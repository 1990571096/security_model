package com.securitymodel.application.task;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.securitymodel.domain.task.PreDefenseTask;

final class AttemptTerminalState {
    static final String SNAPSHOT_FIELD = "terminalAttempts";

    private AttemptTerminalState() {
    }

    static boolean matches(PreDefenseTask task, String runId, Integer attempt) {
        return task != null && runId.equals(task.getCurrentRunId())
                && attempt.equals(task.getCurrentAttempt());
    }

    static String resolve(PreDefenseTask task, String runId, Integer attempt, ObjectMapper mapper) {
        if (matches(task, runId, attempt)) {
            return terminal(task.getStatus());
        }
        if (task == null || task.getExecutionSnapshot() == null || task.getExecutionSnapshot().isBlank()) {
            return null;
        }
        try {
            JsonNode archived = mapper.readTree(task.getExecutionSnapshot())
                    .path(SNAPSHOT_FIELD).path(attempt.toString());
            return runId.equals(archived.path("runId").asText())
                    ? terminal(archived.path("status").asText()) : null;
        } catch (JsonProcessingException exception) {
            return null;
        }
    }

    private static String terminal(String status) {
        return "success".equals(status) || "failed".equals(status) || "canceled".equals(status)
                ? status : null;
    }
}
