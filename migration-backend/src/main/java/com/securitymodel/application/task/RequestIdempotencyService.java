package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.application.audit.CurrentUserService;
import com.securitymodel.domain.task.RequestIdempotencyRecord;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Service;
import org.springframework.transaction.PlatformTransactionManager;
import org.springframework.transaction.TransactionDefinition;
import org.springframework.transaction.support.TransactionTemplate;
import org.springframework.util.StringUtils;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.time.LocalDateTime;
import java.util.function.Supplier;

/**
 * Request-level idempotency for create/start/retry. The key is scoped to the stable owner
 * user, so two users may use the same key without colliding. Same key + same body returns
 * the stored response; same key + different body or an in-flight request returns 409.
 */
@Service
public class RequestIdempotencyService {

    private static final Logger log = LoggerFactory.getLogger(RequestIdempotencyService.class);

    private final IdempotencyRecordStore store;
    private final CurrentUserService currentUserService;
    private final ObjectMapper objectMapper;
    private final long inFlightWaitMillis;
    private final long preBusinessDelayMillis;
    private final TransactionTemplate businessTransaction;

    public RequestIdempotencyService(IdempotencyRecordStore store,
                                     CurrentUserService currentUserService,
                                     ObjectMapper objectMapper) {
        this(store, currentUserService, objectMapper, 0, 0, null);
    }

    @org.springframework.beans.factory.annotation.Autowired
    public RequestIdempotencyService(
            IdempotencyRecordStore store,
            CurrentUserService currentUserService,
            ObjectMapper objectMapper,
            @org.springframework.beans.factory.annotation.Value(
                    "${security-model.idempotency.in-flight-wait-ms:5000}") long inFlightWaitMillis,
            @org.springframework.beans.factory.annotation.Value(
                    "${security-model.idempotency.pre-business-delay-ms:0}") long preBusinessDelayMillis,
            PlatformTransactionManager transactionManager) {
        this.store = store;
        this.currentUserService = currentUserService;
        this.objectMapper = objectMapper;
        this.inFlightWaitMillis = Math.max(0, inFlightWaitMillis);
        this.preBusinessDelayMillis = Math.max(0, preBusinessDelayMillis);
        this.businessTransaction = transactionManager == null ? null : new TransactionTemplate(transactionManager);
        if (this.businessTransaction != null) {
            this.businessTransaction.setPropagationBehavior(TransactionDefinition.PROPAGATION_REQUIRED);
        }
    }

    /**
     * The claim and the duplicate wait run outside a business transaction. Holding a pooled
     * connection while a duplicate polls REQUIRES_NEW would exhaust Hikari under concurrent
     * same-key requests; only the winning action plus its success record share a transaction.
     */
    public IdempotencyResult execute(String operation, String key, Object request,
                                     Long resourceId, Supplier<IdempotencyResult> action) {
        if (key == null) {
            return action.get();
        }
        if (!StringUtils.hasText(key) || key.length() > 128) {
            throw new TaskCommandException("IDEMPOTENCY_KEY_INVALID: 幂等键长度必须为 1-128 个字符");
        }
        Long ownerUserId = currentUserService.requireStableIdentity().userId();
        String requestHash = sha256(writeBody(request));
        LocalDateTime now = LocalDateTime.now();

        RequestIdempotencyRecord record = store.find(ownerUserId, operation, key);
        boolean claimed = false;
        if (record == null) {
            try {
                store.insertNew(ownerUserId, operation, key, requestHash, resourceId, now);
                claimed = true;
            } catch (DuplicateKeyException duplicate) {
                // Another caller won the unique-key insert; observe its state below.
            }
            record = store.find(ownerUserId, operation, key);
        }
        if (record == null) {
            throw new IdempotencyConflictException("REQUEST_IN_PROGRESS",
                    "相同幂等键的请求正在处理中，请稍后重试");
        }
        if (!requestHash.equals(record.getRequestHash())) {
            throw new IdempotencyConflictException("IDEMPOTENCY_KEY_REUSED",
                    "相同幂等键对应了不同的请求内容");
        }
        if (RequestIdempotencyRecord.SUCCEEDED.equals(record.getStatus())) {
            try {
                return new IdempotencyResult(record.getResponseCode(),
                        objectMapper.readTree(record.getResponseBody()));
            } catch (Exception exception) {
                throw new IdempotencyConflictException("IDEMPOTENCY_RESPONSE_INVALID",
                        "幂等响应记录无法读取");
            }
        }
        if (RequestIdempotencyRecord.FAILED.equals(record.getStatus())) {
            throw new IdempotencyConflictException("REQUEST_REQUIRES_RECONCILIATION",
                    "该幂等键的记录在提交前中断，需人工核对业务事实后重试");
        }
        if (RequestIdempotencyRecord.PROCESSING.equals(record.getStatus()) && claimed) {
            return complete(record, resourceId, action);
        }
        if (RequestIdempotencyRecord.PROCESSING.equals(record.getStatus())) {
            return awaitInFlight(ownerUserId, operation, key, requestHash);
        }
        throw new IdempotencyConflictException("REQUEST_IN_PROGRESS",
                "相同幂等键的请求状态未知，请稍后重试");
    }

