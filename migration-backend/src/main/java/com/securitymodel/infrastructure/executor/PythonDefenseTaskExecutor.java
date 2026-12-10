package com.securitymodel.infrastructure.executor;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.securitymodel.application.task.DefenseTaskRequest;
import com.securitymodel.application.task.ExecutionFingerprintService;
import com.securitymodel.application.task.PythonProcessWaiter;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.DataAccessException;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;
import org.springframework.util.StringUtils;

import java.io.IOException;
import java.nio.channels.FileChannel;
import java.nio.channels.FileLock;
import java.nio.channels.OverlappingFileLockException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import com.securitymodel.infrastructure.observability.TaskRuntimeMetrics;
import org.slf4j.MDC;
import java.nio.file.Path;
import java.nio.file.Paths;
import java.nio.file.StandardCopyOption;
import java.nio.file.StandardOpenOption;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentMap;

@Service
public class PythonDefenseTaskExecutor implements DefenseTaskExecutor {

    private static final Logger log = LoggerFactory.getLogger(PythonDefenseTaskExecutor.class);

    private final PreDefenseTaskMapper taskMapper;
    private final ObjectMapper objectMapper;
    private final ExecutionFingerprintService fingerprintService;
    private final com.securitymodel.application.task.GpuLeaseService gpuLeaseService;
    private final ExecutorArtifactPolicy artifactPolicy;
    private final AttemptProcessRegistry processRegistry;
    private final ExecutorProcessGuard processGuard;
    private final TaskRuntimeMetrics runtimeMetrics;
    private final String pythonExecutable;
    private final String pythonScript;
    private final long timeoutSeconds;
    @Value("${security-model.executor.artifacts.shared-root:}")
    private String sharedArtifactRoot;
    private final ConcurrentMap<String, Process> activeProcesses = new ConcurrentHashMap<>();
    private final java.util.Set<String> canceledRuns = ConcurrentHashMap.newKeySet();

    @Override
    public boolean isConfigured() {
        String workspace = fingerprintService.getWorkspace();
        if (!StringUtils.hasText(pythonScript) || !StringUtils.hasText(pythonExecutable)
                || !StringUtils.hasText(workspace)) {
            return false;
        }
        try {
            Path workingDirectory = Path.of(workspace).toAbsolutePath().normalize();
            if (!processRegistry.matchesWorkspace(workingDirectory)) {
                log.warn("Python 防御执行器校验失败: workspace 不匹配 configured={}", workingDirectory);
                return false;
            }
            Path script = workingDirectory.resolve(pythonScript);
            if (!Files.isRegularFile(script) || !Files.isReadable(script)) {
                log.warn("Python 防御执行器校验失败: script 不可读 path={}", script);
                return false;
            }
            // A bare interpreter name is resolved by the operating system on launch.
            Path executable = Path.of(pythonExecutable);
            boolean bare = executable.getParent() == null && !executable.isAbsolute();
            boolean resolvedExecutable = Files.isExecutable(workingDirectory.resolve(executable))
                    && Files.isRegularFile(workingDirectory.resolve(executable));
            if (!bare && !resolvedExecutable) {
                log.warn("Python 防御执行器校验失败: executable 无效 path={}", workingDirectory.resolve(executable));
                return false;
            }
            return true;
        } catch (java.nio.file.InvalidPathException exception) {
            log.warn("Python 防御执行器校验失败: 路径无效", exception);
            return false;
        }
    }

