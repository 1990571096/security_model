package com.securitymodel.application.task;

import com.securitymodel.domain.lease.GpuLease;
import com.securitymodel.domain.task.TaskDispatchIntent;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;

/**
 * One short transaction owns both the {@code pending -> submitting} intent update and the
 * GPU lease acquisition. Any failure rolls both back, so a Worker crash cannot leave a
 * submitting intent without a lease or vice versa.
 */
@Service
public class DispatchClaimTransactionService {

    public record ClaimOutcome(boolean claimed, GpuLease lease) {
    }

    private final TaskDispatchIntentService intentService;
    private final GpuLeaseService gpuLeaseService;
    private final PreDefenseTaskMapper taskMapper;

    public DispatchClaimTransactionService(TaskDispatchIntentService intentService,
                                           GpuLeaseService gpuLeaseService,
                                           PreDefenseTaskMapper taskMapper) {
        this.intentService = intentService;
        this.gpuLeaseService = gpuLeaseService;
        this.taskMapper = taskMapper;
    }

    @Transactional(rollbackFor = Exception.class)
    public ClaimOutcome claim(TaskDispatchIntent intent, LocalDateTime now) {
        if (!intentService.markSubmitting(intent.getTaskId(), intent.getRunId(),
                intent.getAttempt(), now)) {
            return new ClaimOutcome(false, null);
        }
        GpuLease lease = gpuLeaseService.acquire(intent.getTaskId(), intent.getRunId(),
                intent.getAttempt());
        return new ClaimOutcome(true, lease);
    }

    @Transactional
    public void failBeforeExecution(Long taskId, String runId, Integer attempt,
                                    String result, String code, LocalDateTime now) {
        if (taskMapper.failBeforeExecution(taskId, runId, attempt, result, now) == 1) {
            intentService.abandon(taskId, runId, attempt, code, now);
        }
    }
}