    /**
     * Cross-instance duplicate: the winner already committed the claim but has not committed
     * its business transaction yet. Waiting briefly lets the duplicate return the same stored
     * result instead of turning a committed request into an avoidable 409.
     */
    private IdempotencyResult awaitInFlight(Long ownerUserId, String operation, String key,
                                            String requestHash) {
        long deadline = System.nanoTime() + inFlightWaitMillis * 1_000_000L;
        while (inFlightWaitMillis > 0 && System.nanoTime() < deadline) {
            try {
                Thread.sleep(50);
            } catch (InterruptedException exception) {
                Thread.currentThread().interrupt();
                break;
            }
            RequestIdempotencyRecord latest = store.find(ownerUserId, operation, key);
            if (latest == null) {
                break;
            }
            if (!requestHash.equals(latest.getRequestHash())) {
                throw new IdempotencyConflictException("IDEMPOTENCY_KEY_REUSED",
                        "相同幂等键对应了不同的请求内容");
            }
            if (RequestIdempotencyRecord.SUCCEEDED.equals(latest.getStatus())) {
                try {
                    return new IdempotencyResult(latest.getResponseCode(),
                            objectMapper.readTree(latest.getResponseBody()));
                } catch (Exception exception) {
                    throw new IdempotencyConflictException("IDEMPOTENCY_RESPONSE_INVALID",
                            "幂等响应记录无法读取");
                }
            }
            if (RequestIdempotencyRecord.FAILED.equals(latest.getStatus())) {
                throw new IdempotencyConflictException("REQUEST_REQUIRES_RECONCILIATION",
                        "该幂等键的记录在提交前中断，需人工核对业务事实后重试");
            }
        }
        throw new IdempotencyConflictException("REQUEST_IN_PROGRESS",
                "相同幂等键的请求正在处理中，请稍后重试");
    }

    private IdempotencyResult complete(RequestIdempotencyRecord record, Long resourceId,
                                       Supplier<IdempotencyResult> action) {
        if (businessTransaction == null) {
            return completeInTransaction(record, resourceId, action);
        }
        // Fault-injection observation window: default 0. A probe can set a short delay so a
        // competing request occupies the pool after authentication/claim and before this
        // transaction opens, without changing the production path.
        sleepBeforeBusinessTransaction();
        java.util.concurrent.atomic.AtomicBoolean callbackEntered =
                new java.util.concurrent.atomic.AtomicBoolean(false);
        IdempotencyResult result;
        try {
            result = businessTransaction.execute(status -> {
                callbackEntered.set(true);
                return completeInTransaction(record, resourceId, action);
            });
        } catch (RuntimeException exception) {
            boolean startFailure = !callbackEntered.get()
                    && TransientDatabaseFailure.isServiceUnavailable(exception);
            // A start failure never ran the business action: this claim is uncommitted and may
            // be removed. A commit failure is different: the database may already have
            // committed the succeeded record, so the conditional delete must leave it intact.
            if (TransientDatabaseFailure.isServiceUnavailable(exception)) {
                cleanupClaim(record.getRecordId(), exception);
            }
            if (startFailure) {
                throw new BusinessTransactionStartException(exception);
            }
            throw exception;
        }
        if (result == null) {
            throw new TaskCommandException("IDEMPOTENCY_TRANSACTION_INCOMPLETE: 幂等事务未返回结果");
        }
        return result;
    }

