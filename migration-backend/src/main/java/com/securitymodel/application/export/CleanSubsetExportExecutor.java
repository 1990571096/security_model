package com.securitymodel.application.export;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.domain.export.CleanSubsetExportTask;
import com.securitymodel.infrastructure.persistence.mapper.CleanSubsetExportTaskMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Lazy;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;

import java.io.File;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;
import java.util.concurrent.Executors;
import java.util.concurrent.ScheduledExecutorService;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;
import java.util.concurrent.atomic.AtomicReference;

@Service
public class CleanSubsetExportExecutor {

    private static final Logger log = LoggerFactory.getLogger(CleanSubsetExportExecutor.class);

    private final CleanSubsetExportTaskMapper mapper;
    private final CleanSubsetExportService service;
    private final com.securitymodel.infrastructure.executor.ExecutorProcessGuard processGuard;
    private final String pythonExecutable;
    private final String pythonScript;
    private final long timeoutSeconds;
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private com.securitymodel.infrastructure.config.InstanceIdentity instanceIdentity;
    @org.springframework.beans.factory.annotation.Value("${security-model.export.lease-seconds:300}")
    private long leaseSeconds = 300;

    @org.springframework.beans.factory.annotation.Autowired
    public CleanSubsetExportExecutor(
            CleanSubsetExportTaskMapper mapper,
            @Lazy CleanSubsetExportService service,
            com.securitymodel.infrastructure.executor.ExecutorProcessGuard processGuard,
            @Value("${security-model.executor.python.executable:python}") String pythonExecutable,
            @Value("${security-model.executor.python.script:}") String pythonScript,
            @Value("${security-model.executor.python.timeout-seconds:3600}") long timeoutSeconds) {
        this(mapper, service, processGuard, pythonExecutable, pythonScript, timeoutSeconds, 300);
    }

    CleanSubsetExportExecutor(
            CleanSubsetExportTaskMapper mapper,
            @Lazy CleanSubsetExportService service,
            com.securitymodel.infrastructure.executor.ExecutorProcessGuard processGuard,
            String pythonExecutable,
            String pythonScript,
            long timeoutSeconds,
            long leaseSeconds) {
        this.mapper = mapper;
        this.service = service;
        this.processGuard = processGuard;
        this.pythonExecutable = pythonExecutable;
        this.pythonScript = pythonScript;
        this.timeoutSeconds = timeoutSeconds;
        this.leaseSeconds = leaseSeconds;
    }

