package com.securitymodel.application.task;

import com.securitymodel.domain.lease.GpuLease;
import com.securitymodel.infrastructure.persistence.mapper.GpuLeaseMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionSynchronization;
import org.springframework.transaction.support.TransactionSynchronizationManager;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.util.StringUtils;

import java.time.LocalDateTime;
import java.util.List;
import java.util.Set;
import java.util.UUID;
import java.util.concurrent.ConcurrentHashMap;
import java.util.stream.Collectors;

/**
 * MySQL-backed single-GPU lease. The database row is the only authority: a JVM
 * {@code synchronized} block or a file lock cannot survive {@code kill -9} and cannot
 * coordinate two processes.
 *
 * <p>Fencing: each successful acquisition increments {@code fencing_token}. Renew and
 * release are conditional on the exact {@code lease_token}, so a worker whose lease was
 * reclaimed can neither extend nor release the new owner's lease.</p>
 */
@Service
public class GpuLeaseService {

    private static final Logger log = LoggerFactory.getLogger(GpuLeaseService.class);

    private final GpuLeaseMapper mapper;
    private final String slotId;
    private final long ttlSeconds;
    /** Tokens this JVM actually owns; the heartbeat must never keep a dead worker's lease alive. */
    private final Set<String> localTokens = ConcurrentHashMap.newKeySet();
    private final java.util.Map<String, GpuLease> localLeases = new ConcurrentHashMap<>();
    private final Set<String> pendingReleases = ConcurrentHashMap.newKeySet();
    private final TransactionTemplate quarantineTransaction;

    /** Test/manual constructor: no independent transaction is available. */
    public GpuLeaseService(GpuLeaseMapper mapper, String slotId, long ttlSeconds) {
        this(mapper, slotId, ttlSeconds, null);
    }

