package com.securitymodel.domain.task;

import lombok.Data;

import java.time.LocalDateTime;

@Data
public class RelayLease {
    private Integer leaseId;
    private String holderId;
    private Long generation;
    private LocalDateTime leaseUntil;
}