    @Async("taskAsync")
    public void execute(Long exportId) {
        String instanceId = instanceIdentity == null ? "instance-local" : instanceIdentity.id();
        String claimToken = UUID.randomUUID().toString();
        LocalDateTime now = LocalDateTime.now();
        long lease = Math.max(5, leaseSeconds);
        if (mapper.claimForExecution(exportId, instanceId, claimToken,
                now.plusSeconds(lease), now) != 1) {
            return;
        }

        Path runDir = null;
        Process process = null;
        ScheduledExecutorService leaseKeeper = null;
        AtomicBoolean leaseLost = new AtomicBoolean(false);
        AtomicReference<Process> runningProcess = new AtomicReference<>();
        try {
            CleanSubsetExportService.ExportContext context = service.resolveContext(exportId);
            if (pythonScript == null || pythonScript.isBlank()) {
                throw new IllegalStateException("未配置 Python 算法适配器");
            }
            Path outputDir = context.artifactRoot().resolve("clean-subset-exports").normalize();
            Files.createDirectories(outputDir);
            // Every claim writes into its own directory. A stale process that survives a
            // takeover can only finish its own files; it cannot replace the new claim's ZIP.
            String executionKey = "export-" + exportId + "-" + claimToken.substring(0, 8);
            runDir = Files.createDirectories(outputDir.resolve(executionKey));
            String prefix = "clean-subset-ratio-" + context.exportTask().getIsolationRatio();
            Path zip = runDir.resolve(prefix + ".zip");
            Path metadata = runDir.resolve(prefix + ".metadata.json");
            Path zipPart = runDir.resolve(prefix + ".zip.part");
            Path metadataPart = runDir.resolve(prefix + ".metadata.json.part");
            Path logFile = runDir.resolve(prefix + ".export.log");

            if (mapper.updateProgress(exportId, claimToken, 20,
                    LocalDateTime.now().plusSeconds(lease)) != 1) {
                throw new IllegalStateException("导出租约已失效");
            }

            long heartbeatSeconds = Math.max(1, lease / 3);
            leaseKeeper = Executors.newSingleThreadScheduledExecutor(runnable -> {
                Thread thread = new Thread(runnable, "export-lease-" + exportId);
                thread.setDaemon(true);
                return thread;
            });
            Path heartbeatDir = runDir;
            leaseKeeper.scheduleAtFixedRate(() -> {
                if (leaseLost.get()) {
                    return;
                }
                try {
                    LocalDateTime next = LocalDateTime.now().plusSeconds(lease);
                    if (mapper.renewLease(exportId, claimToken, next) != 1) {
                        leaseLost.set(true);
                        Process active = runningProcess.get();
                        if (active != null) {
                            // Losing the token means another instance may already own this
                            // export. Stop the child before it can publish more bytes.
                            processGuard.ensureGone(active, heartbeatDir, 3000, true);
                        }
                    }
                } catch (Exception exception) {
                    // Transient database errors are retried on the next tick; only a
                    // conditional update returning 0 proves the lease was lost.
                    log.warn("导出租约续约暂时失败 exportId={}", exportId, exception);
                }
            }, heartbeatSeconds, heartbeatSeconds, TimeUnit.SECONDS);

            process = new ProcessBuilder(List.of(
                    pythonExecutable, pythonScript, "--export-clean-subset",
                    "--selection-file", context.selectionFile().toString(),
                    "--dataset-root", context.datasetRoot().toString(),
                    "--dataset", "cifar10",
                    "--output", zipPart.toString(),
                    "--metadata", metadataPart.toString()))
                    .directory(new File(context.artifactRoot().toString()))
                    .redirectErrorStream(true)
                    .redirectOutput(logFile.toFile())
                    .start();
            runningProcess.set(process);

            if (!process.waitFor(timeoutSeconds, TimeUnit.SECONDS)) {
                // Kill the whole tree: a Python child writing the ZIP must not survive and
                // keep appending to a file the task has already reported as failed.
                boolean gone = processGuard.ensureGone(process, runDir, 3000, true);
                if (!gone) {
                    throw new IllegalStateException("导出清洗数据集超时，且子进程未能确认退出");
                }
                throw new IllegalStateException("导出清洗数据集超时");
            }
            runningProcess.set(null);
            stopLeaseKeeper(leaseKeeper);
            leaseKeeper = null;

            if (leaseLost.get()) {
                throw new IllegalStateException("导出租约已失效");
            }
            if (mapper.renewLease(exportId, claimToken,
                    LocalDateTime.now().plusSeconds(lease)) != 1) {
                throw new IllegalStateException("导出租约已失效");
            }
            if (process.exitValue() != 0 || !Files.isRegularFile(zipPart) || Files.size(zipPart) == 0) {
                throw new IllegalStateException("Python 导出失败，请查看导出日志");
            }
            Files.move(zipPart, zip, StandardCopyOption.ATOMIC_MOVE);
            if (Files.isRegularFile(metadataPart)) {
                Files.move(metadataPart, metadata, StandardCopyOption.ATOMIC_MOVE);
            }
            String sha256 = sha256(zip);
            if (mapper.markSuccess(exportId, claimToken, zip.toAbsolutePath().toString(),
                    Files.exists(metadata) ? metadata.toAbsolutePath().toString() : null,
                    sha256, LocalDateTime.now()) != 1) {
                throw new IllegalStateException("导出租约已失效，结果未发布");
            }
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            mapper.markFailed(exportId, claimToken, "EXPORT_INTERRUPTED", "导出线程被中断",
                    LocalDateTime.now());
        } catch (Exception exception) {
            mapper.markFailed(exportId, claimToken, "EXPORT_FAILED",
                    exception.getMessage() == null ? "清洗子集导出失败" : exception.getMessage(),
                    LocalDateTime.now());
        } finally {
            runningProcess.set(null);
            stopLeaseKeeper(leaseKeeper);
            if (process != null && process.isAlive()) {
                processGuard.ensureGone(process, runDir, 3000, true);
            }
        }
    }

    private void stopLeaseKeeper(ScheduledExecutorService keeper) {
        if (keeper != null) {
            keeper.shutdownNow();
        }
    }

    private String sha256(Path file) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        try (var input = Files.newInputStream(file)) {
            byte[] buffer = new byte[8192];
            int read;
            while ((read = input.read(buffer)) != -1) {
                digest.update(buffer, 0, read);
            }
        }
        return HexFormat.of().formatHex(digest.digest());
    }
}