    public PythonDefenseTaskExecutor(
            PreDefenseTaskMapper taskMapper,
            ObjectMapper objectMapper,
            ExecutionFingerprintService fingerprintService,
            com.securitymodel.application.task.GpuLeaseService gpuLeaseService,
            ExecutorArtifactPolicy artifactPolicy,
            AttemptProcessRegistry processRegistry,
            ExecutorProcessGuard processGuard,
            TaskRuntimeMetrics runtimeMetrics,
            @Value("${security-model.executor.python.executable:python}") String pythonExecutable,
            @Value("${security-model.executor.python.script:}") String pythonScript,
            @Value("${security-model.executor.python.timeout-seconds:3600}") long timeoutSeconds) {
        this.taskMapper = taskMapper;
        this.objectMapper = objectMapper;
        this.fingerprintService = fingerprintService;
        this.gpuLeaseService = gpuLeaseService;
        this.artifactPolicy = artifactPolicy;
        this.processRegistry = processRegistry;
        this.processGuard = processGuard;
        this.runtimeMetrics = runtimeMetrics;
        this.pythonExecutable = pythonExecutable;
        this.pythonScript = pythonScript;
        this.timeoutSeconds = timeoutSeconds;
        log.info("Python 防御执行器配置: executable={}, script={}, workspace={}",
                pythonExecutable, pythonScript, fingerprintService.getWorkspace());
    }

    @Override
    @Async("taskAsync")
    public void runPreDefense(DefenseTaskRequest request) {
        executeAndWait(request);
    }

    /**
     * Worker path: the caller blocks until this returns. The returned value is an audit
     * outcome, not a command to ACK by itself; the consumer re-reads the MySQL terminal
     * state before ACK.
     */
    @Override
    public String executeAndWait(DefenseTaskRequest request) {
        String startedAt = OffsetDateTime.now().toString();
        long metricsStarted = System.nanoTime();
        String metricOutcome = "failed";
        MDC.put("taskId", String.valueOf(request.getTaskId()));
        MDC.put("runId", request.getRunId() == null ? "" : request.getRunId());
        MDC.put("attempt", String.valueOf(request.getAttempt()));
        ExecutionContext context = null;
        // invoke() rejects a blank script before writing request.json, before the pre-start
        // process marker and before ProcessBuilder.start(), so no child can exist in that case.
        boolean executorConfigured = StringUtils.hasText(pythonScript);
        try {
            if (isCanceled(request)) {
                metricOutcome = "canceled";
                return metricOutcome;
            }
            context = createContext(request);
            updateProgress(request, 10);
            String result = invoke(request, context);
            String status = validateResult(result, request);
            artifactPolicy.finalizeAttempt(context.taskDir);
            result = publishSharedArtifacts(request, context, result);
            metricOutcome = finish(request, status, result) ? status : "unknown";
        } catch (DataAccessException exception) {
            // The DB may have committed before disconnecting. Let recovery read the
            // durable state rather than replacing a valid result with a failure.
            metricOutcome = "unknown";
            throw exception;
        } catch (CanceledException exception) {
            metricOutcome = "canceled";
            log.info("Defense task canceled: taskId={}, runId={}", request.getTaskId(), request.getRunId());
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            metricOutcome = "interrupted";
            if (!isCanceled(request)) {
                fail(request, context, startedAt, "TASK_INTERRUPTED", "防御任务执行线程被中断");
            }
        } catch (Exception exception) {
            metricOutcome = "failed";
            if (!isCanceled(request)) {
                fail(request, context, startedAt, classify(exception), stripCode(exception.getMessage()));
                log.error("Defense task failed: taskId={}, runId={}, attempt={}",
                        request.getTaskId(), request.getRunId(), request.getAttempt(), exception);
            } else {
                metricOutcome = "canceled";
            }
        } finally {
            MDC.remove("taskId");
            MDC.remove("runId");
            MDC.remove("attempt");
            runtimeMetrics.recordExecution(metricOutcome, System.nanoTime() - metricsStarted);
            canceledRuns.remove(request.getRunId());
            Process process = activeProcesses.remove(request.getRunId());
            Path taskDir = context == null ? null : context.taskDir;
            boolean cleanupDecisionComplete = false;
            try {
                // Never release the slot while any known executor process may still be alive.
                // When the executor was never configured nothing was started, so probing the
                // tree would only produce a missing-record UNKNOWN and quarantine the slot
                // forever; release the lease directly instead. The same rule applies when
                // the pre-start record fails: no child was started, so there is no tree to
                // probe.
                boolean processStarted = context != null && context.processStarted;
                boolean treeGone = !executorConfigured || !processStarted
                        || processGuard.ensureGone(process, taskDir, 3000, true);
                if (context != null) {
                    artifactPolicy.finalizeAttempt(context.taskDir);
                }
                if (treeGone) {
                    gpuLeaseService.releaseQuietly(request.getGpuLeaseToken());
                } else {
                    gpuLeaseService.markBlocked(request.getTaskId(), request.getRunId(),
                            "EXECUTOR_TREE_ALIVE");
                    log.error("执行进程树未确认退出，GPU 槽位已隔离: taskId={}, runId={}",
                            request.getTaskId(), request.getRunId());
                }
                cleanupDecisionComplete = true;
            } finally {
                // The accepted marker is the consumer's barrier: it may be cleared only after
                // process-tree, artifact and GPU-slot decisions have completed. If any of them
                // throws, keep the marker so intake cannot reopen and a later recovery retries.
                if (cleanupDecisionComplete) {
                    processRegistry.clearAccepted(request.getTaskId(), request.getRunId(),
                            request.getAttempt());
                } else {
                    log.error("执行清理未完成，保留 accepted 标记阻止消费重开: taskId={}, runId={}",
                            request.getTaskId(), request.getRunId());
                }
            }
        }
        return metricOutcome;
    }

