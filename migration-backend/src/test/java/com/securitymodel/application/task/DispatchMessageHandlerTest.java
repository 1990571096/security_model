package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.domain.task.DispatchConsumption;
import com.securitymodel.domain.task.PreDefenseTask;
import com.securitymodel.domain.task.TaskDispatchIntent;
import com.securitymodel.infrastructure.executor.AttemptProcessRegistry;
import com.securitymodel.infrastructure.observability.DispatchMetrics;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.junit.jupiter.api.Test;
import org.springframework.dao.DataAccessResourceFailureException;

import java.time.LocalDateTime;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.inOrder;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

class DispatchMessageHandlerTest {

    private final DispatchRuntimePolicy policy = new DispatchRuntimePolicy("rabbit", "worker");
    private final TaskOutboxService outboxService = mock(TaskOutboxService.class);
    private final TaskDispatchConsumptionService consumptionService = mock(TaskDispatchConsumptionService.class);
    private final TaskDispatchIntentService intentService = mock(TaskDispatchIntentService.class);
    private final TaskDispatchCoordinator coordinator = mock(TaskDispatchCoordinator.class);
    private final PreDefenseTaskMapper taskMapper = mock(PreDefenseTaskMapper.class);
    private final AttemptProcessRegistry processRegistry = mock(AttemptProcessRegistry.class);
    private final GpuLeaseService gpuLeaseService = mock(GpuLeaseService.class);
    private final DispatchTransport transport = mock(DispatchTransport.class);
    private final DispatchMetrics metrics = mock(DispatchMetrics.class);

    private final DispatchMessageHandler handler = new DispatchMessageHandler(policy, outboxService,
            consumptionService, intentService, coordinator, taskMapper, processRegistry, gpuLeaseService,
            transport, new ObjectMapper(), metrics, "worker-test", 300, 3, 1);

