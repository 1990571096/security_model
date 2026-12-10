package com.securitymodel.infrastructure.executor;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.application.task.DefenseTaskRequest;
import com.securitymodel.application.task.ExecutionFingerprintService;
import com.securitymodel.application.task.GpuLeaseService;
import com.securitymodel.infrastructure.observability.TaskRuntimeMetrics;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.junit.jupiter.api.Assumptions.assumeTrue;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;

/**
 * R2-07: cancel/timeout must terminate the short parent+child tree and only then release
 * the lease; a surviving tree must quarantine the slot. Uses a stub Python process, never LDD.
 */
class PythonDefenseTaskExecutorProcessTest {

    private final ObjectMapper objectMapper = new ObjectMapper();
    private final PreDefenseTaskMapper taskMapper = mock(PreDefenseTaskMapper.class);
    private final GpuLeaseService leaseService = mock(GpuLeaseService.class);

    @Test
    void configurationRequiresReadableScriptMatchingWorkspaceAndExplicitInterpreter(@TempDir Path workspace)
            throws IOException {
        Path script = Files.writeString(workspace.resolve("stub.py"), "");
        assertTrue(configured(workspace, workspace.toString(), "python", "stub.py"));
        assertFalse(configured(workspace, "", "python", script.toString()));
        assertFalse(configured(workspace, workspace.resolve("other").toString(), "python", script.toString()));
        assertFalse(configured(workspace, workspace.toString(), "python", "missing.py"));
        assertFalse(configured(workspace, workspace.toString(),
                workspace.resolve("missing-interpreter").toString(), script.toString()));
    }

