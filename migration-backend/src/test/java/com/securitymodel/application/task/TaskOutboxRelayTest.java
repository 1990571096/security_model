package com.securitymodel.application.task;

import com.securitymodel.domain.task.DispatchOutbox;
import com.securitymodel.infrastructure.observability.DispatchMetrics;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;

import java.time.LocalDateTime;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class TaskOutboxRelayTest {

    private final DispatchRuntimePolicy policy = new DispatchRuntimePolicy("rabbit", "api");
    private final TaskOutboxService outboxService = mock(TaskOutboxService.class);
    private final DispatchTransport transport = mock(DispatchTransport.class);
    private final DispatchOutboxConvergenceService convergenceService =
            mock(DispatchOutboxConvergenceService.class);
    private final DispatchMetrics metrics = mock(DispatchMetrics.class);
    private final TaskOutboxRelay relay = new TaskOutboxRelay(policy, outboxService, transport,
            convergenceService, metrics, 5, 60, 3, "5,30,120");

    @BeforeEach
    void ownClaim() {
        when(outboxService.renewClaim(any(), any(), anyInt())).thenReturn(true);
    }

    @Test
    void expiredClaimAtBackOfBatchIsNotSentToBroker() {
        DispatchOutbox first = outbox(1);
        DispatchOutbox expired = outbox(1);
        expired.setOutboxId(2L);
        when(outboxService.claimBatch(any(), anyString(), eq(5), eq(60)))
                .thenReturn(List.of(first, expired));
        when(outboxService.renewClaim(eq(expired), any(), eq(60))).thenReturn(false);
        when(outboxService.readEvent("{}")).thenReturn(event());
        when(outboxService.markPublished(eq(first), any())).thenReturn(true);

        assertEquals(1, relay.relayOnce());
        verify(transport).publish(any(), eq("{}"));
        verify(outboxService, never()).markPublished(eq(expired), any());
        verify(metrics).count(DispatchMetrics.Event.STALE_CLAIM);
    }

    @Test
    void databaseDisconnectAfterConfirmStopsBatchWithoutCountingPublishFailure() {
        DispatchOutbox first = outbox(1);
        DispatchOutbox next = outbox(1);
        next.setOutboxId(2L);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt())).thenReturn(List.of(first, next));
        when(outboxService.readEvent("{}")).thenReturn(event());
        when(outboxService.markPublished(eq(first), any()))
                .thenThrow(new DataAccessResourceFailureException("db down"));

        assertThrows(DataAccessResourceFailureException.class, relay::relayOnce);
        verify(transport).publish(any(), eq("{}"));
        verify(outboxService, never()).renewClaim(eq(next), any(), anyInt());
        verify(outboxService, never()).markRetry(any(), anyString(), any(), any());
    }

    @Test
    void confirmedPublishMarksPublished() {
        DispatchOutbox outbox = outbox(1);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(outbox));
        when(outboxService.readEvent("{}")).thenReturn(event());
        when(outboxService.markPublished(eq(outbox), any())).thenReturn(true);

        assertEquals(1, relay.relayOnce());
        verify(transport).publish(any(), eq("{}"));
        verify(outboxService).markPublished(eq(outbox), any());
    }

    @Test
    void failedPublishUsesBackoffWhileAttemptsRemain() {
        DispatchOutbox outbox = outbox(1);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(outbox));
        when(outboxService.readEvent("{}")).thenReturn(event());
        doThrow(new IllegalStateException("broker down")).when(transport).publish(any(), eq("{}"));
        when(outboxService.markRetry(eq(outbox), anyString(), any(), any())).thenReturn(true);

        assertEquals(0, relay.relayOnce());
        verify(outboxService).markRetry(eq(outbox), anyString(), any(), any());
    }

    @Test
    void exhaustedPublishMarksDeadButKeepsTaskReplayable() {
        DispatchOutbox outbox = outbox(3);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(outbox));
        when(outboxService.readEvent("{}")).thenReturn(event());
        doThrow(new IllegalStateException("broker down")).when(transport).publish(any(), eq("{}"));
        when(outboxService.markDead(eq(outbox), anyString(), any())).thenReturn(true);

        assertEquals(0, relay.relayOnce());
        verify(outboxService).markDead(eq(outbox), anyString(), any());
        verify(convergenceService, org.mockito.Mockito.never())
                .markDeadAndConverge(any(), anyString(), anyString(), anyString());
    }

    @Test
    void lostConfirmKeepsOutboxRetryableUntilAttemptsAreExhausted() {
        DispatchOutbox first = outbox(1);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(first));
        when(outboxService.readEvent("{}")).thenReturn(event());
        doThrow(new IllegalStateException("RABBIT_PUBLISH_FAILED: 发布确认超时"))
                .when(transport).publish(any(), eq("{}"));
        when(outboxService.markRetry(eq(first), anyString(), any(), any())).thenReturn(true);

        assertEquals(0, relay.relayOnce());
        verify(outboxService).markRetry(eq(first), anyString(), any(), any());
        verify(outboxService, org.mockito.Mockito.never()).markPublished(any(), any());

        DispatchOutbox exhausted = outbox(3);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(exhausted));
        when(outboxService.markDead(eq(exhausted), anyString(), any())).thenReturn(true);

        assertEquals(0, relay.relayOnce());
        verify(outboxService).markDead(eq(exhausted), anyString(), any());
        verify(convergenceService, org.mockito.Mockito.never())
                .markDeadAndConverge(any(), anyString(), anyString(), anyString());
    }

    @Test
    void unroutablePublishConvergesOutboxTaskAndIntentInOneTransaction() {
        DispatchOutbox outbox = outbox(1);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(outbox));
        when(outboxService.readEvent("{}")).thenReturn(event());
        doThrow(new IllegalStateException("RABBIT_UNROUTABLE: 消息不可路由"))
                .when(transport).publish(any(), eq("{}"));
        when(convergenceService.markDeadAndConverge(eq(outbox), anyString(),
                eq("DISPATCH_PUBLISH_FAILED"), anyString()))
                .thenReturn(new DispatchOutboxConvergenceService.ConvergenceResult(true, true, true));

        assertEquals(0, relay.relayOnce());
        verify(convergenceService).markDeadAndConverge(eq(outbox), anyString(),
                eq("DISPATCH_PUBLISH_FAILED"), anyString());
        verify(outboxService, never()).markDead(any(), anyString(), any());
    }

    @Test
    void unroutablePublishWithStaleClaimTokenDoesNotClaimConvergence() {
        DispatchOutbox outbox = outbox(1);
        when(outboxService.claimBatch(any(), anyString(), anyInt(), anyInt()))
                .thenReturn(List.of(outbox));
        when(outboxService.readEvent("{}")).thenReturn(event());
        doThrow(new IllegalStateException("RABBIT_UNROUTABLE: 消息不可路由"))
                .when(transport).publish(any(), eq("{}"));
        when(convergenceService.markDeadAndConverge(eq(outbox), anyString(),
                anyString(), anyString()))
                .thenReturn(new DispatchOutboxConvergenceService.ConvergenceResult(false, false, false));

        assertEquals(0, relay.relayOnce());
        verify(metrics).count(DispatchMetrics.Event.STALE_CLAIM);
    }

    private DispatchOutbox outbox(int attempts) {
        DispatchOutbox outbox = new DispatchOutbox();
        outbox.setOutboxId(1L);
        outbox.setMessageId("m-1");
        outbox.setPayloadJson("{}");
        outbox.setStatus(DispatchOutbox.PUBLISHING);
        outbox.setClaimToken("token");
        outbox.setPublishAttempts(attempts);
        return outbox;
    }

    private DispatchEvent event() {
        return new DispatchEvent(DispatchEvent.SCHEMA_VERSION, "m-1", DispatchEvent.EVENT_TASK_DISPATCH,
                11L, "run-1", 1, null, 7L, "hash", LocalDateTime.now());
    }
}
