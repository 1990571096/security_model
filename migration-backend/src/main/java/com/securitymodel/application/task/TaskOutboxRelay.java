package com.securitymodel.application.task;

import com.securitymodel.domain.task.DispatchOutbox;
import com.securitymodel.infrastructure.observability.DispatchMetrics;
import com.securitymodel.infrastructure.observability.DispatchMetrics.Event;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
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
 */
@Component
@ConditionalOnProperty(name = "security-model.dispatch.mode", havingValue = "rabbit")
public class TaskOutboxRelay {

    private static final Logger log = LoggerFactory.getLogger(TaskOutboxRelay.class);

    private final DispatchRuntimePolicy runtimePolicy;
    private final TaskOutboxService outboxService;
    private final DispatchTransport transport;
    private final TaskDispatchCoordinator dispatchCoordinator;
    private final DispatchMetrics metrics;
    private final String relayOwner = "relay-" + UUID.randomUUID();
    private final int batchSize;
    private final int claimSeconds;
    private final int maxAttempts;
    private final List<Long> retryDelaysMs = new ArrayList<>();

    public TaskOutboxRelay(
            DispatchRuntimePolicy runtimePolicy,
            TaskOutboxService outboxService,
            DispatchTransport transport,
            TaskDispatchCoordinator dispatchCoordinator,
            DispatchMetrics metrics,
            @Value("${security-model.dispatch.outbox.batch-size:5}") int batchSize,
            @Value("${security-model.dispatch.outbox.claim-seconds:60}") int claimSeconds,
            @Value("${security-model.dispatch.outbox.max-publish-attempts:3}") int maxAttempts,
            @Value("${security-model.dispatch.outbox.retry-delays-seconds:5,30,120}")
            String retryDelaysSeconds) {
        this.runtimePolicy = runtimePolicy;
        this.outboxService = outboxService;
        this.transport = transport;
        this.dispatchCoordinator = dispatchCoordinator;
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
        LocalDateTime now = LocalDateTime.now();
        metrics.count(Event.EXPIRED_CLAIMS, outboxService.reclaimExpired(now));
        List<DispatchOutbox> claimed = outboxService.claimBatch(now, relayOwner, batchSize,
                claimSeconds);
        int published = 0;
        for (DispatchOutbox outbox : claimed) {
            if (!outboxService.renewClaim(outbox, LocalDateTime.now(), claimSeconds)) {
                metrics.count(Event.STALE_CLAIM);
                continue;
            }
            DispatchEvent event = null;
            try {
                event = outboxService.readEvent(outbox.getPayloadJson());
                long started = System.nanoTime();
                boolean confirmed = false;
                try {
                    transport.publish(event, outbox.getPayloadJson());
                    confirmed = true;
                } finally {
                    metrics.publishDuration(started, confirmed);
                }
            } catch (RuntimeException exception) {
                recordFailure(outbox, event, exception);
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

    private void recordFailure(DispatchOutbox outbox, DispatchEvent event, Exception exception) {
        LocalDateTime now = LocalDateTime.now();
        String reason = exception.getMessage() == null
                ? exception.getClass().getSimpleName() : exception.getMessage();
        int attempts = outbox.getPublishAttempts() == null ? 1 : outbox.getPublishAttempts();
        if (reason.startsWith("RABBIT_UNROUTABLE") || attempts >= maxAttempts) {
            boolean unroutable = reason.startsWith("RABBIT_UNROUTABLE");
            if (!outboxService.markDead(outbox, reason, now)) {
                metrics.count(Event.STALE_CLAIM);
                return;
            }
            metrics.count(Event.PUBLISH_DEAD);
            if (event != null && unroutable) {
                // After marking the outbox dead, converge the task and intent separately.
                dispatchCoordinator.failAndAbandon(event.taskId(), event.runId(), event.attempt(),
                        "DISPATCH_PUBLISH_FAILED", "Outbox 发布超过上限: " + reason);
            }
            // Confirm timeout leaves delivery unknown. Keep the attempt eligible for
            // same-attempt replay only if the task and intent still allow it.
            if (unroutable) {
                log.error("Outbox 不可路由，标记 dead: messageId={}, attempts={}, reason={}",
                        outbox.getMessageId(), attempts, reason);
            } else {
                log.error("Outbox 发布超过上限，标记 dead 并等待人工重放: messageId={}, attempts={}, reason={}",
                        outbox.getMessageId(), attempts, reason);
            }
            return;
        }
        long delay = retryDelaysMs.get(Math.min(attempts - 1, retryDelaysMs.size() - 1));
        if (!outboxService.markRetry(outbox, reason, now.plusNanos(delay * 1_000_000L), now)) {
            metrics.count(Event.STALE_CLAIM);
            return;
        }
        metrics.count(Event.PUBLISH_RETRY);
        log.warn("Outbox 发布失败，退避重试: messageId={}, attempts={}, delayMs={}, reason={}",
                outbox.getMessageId(), attempts, delay, reason);
    }
}