    @Test
    void terminalTaskAcksOnlyAfterConsumptionRecordIsTerminal() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running(), success());
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenReturn(TaskDispatchCoordinator.QueueDispatchResult.TERMINAL);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("success"), anyString(), any()))
                .thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(consumptionService).markTerminal(eq("m-1"), eq("token"), eq("success"), anyString(), any());
    }

    @Test
    void lateDeliveryUsesArchivedFailureEvenWhenNewAttemptSucceeded() {
        claimDelivery();
        PreDefenseTask newer = success();
        newer.setCurrentRunId("run-2");
        newer.setCurrentAttempt(2);
        newer.setExecutionSnapshot("""
                {"terminalAttempts":{"1":{"runId":"run-1","status":"failed"}}}
                """);
        when(taskMapper.selectById(11L)).thenReturn(newer);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("failed"),
                eq("TASK_FAILED"), any())).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void orphanDeliveryWithoutMatchingArchiveCannotBorrowNewAttemptSuccess() {
        claimDelivery();
        PreDefenseTask newer = success();
        newer.setCurrentRunId("run-2");
        newer.setCurrentAttempt(2);
        when(taskMapper.selectById(11L)).thenReturn(running(), newer);
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenReturn(TaskDispatchCoordinator.QueueDispatchResult.TERMINAL);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("stale"),
                anyString(), any())).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(consumptionService, never()).markTerminal(eq("m-1"), eq("token"), eq("success"),
                anyString(), any());
    }

    @Test
    void deliveryAfterCompletionClosesLedgerWithoutCallingExecutor() {
        claimDelivery();
        when(taskMapper.selectById(11L)).thenReturn(success());
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("success"),
                eq("TASK_SUCCESS"), any())).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void gpuBusyReleasesLedgerAndPublishesRetryBeforeAck() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running());
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenReturn(TaskDispatchCoordinator.QueueDispatchResult.BUSY);
        when(consumptionService.releaseForRetry(eq("m-1"), eq("token"), eq("GPU_BUSY"), any()))
                .thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(transport).publishRetryAfter(any(), eq("{}"), eq(1), eq(1));
        verify(transport, never()).publishRetry(any(), anyString(), anyInt());
    }

    @Test
    void uncertainExecutionIsAckedWithoutRerun() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running());
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenReturn(TaskDispatchCoordinator.QueueDispatchResult.UNCERTAIN);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("uncertain"), anyString(), any()))
                .thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(consumptionService).markTerminal(eq("m-1"), eq("token"), eq("uncertain"), anyString(), any());
    }

    @Test
    void duplicateDeliveryWithActiveLocalExecutionOnlyAcks() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(processRegistry.isLocallyAccepted(11L, "run-1", 1)).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(consumptionService, never()).claim(any(), anyString(), anyInt(), any());
        verify(consumptionService, never()).markTerminal(anyString(), anyString(), anyString(), anyString(), any());
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void duplicateDeliveryForTerminalLedgerOnlyAcks() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.DUPLICATE, null, null));

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(consumptionService, never()).markTerminal(anyString(), anyString(), anyString(), anyString(), any());
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void poisonPayloadIsRejected() {
        when(outboxService.readEvent(anyString())).thenThrow(new IllegalArgumentException("bad"));
        assertEquals(DispatchMessageHandler.Action.REJECT, handler.handle("{}", 0));
    }

    @Test
    void negativeRetryHeaderIsRejectedBeforeAnyLedgerWrite() {
        assertEquals(DispatchMessageHandler.Action.REJECT, handler.handle("{}", -1));
        verify(outboxService, never()).readEvent(anyString());
    }

    @Test
    void inProgressClaimPublishesDelayedRetryInsteadOfAckingAsCompleted() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.IN_PROGRESS, null, null));

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(transport).publishRetryAfter(any(), eq("{}"), eq(0), eq(120));
        verify(coordinator, never()).consume(any(), any());
        verify(consumptionService, never()).markTerminal(anyString(), any(), any(), anyString(), any());
    }

    @Test
    void databaseClaimFailureUsesDelayedRetryAndNotImmediateRequeue() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenThrow(new DataAccessResourceFailureException("db down"));

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(transport).publishRetryAfter(any(), eq("{}"), eq(0), eq(120));
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void resultWriteDisconnectAndUnconfirmedRetryKeepOriginalDelivery() {
        claimDelivery();
        when(taskMapper.selectById(11L)).thenReturn(running());
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenThrow(new DataAccessResourceFailureException("db down"));
        doThrow(new IllegalStateException("confirm unavailable")).when(transport)
                .publishRetryAfter(any(), eq("{}"), eq(1), eq(120));

        assertEquals(DispatchMessageHandler.Action.NO_ACK, handler.handle("{}", 1));
        verify(consumptionService, never()).markTerminal(anyString(), anyString(), anyString(), anyString(), any());
        verify(metrics).count(DispatchMetrics.Event.DELAYED_RETRY_FAILED);
    }

    @Test
    void exhaustingRetryAfterCancelRecordsCanceledAndLeavesOutboxAlone() {
        claimDelivery();
        PreDefenseTask canceled = running();
        canceled.setStatus("canceled");
        when(taskMapper.selectById(11L)).thenReturn(running(), canceled);
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenReturn(TaskDispatchCoordinator.QueueDispatchResult.BUSY);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("canceled"),
                eq("TASK_CANCELED"), any())).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 3));
        verify(outboxService, never()).markDeadByMessageId(anyString(), anyString(), any());
        verify(transport, never()).publishDead(any(), anyString(), anyString());
    }

    @Test
    void retryExhaustionConvergesTaskAndOutboxBeforeDeadPublish() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running(), failed());
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(pendingIntent());
        when(coordinator.consume(any(), any())).thenReturn(TaskDispatchCoordinator.QueueDispatchResult.BUSY);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("failed"), anyString(), any()))
                .thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 3));
        var ordered = inOrder(coordinator, outboxService, consumptionService, transport);
        ordered.verify(coordinator).failAndAbandonWorkerAttempt(eq(11L), eq("run-1"), eq(1),
                eq("DISPATCH_RETRY_EXHAUSTED_GPU_BUSY"), anyString());
        ordered.verify(outboxService).markDeadByMessageId(eq("m-1"), eq("GPU_BUSY"), any());
        ordered.verify(consumptionService).markTerminal(eq("m-1"), eq("token"), eq("failed"),
                anyString(), any());
        ordered.verify(transport).publishDead(any(), eq("{}"), eq("GPU_BUSY"));
    }

    @Test
    void redeliveryAfterJvmCrashConvergesSubmittedAttemptInsteadOfLeavingItRunning() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running(), failed());
        when(processRegistry.isLocallyAccepted(11L, "run-1", 1)).thenReturn(false);
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(submittedIntent());
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("failed"), anyString(), any()))
                .thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));

        var ordered = inOrder(coordinator, consumptionService);
        ordered.verify(coordinator).failAndAbandonWorkerAttempt(eq(11L), eq("run-1"), eq(1),
                eq("DISPATCH_UNCERTAIN_RECOVERY"), anyString());
        ordered.verify(consumptionService).markTerminal(eq("m-1"), eq("token"), eq("failed"),
                anyString(), any());
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void submittingRedeliveryWithLiveRemoteExecutionDefersWithoutConvergingOrSettling() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running());
        when(processRegistry.isLocallyAccepted(11L, "run-1", 1)).thenReturn(false);
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(submittingIntent());
        when(gpuLeaseService.isExecutionOwnedByLiveWorker(eq(11L), eq("run-1"), any())).thenReturn(true);
        when(consumptionService.releaseForRetry(eq("m-1"), eq("token"),
                eq("DISPATCH_EXECUTION_ALIVE_REMOTE"), any())).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));

        // Same retryCount => the replay does not start an implicit retry round.
        verify(transport).publishRetryAfter(any(), eq("{}"), eq(0), eq(120));
        verify(consumptionService, never()).markTerminal(anyString(), any(), any(), anyString(), any());
        verify(coordinator, never()).failAndAbandonWorkerAttempt(any(), anyString(), anyInt(),
                anyString(), anyString());
        verify(coordinator, never()).consume(any(), any());
    }

    @Test
    void submittingRedeliveryWithoutLiveExecutionConvergesToFailure() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running(), failed());
        when(processRegistry.isLocallyAccepted(11L, "run-1", 1)).thenReturn(false);
        when(intentService.findByRun(11L, "run-1", 1)).thenReturn(submittingIntent());
        when(gpuLeaseService.isExecutionOwnedByLiveWorker(eq(11L), eq("run-1"), any())).thenReturn(false);
        when(consumptionService.markTerminal(eq("m-1"), eq("token"), eq("failed"), anyString(), any()))
                .thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));

        verify(coordinator).failAndAbandonWorkerAttempt(eq(11L), eq("run-1"), eq(1),
                eq("DISPATCH_UNCERTAIN_RECOVERY"), anyString());
        // The slot must be quarantined before the attempt is converged, so a later message
        // cannot start the same attempt on another slot.
        var orderedQuarantine = inOrder(gpuLeaseService, coordinator);
        orderedQuarantine.verify(gpuLeaseService).quarantineUnprovenRun(11L, "run-1",
                "EXECUTION_UNPROVEN");
        orderedQuarantine.verify(coordinator).failAndAbandonWorkerAttempt(eq(11L), eq("run-1"),
                eq(1), eq("DISPATCH_UNCERTAIN_RECOVERY"), anyString());
        verify(consumptionService).markTerminal(eq("m-1"), eq("token"), eq("failed"),
                anyString(), any());
    }

    @Test
    void locallyAcceptedAttemptIsAcknowledgedWithoutClaimingOrClosingTheOriginalLedger() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(processRegistry.isLocallyAccepted(11L, "run-1", 1)).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 0));
        verify(consumptionService, never()).claim(any(), anyString(), anyInt(), any());
        verify(consumptionService, never()).markTerminal(anyString(), any(), any(), anyString(), any());
        verify(coordinator, never()).consume(any(), any());
        verify(intentService, never()).findByRun(any(), anyString(), anyInt());
    }

    @Test
    void postClaimLocalAcceptanceReleasesClaimAndDefersWithoutTerminalLedger() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
        when(taskMapper.selectById(11L)).thenReturn(running());
        when(processRegistry.isLocallyAccepted(11L, "run-1", 1)).thenReturn(false, true);
        when(consumptionService.releaseForRetry(eq("m-1"), eq("token"),
                eq("DISPATCH_ALREADY_RUNNING_LOCAL"), any())).thenReturn(true);

        assertEquals(DispatchMessageHandler.Action.ACK, handler.handle("{}", 3));
        verify(consumptionService, never()).markTerminal(anyString(), any(), any(), anyString(), any());
        verify(transport).publishRetryAfter(any(), eq("{}"), eq(3), eq(120));
    }

    private DispatchEvent event() {
        return new DispatchEvent(DispatchEvent.SCHEMA_VERSION, "m-1", DispatchEvent.EVENT_TASK_DISPATCH,
                11L, "run-1", 1, null, 7L, "hash", LocalDateTime.now());
    }

    private void claimDelivery() {
        when(outboxService.readEvent(anyString())).thenReturn(event());
        when(consumptionService.claim(any(), anyString(), anyInt(), any()))
                .thenReturn(new TaskDispatchConsumptionService.Claim(
                        TaskDispatchConsumptionService.ClaimState.CLAIMED, "token", null));
    }

    private TaskDispatchIntent pendingIntent() {
        TaskDispatchIntent intent = new TaskDispatchIntent();
        intent.setIntentId(7L);
        intent.setTaskId(11L);
        intent.setRunId("run-1");
        intent.setAttempt(1);
        intent.setStatus(TaskDispatchIntent.PENDING);
        return intent;
    }

    private PreDefenseTask running() {
        PreDefenseTask task = new PreDefenseTask();
        task.setTaskId(11L);
        task.setCurrentRunId("run-1");
        task.setCurrentAttempt(1);
        task.setStatus("running");
        return task;
    }

    private TaskDispatchIntent submittedIntent() {
        TaskDispatchIntent intent = pendingIntent();
        intent.setStatus(TaskDispatchIntent.SUBMITTED);
        return intent;
    }

    private TaskDispatchIntent submittingIntent() {
        TaskDispatchIntent intent = pendingIntent();
        intent.setStatus(TaskDispatchIntent.SUBMITTING);
        return intent;
    }

    private PreDefenseTask failed() {
        PreDefenseTask task = running();
        task.setStatus("failed");
        return task;
    }

    private PreDefenseTask success() {
        PreDefenseTask task = running();
        task.setStatus("success");
        return task;
    }
}
