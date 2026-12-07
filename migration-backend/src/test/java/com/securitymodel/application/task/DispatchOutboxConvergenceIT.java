package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.SecurityModelApplication;
import com.securitymodel.domain.task.DispatchOutbox;
import com.securitymodel.support.OwnershipE2ESupport;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestConfiguration;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Import;
import org.springframework.dao.DataAccessResourceFailureException;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.sql.Connection;
import java.sql.DriverManager;
import java.sql.Statement;
import java.time.LocalDateTime;
import java.util.UUID;
import java.util.concurrent.atomic.AtomicBoolean;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotEquals;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

/**
 * M1-01: a mandatory publish return must converge Outbox, task and intent in one real MySQL
 * transaction. The test proves four boundaries that a mock cannot:
 * a mid-transaction failure rolls back all three writes, a stale claim token writes nothing,
 * a superseded attempt keeps its newer state, and a successful run leaves dead/failed/abandoned.
 */
@SpringBootTest(classes = SecurityModelApplication.class)
@Import(DispatchOutboxConvergenceIT.FaultConfig.class)
class DispatchOutboxConvergenceIT {

    private static final String JWT_SECRET = "outbox-convergence-secret-0123456789abcdef";
    private static final long TASK_ID = 950L;
    private static final String RUN_ID = "run-950";
    private static final String MESSAGE_ID = "msg-950";
    private static final String CLAIM_TOKEN = "11111111-1111-1111-1111-111111111111";
    private static final String EMPTY_HASH =
            "0000000000000000000000000000000000000000000000000000000000000000";
    private static final AtomicBoolean FAIL_AFTER_OUTBOX = new AtomicBoolean(false);

    static {
        OwnershipE2ESupport.schemaUrl();
        createDispatchTables();
    }

    @Autowired
    private JdbcTemplate jdbc;
    @Autowired
    private ObjectMapper objectMapper;
    @Autowired
    private DispatchOutboxConvergenceService convergenceService;
    @Autowired
    private TaskOutboxService outboxService;

    @DynamicPropertySource
    static void properties(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", OwnershipE2ESupport::schemaUrl);
        registry.add("spring.datasource.username", () -> OwnershipE2ESupport.USERNAME);
        registry.add("spring.datasource.password", () -> OwnershipE2ESupport.PASSWORD);
        registry.add("security-model.auth.jwt-secret", () -> JWT_SECRET);
    }

    @BeforeEach
    void seed() {
        clean();
        jdbc.update("""
                INSERT INTO sys_pre_defense (
                    task_id, task_name, description, status, dataset_id, algorithm_id, custom_params,
                    progress, current_run_id, current_attempt, create_by, create_time, update_time,
                    owner_user_id, data_origin
                ) VALUES (?, 'convergence', 'm1', 'running', 1, 1, '{}', 0, ?, 1,
                    'alice', NOW(3), NOW(3), ?, 'user')
                """, TASK_ID, RUN_ID, OwnershipE2ESupport.ALICE_ID);
        jdbc.update("""
                INSERT INTO sys_task_dispatch_intent
                  (task_id, run_id, attempt, status, schema_version, request_json, request_hash,
                   created_at, updated_at)
                VALUES (?, ?, 1, 'pending', 1, '{}', ?, NOW(3), NOW(3))
                """, TASK_ID, RUN_ID, EMPTY_HASH);
        jdbc.update("""
                INSERT INTO sys_dispatch_outbox
                  (outbox_id, message_id, event_type, task_id, run_id, attempt, intent_id, payload_hash,
                   payload_json, status, publish_attempts, claim_owner, claim_until, claim_token,
                   next_at, created_at, updated_at)
                VALUES (1, ?, 'task.dispatch', ?, ?, 1, 1, ?, '{}', 'publishing', 1,
                    'relay-test', NOW(3) + INTERVAL 5 MINUTE, ?, NOW(3), NOW(3), NOW(3))
                """, MESSAGE_ID, TASK_ID, RUN_ID, EMPTY_HASH, CLAIM_TOKEN);
    }

    @AfterEach
    void cleanup() {
        FAIL_AFTER_OUTBOX.set(false);
        clean();
    }

    @Test
    void unroutableConvergenceMarksDeadAndFailsTaskAndIntentTogether() {
        DispatchOutbox outbox = outbox();

        var result = convergenceService.markDeadAndConverge(outbox,
                "RABBIT_UNROUTABLE: 消息不可路由", "DISPATCH_PUBLISH_FAILED", "Outbox 不可路由");

        assertTrue(result.outboxMarked());
        assertTrue(result.taskFailed());
        assertTrue(result.intentAbandoned());
        assertEquals("dead", outboxStatus());
        assertTaskFailed("DISPATCH_PUBLISH_FAILED");
        assertEquals("abandoned", intentStatus());
    }

