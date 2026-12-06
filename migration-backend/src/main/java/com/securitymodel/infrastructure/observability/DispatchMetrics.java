package com.securitymodel.infrastructure.observability;

import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.util.Locale;

@Component
public class DispatchMetrics {
    public enum Event {
        EXPIRED_CLAIMS, STALE_CLAIM, PUBLISH_RETRY, PUBLISH_DEAD,
        PUBLISH_CONFIRMED, PUBLISH_UNROUTABLE, PUBLISH_NACK, PUBLISH_ERROR, PUBLISH_CONVERGENCE_FAILED,
        DUPLICATE, DELAYED_RETRY, DELAYED_RETRY_FAILED, REQUEUE, REJECT, ACK, REDELIVERED
    }

    private final MeterRegistry registry;

    public DispatchMetrics(MeterRegistry registry) {
        this.registry = registry;
    }

    public void count(Event event) {
        count(event, 1);
    }

    public void count(Event event, int count) {
        if (count > 0) {
            registry.counter("security_model_dispatch_events",
                    "event", event.name().toLowerCase(Locale.ROOT)).increment(count);
        }
    }

    /** {@code result} stays a closed set: confirmed, unroutable, nack, error. */
    public void publishDuration(long startedNanos, String result) {
        registry.timer("security_model_dispatch_publish_duration", "result", result)
                .record(Duration.ofNanos(System.nanoTime() - startedNanos));
    }
}
