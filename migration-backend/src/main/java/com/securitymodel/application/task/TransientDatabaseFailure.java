package com.securitymodel.application.task;

import org.springframework.dao.CannotAcquireLockException;
import org.springframework.dao.DeadlockLoserDataAccessException;
import org.springframework.dao.PessimisticLockingFailureException;
import org.springframework.dao.QueryTimeoutException;
import org.springframework.jdbc.CannotGetJdbcConnectionException;
import org.springframework.transaction.CannotCreateTransactionException;
import org.springframework.transaction.TransactionSystemException;

import java.sql.SQLException;
import java.sql.SQLTimeoutException;
import java.sql.SQLTransactionRollbackException;
import java.sql.SQLTransientConnectionException;

/**
 * Classifies database failures that are safe for the client to retry.
 *
 * <p>Only the exact transient families are included. The web layer must not turn every
 * database error into {@code TASK_QUOTA_BUSY}; a schema bug or a bad statement is still a
 * server error. Deadlocks and transaction-start failures happen outside the business
 * transaction's normal rollback path, so callers classify the original exception after the
 * transaction has ended instead of retrying inside a transaction MySQL already rolled back.</p>
 */
public final class TransientDatabaseFailure {

    private TransientDatabaseFailure() {
    }

    public static boolean isDeadlock(Throwable throwable) {
        for (Throwable current = throwable; current != null; current = current.getCause()) {
            if (current instanceof DeadlockLoserDataAccessException
                    || current instanceof SQLTransactionRollbackException) {
                return true;
            }
            if (current instanceof SQLException sqlException) {
                if (sqlException.getErrorCode() == 1213
                        || "40001".equals(sqlException.getSQLState())) {
                    return true;
                }
            }
        }
        return false;
    }

    public static boolean isLockWait(Throwable throwable) {
        for (Throwable current = throwable; current != null; current = current.getCause()) {
            if (current instanceof CannotAcquireLockException
                    || current instanceof PessimisticLockingFailureException
                    || current instanceof SQLTimeoutException) {
                return true;
            }
            if (current instanceof SQLException sqlException) {
                int code = sqlException.getErrorCode();
                String state = sqlException.getSQLState();
                // 1205: lock wait timeout, 1317/70100: statement cancelled by query timeout,
                // 3024: max execution time exceeded, 41000: MySQL lock wait timeout SQLSTATE.
                if (code == 1205 || code == 1317 || code == 3024
                        || "41000".equals(state) || "70100".equals(state)) {
                    return true;
                }
            }
        }
        return false;
    }

    public static boolean isConnectionUnavailable(Throwable throwable) {
        for (Throwable current = throwable; current != null; current = current.getCause()) {
            if (current instanceof CannotCreateTransactionException
                    || current instanceof CannotGetJdbcConnectionException
                    || current instanceof SQLTransientConnectionException) {
                return true;
            }
            // A lost COMMIT acknowledgement can surface as a failed rollback: the connection
            // died after the server may already have committed. The outcome is unknown, so the
            // client must retry with the same idempotency key instead of receiving a 500.
            if (current instanceof TransactionSystemException
                    && current.getMessage() != null
                    && current.getMessage().contains("JDBC rollback failed")) {
                return true;
            }
            if (current instanceof SQLException sqlException) {
                String state = sqlException.getSQLState();
                // SQLSTATE class 08 is connection exception; 08001/08004/08006 are the
                // transient handshake and connection-failure variants. Hikari's closed
                // proxy connection reports no SQLSTATE, only "Connection is closed".
                if (state != null && state.startsWith("08")) {
                    return true;
                }
                if ("Connection is closed".equals(sqlException.getMessage())) {
                    return true;
                }
            }
        }
        return false;
    }

    public static boolean isBusy(Throwable throwable) {
        return isDeadlock(throwable) || isLockWait(throwable) || isConnectionUnavailable(throwable);
    }

    /** A deadlock or an unavailable connection is a server-capacity condition, not a client error. */
    public static boolean isServiceUnavailable(Throwable throwable) {
        return isDeadlock(throwable) || isConnectionUnavailable(throwable);
    }

    static boolean isQueryTimeout(Throwable throwable) {
        for (Throwable current = throwable; current != null; current = current.getCause()) {
            if (current instanceof QueryTimeoutException || current instanceof SQLTimeoutException) {
                return true;
            }
        }
        return false;
    }
}
