package com.securitymodel.application.task;

import com.fasterxml.jackson.databind.ObjectMapper;

import java.time.LocalDateTime;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * One canonical {@code cleaning_result} payload for a dispatch failure. The Outbox
 * convergence transaction and the Worker's retry-exhausted path must persist byte-identical
 * failure evidence, otherwise a reader cannot tell which path decided the task state.
 */
final class TaskFailureResults {

    private TaskFailureResults() {
    }

    static String build(ObjectMapper objectMapper, Long taskId, String runId, Integer attempt,
                        String errorCode, String reason) {
        Map<String, Object> result = new LinkedHashMap<>();
        result.put("executor", "security-model-platform");
        result.put("stage", "dispatch");
        result.put("status", "failed");
        result.put("task_id", taskId);
        result.put("run_id", runId);
        result.put("attempt", attempt);
        result.put("error_code", errorCode);
        result.put("failure_reason", TaskFailureMessages.forCode(errorCode));
        result.put("finished_at", LocalDateTime.now().toString());
        result.put("artifacts", Map.of());
        try {
            return objectMapper.writeValueAsString(result);
        } catch (Exception exception) {
            return "{\"status\":\"failed\",\"error_code\":\"" + errorCode + "\"}";
        }
    }
}
