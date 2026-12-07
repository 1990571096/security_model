package com.securitymodel.application.export;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.domain.export.CleanSubsetExportTask;
import com.securitymodel.infrastructure.persistence.mapper.CleanSubsetExportTaskMapper;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Lazy;
import org.springframework.scheduling.annotation.Async;
import org.springframework.stereotype.Service;

import java.io.File;
import java.nio.file.*;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.HexFormat;
import java.util.List;
import java.util.UUID;

@Service
public class CleanSubsetExportExecutor {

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

    public CleanSubsetExportExecutor(
            CleanSubsetExportTaskMapper mapper,
            @Lazy CleanSubsetExportService service,
            com.securitymodel.infrastructure.executor.ExecutorProcessGuard processGuard,
            @Value("${security-model.executor.python.executable:python}") String pythonExecutable,
            @Value("${security-model.executor.python.script:}") String pythonScript,
            @Value("${security-model.executor.python.timeout-seconds:3600}") long timeoutSeconds) {
        this.mapper = mapper;
        this.service = service;
        this.processGuard = processGuard;
        this.pythonExecutable = pythonExecutable;
        this.pythonScript = pythonScript;
        this.timeoutSeconds = timeoutSeconds;
    }

    @Async("taskAsync")
    public void execute(Long exportId) {
        String instanceId = instanceIdentity == null ? "instance-local" : instanceIdentity.id();
        String claimToken = UUID.randomUUID().toString();
        LocalDateTime now = LocalDateTime.now();
        long lease = Math.max(30, leaseSeconds);
        if (mapper.claimForExecution(exportId, instanceId, claimToken,
                now.plusSeconds(lease), now) != 1) {
            return;
        }
        CleanSubsetExportService.ExportContext context = null;
        try {
            context = service.resolveContext(exportId);
            if (pythonScript == null || pythonScript.isBlank()) {
                throw new IllegalStateException("未配置 Python 算法适配器");
            }
            Path outputDir = context.artifactRoot().resolve("clean-subset-exports").normalize();
            Files.createDirectories(outputDir);
            String prefix = "clean-subset-ratio-" + context.exportTask().getIsolationRatio();
            Path zip = outputDir.resolve(prefix + ".zip");
            Path metadata = outputDir.resolve(prefix + ".metadata.json");
            Path zipPart = outputDir.resolve(prefix + ".zip.part");
            Path metadataPart = outputDir.resolve(prefix + ".metadata.json.part");
            Files.deleteIfExists(zipPart);
            Files.deleteIfExists(metadataPart);
            Path log = outputDir.resolve(prefix + ".export.log");
            mapper.updateProgress(exportId, claimToken, 20,
                    LocalDateTime.now().plusSeconds(lease));
            Process process = new ProcessBuilder(List.of(
                    pythonExecutable, pythonScript, "--export-clean-subset",
                    "--selection-file", context.selectionFile().toString(),
                    "--dataset-root", context.datasetRoot().toString(),
                    "--dataset", "cifar10",
                    "--output", zipPart.toString(),
                    "--metadata", metadataPart.toString()))
                    .directory(new File(context.artifactRoot().toString()))
                    .redirectErrorStream(true)
                    .redirectOutput(log.toFile())
                    .start();
            if (!process.waitFor(timeoutSeconds, java.util.concurrent.TimeUnit.SECONDS)) {
                // Kill the whole tree: a Python child writing the ZIP must not survive and
                // keep appending to a file the task has already reported as failed.
                boolean gone = processGuard.ensureGone(process, outputDir, 3000, true);
                if (!gone) {
                    throw new IllegalStateException("导出清洗数据集超时，且子进程未能确认退出");
                }
                throw new IllegalStateException("导出清洗数据集超时");
            }
            mapper.updateProgress(exportId, claimToken, 85,
                    LocalDateTime.now().plusSeconds(lease));
            if (process.exitValue() != 0 || !Files.isRegularFile(zipPart) || Files.size(zipPart) == 0) {
                throw new IllegalStateException("Python 导出失败，请查看导出日志");
            }
            Files.move(zipPart, zip, StandardCopyOption.REPLACE_EXISTING);
            if (Files.isRegularFile(metadataPart)) {
                Files.move(metadataPart, metadata, StandardCopyOption.REPLACE_EXISTING);
            }
            mapper.markSuccess(exportId, claimToken, zip.toAbsolutePath().toString(),
                    Files.exists(metadata) ? metadata.toAbsolutePath().toString() : null,
                    sha256(zip), LocalDateTime.now());
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            mapper.markFailed(exportId, claimToken, "EXPORT_INTERRUPTED", "导出线程被中断",
                    LocalDateTime.now());
        } catch (Exception exception) {
            mapper.markFailed(exportId, claimToken, "EXPORT_FAILED",
                    exception.getMessage() == null ? "清洗子集导出失败" : exception.getMessage(),
                    LocalDateTime.now());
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
