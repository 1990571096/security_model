package com.securitymodel.application.task;

import com.securitymodel.domain.task.PreDefenseTask;
import com.securitymodel.infrastructure.executor.AttemptProcessRegistry;
import com.securitymodel.infrastructure.executor.AttemptProcessRegistry.LocalAttempt;
import com.securitymodel.infrastructure.executor.DefenseTaskExecutor;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Optional;

import static org.mockito.ArgumentMatchers.anyInt;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.anyString;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.times;
import static org.mockito.Mockito.verify;
import static org.mockito.Mockito.verifyNoInteractions;
import static org.mockito.Mockito.when;

class WorkerCancellationMonitorTest {

    private DispatchRuntimePolicy runtimePolicy;
    private PreDefenseTaskMapper taskMapper;
    private AttemptProcessRegistry processRegistry;
    private DefenseTaskExecutor executor;
    private WorkerCancellationMonitor monitor;

    private static final Long TASK_ID = 42L;
    private static final String RUN_ID = "run-42";
    private static final int ATTEMPT = 1;

    @BeforeEach
    void setUp() {
        runtimePolicy = mock(DispatchRuntimePolicy.class);
        taskMapper = mock(PreDefenseTaskMapper.class);
        processRegistry = mock(AttemptProcessRegistry.class);
        executor = mock(DefenseTaskExecutor.class);
        when(runtimePolicy.runsConsumer()).thenReturn(true);
        monitor = new WorkerCancellationMonitor(runtimePolicy, taskMapper, processRegistry, executor);
    }

    @Test
    void signalsTheExactLocalAttemptThatWasCanceled() {
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT));
        when(taskMapper.findCanceledAttempt(TASK_ID, RUN_ID, ATTEMPT))
                .thenReturn(Optional.of(canceledTask()));

        monitor.scan();

        verify(taskMapper).findCanceledAttempt(TASK_ID, RUN_ID, ATTEMPT);
        verify(executor).cancelPreDefense(TASK_ID, RUN_ID);
    }

    @Test
    void queriesEachLocalAttemptIndividuallyInsteadOfAGlobalWindow() {
        LocalAttempt other = new LocalAttempt(7L, "run-7", 1);
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT), other);
        when(taskMapper.findCanceledAttempt(TASK_ID, RUN_ID, ATTEMPT))
                .thenReturn(Optional.of(canceledTask()));
        when(taskMapper.findCanceledAttempt(7L, "run-7", 1)).thenReturn(Optional.empty());

        monitor.scan();

        // Each locally executed identity is asked about directly: unrelated cancellations cannot
        // push one of them out of a bounded "latest N" window.
        verify(taskMapper).findCanceledAttempt(TASK_ID, RUN_ID, ATTEMPT);
        verify(taskMapper).findCanceledAttempt(7L, "run-7", 1);
        verify(executor, times(1)).cancelPreDefense(anyLong(), anyString());
    }

    @Test
    void ignoresLocalAttemptsThatAreNotCanceled() {
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT));
        when(taskMapper.findCanceledAttempt(anyLong(), anyString(), anyInt()))
                .thenReturn(Optional.empty());

        monitor.scan();

        verify(executor, never()).cancelPreDefense(anyLong(), anyString());
    }

    @Test
    void onlySignalsASingleRunOnceEvenWhenScannedRepeatedly() {
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT));
        when(taskMapper.findCanceledAttempt(TASK_ID, RUN_ID, ATTEMPT))
                .thenReturn(Optional.of(canceledTask()));

        monitor.scan();
        monitor.scan();
        monitor.scan();

        verify(executor, times(1)).cancelPreDefense(TASK_ID, RUN_ID);
    }

    @Test
    void skipsAnAttemptThatFinishedDuringTheScan() {
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT));
        when(processRegistry.isLocallyAccepted(TASK_ID, RUN_ID, ATTEMPT)).thenReturn(false);
        when(taskMapper.findCanceledAttempt(anyLong(), anyString(), anyInt()))
                .thenReturn(Optional.of(canceledTask()));

        monitor.scan();

        verifyNoInteractions(executor);
        verify(taskMapper, never()).findCanceledAttempt(anyLong(), anyString(), anyInt());
    }

    @Test
    void doesNothingWhileThisWorkerDoesNotConsume() {
        when(runtimePolicy.runsConsumer()).thenReturn(false);

        monitor.scan();

        verifyNoInteractions(taskMapper);
        verifyNoInteractions(executor);
    }

    @Test
    void forgetsTheSignalOnceTheAttemptIsNoLongerLocal() {
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT));
        when(taskMapper.findCanceledAttempt(TASK_ID, RUN_ID, ATTEMPT))
                .thenReturn(Optional.of(canceledTask()));
        monitor.scan();

        // A later retry of the same task/run sequence must be signalable again.
        stubLocalAttempts();
        monitor.scan();
        stubLocalAttempts(new LocalAttempt(TASK_ID, RUN_ID, ATTEMPT));
        monitor.scan();

        verify(executor, times(2)).cancelPreDefense(eq(TASK_ID), eq(RUN_ID));
    }

    private void stubLocalAttempts(LocalAttempt... attempts) {
        List<LocalAttempt> list = List.of(attempts);
        when(processRegistry.localAcceptedAttempts()).thenReturn(list);
        for (LocalAttempt attempt : list) {
            when(processRegistry.isLocallyAccepted(
                    attempt.taskId(), attempt.runId(), attempt.attempt())).thenReturn(true);
        }
    }

    private PreDefenseTask canceledTask() {
        PreDefenseTask task = new PreDefenseTask();
        task.setTaskId(TASK_ID);
        task.setStatus("canceled");
        task.setCurrentRunId(RUN_ID);
        task.setCurrentAttempt(ATTEMPT);
        task.setEndTime(LocalDateTime.now());
        return task;
    }
}