    @Autowired
    public GpuLeaseService(
            GpuLeaseMapper mapper,
            @Value("${security-model.executor.gpu.slot-id:default-gpu-0}") String slotId,
            @Value("${security-model.executor.gpu.lease-ttl-seconds:300}") long ttlSeconds,
            PlatformTransactionManager transactionManager) {
        this.mapper = mapper;
        this.slotId = slotId;
        this.ttlSeconds = ttlSeconds;
        this.quarantineTransaction = transactionManager == null ? null : new TransactionTemplate(transactionManager);
        if (this.quarantineTransaction != null) {
            this.quarantineTransaction.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRES_NEW);
        }
    }

    /**
     * Must be called inside the same transaction as the task claim. Either the conditional
     * UPDATE wins the slot, or the caller gets {@code GPU_BUSY} and the transaction rolls
     * back without leaving a half-claimed lease.
     */
    public GpuLease acquire(Long taskId, String runId, Integer attempt) {
        if (!StringUtils.hasText(runId)) {
            throw new TaskCommandException("GPU_LEASE_INVALID: 缺少运行标识，无法申请 GPU 租约");
        }
        mapper.bootstrap(slotId);
        LocalDateTime now = LocalDateTime.now();
        String token = UUID.randomUUID().toString();
        int updated = mapper.acquire(slotId, token, taskId, runId, attempt, now, now.plusSeconds(ttlSeconds));
        if (updated != 1) {
            GpuLease current = mapper.findBySlot(slotId);
            if (current != null && current.getBlockedAt() != null) {
                throw new TaskCommandException("GPU_LEASE_BLOCKED: GPU 槽位因遗留进程未确认退出而被隔离("
                        + current.getBlockedReason() + ")，需确认进程退出后解除");
            }
            if (current != null && current.getLeaseToken() != null
                    && current.getExpiresAt() != null && current.getExpiresAt().isBefore(now)) {
                // TTL expiry proves only that heartbeats stopped, not that the GPU is idle.
                // The failed conditional UPDATE above still holds this row's lock in the
                // caller transaction. Persist quarantine only after the caller completes,
                // otherwise a REQUIRES_NEW write would deadlock and the rollback would erase it.
                scheduleQuarantine(current, now);
                throw new TaskCommandException("GPU_LEASE_EXPIRED: GPU 租约已过期但进程未确认退出，槽位已隔离");
            }
            throw new TaskCommandException("GPU_BUSY: 当前 GPU 正被其他任务占用，请稍后重试");
        }
        GpuLease lease = mapper.findBySlot(slotId);
        if (lease == null || !token.equals(lease.getLeaseToken())) {
            throw new TaskCommandException("GPU_LEASE_UNAVAILABLE: GPU 租约申请结果无法确认");
        }
        localTokens.add(token);
        localLeases.put(token, lease);
        return lease;
    }

    private void scheduleQuarantine(GpuLease current, LocalDateTime now) {
        if (TransactionSynchronizationManager.isSynchronizationActive()) {
            TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
                @Override
                public void afterCompletion(int status) {
                    quarantine(current, now);
                }
            });
            return;
        }
        quarantine(current, now);
    }

    private void quarantine(GpuLease current, LocalDateTime now) {
        Runnable block = () -> mapper.block(slotId, current.getTaskId(), current.getRunId(),
                "LEASE_EXPIRED", now);
        if (quarantineTransaction == null) {
            block.run();
            return;
        }
        // REQUIRES_NEW: the outer start transaction is about to roll back and must not
        // erase the isolation decision.
        quarantineTransaction.executeWithoutResult(status -> block.run());
    }

    /** Removes a lease this JVM registered but could not commit as a successful claim. */
    public void forgetLocal(String leaseToken) {
        if (leaseToken == null) {
            return;
        }
        localTokens.remove(leaseToken);
        localLeases.remove(leaseToken);
    }

    public boolean renew(GpuLease lease) {
        if (lease == null || !StringUtils.hasText(lease.getLeaseToken())) {
            return false;
        }
        LocalDateTime now = LocalDateTime.now();
        return mapper.renew(slotId, lease.getLeaseToken(), now, now.plusSeconds(ttlSeconds)) == 1;
    }

    public void release(GpuLease lease) {
        if (lease == null || !StringUtils.hasText(lease.getLeaseToken())) {
            return;
        }
        mapper.release(slotId, lease.getLeaseToken(), LocalDateTime.now());
        localTokens.remove(lease.getLeaseToken());
        localLeases.remove(lease.getLeaseToken());
    }

    /** Only called after the executor has confirmed that this lease's process is gone. */
    public void releaseQuietly(String leaseToken) {
        if (!StringUtils.hasText(leaseToken)) {
            return;
        }
        forgetLocal(leaseToken);
        try {
            mapper.release(slotId, leaseToken, LocalDateTime.now());
        } catch (Exception exception) {
            pendingReleases.add(leaseToken);
            log.warn("GPU lease release deferred until the database recovers: slot={}", slotId);
        }
    }

    @Scheduled(fixedDelay = 5000)
    void retryPendingReleases() {
        for (String leaseToken : pendingReleases) {
            try {
                // A zero-row update also settles the retry: this token no longer owns the slot.
                mapper.release(slotId, leaseToken, LocalDateTime.now());
                pendingReleases.remove(leaseToken);
            } catch (Exception exception) {
                log.debug("GPU lease release retry failed: slot={}", slotId, exception);
            }
        }
    }

    /** Recovery path: the executing JVM is gone, so release by the recorded run identity. */
    public void releaseByRun(Long taskId, String runId) {
        if (taskId == null || !StringUtils.hasText(runId)) {
            return;
        }
        mapper.releaseByRun(slotId, taskId, runId, LocalDateTime.now());
        localLeases.entrySet().removeIf(entry -> taskId.equals(entry.getValue().getTaskId())
                && runId.equals(entry.getValue().getRunId()));
        localTokens.removeIf(token -> !localLeases.containsKey(token));
    }

    /** Quarantine the slot until an orphaned executor is proven gone; TTL alone is not proof. */
    public void markBlocked(Long taskId, String runId, String reason) {
        if (taskId == null || !StringUtils.hasText(runId)) {
            return;
        }
        mapper.block(slotId, taskId, runId, StringUtils.hasText(reason) ? reason : "ORPHANED_PROCESS_UNKNOWN",
                LocalDateTime.now());
    }

    /**
     * Any slot still naming this run as owner, released or not distinguished by the caller.
     * Used as the "execution already exists" gate before an attempt is started again.
     */
    public List<GpuLease> findUnreleasedByRun(Long taskId, String runId) {
        if (taskId == null || !StringUtils.hasText(runId)) {
            return List.of();
        }
        return mapper.findUnreleasedByRun(taskId, runId);
    }

    /**
     * Quarantines every slot that still names this run. Called when an attempt turns out to have
     * an unreleased lease: TTL expiry proves only that heartbeats stopped, so the slot must stay
     * isolated until a probe confirms the process tree is gone.
     */
    public int quarantineUnprovenRun(Long taskId, String runId, String reason) {
        if (taskId == null || !StringUtils.hasText(runId)) {
            return 0;
        }
        return mapper.blockByRun(taskId, runId,
                StringUtils.hasText(reason) ? reason : "EXECUTION_UNPROVEN", LocalDateTime.now());
    }

    /** Quarantined slots, re-probed by {@code GpuLeaseBlockedProbe}. */
    public List<GpuLease> findBlocked() {
        return mapper.findBlocked();
    }

    /**
     * A row that already carries {@code released_at} owns no execution, so a leftover quarantine
     * marker on it must not keep the dispatch gate closed or the slot unusable.
     */
    public int clearReleasedBlock(String slotId) {
        if (!StringUtils.hasText(slotId)) {
            return 0;
        }
        return mapper.unblockReleased(slotId);
    }

    public List<GpuLease> findActive() {
        return mapper.findActive(LocalDateTime.now());
    }

    /**
     * Cross-worker "is the original execution still alive" signal. A lease counts as a live
     * owner only while it is un-released and unexpired (the heartbeat keeps {@code expires_at}
     * ahead of now). Two Workers never share a slot, so an active lease for this exact run on
     * any slot means the original Worker's Python may still be running and must not be
     * duplicated or settled by a remote redelivery.
     */
    public boolean isExecutionOwnedByLiveWorker(Long taskId, String runId, LocalDateTime now) {
        if (taskId == null || !StringUtils.hasText(runId)) {
            return false;
        }
        return mapper.findActive(now).stream()
                .anyMatch(lease -> taskId.equals(lease.getTaskId())
                        && runId.equals(lease.getRunId()));
    }

    /**
     * Only leases whose token lives in this JVM. Renewing every active row would resurrect
     * a crashed worker's lease and break expiry reclaim.
     */
    public List<GpuLease> findOwnedActive() {
        return mapper.findActive(LocalDateTime.now()).stream()
                .filter(lease -> lease.getLeaseToken() != null && localTokens.contains(lease.getLeaseToken()))
                .collect(Collectors.toList());
    }

    /**
     * Local snapshot for the heartbeat. It deliberately does not query MySQL, so a database
     * outage still lets the heartbeat cancel a process whose lease can no longer be proven.
     */
    public List<GpuLease> findLocalLeases() {
        return List.copyOf(localLeases.values());
    }

    public String getSlotId() {
        return slotId;
    }

    public long getTtlSeconds() {
        return ttlSeconds;
    }
}
