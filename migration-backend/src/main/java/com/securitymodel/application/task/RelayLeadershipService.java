package com.securitymodel.application.task;

import com.securitymodel.domain.task.RelayLease;
import com.securitymodel.infrastructure.persistence.mapper.RelayLeaseMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Propagation;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDateTime;

/**
 * MySQL-backed single-writer lease for the logical Relay.
 *
 * <p>Both API instances are Relay candidates. Only the holder may claim Outbox rows. The
 * generation increments on every takeover, so a paused old leader cannot renew or publish
 * under a new leader's generation.</p>
 */
@Service
public class RelayLeadershipService {

    private static final Logger log = LoggerFactory.getLogger(RelayLeadershipService.class);

    private final RelayLeaseMapper mapper;
    private final int ttlSeconds;

    public RelayLeadershipService(
            RelayLeaseMapper mapper,
            @Value("${security-model.dispatch.relay.lease-seconds:15}") int ttlSeconds) {
        this.mapper = mapper;
        this.ttlSeconds = Math.max(3, ttlSeconds);
    }

    /**
     * Acquires or renews leadership. Returns null when another live candidate owns the lease.
     * Expired leadership is taken over with a new generation.
     */
    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public RelayLease tryAcquireOrRenew(String candidateId) {
        mapper.ensureRow();
        RelayLease current = mapper.lockRow();
        LocalDateTime now = LocalDateTime.now();
        if (current == null) {
            return null;
        }
        if (current.getHolderId() == null
                || current.getLeaseUntil() == null
                || !current.getLeaseUntil().isAfter(now)) {
            long generation = current.getGeneration() == null ? 1 : current.getGeneration() + 1;
            mapper.takeOver(candidateId, generation, now.plusSeconds(ttlSeconds));
            RelayLease acquired = new RelayLease();
            acquired.setLeaseId(1);
            acquired.setHolderId(candidateId);
            acquired.setGeneration(generation);
            acquired.setLeaseUntil(now.plusSeconds(ttlSeconds));
            log.info("Relay 领导权获取: candidate={}, generation={}, ttlSeconds={}",
                    candidateId, generation, ttlSeconds);
            return acquired;
        }
        if (current.getHolderId().equals(candidateId)) {
            LocalDateTime renewedUntil = now.plusSeconds(ttlSeconds);
            if (mapper.renew(candidateId, current.getGeneration(), renewedUntil) == 1) {
                current.setLeaseUntil(renewedUntil);
                return current;
            }
        }
        return null;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public boolean renew(String candidateId, long generation) {
        return mapper.renew(candidateId, generation,
                LocalDateTime.now().plusSeconds(ttlSeconds)) == 1;
    }

    @Transactional(propagation = Propagation.REQUIRES_NEW, rollbackFor = Exception.class)
    public void release(String candidateId, long generation) {
        mapper.release(candidateId, generation);
    }

    public int ttlSeconds() {
        return ttlSeconds;
    }
}
