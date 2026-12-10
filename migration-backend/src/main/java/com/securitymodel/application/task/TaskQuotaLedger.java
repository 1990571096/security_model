package com.securitymodel.application.task;

import com.securitymodel.domain.task.TaskQuotaReservation;
import com.securitymodel.infrastructure.persistence.mapper.TaskQuotaMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;

/**
 * Durable quota ledger shared by every API instance.
 *
 * <p>The capacity rows are the serialization point: every reservation locks {@code global}
 * first and then {@code user:<id>}, so two instances cannot both observe a free slot. The
 * reservation row is unique per run and is moved to {@code released} by a conditional update,
 * which makes duplicate terminal notifications harmless.</p>
 */
@Service
public class TaskQuotaLedger {

    private static final Logger log = LoggerFactory.getLogger(TaskQuotaLedger.class);
    private static final String GLOBAL = "global";
    private static final int MAX_ATTEMPTS = 3;

    private final TaskQuotaMapper mapper;

    public TaskQuotaLedger(TaskQuotaMapper mapper) {
        this.mapper = mapper;
    }

    /**
     * Called inside the start/retry transaction, after the task has been claimed and its
     * intent/outbox rows have been written. Keeping the global row lock in this short
     * scope prevents the whole launch transaction from serializing every concurrent start.
     *
     * <p>The ledger locks every capacity row before incrementing any counter, so a lock
     * wait timeout cannot leave a partially applied increment behind. That means a lock
     * wait can be retried in the same transaction without a savepoint. A deadlock is
     * different: MySQL has already rolled back the whole transaction, so it is propagated
     * unchanged and the web layer classifies it after the transaction boundary.</p>
     */
    @Transactional(propagation = Propagation.MANDATORY, rollbackFor = Exception.class)
    public void reserve(Long taskId, String runId, Integer attempt, Long ownerUserId,
                        int maxRunning, int maxPerUser) {
        DataAccessException last = null;
        for (int round = 1; round <= MAX_ATTEMPTS; round++) {
            try {
                reserveOnce(taskId, runId, attempt, ownerUserId, maxRunning, maxPerUser);
                return;
            } catch (TaskCommandException exception) {
                throw exception;
            } catch (DataAccessException exception) {
                // A deadlock has already rolled back the whole MySQL transaction. Retrying
                // here would run inside an aborted transaction; let the original 1213 reach
                // the web layer, which classifies it after the transaction has ended.
                if (TransientDatabaseFailure.isDeadlock(exception)) {
                    throw exception;
                }
                if (!TransientDatabaseFailure.isLockWait(exception)) {
                    throw exception;
                }
                last = exception;
                if (round == MAX_ATTEMPTS) {
                    break;
                }
                sleepBeforeRetry(round, exception);
            }
        }
        throw quotaBusy(last);
    }

    private void reserveOnce(Long taskId, String runId, Integer attempt, Long ownerUserId,
                             int maxRunning, int maxPerUser) {
        lockGlobal();
        String userScope = userScope(ownerUserId);
        if (userScope != null) {
            mapper.ensureCapacity(userScope);
            Integer userCount = mapper.lockCapacity(userScope);
            if (userCount == null) {
                throw new TaskCommandException("TASK_QUOTA_LEDGER_UNAVAILABLE", "用户配额行不可用");
            }
        }
        // Insert before any counter increment. The unique run key can wait, but a timeout
        // here leaves no capacity change; the outer transaction rolls the row back anyway.
        if (mapper.insertReservation(taskId, runId, attempt, ownerUserId, LocalDateTime.now()) != 1) {
            throw new TaskCommandException("TASK_QUOTA_RESERVATION_CONFLICT",
                    "该运行轮次已存在配额预留");
        }
        // Both capacity rows are already locked, so these updates cannot wait. If either
        // limit is reached, the command exception rolls the whole transaction back.
        if (maxRunning > 0 && mapper.tryReserve(GLOBAL, maxRunning) != 1) {
            throw new TaskCommandException("TASK_QUOTA_EXCEEDED",
                    "当前运行任务数已达到系统上限 " + maxRunning);
        }
        if (userScope != null && maxPerUser > 0 && mapper.tryReserve(userScope, maxPerUser) != 1) {
            throw new TaskCommandException("TASK_USER_QUOTA_EXCEEDED",
                    "当前用户运行任务数已达到上限 " + maxPerUser);
        }
    }

    private TaskCommandException quotaBusy(DataAccessException exception) {
        log.warn("Quota ledger contended after {} attempts: {}", MAX_ATTEMPTS, exception.toString());
        return new TaskCommandException("TASK_QUOTA_BUSY",
                "配额服务繁忙，请稍后重试");
    }

    private void sleepBeforeRetry(int round, DataAccessException exception) {
        long millis = round == 1 ? 20L : 50L;
        log.debug("Quota ledger lock wait (round {}), retrying in {} ms: {}",
                round, millis, exception.toString());
        try {
            Thread.sleep(millis);
        } catch (InterruptedException interrupted) {
            Thread.currentThread().interrupt();
            throw quotaBusy(exception);
        }
    }

    /**
     * Releases once. The reservation row is read without a lock, then the global capacity row
     * is locked before the conditional reservation update; this matches the start lock order
     * and prevents a release from decrementing a different run's reservation.
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public boolean release(Long taskId, String runId, Integer attempt, String reason) {
        return releaseInternal(taskId, runId, attempt, reason);
    }

    /** Cancel path: the release commits or rolls back with the task status transition. */
    @Transactional(propagation = Propagation.MANDATORY, rollbackFor = Exception.class)
    public boolean releaseInTransaction(Long taskId, String runId, Integer attempt, String reason) {
        return releaseInternal(taskId, runId, attempt, reason);
    }

    private boolean releaseInternal(Long taskId, String runId, Integer attempt, String reason) {
        if (taskId == null || runId == null || attempt == null) {
            return false;
        }
        TaskQuotaReservation reservation = mapper.findByRun(taskId, runId, attempt);
        if (reservation == null || !"reserved".equals(reservation.getStatus())) {
            return false;
        }
        lockGlobal();
        LocalDateTime now = LocalDateTime.now();
        int released = mapper.markReleased(reservation.getReservationId(),
                reason == null ? "TERMINAL" : reason, now);
        if (released != 1) {
            return false;
        }
        mapper.releaseCapacity(GLOBAL);
        String userScope = userScope(reservation.getOwnerUserId());
        if (userScope != null) {
            mapper.ensureCapacity(userScope);
            mapper.releaseCapacity(userScope);
        }
        return true;
    }

    private void lockGlobal() {
        mapper.ensureCapacity(GLOBAL);
        Integer count = mapper.lockCapacity(GLOBAL);
        if (count == null) {
            throw new TaskCommandException("TASK_QUOTA_LEDGER_UNAVAILABLE", "全局配额行不可用");
        }
    }

    private String userScope(Long ownerUserId) {
        return ownerUserId == null ? null : "user:" + ownerUserId;
    }
}
