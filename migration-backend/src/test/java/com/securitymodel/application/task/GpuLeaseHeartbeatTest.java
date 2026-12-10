package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.domain.lease.GpuLease;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.ArgumentMatchers.any;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.when;

/**
 * R2-07 + M3-03: only a lease lost while the database answers may cancel the local process.
 * An unreachable database is unknown ownership, not a lost slot.
 */
class GpuLeaseHeartbeatTest {

    private final GpuLeaseService leaseService = mock(GpuLeaseService.class);
    private final PreDefenseTaskMapper taskMapper = mock(PreDefenseTaskMapper.class);
    private final com.securitymodel.infrastructure.executor.DefenseTaskExecutor executor =
            mock(com.securitymodel.infrastructure.executor.DefenseTaskExecutor.class);
    private final GpuLeaseHeartbeat heartbeat =
            new GpuLeaseHeartbeat(leaseService, taskMapper, executor, new ObjectMapper());

    private GpuLease lease(long taskId) {
        GpuLease lease = new GpuLease();
        lease.setSlotId("default-gpu-0");
        lease.setTaskId(taskId);
        lease.setRunId("run-" + taskId);
        lease.setAttempt(1);
        lease.setLeaseToken("token-" + taskId);
        lease.setExpiresAt(LocalDateTime.now().plusSeconds(300));
        return lease;
    }

    @Test
    void failedRenewFailsTheTaskThroughTheLeaseFenceAndCancelsTheLocalProcess() {
        GpuLease lease = lease(61L);
        when(leaseService.findLocalLeases()).thenReturn(List.of(lease));
        when(leaseService.renew(lease)).thenReturn(false);
        when(taskMapper.failBeforeExecutionFenced(eq(61L), eq("run-61"), eq(1), anyString(), any(),
                eq("default-gpu-0"), eq("token-61"), any())).thenReturn(1);

        heartbeat.renewActiveLeases();

        verify(taskMapper).failBeforeExecutionFenced(eq(61L), eq("run-61"), eq(1), anyString(), any(),
                eq("default-gpu-0"), eq("token-61"), any());
        verify(taskMapper, never()).failBeforeExecution(anyLong(), anyString(), any(), anyString(), any());
        verify(executor).cancelPreDefense(61L, "run-61");
        assertThat(heartbeat.unprovenLeases()).isEmpty();
    }

    @Test
    void staleRenewalZeroRowKeepsTheTaskUntouchedButStillStopsTheProcess() {
        GpuLease lease = lease(64L);
        when(leaseService.findLocalLeases()).thenReturn(List.of(lease));
        when(leaseService.renew(lease)).thenReturn(false);
        // The new owner already settled the attempt: the fence matches no lease row.
        when(taskMapper.failBeforeExecutionFenced(anyLong(), anyString(), any(), anyString(), any(),
                anyString(), anyString(), any())).thenReturn(0);

        heartbeat.renewActiveLeases();

        verify(executor).cancelPreDefense(64L, "run-64");
        verify(taskMapper, never()).failBeforeExecution(anyLong(), anyString(), any(), anyString(), any());
    }

    @Test
    void healthyLeaseIsRenewedWithoutCancel() {
        GpuLease lease = lease(62L);
        when(leaseService.findLocalLeases()).thenReturn(List.of(lease));
        when(leaseService.renew(lease)).thenReturn(true);

        heartbeat.renewActiveLeases();

        verify(taskMapper, never()).failBeforeExecution(anyLong(), anyString(), any(), anyString(), any());
        verify(taskMapper, never()).failBeforeExecutionFenced(anyLong(), anyString(), any(), anyString(),
                any(), anyString(), anyString(), any());
        verify(executor, never()).cancelPreDefense(anyLong(), anyString());
        assertThat(heartbeat.unprovenLeases()).isEmpty();
    }

    @Test
    void databaseFailureKeepsTheLocalProcessAndMarksOwnershipUnproven() {
        GpuLease lease = lease(63L);
        when(leaseService.findLocalLeases()).thenReturn(List.of(lease));
        when(leaseService.renew(lease)).thenThrow(new IllegalStateException("db down"));

        heartbeat.renewActiveLeases();

        verify(executor, never()).cancelPreDefense(anyLong(), anyString());
        verify(taskMapper, never()).failBeforeExecution(anyLong(), anyString(), any(), anyString(), any());
        verify(taskMapper, never()).failBeforeExecutionFenced(anyLong(), anyString(), any(), anyString(),
                any(), anyString(), anyString(), any());
        assertThat(heartbeat.unprovenLeases()).containsKey("token-63");
    }

    @Test
    void ownershipRecoversWhenTheDatabaseAnswersAgain() {
        GpuLease lease = lease(65L);
        when(leaseService.findLocalLeases()).thenReturn(List.of(lease));
        when(leaseService.renew(lease))
                .thenThrow(new IllegalStateException("db down"))
                .thenReturn(true);

        heartbeat.renewActiveLeases();
        assertThat(heartbeat.unprovenLeases()).containsKey("token-65");

        heartbeat.renewActiveLeases();

        assertThat(heartbeat.unprovenLeases()).isEmpty();
        verify(executor, never()).cancelPreDefense(anyLong(), anyString());
    }
}