    @Override
    public boolean cancelPreDefense(Long taskId, String runId) {
        if (!StringUtils.hasText(runId)) {
            return false;
        }
        canceledRuns.add(runId);
        Process process = activeProcesses.get(runId);
        if (process == null) {
            return false;
        }
        process.descendants().forEach(ProcessHandle::destroyForcibly);
        process.destroyForcibly();
        return true;
    }

    private ExecutionContext createContext(DefenseTaskRequest request) throws IOException {
        Path taskDir = Paths.get(fingerprintService.getWorkspace(), "pre_defense-" + request.getTaskId(),
                "attempt-" + request.getAttempt()).toAbsolutePath().normalize();
        Files.createDirectories(taskDir);
        return new ExecutionContext(taskDir, taskDir.resolve("request.json"), taskDir.resolve("result.json"),
                taskDir.resolve("stdout.log"), taskDir.resolve("stderr.log"),
                taskDir.resolve("progress.json"));
    }

    private String publishSharedArtifacts(DefenseTaskRequest request, ExecutionContext context,
                                          String rawResult) throws IOException {
        if (!StringUtils.hasText(sharedArtifactRoot) || context == null) {
            return rawResult;
        }
        Path localRoot = context.taskDir.toRealPath();
        Path sharedRoot = Path.of(sharedArtifactRoot).toAbsolutePath().normalize();
        Files.createDirectories(sharedRoot);
        sharedRoot = sharedRoot.toRealPath();
        Path taskRoot = sharedRoot.resolve("task-" + request.getTaskId()).normalize();
        Path runRoot = taskRoot.resolve(request.getRunId()).normalize();
        Path published = runRoot.resolve("attempt-" + request.getAttempt()).normalize();
        if (!taskRoot.startsWith(sharedRoot) || !runRoot.startsWith(taskRoot)
                || !published.startsWith(runRoot)) {
            throw new IOException("共享产物路径无效");
        }
        if (Files.isSymbolicLink(taskRoot)) {
            throw new IOException("共享产物任务目录不能是符号链接");
        }
        Files.createDirectories(taskRoot);
        if (!taskRoot.toRealPath().startsWith(sharedRoot)) {
            throw new IOException("共享产物任务目录不能越出配置根目录");
        }
        if (Files.isSymbolicLink(runRoot)) {
            throw new IOException("共享产物运行目录不能是符号链接");
        }
        Files.createDirectories(runRoot);
        if (!runRoot.toRealPath().startsWith(sharedRoot)) {
            throw new IOException("共享产物目录不能越出配置根目录");
        }
        if (Files.exists(published, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
            throw new IOException("共享产物 attempt 已存在，拒绝覆盖");
        }
        Path publicationLock = runRoot.resolve(".attempt-" + request.getAttempt() + ".publishing.lock");
        Path staging = null;
        try (FileChannel lockChannel = FileChannel.open(publicationLock,
                StandardOpenOption.CREATE, StandardOpenOption.WRITE);
             FileLock ignored = acquirePublicationLock(lockChannel)) {
            if (Files.exists(published, java.nio.file.LinkOption.NOFOLLOW_LINKS)) {
                throw new IOException("共享产物 attempt 已存在，拒绝覆盖");
            }
            staging = Files.createTempDirectory(runRoot, ".publishing-");
            try (var entries = Files.walk(localRoot)) {
                for (Path source : entries.filter(Files::isRegularFile).toList()) {
                    Path relative = localRoot.relativize(source);
                    if (isPrivateExecutorFile(source.getFileName().toString())) {
                        continue;
                    }
                    Path realSource = source.toRealPath();
                    if (!realSource.startsWith(localRoot)) {
                        throw new IOException("执行器文件越出 attempt 工作目录");
                    }
                    Path target = staging.resolve(relative).normalize();
                    if (!target.startsWith(staging)) {
                        throw new IOException("执行器文件路径无效");
                    }
                    Files.createDirectories(target.getParent());
                    Files.copy(realSource, target);
                }
            }
            try {
                Files.move(staging, published, StandardCopyOption.ATOMIC_MOVE);
            } catch (java.nio.file.AtomicMoveNotSupportedException exception) {
                Files.move(staging, published);
            }
        } catch (IOException | RuntimeException exception) {
            deleteTree(staging);
            throw exception;
        }

        ObjectNode result = (ObjectNode) objectMapper.readTree(rawResult);
        JsonNode artifactsNode = result.path("artifacts");
        if (artifactsNode instanceof ObjectNode artifacts) {
            artifacts.put("path", published.toString());
            artifacts.put("storage", "shared-filesystem");
            artifacts.put("task_id", request.getTaskId());
            artifacts.put("run_id", request.getRunId());
            artifacts.put("attempt", request.getAttempt());
            rewritePublishedPaths(artifacts, localRoot, published);
            var logs = objectMapper.createArrayNode();
            for (String name : List.of("stdout.log", "stderr.log")) {
                Path log = published.resolve(name);
                if (Files.isRegularFile(log)) {
                    logs.add(log.toString());
                }
            }
            artifacts.set("logs", logs);
        }
        return objectMapper.writeValueAsString(result);
    }

    private FileLock acquirePublicationLock(FileChannel channel) throws IOException {
        try {
            FileLock lock = channel.tryLock();
            if (lock == null) {
                throw new IOException("共享产物 attempt 正在由其他 Worker 发布，拒绝并发写入");
            }
            return lock;
        } catch (OverlappingFileLockException exception) {
            throw new IOException("共享产物 attempt 正在由当前进程并发发布，拒绝并发写入", exception);
        }
    }

    private boolean isPrivateExecutorFile(String name) {
        String normalized = name.toLowerCase(java.util.Locale.ROOT);
        return normalized.startsWith(".") || normalized.endsWith(".part")
                || normalized.endsWith(".tmp")
                || List.of("request.json", "result.json", "progress.json", "process.json",
                "python-children.json", "manifest.json").contains(normalized);
    }

    private void rewritePublishedPaths(JsonNode node, Path localRoot, Path publishedRoot) {
        if (node instanceof ObjectNode object) {
            List<String> names = new ArrayList<>();
            object.fieldNames().forEachRemaining(names::add);
            for (String name : names) {
                JsonNode value = object.get(name);
                if (value.isTextual()) {
                    object.put(name, rewritePath(value.asText(), localRoot, publishedRoot));
                } else {
                    rewritePublishedPaths(value, localRoot, publishedRoot);
                }
            }
        } else if (node instanceof com.fasterxml.jackson.databind.node.ArrayNode array) {
            for (int index = 0; index < array.size(); index++) {
                JsonNode value = array.get(index);
                if (value.isTextual()) {
                    array.set(index, objectMapper.getNodeFactory().textNode(
                            rewritePath(value.asText(), localRoot, publishedRoot)));
                } else {
                    rewritePublishedPaths(value, localRoot, publishedRoot);
                }
            }
        }
    }

    private String rewritePath(String raw, Path localRoot, Path publishedRoot) {
        try {
            Path value = Path.of(raw).toAbsolutePath().normalize();
            if (value.startsWith(localRoot)) {
                Path replacement = publishedRoot.resolve(localRoot.relativize(value)).normalize();
                if (replacement.startsWith(publishedRoot)) {
                    return replacement.toString();
                }
            }
        } catch (RuntimeException ignored) {
            // Non-path result strings are left unchanged.
        }
        return raw;
    }

    private void deleteTree(Path root) {
        if (root == null || !Files.exists(root)) {
            return;
        }
        try (var entries = Files.walk(root)) {
            for (Path entry : entries.sorted(java.util.Comparator.reverseOrder()).toList()) {
                Files.deleteIfExists(entry);
            }
        } catch (IOException exception) {
            log.warn("Could not remove unpublished artifact staging directory: {}", root, exception);
        }
    }

    private String invoke(DefenseTaskRequest request, ExecutionContext context)
            throws IOException, InterruptedException, CanceledException {
        if (!StringUtils.hasText(pythonScript)) {
            throw new IllegalStateException("EXECUTOR_NOT_CONFIGURED: 未配置 security-model.executor.python.script（环境变量 SECURITY_MODEL_EXECUTOR_PYTHON_SCRIPT）");
        }
        Files.writeString(context.requestFile, objectMapper.writeValueAsString(request), StandardCharsets.UTF_8);
        List<String> command = List.of(pythonExecutable, pythonScript,
                "--stage", request.getStage(),
                "--request", context.requestFile.toString(),
                "--result", context.resultFile.toString(),
                "--progress-file", context.progressFile.toString());
        ProcessBuilder builder = new ProcessBuilder(command)
                .redirectOutput(context.stdoutFile.toFile())
                .redirectError(context.stderrFile.toFile());
        builder.directory(Paths.get(fingerprintService.getWorkspace()).toFile());
        try {
            // Pre-start marker: if this cannot be written we must not start an untraceable child.
            processRegistry.prepare(context.taskDir);
        } catch (IOException exception) {
            throw new IllegalStateException("PROCESS_RECORD_FAILED: 无法记录执行进程，已拒绝启动", exception);
        }
        Process process = builder.start();
        context.processStarted = true;
        activeProcesses.put(request.getRunId(), process);
        runtimeMetrics.recordProcessStarted(request.getAcceptedAt());
        try {
            processRegistry.record(context.taskDir, process);
        } catch (IOException | RuntimeException exception) {
            // The child is already running but untraceable. Kill it before reporting failure.
            boolean gone = processGuard.ensureGone(process, context.taskDir, 3000, true);
            if (!gone) {
                gpuLeaseService.markBlocked(request.getTaskId(), request.getRunId(),
                        "EXECUTOR_TREE_ALIVE");
            }
            throw new IllegalStateException("PROCESS_RECORD_FAILED: 无法记录执行进程，已终止本次执行", exception);
        }
        try {
            PythonProcessWaiter.Outcome outcome = new PythonProcessWaiter()
                    .waitFor(process, timeoutSeconds, () -> isCanceled(request),
                            context.progressFile, path -> updateProgressFromSnapshot(request, path));
            if (outcome == PythonProcessWaiter.Outcome.CANCELED) {
                throw new CanceledException();
            }
            if (outcome == PythonProcessWaiter.Outcome.TIMED_OUT) {
                throw new IllegalStateException("TASK_TIMEOUT: 防御任务执行超过 " + timeoutSeconds + " 秒");
            }
            String result = readIfExists(context.resultFile);
            if (process.exitValue() != 0 && !isFailedResult(result)) {
                String stderr = readIfExists(context.stderrFile);
                throw new IllegalStateException(classifyProcessFailure(stderr)
                        + ": Python 进程退出码 " + process.exitValue() + "，stderr: " + stderr);
            }
            updateProgress(request, 90);
            if (!StringUtils.hasText(result)) {
                throw new IllegalStateException("RESULT_MISSING: 未生成 result.json");
            }
            return result;
        } catch (InterruptedException exception) {
            processGuard.ensureGone(process, context.taskDir, 3000, true);
            throw exception;
        }
    }

    private String validateResult(String raw, DefenseTaskRequest request) {
        try {
            JsonNode result = objectMapper.readTree(raw);
            requireText(result, "executor");
            requireText(result, "stage");
            requireText(result, "message");
            requireText(result, "started_at");
            requireText(result, "finished_at");
            if (!"pre_defense".equals(result.get("stage").asText())) {
                throw new IllegalStateException("RESULT_PROTOCOL_ERROR: stage 不匹配");
            }
            if (!request.getRunId().equals(text(result, "run_id"))
                    || !request.getAttempt().equals(result.path("attempt").asInt(-1))) {
                throw new IllegalStateException("RESULT_PROTOCOL_ERROR: run_id 或 attempt 不匹配");
            }
            String status = text(result, "status");
            if (!"success".equals(status) && !"failed".equals(status)) {
                throw new IllegalStateException("RESULT_PROTOCOL_ERROR: status 必须为 success 或 failed");
            }
            if (!result.has("artifacts") || !result.get("artifacts").isObject()) {
                throw new IllegalStateException("RESULT_PROTOCOL_ERROR: artifacts 必须为 JSON 对象");
            }
            if ("failed".equals(status)
                    && (!StringUtils.hasText(text(result, "error_code"))
                    || !StringUtils.hasText(text(result, "failure_reason")))) {
                throw new IllegalStateException("RESULT_PROTOCOL_ERROR: failed 结果缺少错误信息");
            }
            return status;
        } catch (IllegalStateException exception) {
            throw exception;
        } catch (Exception exception) {
            throw new IllegalStateException("RESULT_INVALID_JSON: result.json 不是合法 JSON", exception);
        }
    }

    /**
     * Progress is a lease-fenced writeback. The Worker only learns that it lost the slot after
     * the fact, so the SQL itself must reject a write made with a lease that expired, was
     * released, or was superseded; 0 rows is recorded instead of silently reviving a stale run.
     */
    private void updateProgress(DefenseTaskRequest request, int progress) {
        if (!StringUtils.hasText(request.getGpuLeaseToken())
                || !StringUtils.hasText(request.getGpuSlotId())) {
            taskMapper.updateRunningProgress(request.getTaskId(), request.getRunId(), progress);
            return;
        }
        int updated = taskMapper.updateRunningProgressFenced(request.getTaskId(), request.getRunId(),
                request.getAttempt(), progress, request.getGpuSlotId(), request.getGpuLeaseToken(),
                java.time.LocalDateTime.now());
        if (updated != 1) {
            log.warn("陈旧进度写回被拒绝: taskId={}, runId={}, attempt={}, progress={}, slot={}",
                    request.getTaskId(), request.getRunId(), request.getAttempt(), progress,
                    request.getGpuSlotId());
        }
    }

    private void updateProgressFromSnapshot(DefenseTaskRequest request, Path progressFile) {
        try {
            JsonNode snapshot = objectMapper.readTree(Files.readString(progressFile, StandardCharsets.UTF_8));
            String runId = text(snapshot, "run_id");
            int attempt = snapshot.path("attempt").asInt(-1);
            if (runId != null && !runId.equals(request.getRunId())) {
                return;
            }
            if (attempt >= 0 && !request.getAttempt().equals(attempt)) {
                return;
            }
            if (!snapshot.has("progress") || !snapshot.get("progress").canConvertToInt()) {
                return;
            }
            int progress = Math.max(0, Math.min(99, snapshot.get("progress").asInt()));
            updateProgress(request, progress);
        } catch (Exception exception) {
            log.debug("Ignore malformed defense progress snapshot: {}", progressFile, exception);
        }
    }

    private boolean finish(DefenseTaskRequest request, String status, String result) {
        int progress = "success".equals(status) ? 100 : 0;
        if (!StringUtils.hasText(request.getGpuLeaseToken())
                || !StringUtils.hasText(request.getGpuSlotId())) {
            return taskMapper.finishWithResultForAttempt(request.getTaskId(), request.getRunId(),
                    request.getAttempt(), result, status, progress,
                    java.time.LocalDateTime.now()) == 1;
        }
        int updated = taskMapper.finishWithResultForAttemptFenced(request.getTaskId(),
                request.getRunId(), request.getAttempt(), result, status, progress,
                java.time.LocalDateTime.now(), request.getGpuSlotId(), request.getGpuLeaseToken(),
                java.time.LocalDateTime.now());
        if (updated != 1) {
            // The result is real but this Worker may no longer decide the attempt: the lease
            // expired, was released, or the slot was quarantined. Never claim success here.
            log.warn("陈旧终态写回被拒绝，结果保持未收敛: taskId={}, runId={}, attempt={}, status={}, slot={}",
                    request.getTaskId(), request.getRunId(), request.getAttempt(), status,
                    request.getGpuSlotId());
            return false;
        }
        return true;
    }

    private void fail(DefenseTaskRequest request, ExecutionContext context, String startedAt,
                      String errorCode, String reason) {
        ObjectNode result = objectMapper.createObjectNode();
        result.put("executor", "spring-boot-python-process");
        result.put("stage", "pre_defense");
        result.put("status", "failed");
        result.put("message", "防御任务执行失败");
        result.put("run_id", request.getRunId());
        result.put("attempt", request.getAttempt());
        result.put("error_code", errorCode);
        // Never persist the raw exception/stderr: it can contain paths, commands and
        // sample markers. The exact detail stays in the server log.
        result.put("failure_reason", com.securitymodel.application.task.TaskFailureMessages.forCode(errorCode));
        log.warn("Defense execution failed: taskId={}, runId={}, errorCode={}",
                request.getTaskId(), request.getRunId(), errorCode);
        result.put("started_at", startedAt);
        result.put("finished_at", OffsetDateTime.now().toString());
        result.set("artifacts", artifacts(context));
        String serialized = result.toString();
        try {
            if (context != null) {
                artifactPolicy.finalizeAttempt(context.taskDir);
                serialized = publishSharedArtifacts(request, context, serialized);
            }
        } catch (Exception exception) {
            log.warn("Failed task artifacts could not be published: taskId={}, runId={}, reason={}",
                    request.getTaskId(), request.getRunId(), exception.getMessage());
            if (StringUtils.hasText(sharedArtifactRoot)) {
                ObjectNode unavailable = (ObjectNode) result.get("artifacts");
                unavailable.remove(List.of("path", "logs"));
                unavailable.put("available", false);
                serialized = result.toString();
            }
        }
        finish(request, "failed", serialized);
    }

    private ObjectNode artifacts(ExecutionContext context) {
        ObjectNode artifacts = objectMapper.createObjectNode();
        artifacts.put("type", "executor_workspace");
        artifacts.put("available", context != null);
        if (context != null) {
            if (!StringUtils.hasText(sharedArtifactRoot)) {
                artifacts.put("path", context.taskDir.toString());
                var logs = objectMapper.createArrayNode();
                logs.add(context.stdoutFile.toString());
                logs.add(context.stderrFile.toString());
                artifacts.set("logs", logs);
            }
        }
        return artifacts;
    }

    private boolean isCanceled(DefenseTaskRequest request) {
        return request.getRunId() != null && canceledRuns.contains(request.getRunId());
    }

    private boolean isFailedResult(String raw) {
        try {
            return "failed".equals(text(objectMapper.readTree(raw), "status"));
        } catch (Exception ignored) {
            return false;
        }
    }

    private String readIfExists(Path path) throws IOException {
        return Files.exists(path) ? Files.readString(path, StandardCharsets.UTF_8) : "";
    }

    private void requireText(JsonNode node, String field) {
        if (!StringUtils.hasText(text(node, field))) {
            throw new IllegalStateException("RESULT_PROTOCOL_ERROR: " + field + " 是必填项");
        }
    }

    private String text(JsonNode node, String field) {
        return node == null || node.get(field) == null ? null : node.get(field).asText();
    }

    private String classify(Exception exception) {
        String message = exception.getMessage();
        if (StringUtils.hasText(message) && message.contains(":")) {
            String code = message.substring(0, message.indexOf(':'));
            if (List.of("EXECUTOR_NOT_CONFIGURED", "TASK_TIMEOUT", "PYTHON_PROCESS_EXITED",
                    "RESULT_MISSING", "RESULT_INVALID_JSON", "RESULT_PROTOCOL_ERROR",
                    "GPU_OOM", "CUDA_UNAVAILABLE", "GPU_LOCK_BUSY",
                    "GPU_LEASE_LOST", "GPU_BUSY", "PROCESS_RECORD_FAILED").contains(code)) {
                return code;
            }
        }
        return "PYTHON_EXECUTION_ERROR";
    }

    /**
     * Stable failure code for a child process that died without writing result.json.
     * Text matching only; never used to infer success.
     */
    static String classifyProcessFailure(String output) {
        String lowered = output == null ? "" : output.toLowerCase(java.util.Locale.ROOT);
        if (lowered.contains("cuda out of memory")
                || lowered.contains("outofmemoryerror")
                || lowered.contains("cublas_status_alloc_failed")
                || lowered.contains("cudnn_status_alloc_failed")) {
            return "GPU_OOM";
        }
        if (lowered.contains("no cuda-capable device")
                || lowered.contains("cuda driver version")
                || lowered.contains("torch not compiled with cuda")
                || lowered.contains("cuda_error_no_device")
                || lowered.contains("no device of requested type")) {
            return "CUDA_UNAVAILABLE";
        }
        if (lowered.contains("gpu_lock_busy") || lowered.contains(".security-model-vab.lock")) {
            return "GPU_LOCK_BUSY";
        }
        return "PYTHON_PROCESS_EXITED";
    }

    private String stripCode(String message) {
        if (!StringUtils.hasText(message)) {
            return "未知执行错误";
        }
        int index = message.indexOf(':');
        return index > 0 ? message.substring(index + 1).trim() : message;
    }

    private static final class ExecutionContext {
        private final Path taskDir;
        private final Path requestFile;
        private final Path resultFile;
        private final Path stdoutFile;
        private final Path stderrFile;
        private final Path progressFile;
        private boolean processStarted;

        private ExecutionContext(Path taskDir, Path requestFile, Path resultFile,
                                 Path stdoutFile, Path stderrFile, Path progressFile) {
            this.taskDir = taskDir;
            this.requestFile = requestFile;
            this.resultFile = resultFile;
            this.stdoutFile = stdoutFile;
            this.stderrFile = stderrFile;
            this.progressFile = progressFile;
        }
    }

    private static class CanceledException extends Exception {
        private static final long serialVersionUID = 1L;
    }
}
