package com.securitymodel.application.task;

import com.securitymodel.domain.task.PreDefenseTask;
import com.securitymodel.infrastructure.executor.AttemptProcessRegistry;
import com.securitymodel.infrastructure.executor.AttemptProcessRegistry.LocalAttempt;
import com.securitymodel.infrastructure.executor.DefenseTaskExecutor;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.slf4j.MDC;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.util.HashSet;
import java.util.List;
import java.util.Optional;
import java.util.Set;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Cancellation is a control-plane signal and must not share the message consumer thread,
 * which can be blocked by a long Python run. This monitor polls committed canceled rows and
 * asks only the local executor (whose process registry has evidence) to terminate its tree.
 *
 * <p>Each scan asks the database about the exact attempts this JVM accepted
 * ({@code taskId + runId + attempt}). It deliberately does not read "the latest N canceled tasks":
 * that window is global, so a burst of cancellations for other tasks could push a local target out
 * of it and delay the interruption by an unbounded number of scans.</p>
 */
@Component
@ConditionalOnProperty(name = "security-model.dispatch.mode", havingValue = "rabbit")
public class WorkerCancellationMonitor {

    private static final Logger log = LoggerFactory.getLogger(WorkerCancellationMonitor.class);

    private final DispatchRuntimePolicy runtimePolicy;
    private final PreDefenseTaskMapper taskMapper;
    private final AttemptProcessRegistry processRegistry;
    private final DefenseTaskExecutor executor;
    /** Runs already interrupted by this JVM, to keep the signal idempotent across scans. */
    private final Set<String> signaled = ConcurrentHashMap.newKeySet();

    public WorkerCancellationMonitor(
            DispatchRuntimePolicy runtimePolicy,
            PreDefenseTaskMapper taskMapper,
            AttemptProcessRegistry processRegistry,
            DefenseTaskExecutor executor) {
        this.runtimePolicy = runtimePolicy;
        this.taskMapper = taskMapper;
        this.processRegistry = processRegistry;
        this.executor = executor;
    }

    @Scheduled(fixedDelayString = "${security-model.dispatch.worker.cancel-scan-interval-ms:2000}",
            initialDelayString = "${security-model.dispatch.worker.cancel-scan-interval-ms:2000}")
    public void scan() {
        if (!runtimePolicy.runsConsumer()) {
            return;
        }
        List<LocalAttempt> attempts = processRegistry.localAcceptedAttempts();
        Set<String> active = new HashSet<>();
        for (LocalAttempt attempt : attempts) {
            String key = attempt.taskId() + "|" + attempt.runId() + "|" + attempt.attempt();
            active.add(key);
            if (signaled.contains(key)) {
                continue;
            }
            if (!processRegistry.isLocallyAccepted(attempt.taskId(), attempt.runId(), attempt.attempt())) {
                continue;
            }
            Optional<PreDefenseTask> canceled = taskMapper.findCanceledAttempt(
                    attempt.taskId(), attempt.runId(), attempt.attempt());
            if (canceled.isEmpty()) {
                continue;
            }
            signaled.add(key);
            try (MDC.MDCCloseable ignored = MDC.putCloseable("taskId", String.valueOf(attempt.taskId()))) {
                boolean terminated = executor.cancelPreDefense(attempt.taskId(), attempt.runId());
                log.info("Worker 取消信号: taskId={}, runId={}, attempt={}, terminatedProcess={}, "
                                + "canceledAt={}",
                        attempt.taskId(), attempt.runId(), attempt.attempt(), terminated,
                        canceled.get().getEndTime());
            }
        }
        // Keep the idempotence set bounded: an attempt that has finished is never signaled again.
        signaled.retainAll(active);
    }
}

