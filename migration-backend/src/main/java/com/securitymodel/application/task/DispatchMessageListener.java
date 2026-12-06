package com.securitymodel.application.task;

import com.rabbitmq.client.Channel;
import com.securitymodel.infrastructure.observability.DispatchMetrics;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.listener.api.ChannelAwareMessageListener;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.atomic.AtomicInteger;

/**
 * Manual-ACK adapter. A handler {@code NO_ACK} means the original delivery is still the only
 * proof of work, so it is requeued only after a bounded wait. Consecutive failures back off
 * exponentially up to a ceiling: an immediate requeue loop would starve the single prefetch
 * slot and flood the broker log while the DB or broker is down.
 */
@Component
@ConditionalOnProperty(name = "security-model.dispatch.mode", havingValue = "rabbit")
public class DispatchMessageListener implements ChannelAwareMessageListener {

    private static final Logger log = LoggerFactory.getLogger(DispatchMessageListener.class);

    private final DispatchMessageHandler handler;
    private final DispatchMetrics metrics;
    private final long requeueDelayMs;
    private final long maxRequeueDelayMs;
    private final AtomicInteger consecutiveRequeues = new AtomicInteger();

    public DispatchMessageListener(DispatchMessageHandler handler, DispatchMetrics metrics,
                                   @Value("${security-model.dispatch.worker.requeue-delay-ms:1000}")
                                   long requeueDelayMs,
                                   @Value("${security-model.dispatch.worker.max-requeue-delay-ms:10000}")
                                   long maxRequeueDelayMs) {
        this.handler = handler;
        this.metrics = metrics;
        this.requeueDelayMs = Math.max(100, Math.min(10_000, requeueDelayMs));
        this.maxRequeueDelayMs = Math.max(this.requeueDelayMs,
                Math.min(60_000, maxRequeueDelayMs));
    }

    @Override
    public void onMessage(Message message, Channel channel) throws IOException {
        long deliveryTag = message.getMessageProperties().getDeliveryTag();
        if (Boolean.TRUE.equals(message.getMessageProperties().isRedelivered())) {
            metrics.count(DispatchMetrics.Event.REDELIVERED);
        }
        String payload = new String(message.getBody(), StandardCharsets.UTF_8);
        Object retryHeader = message.getMessageProperties().getHeaders().get("x-retry-count");
        int retryCount;
        try {
            retryCount = retryHeader == null ? 0 : Integer.parseInt(String.valueOf(retryHeader));
        } catch (NumberFormatException exception) {
            log.warn("调度消息重试头非法，拒绝到死信: {}", retryHeader);
            rejectToDeadLetter(channel, deliveryTag);
            return;
        }
        if (retryCount < 0) {
            log.warn("调度消息重试头为负数，拒绝到死信: {}", retryCount);
            rejectToDeadLetter(channel, deliveryTag);
            return;
        }
        DispatchMessageHandler.Action action;
        try {
            action = handler.handle(payload, retryCount);
        } catch (RuntimeException exception) {
            log.error("Worker 消息处理未决异常，保留未确认: {}", exception.getMessage());
            requeue(channel, deliveryTag);
            return;
        }
        switch (action) {
            case ACK -> {
                consecutiveRequeues.set(0);
                channel.basicAck(deliveryTag, false);
                metrics.count(DispatchMetrics.Event.ACK);
            }
            case REJECT -> rejectToDeadLetter(channel, deliveryTag);
            case NO_ACK -> requeue(channel, deliveryTag);
        }
    }

    private void rejectToDeadLetter(Channel channel, long deliveryTag) throws IOException {
        consecutiveRequeues.set(0);
        channel.basicNack(deliveryTag, false, false);
        metrics.count(DispatchMetrics.Event.REJECT);
    }

    private void requeue(Channel channel, long deliveryTag) throws IOException {
        int attempt = consecutiveRequeues.getAndIncrement();
        long delay = backoffMs(attempt);
        // With prefetch=1, holding the delivery briefly also stops intake on this consumer.
        try {
            Thread.sleep(delay);
            channel.basicNack(deliveryTag, false, true);
            metrics.count(DispatchMetrics.Event.REQUEUE);
            log.warn("保留原投递并退避重入队: deliveryTag={}, consecutive={}, delayMs={}",
                    deliveryTag, attempt + 1, delay);
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            // Container shutdown closes the channel and returns the outstanding delivery.
            throw new IOException("Dispatch requeue interrupted", exception);
        }
    }

    private long backoffMs(int attempt) {
        int shift = Math.min(attempt, 10);
        long delay = requeueDelayMs << shift;
        return Math.min(delay, maxRequeueDelayMs);
    }
}
