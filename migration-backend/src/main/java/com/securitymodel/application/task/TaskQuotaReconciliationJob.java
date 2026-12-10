package com.securitymodel.application.task;

import com.securitymodel.domain.task.TaskQuotaReservation;
import com.securitymodel.infrastructure.persistence.mapper.TaskQuotaMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** Reconciles a terminal task whose transaction committed before the quota release wrote. */
@Component
public class TaskQuotaReconciliationJob {

    private static final Logger log = LoggerFactory.getLogger(TaskQuotaReconciliationJob.class);

    private final TaskQuotaMapper mapper;
    private final TaskQuotaLedger ledger;
    private final int batchSize;

    public TaskQuotaReconciliationJob(
            TaskQuotaMapper mapper,
            TaskQuotaLedger ledger,
            @Value("${security-model.quota.reconcile-batch-size:50}") int batchSize) {
        this.mapper = mapper;
        this.ledger = ledger;
        this.batchSize = Math.max(1, batchSize);
    }

    @Scheduled(fixedDelayString = "${security-model.quota.reconcile-interval-ms:5000}",
            initialDelayString = "${security-model.quota.reconcile-initial-delay-ms:15000}")
    public void reconcile() {
        for (TaskQuotaReservation reservation : mapper.findReleasable(batchSize)) {
            try {
                ledger.release(reservation.getTaskId(), reservation.getRunId(),
                        reservation.getAttempt(), "RECONCILED_TERMINAL");
            } catch (RuntimeException exception) {
                log.warn("配额对账释放失败: taskId={}, runId={}, reason={}",
                        reservation.getTaskId(), reservation.getRunId(), exception.getMessage());
            }
        }
    }
}
