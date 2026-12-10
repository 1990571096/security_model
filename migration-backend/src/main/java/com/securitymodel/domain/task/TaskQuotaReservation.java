package com.securitymodel.domain.task;

import com.baomidou.mybatisplus.annotation.TableId;
import com.baomidou.mybatisplus.annotation.TableName;
import lombok.Data;

import java.time.LocalDateTime;

@Data
@TableName("sys_task_quota_reservation")
public class TaskQuotaReservation {

    @TableId("reservation_id")
    private Long reservationId;
    private Long taskId;
    private String runId;
    private Integer attempt;
    private Long ownerUserId;
    private String status;
    private String releaseReason;
    private LocalDateTime createdAt;
    private LocalDateTime releasedAt;
}