    @Test
    void failureInsideTheTransactionRollsBackOutboxTaskAndIntent() {
        FAIL_AFTER_OUTBOX.set(true);
        DispatchOutbox outbox = outbox();

        assertThrows(DataAccessResourceFailureException.class,
                () -> convergenceService.markDeadAndConverge(outbox,
                        "RABBIT_UNROUTABLE: 消息不可路由", "DISPATCH_PUBLISH_FAILED", "Outbox 不可路由"));

        assertEquals("publishing", outboxStatus(), "the dead mark must roll back with the task write");
        assertEquals("running", taskStatus());
        assertEquals("pending", intentStatus());
    }

    @Test
    void lateConfirmationCannotOverwriteTheNextClaim() {
        // Simulate a relay that claimed the row and was killed before confirming: the claim
        // lease expires, the survivor reclaims it, and the old confirmation arrives late.
        jdbc.update("""
                UPDATE sys_dispatch_outbox
                SET claim_until = NOW(3) - INTERVAL 1 SECOND
                WHERE message_id = ?
                """, MESSAGE_ID);
        LocalDateTime now = LocalDateTime.now();
        assertEquals(1, outboxService.reclaimExpired(now));

        LocalDateTime afterReclaim = now.plusSeconds(1);
        var claimed = outboxService.claimBatch(afterReclaim, "relay-survivor", 5, 60);
        assertEquals(1, claimed.size());
        String nextToken = claimed.get(0).getClaimToken();
        assertNotEquals(CLAIM_TOKEN, nextToken);

        DispatchOutbox late = outbox();
        assertFalse(outboxService.markPublished(late, afterReclaim),
                "a stale claim token must not confirm the next claim");
        assertEquals("publishing", outboxStatus());
        assertEquals(nextToken, jdbc.queryForObject(
                "SELECT claim_token FROM sys_dispatch_outbox WHERE message_id = ?",
                String.class, MESSAGE_ID));

        assertTrue(outboxService.markPublished(claimed.get(0), afterReclaim));
        assertEquals("published", outboxStatus());
    }

    @Test
    void staleClaimTokenCannotWriteTaskOrIntent() {
        DispatchOutbox stale = outbox();
        stale.setClaimToken("22222222-2222-2222-2222-222222222222");

        var result = convergenceService.markDeadAndConverge(stale,
                "RABBIT_UNROUTABLE: 消息不可路由", "DISPATCH_PUBLISH_FAILED", "Outbox 不可路由");

        assertFalse(result.outboxMarked());
        assertEquals("publishing", outboxStatus());
        assertEquals("running", taskStatus());
        assertEquals("pending", intentStatus());
    }

    @Test
    void supersededAttemptKeepsNewerTaskAndIntentState() {
        jdbc.update("""
                UPDATE sys_pre_defense
                SET current_run_id = 'run-951', current_attempt = 2, status = 'running'
                WHERE task_id = ?
                """, TASK_ID);
        jdbc.update("""
                INSERT INTO sys_task_dispatch_intent
                  (task_id, run_id, attempt, status, schema_version, request_json, request_hash,
                   created_at, updated_at)
                VALUES (?, 'run-951', 2, 'pending', 1, '{}', ?, NOW(3), NOW(3))
                """, TASK_ID, EMPTY_HASH);

        var result = convergenceService.markDeadAndConverge(outbox(),
                "RABBIT_UNROUTABLE: 消息不可路由", "DISPATCH_PUBLISH_FAILED", "Outbox 不可路由");

        assertTrue(result.outboxMarked(), "the old event itself may become dead");
        assertFalse(result.taskFailed(), "a new attempt owns the task state");
        assertEquals("dead", outboxStatus());
        assertEquals("running", taskStatus());
        assertEquals("pending", intentStatusFor("run-951", 2));
    }

    @Test
    void failureResultCarriesTheConvergenceCodeAndIdentity() throws Exception {
        convergenceService.markDeadAndConverge(outbox(),
                "RABBIT_UNROUTABLE: 消息不可路由", "DISPATCH_PUBLISH_FAILED", "Outbox 不可路由");

        String raw = jdbc.queryForObject(
                "SELECT cleaning_result FROM sys_pre_defense WHERE task_id = ?", String.class, TASK_ID);
        var json = objectMapper.readTree(raw);
        assertEquals("failed", json.path("status").asText());
        assertEquals("DISPATCH_PUBLISH_FAILED", json.path("error_code").asText());
        assertEquals(TASK_ID, json.path("task_id").asLong());
        assertEquals(RUN_ID, json.path("run_id").asText());
        assertEquals(1, json.path("attempt").asInt());
    }

