package com.securitymodel.application.task;

import com.securitymodel.domain.task.TaskQuotaReservation;
import com.securitymodel.infrastructure.persistence.mapper.TaskQuotaMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.dao.PessimisticLockingFailureException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;
import org.springframework.transaction.support.TransactionTemplate;

import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.sql.SQLTransactionRollbackException;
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
    private final TransactionTemplate quotaTransaction;

    public TaskQuotaLedger(TaskQuotaMapper mapper, PlatformTransactionManager transactionManager) {
        this.mapper = mapper;
        this.quotaTransaction = new TransactionTemplate(transactionManager);
        this.quotaTransaction.setPropagationBehavior(TransactionDefinition.PROPAGATION_NESTED);
    }

    /**
     * Called inside the start/retry transaction, after the task has been claimed and its
     * intent/outbox rows have been written. Keeping the global row lock in this short nested
     * scope prevents the whole launch transaction from serializing every concurrent start.
     *
     * <p>A savepoint is used for each attempt so a lock-wait timeout cannot leave a
     * half-applied capacity increment behind. Deadlocks are not retried because MySQL rolls
     * back the whole transaction, not just the statement.</p>
     */
    @Transactional(propagation = Propagation.MANDATORY, rollbackFor = Exception.class)
    public void reserve(Long taskId, String runId, Integer attempt, Long ownerUserId,
                        int maxRunning, int maxPerUser) {
        DataAccessException last = null;
        for (int round = 1; round <= MAX_ATTEMPTS; round++) {
            try {
                quotaTransaction.executeWithoutResult(status ->
                        reserveOnce(taskId, runId, attempt, ownerUserId, maxRunning, maxPerUser));
                return;
            } catch (TaskCommandException exception) {
                throw exception;
            } catch (DataAccessException exception) {
                if (isDeadlock(exception)) {
                    throw quotaBusy(exception);
                }
                if (!isLockWait(exception)) {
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
        if (maxRunning > 0 && mapper.tryReserve(GLOBAL, maxRunning) != 1) {
            throw new TaskCommandException("TASK_QUOTA_EXCEEDED",
                    "当前运行任务数已达到系统上限 " + maxRunning);
        }
        String userScope = userScope(ownerUserId);
        if (userScope != null) {
            mapper.ensureCapacity(userScope);
            Integer userCount = mapper.lockCapacity(userScope);
            if (userCount == null) {
                throw new TaskCommandException("TASK_QUOTA_LEDGER_UNAVAILABLE", "用户配额行不可用");
            }
            if (maxPerUser > 0 && mapper.tryReserve(userScope, maxPerUser) != 1) {
                throw new TaskCommandException("TASK_USER_QUOTA_EXCEEDED",
                        "当前用户运行任务数已达到上限 " + maxPerUser);
            }
        }
        if (mapper.insertReservation(taskId, runId, attempt, ownerUserId, LocalDateTime.now()) != 1) {
            throw new TaskCommandException("TASK_QUOTA_RESERVATION_CONFLICT",
                    "该运行轮次已存在配额预留");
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

    private boolean isLockWait(Throwable throwable) {
        Throwable current = throwable;
        while (current != null) {
            if (current instanceof PessimisticLockingFailureException
                    || current instanceof SQLTimeoutException) {
                return true;
            }
            if (current instanceof SQLException sqlException) {
                int code = sqlException.getErrorCode();
                String state = sqlException.getSQLState();
                // 1205: lock wait timeout, 1317/70100: statement cancelled by query timeout,
                // 3024: max execution time exceeded, 41000: MySQL lock wait timeout SQLSTATE.
                if (code == 1205 || code == 1317 || code == 3024
                        || "41000".equals(state) || "70100".equals(state)) {
                    return true;
                }
            }
            current = current.getCause();
        }
        return false;
    }

    private boolean isDeadlock(Throwable throwable) {
        Throwable current = throwable;
        while (current != null) {
            if (current instanceof SQLTransactionRollbackException) {
                return true;
            }
            if (current instanceof SQLException sqlException) {
                if (sqlException.getErrorCode() == 1213
                        || "40001".equals(sqlException.getSQLState())) {
                    return true;
                }
            }
            current = current.getCause();
        }
        return false;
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
