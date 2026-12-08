package com.securitymodel.application.task;

import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.securitymodel.domain.task.PreDefenseTask;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.concurrent.ThreadPoolTaskExecutor;
import org.springframework.stereotype.Component;

import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.ThreadPoolExecutor;

@Component
public class TaskExecutionQuotaPolicy {
    private final PreDefenseTaskMapper taskMapper;
    private final ThreadPoolTaskExecutor executor;
    private final ObjectMapper objectMapper;
    private final int maxRunning;
    private final int maxPerUser;
    private final long maxTimeoutSeconds;
    private final TaskQuotaLedger quotaLedger;

    public TaskExecutionQuotaPolicy(
            PreDefenseTaskMapper taskMapper,
            @Qualifier("taskAsync") ThreadPoolTaskExecutor executor,
            ObjectMapper objectMapper,
            int maxRunning, int maxPerUser, long maxTimeoutSeconds) {
        this(taskMapper, executor, objectMapper, maxRunning, maxPerUser, maxTimeoutSeconds, null);
    }

    @org.springframework.beans.factory.annotation.Autowired
    public TaskExecutionQuotaPolicy(
            PreDefenseTaskMapper taskMapper,
            @Qualifier("taskAsync") ThreadPoolTaskExecutor executor,
            ObjectMapper objectMapper,
            @Value("${security-model.executor.quota.max-running-tasks:4}") int maxRunning,
            @Value("${security-model.executor.quota.max-running-tasks-per-user:2}") int maxPerUser,
            @Value("${security-model.executor.quota.max-task-timeout-seconds:3600}") long maxTimeoutSeconds,
            TaskQuotaLedger quotaLedger) {
        this.taskMapper = taskMapper;
        this.executor = executor;
        this.objectMapper = objectMapper;
        this.maxRunning = maxRunning;
        this.maxPerUser = maxPerUser;
        this.maxTimeoutSeconds = maxTimeoutSeconds;
        this.quotaLedger = quotaLedger;
    }

    /**
     * Cross-instance path: the durable reservation is written in the caller's start/retry
     * transaction. The local row count remains only a diagnostic snapshot. This method is
     * called after the task is claimed, so the current task is excluded from the local
     * running count; the durable ledger is authoritative.
     */
    public ObjectNode reserveAndBuildSnapshot(PreDefenseTask task, String runId,
                                              Integer attempt) {
        ObjectNode snapshot = validateAndBuildSnapshot(task);
        reserveQuota(task, runId, attempt);
        if (quotaLedger != null) {
            snapshot.put("reservationLedger", "mysql");
            snapshot.put("reservationRunId", runId);
            snapshot.put("reservationAttempt", attempt);
        } else {
            snapshot.put("reservationLedger", "disabled");
        }
        return snapshot;
    }

    /**
     * Writes only the durable reservation. Callers that need the local pre-check snapshot
     * should call {@link #validateAndBuildSnapshot(PreDefenseTask)} before claiming the task,
     * then this method at the end of the launch transaction.
     */
    public void reserveQuota(PreDefenseTask task, String runId, Integer attempt) {
        if (quotaLedger != null) {
            quotaLedger.reserve(task.getTaskId(), runId, attempt, task.getOwnerUserId(),
                    maxRunning, maxPerUser);
        }
    }

    public boolean ledgerEnabled() {
        return quotaLedger != null;
    }

    /** Terminal paths call this in the same transaction when possible; duplicate calls are no-ops. */
    public boolean release(Long taskId, String runId, Integer attempt, String reason) {
        return quotaLedger != null && quotaLedger.release(taskId, runId, attempt, reason);
    }

    public boolean releaseInTransaction(Long taskId, String runId, Integer attempt, String reason) {
        return quotaLedger != null && quotaLedger.releaseInTransaction(taskId, runId, attempt, reason);
    }

    public ObjectNode validateAndBuildSnapshot(PreDefenseTask task) {
        List<PreDefenseTask> running = taskMapper.selectList(
                        Wrappers.<PreDefenseTask>lambdaQuery().eq(PreDefenseTask::getStatus, "running"))
                .stream()
                // The caller reserves quota after claiming this task. Exclude the current row
                // so a fourth slot is not rejected merely because the task has already become
                // "running" inside the same transaction.
                .filter(item -> item.getTaskId() == null
                        || !item.getTaskId().equals(task.getTaskId()))
                .toList();
        int userCount = (int) running.stream().filter(item -> sameOwner(task, item)).count();
        ThreadPoolExecutor pool = executor.getThreadPoolExecutor();
        if (pool.isShutdown() || pool.isTerminated()) {
            throw new TaskCommandException("TASK_QUEUE_UNAVAILABLE", "当前执行池不再接收新任务");
        }
        if (maxRunning > 0 && running.size() >= maxRunning) {
            throw new TaskCommandException("TASK_QUOTA_EXCEEDED",
                    "当前运行任务数已达到系统上限 " + maxRunning);
        }
        if (maxPerUser > 0 && userCount >= maxPerUser) {
            throw new TaskCommandException("TASK_USER_QUOTA_EXCEEDED",
                    "当前用户运行任务数已达到上限 " + maxPerUser);
        }
        ObjectNode snapshot = objectMapper.createObjectNode();
        snapshot.put("maxRunningTasks", maxRunning);
        snapshot.put("maxRunningTasksPerUser", maxPerUser);
        snapshot.put("maxTaskTimeoutSeconds", maxTimeoutSeconds);
        snapshot.put("runningTasksBeforeClaim", running.size());
        snapshot.put("userRunningTasksBeforeClaim", userCount);
        snapshot.put("executorAcceptingTasks", true);
        return snapshot;
    }

    /** Per-user quota is keyed by the stable owner id; legacy rows without an owner fall back to the username snapshot. */
    private boolean sameOwner(PreDefenseTask candidate, PreDefenseTask running) {
        if (candidate.getOwnerUserId() != null && running.getOwnerUserId() != null) {
            return candidate.getOwnerUserId().equals(running.getOwnerUserId());
        }
        return candidate.getCreateBy() != null && candidate.getCreateBy().equals(running.getCreateBy());
    }

    public Map<String, Object> status() {
        ThreadPoolExecutor pool = executor.getThreadPoolExecutor();
        List<PreDefenseTask> running = taskMapper.selectList(
                Wrappers.<PreDefenseTask>lambdaQuery().eq(PreDefenseTask::getStatus, "running"));
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("maxRunningTasks", maxRunning);
        result.put("runningTasks", running.size());
        result.put("remainingTaskSlots", maxRunning <= 0 ? -1 : Math.max(0, maxRunning - running.size()));
        result.put("maxRunningTasksPerUser", maxPerUser);
        result.put("maxTaskTimeoutSeconds", maxTimeoutSeconds);
        result.put("acceptingTasks", !pool.isShutdown() && !pool.isTerminated());
        return result;
    }
}
