package com.securitymodel.infrastructure.persistence.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.securitymodel.domain.task.TaskQuotaReservation;
import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Options;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;
import java.util.List;

@Mapper
public interface TaskQuotaMapper extends BaseMapper<TaskQuotaReservation> {

    @Options(timeout = 1)
    @Insert("""
            INSERT INTO sys_task_quota_capacity (scope_key, reserved_count, updated_at)
            VALUES (#{scopeKey}, 0, NOW())
            ON DUPLICATE KEY UPDATE scope_key = scope_key
            """)
    int ensureCapacity(@Param("scopeKey") String scopeKey);

    @Options(timeout = 1)
    @Select("""
            SELECT reserved_count FROM sys_task_quota_capacity
            WHERE scope_key = #{scopeKey}
            FOR UPDATE
            """)
    Integer lockCapacity(@Param("scopeKey") String scopeKey);

    @Options(timeout = 1)
    @Update("""
            UPDATE sys_task_quota_capacity
            SET reserved_count = reserved_count + 1, updated_at = NOW()
            WHERE scope_key = #{scopeKey} AND (#{max} <= 0 OR reserved_count < #{max})
            """)
    int tryReserve(@Param("scopeKey") String scopeKey, @Param("max") int max);

    @Update("""
            UPDATE sys_task_quota_capacity
            SET reserved_count = IF(reserved_count > 0, reserved_count - 1, 0), updated_at = NOW()
            WHERE scope_key = #{scopeKey}
            """)
    int releaseCapacity(@Param("scopeKey") String scopeKey);

    @Options(timeout = 1)
    @Insert("""
            INSERT IGNORE INTO sys_task_quota_reservation
              (task_id, run_id, attempt, owner_user_id, status, created_at)
            VALUES
              (#{taskId}, #{runId}, #{attempt}, #{ownerUserId}, 'reserved', #{now})
            """)
    int insertReservation(@Param("taskId") Long taskId,
                          @Param("runId") String runId,
                          @Param("attempt") Integer attempt,
                          @Param("ownerUserId") Long ownerUserId,
                          @Param("now") LocalDateTime now);

    @Select("""
            SELECT * FROM sys_task_quota_reservation
            WHERE task_id = #{taskId} AND run_id = #{runId} AND attempt = #{attempt}
            """)
    TaskQuotaReservation findByRun(@Param("taskId") Long taskId,
                                   @Param("runId") String runId,
                                   @Param("attempt") Integer attempt);

    @Update("""
            UPDATE sys_task_quota_reservation
            SET status = 'released', release_reason = #{reason}, released_at = #{now}
            WHERE reservation_id = #{reservationId} AND status = 'reserved'
            """)
    int markReleased(@Param("reservationId") Long reservationId,
                     @Param("reason") String reason,
                     @Param("now") LocalDateTime now);

    @Select("""
            SELECT r.* FROM sys_task_quota_reservation r
            JOIN sys_pre_defense t ON t.task_id = r.task_id
            WHERE r.status = 'reserved'
              AND (
                  t.status IN ('success', 'failed', 'canceled')
                  OR t.current_run_id IS NULL
                  OR t.current_run_id <> r.run_id
              )
            ORDER BY r.reservation_id ASC
            LIMIT #{limit}
            """)
    List<TaskQuotaReservation> findReleasable(@Param("limit") int limit);

    @Select("""
            SELECT * FROM sys_task_quota_reservation
            WHERE status = 'reserved'
            ORDER BY reservation_id ASC
            LIMIT #{limit}
            """)
    List<TaskQuotaReservation> findReserved(@Param("limit") int limit);
}