    @Test
    void sharedArtifactPublicationRewritesPathsAndExcludesWorkerPrivateFiles(@TempDir Path workspace)
            throws Exception {
        Path localWorkspace = Files.createDirectories(workspace.resolve("worker-local"));
        Path sharedRoot = Files.createDirectories(workspace.resolve("shared"));
        Path script = Files.writeString(localWorkspace.resolve("stub.py"), "");
        ExecutionFingerprintService fingerprint = new ExecutionFingerprintService(objectMapper,
                localWorkspace.toString(), "python", script.toString(), false, 1024);
        PythonDefenseTaskExecutor executor = new PythonDefenseTaskExecutor(taskMapper, objectMapper, fingerprint,
                leaseService, new ExecutorArtifactPolicy(objectMapper, 1024),
                new AttemptProcessRegistry(objectMapper, localWorkspace.toString()),
                new ExecutorProcessGuard(objectMapper), mock(TaskRuntimeMetrics.class),
                "python", script.toString(), 1);
        var sharedRootField = PythonDefenseTaskExecutor.class.getDeclaredField("sharedArtifactRoot");
        sharedRootField.setAccessible(true);
        sharedRootField.set(executor, sharedRoot.toString());

        DefenseTaskRequest request = request(73L, "shared-run-73");
        Method createContext = PythonDefenseTaskExecutor.class.getDeclaredMethod(
                "createContext", DefenseTaskRequest.class);
        createContext.setAccessible(true);
        Object context = createContext.invoke(executor, request);
        var taskDirField = context.getClass().getDeclaredField("taskDir");
        taskDirField.setAccessible(true);
        Path taskDir = (Path) taskDirField.get(context);
        Path preview = Files.writeString(taskDir.resolve("preview.png"), "preview");
        Files.writeString(taskDir.resolve("stdout.log"), "worker output");
        Files.writeString(taskDir.resolve("request.json"), "private request");
        Files.writeString(taskDir.resolve("progress.json"), "private progress");
        Files.writeString(taskDir.resolve("process.json"), "private process");
        Files.writeString(taskDir.resolve("python-children.json"), "private children");
        Files.writeString(taskDir.resolve("result.json"), "private result");
        Files.writeString(taskDir.resolve(".staging.tmp"), "private staging");

        var result = objectMapper.createObjectNode();
        var artifacts = result.putObject("artifacts");
        artifacts.put("path", taskDir.toString());
        artifacts.put("preview", preview.toString());
        artifacts.put("workerId", "worker-1");

        Method publish = PythonDefenseTaskExecutor.class.getDeclaredMethod(
                "publishSharedArtifacts", DefenseTaskRequest.class, context.getClass(), String.class);
        publish.setAccessible(true);
        Path runRoot = sharedRoot.resolve("task-" + request.getTaskId())
                .resolve(request.getRunId()).toAbsolutePath().normalize();
        Files.createDirectories(runRoot);
        Path publicationLock = runRoot.resolve(
                ".attempt-" + request.getAttempt() + ".publishing.lock");
        try (FileChannel channel = FileChannel.open(publicationLock,
                StandardOpenOption.CREATE, StandardOpenOption.WRITE);
             var heldLock = channel.lock()) {
            InvocationTargetException inProgress = assertThrows(InvocationTargetException.class,
                    () -> publish.invoke(executor, request, context, result.toString()));
            assertTrue(inProgress.getCause() instanceof IOException,
                    "a concurrent publisher must not write into the same attempt");
            assertFalse(Files.exists(runRoot.resolve("attempt-" + request.getAttempt())),
                    "a rejected publisher must not expose a partial attempt");
        }

        // A process crash releases the OS lock but leaves its lock file behind. A later
        // publisher must recover without deleting a file another publisher may be using.
        String publishedJson = (String) publish.invoke(executor, request, context, result.toString());
        var publishedArtifacts = objectMapper.readTree(publishedJson).path("artifacts");
        Path publishedDir = Path.of(publishedArtifacts.path("path").asText());

        assertEquals("shared-filesystem", publishedArtifacts.path("storage").asText());
        assertEquals(publishedDir.resolve("preview.png").toString(),
                publishedArtifacts.path("preview").asText());
        assertEquals("worker-1", publishedArtifacts.path("workerId").asText());
        assertTrue(Files.isRegularFile(publishedDir.resolve("preview.png")));
        assertEquals("worker output", Files.readString(publishedDir.resolve("stdout.log")));
        for (String privateName : new String[]{"request.json", "progress.json", "process.json",
                "python-children.json", "result.json", ".staging.tmp"}) {
            assertFalse(Files.exists(publishedDir.resolve(privateName)), privateName + " must stay local");
        }
        InvocationTargetException duplicate = assertThrows(InvocationTargetException.class,
                () -> publish.invoke(executor, request, context, result.toString()));
        assertTrue(duplicate.getCause() instanceof IOException,
                "a second publication must not overwrite an existing attempt");
    }

    private boolean configured(Path workspace, String registryWorkspace, String interpreter, String script) {
        var fingerprint = new ExecutionFingerprintService(objectMapper, workspace.toString(),
                interpreter, script, false, 1024);
        return new PythonDefenseTaskExecutor(taskMapper, objectMapper, fingerprint, leaseService,
                new ExecutorArtifactPolicy(objectMapper, 0),
                new AttemptProcessRegistry(objectMapper, registryWorkspace),
                new ExecutorProcessGuard(objectMapper), mock(TaskRuntimeMetrics.class),
                interpreter, script, 1).isConfigured();
    }

    @Test
    void timeoutKillsTheWholeShortProcessTreeAndReleasesOnlyAfterExit(@TempDir Path workspace) throws Exception {
        assumeTrue(pythonAvailable(), "python is not available on this host");
        PythonDefenseTaskExecutor executor = executor(workspace, 1);
        DefenseTaskRequest request = request(41L, "run-timeout");

        executor.runPreDefense(request);

        verify(leaseService, never()).markBlocked(any(), anyString(), anyString());
        verify(leaseService).releaseQuietly(request.getGpuLeaseToken());
        assertFalse(rootAlive(workspace, 41L), "the timed-out parent must be gone");
        assertFalse(childAlive(workspace, 41L), "the timed-out descendant must be gone");
    }