    private void sleepBeforeBusinessTransaction() {
        if (preBusinessDelayMillis <= 0) {
            return;
        }
        try {
            Thread.sleep(preBusinessDelayMillis);
        } catch (InterruptedException exception) {
            Thread.currentThread().interrupt();
            throw new TaskCommandException("IDEMPOTENCY_DELAY_INTERRUPTED: 幂等事务等待被中断");
        }
    }

    private void cleanupClaim(Long recordId, RuntimeException original) {
        try {
            boolean deleted = store.deleteProcessing(recordId);
            if (!deleted) {
                // The row is already succeeded (commit acknowledgement lost) or failed. Keep
                // it: a cross-instance replay must be able to return the committed response.
                log.info("幂等占位已不是 processing，保留已有记录: recordId={}", recordId);
            }
        } catch (RuntimeException cleanupFailure) {
            log.warn("幂等占位清理失败，保留原始异常: recordId={}, original={}, cleanup={}",
                    recordId, original.toString(), cleanupFailure.toString());
        }
    }

    private IdempotencyResult completeInTransaction(RequestIdempotencyRecord record, Long resourceId,
                                                   Supplier<IdempotencyResult> action) {
        registerRollbackCleanup(record.getRecordId());
        try {
            IdempotencyResult result = action.get();
            String body = objectMapper.writeValueAsString(result.body());
            store.markSucceeded(record.getRecordId(), result.status(), body, resourceId,
                    LocalDateTime.now());
            return result;
        } catch (RuntimeException exception) {
            // This delete runs in its own transaction. If that cleanup also fails (for
            // example because the pool is saturated), keep the original exception.
            cleanupClaim(record.getRecordId(), exception);
            throw exception;
        } catch (Exception exception) {
            cleanupClaim(record.getRecordId(), new TaskCommandException(
                    "IDEMPOTENCY_RESPONSE_WRITE_FAILED: 幂等响应无法保存"));
            throw new TaskCommandException("IDEMPOTENCY_RESPONSE_WRITE_FAILED: 幂等响应无法保存");
        }
    }

    /**
     * markSucceeded participates in the business transaction. If that transaction fails at
     * commit (after the method body returned), the claim row would otherwise stay "processing"
     * for 24h; delete it in a new transaction on rollback.
     */
    private void registerRollbackCleanup(Long recordId) {
        if (!org.springframework.transaction.support.TransactionSynchronizationManager
                .isSynchronizationActive()) {
            return;
        }
        org.springframework.transaction.support.TransactionSynchronizationManager
                .registerSynchronization(new org.springframework.transaction.support.TransactionSynchronization() {
                    @Override
                    public void afterCompletion(int status) {
                        if (status == org.springframework.transaction.support.TransactionSynchronization.STATUS_ROLLED_BACK) {
                            try {
                                store.deleteProcessing(recordId);
                            } catch (RuntimeException ignored) {
                                // The stale-row reconciler remains the last resort.
                            }
                        }
                    }
                });
    }

    private String writeBody(Object request) {
        try {
            return request == null ? "" : objectMapper.writeValueAsString(request);
        } catch (Exception exception) {
            throw new TaskCommandException("IDEMPOTENCY_REQUEST_INVALID: 请求内容无法序列化");
        }
    }

    private String sha256(String value) {
        try {
            byte[] hash = MessageDigest.getInstance("SHA-256")
                    .digest(value.getBytes(StandardCharsets.UTF_8));
            StringBuilder hex = new StringBuilder();
            for (byte item : hash) {
                hex.append(String.format("%02x", item));
            }
            return hex.toString();
        } catch (Exception exception) {
            throw new IllegalStateException("无法计算请求摘要", exception);
        }
    }
}
