package com.securitymodel.application.task;

import org.junit.jupiter.api.Test;
import org.springframework.dao.DeadlockLoserDataAccessException;
import org.springframework.dao.QueryTimeoutException;
import org.springframework.jdbc.BadSqlGrammarException;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.transaction.TransactionSystemException;

import java.sql.SQLException;
import java.sql.SQLTransientConnectionException;

import static org.assertj.core.api.Assertions.assertThat;

class TransientDatabaseFailureTest {

    @Test
    void classifiesInnoDbDeadlockAsServiceUnavailable() {
        DeadlockLoserDataAccessException exception = new DeadlockLoserDataAccessException(
                "deadlock", new SQLException("Deadlock found", "40001", 1213));

        assertThat(TransientDatabaseFailure.isDeadlock(exception)).isTrue();
        assertThat(TransientDatabaseFailure.isServiceUnavailable(exception)).isTrue();
    }

    @Test
    void classifiesLockWaitAsBusyButNotServiceUnavailable() {
        QueryTimeoutException exception = new QueryTimeoutException(
                "lock wait", new SQLException("Lock wait timeout exceeded", "41000", 1205));

        assertThat(TransientDatabaseFailure.isLockWait(exception)).isTrue();
        assertThat(TransientDatabaseFailure.isBusy(exception)).isTrue();
        assertThat(TransientDatabaseFailure.isServiceUnavailable(exception)).isFalse();
    }

    @Test
    void classifiesTransactionStartPoolExhaustionAsServiceUnavailable() {
        CannotCreateTransactionException exception = new CannotCreateTransactionException(
                "Could not open JDBC Connection for transaction",
                new SQLTransientConnectionException("Connection is not available"));

        assertThat(TransientDatabaseFailure.isConnectionUnavailable(exception)).isTrue();
        assertThat(TransientDatabaseFailure.isServiceUnavailable(exception)).isTrue();
    }

    @Test
    void classifiesNestedConnectionAcquisitionFailure() {
        CannotGetJdbcConnectionException exception = new CannotGetJdbcConnectionException(
                "Failed to obtain JDBC Connection",
                new SQLTransientConnectionException("Connection is not available"));

        assertThat(TransientDatabaseFailure.isConnectionUnavailable(exception)).isTrue();
        assertThat(TransientDatabaseFailure.isServiceUnavailable(exception)).isTrue();
    }

    @Test
    void classifiesUnknownCommitOutcomeAsServiceUnavailable() {
        TransactionSystemException exception = new TransactionSystemException(
                "JDBC rollback failed", new SQLException("Connection is closed"));

        assertThat(TransientDatabaseFailure.isConnectionUnavailable(exception)).isTrue();
        assertThat(TransientDatabaseFailure.isServiceUnavailable(exception)).isTrue();
    }

    @Test
    void doesNotTurnSchemaErrorsIntoBusy() {
        BadSqlGrammarException exception = new BadSqlGrammarException(
                "query", "select broken", new SQLException("Unknown column", "42000", 1054));

        assertThat(TransientDatabaseFailure.isDeadlock(exception)).isFalse();
        assertThat(TransientDatabaseFailure.isLockWait(exception)).isFalse();
        assertThat(TransientDatabaseFailure.isConnectionUnavailable(exception)).isFalse();
        assertThat(TransientDatabaseFailure.isServiceUnavailable(exception)).isFalse();
    }
}
