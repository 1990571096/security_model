package com.securitymodel.application.task;

import com.securitymodel.domain.task.RequestIdempotencyRecord;
import com.securitymodel.infrastructure.persistence.mapper.RequestIdempotencyMapper;
import org.springframework.dao.DuplicateKeyException;
import org.springframework.stereotype.Component;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;

/**
 * Short transactions around the idempotency row. The claim commits before the business
 * transaction starts so a concurrent duplicate can observe "processing"; the success
 * record is updated inside the business transaction so both commit or roll back together.
 */
@Component
public class IdempotencyRecordStore {

    private final RequestIdempotencyMapper mapper;

    public IdempotencyRecordStore(RequestIdempotencyMapper mapper) {
        this.mapper = mapper;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void insertNew(Long ownerUserId, String operation, String key,
                          String requestHash, Long resourceId, LocalDateTime now) {
        // Do not delete expired rows in this transaction: the extra range/gap lock on the
        // unique key deadlocks with concurrent inserts for the same key. IdempotencyRecoveryJob
        // owns expiry cleanup; a duplicate insert here is the expected single-winner signal.
        RequestIdempotencyRecord record = new RequestIdempotencyRecord();
        record.setOwnerUserId(ownerUserId);
        record.setOperation(operation);
        record.setIdempotencyKey(key);
        record.setRequestHash(requestHash);
        record.setResourceId(resourceId);
        record.setStatus(RequestIdempotencyRecord.PROCESSING);
        record.setCreatedAt(now);
        record.setUpdatedAt(now);
        record.setExpiresAt(now.plusHours(24));
        mapper.insert(record);
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public RequestIdempotencyRecord find(Long ownerUserId, String operation, String key) {
        return mapper.findByKey(ownerUserId, operation, key, LocalDateTime.now());
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public void markStaleProcessingFailed(Long recordId, LocalDateTime now) {
        mapper.markStaleProcessingFailed(recordId, now);
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public java.util.List<RequestIdempotencyRecord> findStaleProcessing(LocalDateTime cutoff, int limit) {
        return mapper.findStaleProcessing(cutoff, limit);
    }

    @Transactional(propagation = Propagation.MANDATORY)
    public void markSucceeded(Long recordId, int responseCode, String responseBody, Long resourceId,
                              LocalDateTime now) {
        int updated = mapper.markSucceeded(recordId, responseCode, responseBody, resourceId, now);
        if (updated != 1) {
            throw new IllegalStateException("幂等成功记录无法写入");
        }
    }

    /**
     * Releases only this attempt's {@code processing} claim; a {@code succeeded} row is
     * immutable here because its business transaction may have committed even when the
     * client never received the commit acknowledgement.
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW)
    public boolean deleteProcessing(Long recordId) {
        return mapper.deleteProcessingById(recordId) == 1;
    }

    public static boolean isDuplicate(DuplicateKeyException exception) {
        return exception != null;
    }
}
