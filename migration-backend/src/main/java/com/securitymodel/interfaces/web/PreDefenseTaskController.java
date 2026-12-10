package com.securitymodel.interfaces.web;

import com.securitymodel.application.task.BusinessTransactionStartException;
import com.securitymodel.application.task.PreDefenseTaskCommand;
import com.securitymodel.application.task.PreDefenseTaskCommandService;
import com.securitymodel.application.task.IdempotencyResult;
import com.securitymodel.application.task.RequestIdempotencyService;
import com.securitymodel.application.task.TransientDatabaseFailure;
import com.securitymodel.domain.task.PreDefenseTask;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.web.bind.annotation.*;

import java.util.Collection;
import java.util.Map;
import java.util.function.Supplier;

@RestController
@RequestMapping("/api/pre-defense")
public class PreDefenseTaskController {

    private static final Logger log = LoggerFactory.getLogger(PreDefenseTaskController.class);

    private final PreDefenseTaskCommandService taskCommandService;
    private final RequestIdempotencyService idempotencyService;
    private final ObjectMapper objectMapper;

    public PreDefenseTaskController(PreDefenseTaskCommandService taskCommandService,
                                    RequestIdempotencyService idempotencyService,
                                    ObjectMapper objectMapper) {
        this.taskCommandService = taskCommandService;
        this.idempotencyService = idempotencyService;
        this.objectMapper = objectMapper;
    }

    @GetMapping("/{taskId}")
    public PreDefenseTask detail(@PathVariable Long taskId) {
        return taskCommandService.findRequired(taskId);
    }

    @PostMapping("/parameter-preview")
    public JsonNode previewParameters(@RequestBody PreDefenseTaskCommand command) {
        var parameters = taskCommandService.plan(command).finalParameters().deepCopy();
        parameters.remove("data_path");
        return parameters;
    }

    @PostMapping
    public ResponseEntity<JsonNode> create(
            @RequestHeader(value = "Idempotency-Key", required = false) String idempotencyKey,
            @RequestBody PreDefenseTaskCommand command) {
        IdempotencyResult result = idempotencyService.execute("task.create", idempotencyKey, command, null,
                () -> new IdempotencyResult(201, objectMapper.valueToTree(taskCommandService.create(command))));
        return ResponseEntity.status(result.status()).body(result.body());
    }

    @PutMapping
    public PreDefenseTask update(@RequestBody PreDefenseTaskCommand command) {
        return taskCommandService.update(requiredCommandId(command), command);
    }

    @PutMapping("/{taskId}")
    public PreDefenseTask updateByPath(
            @PathVariable Long taskId,
            @RequestBody PreDefenseTaskCommand command) {
        return taskCommandService.update(taskId, command);
    }

    @DeleteMapping
    public ResponseEntity<Void> delete(@RequestBody Collection<Long> taskIds) {
        taskCommandService.delete(taskIds);
        return ResponseEntity.noContent().build();
    }

    @PostMapping("/start/{taskId}")
    public ResponseEntity<JsonNode> start(
            @PathVariable Long taskId,
            @RequestHeader(value = "Idempotency-Key", required = false) String idempotencyKey) {
        return executeTransientAware(taskId, () -> idempotencyService.execute("task.start", idempotencyKey,
                Map.of("taskId", taskId), taskId,
                () -> new IdempotencyResult(200, objectMapper.valueToTree(taskCommandService.start(taskId)))));
    }

    @PostMapping("/retry/{taskId}")
    public ResponseEntity<JsonNode> retry(
            @PathVariable Long taskId,
            @RequestHeader(value = "Idempotency-Key", required = false) String idempotencyKey) {
        return executeTransientAware(taskId, () -> idempotencyService.execute("task.retry", idempotencyKey,
                Map.of("taskId", taskId), taskId,
                () -> new IdempotencyResult(200, objectMapper.valueToTree(taskCommandService.retry(taskId)))));
    }

    /**
     * A deadlock has already rolled back the business transaction, and a transaction that
     * cannot even obtain a connection never started. Both are transient server-capacity
     * failures, so classify them after the transaction boundary and return the retryable
     * 503 contract instead of the generic 500. Other database errors still fall through.
     */
    private ResponseEntity<JsonNode> executeTransientAware(Long taskId,
                                                           Supplier<IdempotencyResult> action) {
        try {
            IdempotencyResult result = action.get();
            return ResponseEntity.status(result.status()).body(result.body());
        } catch (RuntimeException exception) {
            if (exception instanceof BusinessTransactionStartException) {
                log.warn("task command transient failure taskId={} stage=business-transaction-start",
                        taskId, exception);
                return busyResponse();
            }
            if (TransientDatabaseFailure.isServiceUnavailable(exception)) {
                log.warn("task command transient failure taskId={} stage=before-business-transaction",
                        taskId, exception);
                return busyResponse();
            }
            throw exception;
        }
    }

    private ResponseEntity<JsonNode> busyResponse() {
        return ResponseEntity.status(HttpStatus.SERVICE_UNAVAILABLE).body(
                objectMapper.valueToTree(Map.of(
                        "code", "TASK_QUOTA_BUSY",
                        "message", "服务繁忙，请稍后重试")));
    }

    @PostMapping("/cancel/{taskId}")
    public Map<String, Object> cancel(@PathVariable Long taskId) {
        return taskCommandService.cancel(taskId);
    }

    private Long requiredCommandId(PreDefenseTaskCommand command) {
        if (command == null || command.getTaskId() == null) {
            throw new com.securitymodel.application.task.TaskCommandException("任务ID不能为空");
        }
        return command.getTaskId();
    }
}
