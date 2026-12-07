package com.securitymodel.application.task;

import com.securitymodel.domain.task.DispatchOutbox;
import com.securitymodel.infrastructure.observability.DispatchMetrics;
import com.securitymodel.infrastructure.observability.DispatchMetrics.Event;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.dao.DataAccessException;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.UUID;

/**
 * API-process relay. It claims rows in a short transaction, publishes outside the
 * transaction, then conditionally records the result. A crash leaves a {@code publishing}
 * row that is reclaimed after its claim lease expires; an old confirm cannot overwrite the
 * next claim because every write also matches {@code claim_token}.
 *
 * <p>A mandatory return differs from a retryable publish failure: the broker has proven
 * that no queue is bound, so the attempt cannot become deliverable by retrying. That case
 * converges Outbox, task and intent in one transaction. An ordinary failure that exhausts
 * its attempts only marks the Outbox dead, which keeps the same-attempt replay path open.</p>
 */
@Component
@ConditionalOnProperty(name = "security-model.dispatch.mode", havingValue = "rabbit")
public class TaskOutboxRelay {

    private static final Logger log = LoggerFactory.getLogger(TaskOutboxRelay.class);

    private final DispatchRuntimePolicy runtimePolicy;
    private final TaskOutboxService outboxService;
    private final DispatchTransport transport;
    private final DispatchOutboxConvergenceService convergenceService;
    private final DispatchMetrics metrics;
    private final String relayOwner = "relay-" + UUID.randomUUID();
    private final int batchSize;
    private final int claimSeconds;
    private final int maxAttempts;
    private final List<Long> retryDelaysMs = new ArrayList<>();
    @org.springframework.beans.factory.annotation.Autowired(required = false)
    private RelayLeadershipService leadership;
    private Long leaderGeneration;
    private boolean leadershipHeld;

    public TaskOutboxRelay(
            DispatchRuntimePolicy runtimePolicy,
            TaskOutboxService outboxService,
            DispatchTransport transport,
            DispatchOutboxConvergenceService convergenceService,
            DispatchMetrics metrics,
            @Value("${security-model.dispatch.outbox.batch-size:5}") int batchSize,
            @Value("${security-model.dispatch.outbox.claim-seconds:60}") int claimSeconds,
            @Value("${security-model.dispatch.outbox.max-publish-attempts:3}") int maxAttempts,
            @Value("${security-model.dispatch.outbox.retry-delays-seconds:5,30,120}")
            String retryDelaysSeconds) {
        this.runtimePolicy = runtimePolicy;
        this.outboxService = outboxService;
        this.transport = transport;
        this.convergenceService = convergenceService;
        this.metrics = metrics;
        this.batchSize = batchSize;
        this.claimSeconds = claimSeconds;
        this.maxAttempts = maxAttempts;
        for (String value : retryDelaysSeconds.split(",")) {
            retryDelaysMs.add(Long.parseLong(value.trim()) * 1000L);
        }
    }

    @Scheduled(fixedDelayString = "${security-model.dispatch.outbox.relay-interval-ms:3000}",
            initialDelayString = "${security-model.dispatch.outbox.relay-interval-ms:3000}")
    public void scheduledRelay() {
        relayOnce();
    }

    /** Exposed for tests and a manual ops trigger; safe to call repeatedly. */
    public synchronized int relayOnce() {
        if (!runtimePolicy.runsRelay()) {
            return 0;
        }
        if (!ensureLeadership()) {
            return 0;
        }
        if (!renewLeadership()) {
            return 0;
        }
        LocalDateTime now = LocalDateTime.now();
        metrics.count(Event.EXPIRED_CLAIMS, outboxService.reclaimExpired(now));
        List<DispatchOutbox> claimed = outboxService.claimBatch(now, relayOwner, batchSize,
                claimSeconds);
        int published = 0;
        for (DispatchOutbox outbox : claimed) {
            if (!renewLeadership()) {
                break;
            }
            if (!outboxService.renewClaim(outbox, LocalDateTime.now(), claimSeconds)) {
                metrics.count(Event.STALE_CLAIM);
                continue;
            }
            DispatchEvent event = null;
            long started = System.nanoTime();
            try {
                event = outboxService.readEvent(outbox.getPayloadJson());
                transport.publish(event, outbox.getPayloadJson());
                metrics.publishDuration(started, "confirmed");
                metrics.count(Event.PUBLISH_CONFIRMED);
            } catch (RuntimeException exception) {
                String result = publishResult(exception);
                metrics.publishDuration(started, result);
                countPublishFailure(result);
                recordFailure(outbox, event, exception, result);
                continue;
            }
            // A DB failure after confirm leaves the claim recoverable. Do not record it
            // as a broker failure or keep publishing the rest of the batch blindly.
            if (outboxService.markPublished(outbox, LocalDateTime.now())) {
                published++;
            } else {
                metrics.count(Event.STALE_CLAIM);
            }
        }
        return published;
    }

    private boolean ensureLeadership() {
        if (leadership == null) {
            return true;
        }
        if (leadershipHeld) {
            return true;
        }
        try {
            com.securitymodel.domain.task.RelayLease lease =
                    leadership.tryAcquireOrRenew(relayOwner);
            if (lease == null) {
                return false;
            }
            leaderGeneration = lease.getGeneration();
            leadershipHeld = true;
            return true;
        } catch (RuntimeException exception) {
            // Database outage: fail closed rather than becoming a second publisher.
            leadershipHeld = false;
            leaderGeneration = null;
            log.warn("Relay 领导权检查失败，暂停领取: candidate={}, reason={}",
                    relayOwner, exception.getMessage());
            return false;
        }
    }

