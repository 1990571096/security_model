package com.securitymodel.infrastructure.observability;

import io.micrometer.core.instrument.MeterRegistry;
import org.springframework.stereotype.Component;

import java.time.Duration;
import java.util.Locale;

@Component
public class DispatchMetrics {
    public enum Event {
        EXPIRED_CLAIMS, STALE_CLAIM, PUBLISH_RETRY, PUBLISH_DEAD,
        DUPLICATE, DELAYED_RETRY, DELAYED_RETRY_FAILED, REQUEUE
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

    public void publishDuration(long startedNanos, boolean confirmed) {
        registry.timer("security_model_dispatch_publish_duration",
                "result", confirmed ? "confirmed" : "failed")
                .record(Duration.ofNanos(System.nanoTime() - startedNanos));
    }

}
