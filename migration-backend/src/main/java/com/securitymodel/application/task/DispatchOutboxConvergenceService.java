package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.domain.task.DispatchOutbox;
import com.securitymodel.infrastructure.persistence.mapper.DispatchOutboxMapper;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import com.securitymodel.infrastructure.persistence.mapper.TaskDispatchIntentMapper;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;

/**
 * Atomic convergence for an Outbox event that the broker can never route.
 *
 * <p>A publish return is proof that no consumer will ever see this message. The event must
 * be marked {@code dead}, the task must leave {@code running}, and the dispatch intent must
 * leave {@code pending} in one database transaction. Three independent transactions would
 * allow "Outbox dead but task still running" after a crash, which no replay path could
 * repair without guessing. Every write is conditional on the identity captured by the
 * claiming relay: a stale claim token, a newer attempt or an already terminal task is left
 * untouched.</p>
 */
@Service
public class DispatchOutboxConvergenceService {

    /** Test seam. Production has no implementation and therefore no injected behaviour. */
    public interface FaultInjector {
        void afterOutboxMarkedDead(DispatchOutbox outbox);
    }

    public record ConvergenceResult(boolean outboxMarked, boolean taskFailed,
                                    boolean intentAbandoned) {
        static ConvergenceResult stale() {
            return new ConvergenceResult(false, false, false);
        }
    }

    private static final FaultInjector NO_FAULT = outbox -> {
    };

    private final DispatchOutboxMapper outboxMapper;
    private final PreDefenseTaskMapper taskMapper;
    private final TaskDispatchIntentMapper intentMapper;
    private final ObjectMapper objectMapper;
    private final FaultInjector faultInjector;

    public DispatchOutboxConvergenceService(
            DispatchOutboxMapper outboxMapper,
            PreDefenseTaskMapper taskMapper,
            TaskDispatchIntentMapper intentMapper,
            ObjectMapper objectMapper,
            ObjectProvider<FaultInjector> faultInjectorProvider) {
        this.outboxMapper = outboxMapper;
        this.taskMapper = taskMapper;
        this.intentMapper = intentMapper;
        this.objectMapper = objectMapper;
        this.faultInjector = faultInjectorProvider.getIfAvailable(() -> NO_FAULT);
    }

    /**
     * Marks the Outbox dead and, only when the claim token still owns it, converges the
     * task and intent in the same transaction.
     *
     * @return a result whose {@code outboxMarked} flag is {@code false} when the claim
     *         token no longer owns the Outbox; no other row was written in that case.
     */
    @Transactional(rollbackFor = Exception.class)
    public ConvergenceResult markDeadAndConverge(DispatchOutbox outbox, String error,
                                                 String errorCode, String reason) {
        LocalDateTime now = LocalDateTime.now();
        int dead = outboxMapper.markDead(outbox.getOutboxId(), outbox.getClaimToken(),
                truncate(error, 255), now);
        if (dead != 1) {
            return ConvergenceResult.stale();
        }
        faultInjector.afterOutboxMarkedDead(outbox);
        String failureResult = TaskFailureResults.build(objectMapper, outbox.getTaskId(),
                outbox.getRunId(), outbox.getAttempt(), errorCode, reason);
        int failed = taskMapper.failBeforeExecution(outbox.getTaskId(), outbox.getRunId(),
                outbox.getAttempt(), failureResult, now);
        if (failed != 1) {
            // A cancelled task or a newer attempt already owns the state. The old Outbox
            // event is still dead, but no new attempt may be overwritten by this one.
            return new ConvergenceResult(true, false, false);
        }
        int abandoned = intentMapper.abandon(outbox.getTaskId(), outbox.getRunId(),
                outbox.getAttempt(), errorCode, now);
        return new ConvergenceResult(true, true, abandoned == 1);
    }

    private String truncate(String value, int max) {
        if (value == null) {
            return null;
        }
        return value.length() <= max ? value : value.substring(0, max);
    }
}