    @Test
    void cancelKillsTheWholeShortProcessTreeBeforeReleasingTheLease(@TempDir Path workspace) throws Exception {
        assumeTrue(pythonAvailable(), "python is not available on this host");
        PythonDefenseTaskExecutor executor = executor(workspace, 60);
        DefenseTaskRequest request = request(42L, "run-cancel");
        ExecutorService worker = Executors.newSingleThreadExecutor();
        try {
            worker.submit(() -> executor.runPreDefense(request));
            waitFor(workspace.resolve("pre_defense-42").resolve("attempt-1").resolve("root.pid"), 10);

            executor.cancelPreDefense(42L, "run-cancel");
            worker.shutdown();
            assertTrue(worker.awaitTermination(20, TimeUnit.SECONDS));

            verify(leaseService).releaseQuietly(request.getGpuLeaseToken());
            assertFalse(rootAlive(workspace, 42L), "cancel must stop the parent");
            assertFalse(childAlive(workspace, 42L), "cancel must stop descendants too");
        } finally {
            worker.shutdownNow();
        }
    }

    private PythonDefenseTaskExecutor executor(Path workspace, long timeoutSeconds) throws IOException {
        Path script = workspace.resolve("stub_ldd.py");
        Files.writeString(script, String.join("\n",
                "import os, subprocess, sys, time",
                "root = os.path.dirname(sys.argv[sys.argv.index('--result') + 1])",
                "open(os.path.join(root, 'root.pid'), 'w').write(str(os.getpid()))",
                "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])",
                "open(os.path.join(root, 'child.pid'), 'w').write(str(child.pid))",
                "open(os.path.join(root, 'python-children.json'), 'w').write('{\"pids\":[%d]}' % child.pid)",
                "time.sleep(60)"), StandardCharsets.UTF_8);
        ExecutionFingerprintService fingerprint =
                new ExecutionFingerprintService(objectMapper, workspace.toString(), "python", script.toString(),
                        false, 1024);
        return new PythonDefenseTaskExecutor(taskMapper, objectMapper, fingerprint, leaseService,
                new ExecutorArtifactPolicy(objectMapper, 0),
                new AttemptProcessRegistry(objectMapper, workspace.toString()),
                new ExecutorProcessGuard(objectMapper), mock(TaskRuntimeMetrics.class),
                "python", script.toString(), timeoutSeconds);
    }

    private DefenseTaskRequest request(long taskId, String runId) {
        return DefenseTaskRequest.builder()
                .taskId(taskId)
                .runId(runId)
                .attempt(1)
                .stage("pre_defense")
                .gpuLeaseToken("token-" + taskId)
                .build();
    }

    private void waitFor(Path file, int seconds) throws InterruptedException {
        long deadline = System.currentTimeMillis() + seconds * 1000L;
        while (System.currentTimeMillis() < deadline) {
            if (Files.isRegularFile(file)) {
                return;
            }
            Thread.sleep(100);
        }
        throw new IllegalStateException("stub process did not start: " + file);
    }

    private boolean rootAlive(Path workspace, long taskId) throws IOException {
        return pidAlive(workspace.resolve("pre_defense-" + taskId).resolve("attempt-1").resolve("root.pid"));
    }

    private boolean childAlive(Path workspace, long taskId) throws IOException {
        return pidAlive(workspace.resolve("pre_defense-" + taskId).resolve("attempt-1").resolve("child.pid"));
    }

    private boolean pidAlive(Path pidFile) throws IOException {
        if (!Files.isRegularFile(pidFile)) {
            return false;
        }
        long pid = Long.parseLong(Files.readString(pidFile).trim());
        return ProcessHandle.of(pid).map(ProcessHandle::isAlive).orElse(false);
    }

    private boolean pythonAvailable() {
        try {
            return new ProcessBuilder("python", "-c", "print(1)").redirectErrorStream(true).start().waitFor() == 0;
        } catch (IOException | InterruptedException exception) {
            return false;
        }
    }
}
