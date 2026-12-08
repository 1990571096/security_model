package com.securitymodel.interfaces.web;

import java.time.OffsetDateTime;
import java.util.Map;

import jakarta.servlet.http.HttpServletRequest;

import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import com.securitymodel.application.audit.AdminRequiredException;
import com.securitymodel.application.task.TaskCommandException;
import com.securitymodel.application.resource.ResourceConflictException;
import com.securitymodel.application.resource.ResourceNotFoundException;
import org.springframework.security.access.AccessDeniedException;
import org.springframework.web.bind.MethodArgumentNotValidException;
import org.springframework.web.bind.annotation.ExceptionHandler;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

@RestControllerAdvice
public class ApiExceptionHandler {

    private static final Logger log = LoggerFactory.getLogger(ApiExceptionHandler.class);

    @ExceptionHandler(com.securitymodel.application.export.CleanSubsetExportService.ExportFileUnavailableException.class)
    public ResponseEntity<Map<String, Object>> exportFileUnavailable(RuntimeException exception) {
        return ResponseEntity.status(HttpStatus.GONE).body(Map.of(
                "code", "EXPORT_FILE_UNAVAILABLE", "message", exception.getMessage()));
    }

    @ExceptionHandler(ResourceNotFoundException.class)
    public ResponseEntity<Map<String, Object>> handleNotFound(ResourceNotFoundException exception) {
        return ResponseEntity.status(HttpStatus.NOT_FOUND).body(Map.of("code", "RESOURCE_NOT_FOUND",
                "message", exception.getMessage()));
    }

    @ExceptionHandler(com.securitymodel.application.task.IdempotencyConflictException.class)
    public ResponseEntity<Map<String, Object>> handleIdempotencyConflict(
            com.securitymodel.application.task.IdempotencyConflictException exception) {
        return ResponseEntity.status(HttpStatus.CONFLICT).body(Map.of(
                "code", exception.getCode(),
                "message", exception.getMessage()));
    }

    @ExceptionHandler(ResourceConflictException.class)
    public ResponseEntity<Map<String, Object>> handleConflict(ResourceConflictException exception) {
        return ResponseEntity.status(HttpStatus.CONFLICT).body(Map.of("code", "RESOURCE_CONFLICT",
                "message", exception.getMessage()));
    }

    @ExceptionHandler(com.securitymodel.application.assistant.AssistantException.class)
    public ResponseEntity<Map<String, Object>> handleAssistant(
            com.securitymodel.application.assistant.AssistantException exception,
            HttpServletRequest request) {
        return ResponseEntity.status(exception.getStatus()).body(Map.of(
                "code", exception.getCode(),
                "message", exception.getMessage() == null ? "助手请求失败" : exception.getMessage(),
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }

    @ExceptionHandler(MethodArgumentNotValidException.class)
    public ResponseEntity<Map<String, Object>> handleValidation(MethodArgumentNotValidException exception) {
        var error = exception.getBindingResult().getFieldError();
        return ResponseEntity.badRequest().body(Map.of("code", "VALIDATION_FAILED",
                "message", error == null ? "请求字段无效" : error.getField() + ": " + error.getDefaultMessage()));
    }

    @ExceptionHandler(AdminRequiredException.class)
    public ResponseEntity<Map<String, Object>> handleAdminRequired(
            AdminRequiredException exception,
            HttpServletRequest request) {
        return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of(
                "code", "ADMIN_REQUIRED",
                "message", exception.getMessage(),
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }

    @ExceptionHandler(AccessDeniedException.class)
    public ResponseEntity<Map<String, Object>> handleAccessDenied(
            AccessDeniedException exception,
            HttpServletRequest request) {
        return ResponseEntity.status(HttpStatus.FORBIDDEN).body(Map.of(
                "code", "ACCESS_DENIED",
                "message", exception.getMessage(),
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }

    @ExceptionHandler(TaskCommandException.class)
    public ResponseEntity<Map<String, Object>> handleTaskCommand(
            TaskCommandException exception,
            HttpServletRequest request) {
        String code = exception.getCode() == null ? "TASK_COMMAND_INVALID" : exception.getCode();
        HttpStatus status = "TASK_QUOTA_BUSY".equals(code)
                ? HttpStatus.TOO_MANY_REQUESTS
                : HttpStatus.BAD_REQUEST;
        return ResponseEntity.status(status).body(Map.of(
                "code", code,
                "message", exception.getMessage(),
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }

    /**
     * A saturated pool or an uncaught lock timeout is a transient capacity condition, not a
     * client error. Return a stable busy code so callers can back off instead of surfacing 500.
     */
    @ExceptionHandler({
            org.springframework.dao.CannotAcquireLockException.class,
            org.springframework.dao.QueryTimeoutException.class,
            org.springframework.jdbc.CannotGetJdbcConnectionException.class
    })
    public ResponseEntity<Map<String, Object>> handleTransientDatabase(
            RuntimeException exception,
            HttpServletRequest request) {
        log.warn("Transient database capacity failure: {} {}: {}",
                request.getMethod(), request.getRequestURI(), exception.toString());
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).body(Map.of(
                "code", "TASK_QUOTA_BUSY",
                "message", "服务繁忙，请稍后重试",
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }

    @ExceptionHandler(IllegalArgumentException.class)
    public ResponseEntity<Map<String, Object>> handleBadRequest(
            IllegalArgumentException exception,
            HttpServletRequest request) {
        return ResponseEntity.status(HttpStatus.BAD_REQUEST).body(Map.of(
                "code", "REQUEST_INVALID",
                "message", exception.getMessage() == null ? "请求参数无效" : exception.getMessage(),
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }

    @ExceptionHandler(Exception.class)
    public ResponseEntity<Map<String, Object>> handle(Exception exception, HttpServletRequest request) {
        log.error("Unhandled API error: {} {}", request.getMethod(), request.getRequestURI(), exception);
        return ResponseEntity.status(HttpStatus.INTERNAL_SERVER_ERROR).body(Map.of(
                "code", "INTERNAL_ERROR",
                "message", "服务处理失败",
                "path", request.getRequestURI(),
                "timestamp", OffsetDateTime.now().toString()
        ));
    }
}