    private DispatchOutbox outbox() {
        DispatchOutbox outbox = new DispatchOutbox();
        outbox.setOutboxId(1L);
        outbox.setMessageId(MESSAGE_ID);
        outbox.setTaskId(TASK_ID);
        outbox.setRunId(RUN_ID);
        outbox.setAttempt(1);
        outbox.setClaimToken(CLAIM_TOKEN);
        return outbox;
    }

    private String outboxStatus() {
        return jdbc.queryForObject(
                "SELECT status FROM sys_dispatch_outbox WHERE message_id = ?", String.class, MESSAGE_ID);
    }

    private String taskStatus() {
        return jdbc.queryForObject(
                "SELECT status FROM sys_pre_defense WHERE task_id = ?", String.class, TASK_ID);
    }

    private void assertTaskFailed(String code) {
        assertEquals("failed", taskStatus());
        String raw = jdbc.queryForObject(
                "SELECT cleaning_result FROM sys_pre_defense WHERE task_id = ?", String.class, TASK_ID);
        try {
            assertEquals(code, objectMapper.readTree(raw).path("error_code").asText());
        } catch (Exception exception) {
            throw new AssertionError("failure result is not valid JSON: " + raw, exception);
        }
    }

    private String intentStatus() {
        return intentStatusFor(RUN_ID, 1);
    }

    private String intentStatusFor(String runId, int attempt) {
        return jdbc.queryForObject("""
                SELECT status FROM sys_task_dispatch_intent
                WHERE task_id = ? AND run_id = ? AND attempt = ?
                """, String.class, TASK_ID, runId, attempt);
    }

    private void clean() {
        jdbc.update("DELETE FROM sys_dispatch_outbox WHERE task_id = ?", TASK_ID);
        jdbc.update("DELETE FROM sys_task_dispatch_intent WHERE task_id = ?", TASK_ID);
        jdbc.update("DELETE FROM sys_pre_defense WHERE task_id = ?", TASK_ID);
    }

    private static void createDispatchTables() {
        try (Connection connection = DriverManager.getConnection(
                OwnershipE2ESupport.schemaUrl(), OwnershipE2ESupport.USERNAME, OwnershipE2ESupport.PASSWORD);
             Statement statement = connection.createStatement()) {
            statement.execute("""
                    CREATE TABLE IF NOT EXISTS sys_task_dispatch_intent (
                      intent_id BIGINT NOT NULL AUTO_INCREMENT,
                      task_id BIGINT NOT NULL,
                      run_id VARCHAR(64) NOT NULL,
                      attempt INT NOT NULL,
                      status VARCHAR(20) NOT NULL,
                      schema_version INT NOT NULL DEFAULT 1,
                      request_json LONGTEXT NOT NULL,
                      request_hash CHAR(64) NOT NULL,
                      runtime_hash CHAR(64) NULL,
                      error_code VARCHAR(64) NULL,
                      created_at DATETIME(3) NOT NULL,
                      updated_at DATETIME(3) NOT NULL,
                      submitted_at DATETIME(3) NULL,
                      PRIMARY KEY (intent_id),
                      UNIQUE KEY uk_dispatch_intent_run (task_id, run_id, attempt)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                    """);
            statement.execute("""
                    CREATE TABLE IF NOT EXISTS sys_dispatch_outbox (
                      outbox_id BIGINT NOT NULL AUTO_INCREMENT,
                      message_id VARCHAR(64) NOT NULL,
                      event_type VARCHAR(32) NOT NULL,
                      task_id BIGINT NOT NULL,
                      run_id VARCHAR(64) NOT NULL,
                      attempt INT NOT NULL,
                      intent_id BIGINT NOT NULL,
                      payload_hash CHAR(64) NOT NULL,
                      payload_json LONGTEXT NOT NULL,
                      status VARCHAR(20) NOT NULL,
                      publish_attempts INT NOT NULL DEFAULT 0,
                      claim_owner VARCHAR(128) NULL,
                      claim_until DATETIME(3) NULL,
                      claim_token CHAR(36) NULL,
                      next_at DATETIME(3) NOT NULL,
                      last_error VARCHAR(255) NULL,
                      created_at DATETIME(3) NOT NULL,
                      updated_at DATETIME(3) NOT NULL,
                      published_at DATETIME(3) NULL,
                      PRIMARY KEY (outbox_id),
                      UNIQUE KEY uk_dispatch_outbox_message (message_id),
                      UNIQUE KEY uk_dispatch_outbox_run (task_id, run_id, attempt, event_type)
                    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
                    """);
        } catch (Exception exception) {
            throw new IllegalStateException("cannot create convergence test tables", exception);
        }
    }

    @TestConfiguration
    static class FaultConfig {
        @Bean
        DispatchOutboxConvergenceService.FaultInjector faultInjector() {
            return outbox -> {
                if (FAIL_AFTER_OUTBOX.get()) {
                    throw new DataAccessResourceFailureException("injected after outbox mark");
                }
            };
        }
    }
}
