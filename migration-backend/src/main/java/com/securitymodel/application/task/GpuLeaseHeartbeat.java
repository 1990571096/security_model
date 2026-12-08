package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.node.ObjectNode;
import com.securitymodel.domain.lease.GpuLease;
import com.securitymodel.infrastructure.persistence.mapper.PreDefenseTaskMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DataAccessException;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.util.StringUtils;

import java.time.LocalDateTime;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;

/**
 * Renews the lease of tasks that are still executing in this JVM, and is the only component
 * allowed to decide that a locally running execution lost its slot.
 *
 * <p>Two different failures must not be conflated:</p>
 * <ul>
 *   <li><b>Database unreachable.</b> Being unable to reach MySQL is not proof that the slot was
 *   taken away; killing the local Python would destroy a healthy run. The process is kept and
 *   the JVM records an "ownership unproven" state. Intake is already closed by
 *   {@code WorkerConsumerLifecycle} because the ownership lock session died, so the same Worker
 *   cannot start new work while its own execution is unproven. If the outage ends before the
 *   TTL lapses, the next renew succeeds and the run continues.</li>
 *   <li><b>Lease lost while the database answers.</b> A zero-row renew with a reachable database
 *   is positive proof that this token no longer owns the slot. The local process is canceled,
 *   and the terminal writeback is lease-fenced, so a Worker that actually lost the slot writes
 *   0 rows instead of settling an attempt it no longer owns.</li>
 * </ul>
 */
@Component
public class GpuLeaseHeartbeat {

    private static final Logger log = LoggerFactory.getLogger(GpuLeaseHeartbeat.class);

    private final GpuLeaseService leaseService;
    private final PreDefenseTaskMapper taskMapper;
    private final com.securitymodel.infrastructure.executor.DefenseTaskExecutor executor;
    private final ObjectMapper objectMapper;
    /** Lease tokens whose ownership could not be proven, by the time it was first observed. */
    private final Map<String, LocalDateTime> unprovenSince = new ConcurrentHashMap<>();

    public GpuLeaseHeartbeat(
            GpuLeaseService leaseService,
            PreDefenseTaskMapper taskMapper,
            com.securitymodel.infrastructure.executor.DefenseTaskExecutor executor,
            ObjectMapper objectMapper) {
        this.leaseService = leaseService;
        this.taskMapper = taskMapper;
        this.executor = executor;
        this.objectMapper = objectMapper;
    }

    /** Ops view: leases this JVM still runs but cannot currently prove to the database. */
    public Map<String, LocalDateTime> unprovenLeases() {
        return Map.copyOf(unprovenSince);
    }

    @Scheduled(fixedDelayString = "${security-model.executor.gpu.heartbeat-interval-ms:60000}")
    public void renewActiveLeases() {
        for (GpuLease lease : leaseService.findLocalLeases()) {
            if (!StringUtils.hasText(lease.getLeaseToken())) {
                continue;
            }
            boolean renewed;
            try {
                renewed = leaseService.renew(lease);
            } catch (DataAccessException exception) {
                // Unknown, not lost. Keep the process, remember that ownership is unproven and
                // let the next beat decide. Killing here would turn a network blip into a
                // destroyed healthy execution.
                markUnproven(lease, exception);
                continue;
            } catch (Exception exception) {
                markUnproven(lease, exception);
                continue;
            }
            if (unprovenSince.remove(lease.getLeaseToken()) != null) {
                log.info("GPU 租约归属已恢复: slot={}, taskId={}, runId={}",
                        lease.getSlotId(), lease.getTaskId(), lease.getRunId());
            }
            if (!renewed) {
                log.error("GPU 租约已失效（数据库可达），取消本地执行: slot={}, taskId={}, runId={}",
                        lease.getSlotId(), lease.getTaskId(), lease.getRunId());
                failLeaseLost(lease);
            }
        }
    }

    private void markUnproven(GpuLease lease, Exception exception) {
        LocalDateTime first = unprovenSince.putIfAbsent(lease.getLeaseToken(), LocalDateTime.now());
        if (first == null) {
            log.warn("数据库不可达，保留本地执行并标记归属未证明: slot={}, taskId={}, runId={}, reason={}",
                    lease.getSlotId(), lease.getTaskId(), lease.getRunId(), exception.getMessage());
        } else {
            log.debug("数据库仍不可达，继续保留本地执行: slot={}, taskId={}",
                    lease.getSlotId(), lease.getTaskId());
        }
    }

    private void failLeaseLost(GpuLease lease) {
        if (lease.getTaskId() == null || lease.getAttempt() == null || lease.getRunId() == null) {
            return;
        }
        unprovenSince.remove(lease.getLeaseToken());
        try {
            // Cancel first: process termination must not depend on a database write succeeding.
            executor.cancelPreDefense(lease.getTaskId(), lease.getRunId());
        } catch (Exception exception) {
            log.warn("GPU 租约丢失后取消执行失败: taskId={}, reason={}",
                    lease.getTaskId(), exception.getMessage());
        }
        try {
            ObjectNode result = objectMapper.createObjectNode();
            result.put("executor", "security-model-platform");
            result.put("stage", "pre_defense");
            result.put("status", "failed");
            result.put("message", "GPU 租约已过期并被回收");
            result.put("run_id", lease.getRunId());
            result.put("attempt", lease.getAttempt());
            result.put("error_code", "GPU_LEASE_LOST");
            result.put("failure_reason", "GPU 租约续期失败，执行已取消");
            result.put("finished_at", LocalDateTime.now().toString());
            result.set("artifacts", objectMapper.createObjectNode());
            int updated = taskMapper.failBeforeExecutionFenced(lease.getTaskId(), lease.getRunId(),
                    lease.getAttempt(), result.toString(), LocalDateTime.now(),
                    lease.getSlotId(), lease.getLeaseToken(), LocalDateTime.now());
            if (updated != 1) {
                // This JVM no longer owns the slot, so it must not decide the attempt either.
                // Recovery/the new owner converges the task; the stale worker only logs.
                log.warn("陈旧失败写回被拒绝（已失去租约）: taskId={}, runId={}, attempt={}, slot={}",
                        lease.getTaskId(), lease.getRunId(), lease.getAttempt(), lease.getSlotId());
            }
        } catch (DataAccessException exception) {
            // The database went away between renew and settle: ownership is unproven again.
            markUnproven(lease, exception);
        } catch (Exception exception) {
            log.warn("GPU 租约丢失后的任务收敛失败: taskId={}, reason={}",
                    lease.getTaskId(), exception.getMessage());
        }
    }
}
