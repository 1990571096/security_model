package com.securitymodel.application.task;

import com.securitymodel.SecurityModelApplication;
import com.securitymodel.domain.task.RelayLease;
import com.securitymodel.infrastructure.persistence.mapper.RelayLeaseMapper;
import com.securitymodel.support.OwnershipE2ESupport;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.Statement;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * M2-04: the Relay lease is the single-writer fence. A killed holder is replaced after the
 * lease expires with a new generation; the old holder can neither renew nor release, so a
 * delayed write from it cannot affect the survivor.
 */
@SpringBootTest(classes = SecurityModelApplication.class)
class RelayLeadershipIT {

    private static final String JWT_SECRET = "relay-leadership-secret-0123456789abcdef";

    static {
        OwnershipE2ESupport.schemaUrl();
        createLeaseTable();
    }

    @Autowired
    private RelayLeadershipService leadership;
    @Autowired
    private RelayLeaseMapper mapper;
    @Autowired
    private JdbcTemplate jdbc;

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", OwnershipE2ESupport::schemaUrl);
        registry.add("spring.datasource.username", () -> OwnershipE2ESupport.USERNAME);
        registry.add("spring.datasource.password", () -> OwnershipE2ESupport.PASSWORD);
        registry.add("security-model.auth.jwt-secret", () -> JWT_SECRET);
    }

    @BeforeEach
    void resetLease() {
        jdbc.update("DELETE FROM sys_dispatch_relay_lease WHERE lease_id = 1");
        jdbc.update("""
                INSERT INTO sys_dispatch_relay_lease (lease_id, holder_id, generation, lease_until)
                VALUES (1, NULL, 0, NULL)
                """);
    }

    @Test
    void killedHolderIsReplacedAndItsDelayedWritesAreFenced() {
        RelayLease first = leadership.tryAcquireOrRenew("relay-a");
        assertNotNull(first);
        assertEquals(1, first.getGeneration());
        assertNull(leadership.tryAcquireOrRenew("relay-b"), "a live holder keeps the lease");
        assertTrue(leadership.renew("relay-a", first.getGeneration()));

        // Kill relay-a: no release, the row expires on its own.
        jdbc.update("""
                UPDATE sys_dispatch_relay_lease
                SET lease_until = NOW(3) - INTERVAL 1 SECOND
                WHERE lease_id = 1
                """);

        RelayLease second = leadership.tryAcquireOrRenew("relay-b");
        assertNotNull(second);
        assertEquals(2, second.getGeneration());
        assertEquals("relay-b", mapper.readRow().getHolderId());

        assertFalse(leadership.renew("relay-a", first.getGeneration()),
                "an old generation must not renew the survivor's lease");
        leadership.release("relay-a", first.getGeneration());
        assertEquals("relay-b", mapper.readRow().getHolderId(),
                "an old generation must not release the survivor's lease");
        assertEquals(2, mapper.readRow().getGeneration());
        assertTrue(leadership.renew("relay-b", second.getGeneration()));
    }

    private static void createLeaseTable() {
        try (Connection connection = DriverManager.getConnection(
                OwnershipE2ESupport.schemaUrl(), OwnershipE2ESupport.USERNAME, OwnershipE2ESupport.PASSWORD);
             Statement statement = connection.createStatement()) {
            statement.execute("""
                    CREATE TABLE IF NOT EXISTS sys_dispatch_relay_lease (
                      lease_id TINYINT NOT NULL,
                      holder_id VARCHAR(128) DEFAULT NULL,
                      generation BIGINT NOT NULL DEFAULT 0,
                      lease_until DATETIME(3) DEFAULT NULL,
                      updated_at DATETIME(3) NOT NULL DEFAULT CURRENT_TIMESTAMP(3)
                        ON UPDATE CURRENT_TIMESTAMP(3),
                      PRIMARY KEY (lease_id)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                    """);
        } catch (Exception exception) {
            throw new IllegalStateException("cannot create relay lease test table", exception);
        }
    }
}
