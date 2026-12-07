package com.securitymodel.application.task;

import com.securitymodel.domain.task.TaskQuotaReservation;
import com.securitymodel.infrastructure.persistence.mapper.TaskQuotaMapper;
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

    private static final String GLOBAL = "global";

    private final TaskQuotaMapper mapper;

    public TaskQuotaLedger(TaskQuotaMapper mapper) {
        this.mapper = mapper;
    }

    /** Called inside the start/retry transaction. Any over-limit result rolls the task back. */
    @Transactional(propagation = Propagation.MANDATORY, rollbackFor = Exception.class)
    public void reserve(Long taskId, String runId, Integer attempt, Long ownerUserId,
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