    private boolean renewLeadership() {
        if (leadership == null) {
            return true;
        }
        if (!leadershipHeld || leaderGeneration == null) {
            return false;
        }
        try {
            if (leadership.renew(relayOwner, leaderGeneration)) {
                return true;
            }
        } catch (RuntimeException exception) {
            log.warn("Relay 领导权续约失败，暂停领取: candidate={}, generation={}, reason={}",
                    relayOwner, leaderGeneration, exception.getMessage());
        }
        leadershipHeld = false;
        leaderGeneration = null;
        return false;
    }

    @jakarta.annotation.PreDestroy
    public void releaseLeadership() {
        if (leadership != null && leadershipHeld && leaderGeneration != null) {
            try {
                leadership.release(relayOwner, leaderGeneration);
            } catch (RuntimeException ignored) {
                // The lease expires on its own; shutdown must not block.
            }
        }
    }

    private void recordFailure(DispatchOutbox outbox, DispatchEvent event, Exception exception,
                               String result) {
        LocalDateTime now = LocalDateTime.now();
        String reason = exception.getMessage() == null
                ? exception.getClass().getSimpleName() : exception.getMessage();
        int attempts = outbox.getPublishAttempts() == null ? 1 : outbox.getPublishAttempts();
        boolean unroutable = "unroutable".equals(result);
        if (unroutable && event != null) {
            convergeUnroutable(outbox, event, reason, attempts);
            return;
        }
        if (unroutable || attempts >= maxAttempts) {
            if (!outboxService.markDead(outbox, reason, now)) {
                metrics.count(Event.STALE_CLAIM);
                return;
            }
            metrics.count(Event.PUBLISH_DEAD);
            // Ordinary exhaustion keeps "Outbox dead, task running, intent pending". The
            // owner may replay the same attempt after fixing the broker; only a mandatory
            // return proves that no consumer can ever see the event.
            log.error("Outbox 发布超过上限，标记 dead 并保留同 attempt 重放语义: taskId={}, runId={}, "
                            + "attempt={}, messageId={}, attempts={}, result={}, reason={}",
                    outbox.getTaskId(), outbox.getRunId(), outbox.getAttempt(),
                    outbox.getMessageId(), attempts, result, reason);
            return;
        }
        long delay = retryDelaysMs.get(Math.min(attempts - 1, retryDelaysMs.size() - 1));
        if (!outboxService.markRetry(outbox, reason, now.plusNanos(delay * 1_000_000L), now)) {
            metrics.count(Event.STALE_CLAIM);
            return;
        }
        metrics.count(Event.PUBLISH_RETRY);
        log.warn("Outbox 发布失败，退避重试: taskId={}, runId={}, attempt={}, messageId={}, "
                        + "attempts={}, delayMs={}, result={}, reason={}",
                outbox.getTaskId(), outbox.getRunId(), outbox.getAttempt(), outbox.getMessageId(),
                attempts, delay, result, reason);
    }

    private void convergeUnroutable(DispatchOutbox outbox, DispatchEvent event, String reason,
                                    int attempts) {
        try {
            DispatchOutboxConvergenceService.ConvergenceResult result =
                    convergenceService.markDeadAndConverge(outbox, reason,
                            "DISPATCH_PUBLISH_FAILED", "Outbox 不可路由: " + reason);
            if (!result.outboxMarked()) {
                metrics.count(Event.STALE_CLAIM);
                return;
            }
            metrics.count(Event.PUBLISH_DEAD);
            if (!result.taskFailed()) {
                log.warn("Outbox 不可路由，但任务已不在当前 attempt 的 running 状态，保留新状态: "
                                + "taskId={}, runId={}, attempt={}, messageId={}, attempts={}, reason={}",
                        outbox.getTaskId(), outbox.getRunId(), outbox.getAttempt(),
                        outbox.getMessageId(), attempts, reason);
                return;
            }
            log.error("Outbox 不可路由，Outbox/任务/意图已同事务收敛: taskId={}, runId={}, attempt={}, "
                            + "messageId={}, attempts={}, intentAbandoned={}, reason={}",
                    outbox.getTaskId(), outbox.getRunId(), outbox.getAttempt(),
                    outbox.getMessageId(), attempts, result.intentAbandoned(), reason);
        } catch (DataAccessException exception) {
            metrics.count(Event.PUBLISH_CONVERGENCE_FAILED);
            // The whole transaction rolled back, including the dead mark. The row is still
            // publishing and will be reclaimed after the claim lease expires.
            log.error("Outbox 不可路由收敛事务失败，已整体回滚并等待 claim 过期重试: taskId={}, "
                            + "runId={}, attempt={}, messageId={}, reason={}",
                    outbox.getTaskId(), outbox.getRunId(), outbox.getAttempt(),
                    outbox.getMessageId(), exception.getMessage());
        }
    }

    private String publishResult(RuntimeException exception) {
        String reason = exception.getMessage() == null ? "" : exception.getMessage();
        if (reason.startsWith("RABBIT_UNROUTABLE")) {
            return "unroutable";
        }
        if (reason.startsWith("RABBIT_PUBLISH_NACK")) {
            return "nack";
        }
        return "error";
    }

    private void countPublishFailure(String result) {
        switch (result) {
            case "unroutable" -> metrics.count(Event.PUBLISH_UNROUTABLE);
            case "nack" -> metrics.count(Event.PUBLISH_NACK);
            default -> metrics.count(Event.PUBLISH_ERROR);
        }
    }
}
