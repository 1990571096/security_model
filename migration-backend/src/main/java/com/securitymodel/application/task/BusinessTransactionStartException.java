package com.securitymodel.application.task;

/**
 * Marks a task command that failed while opening its business transaction, before the
 * action supplier ran. The cause carries the original connection-pool or transaction
 * failure; the web layer maps this marker to the retryable 503 contract.
 */
public class BusinessTransactionStartException extends RuntimeException {

    public BusinessTransactionStartException(Throwable cause) {
        super(cause.getMessage(), cause);
    }
}
