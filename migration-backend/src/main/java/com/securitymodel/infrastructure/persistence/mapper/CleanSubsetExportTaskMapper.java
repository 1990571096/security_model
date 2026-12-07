package com.securitymodel.infrastructure.persistence.mapper;

import com.baomidou.mybatisplus.core.mapper.BaseMapper;
import com.securitymodel.domain.export.CleanSubsetExportTask;
import org.apache.ibatis.annotations.*;

import java.time.LocalDateTime;
import java.util.List;

@Mapper
public interface CleanSubsetExportTaskMapper extends BaseMapper<CleanSubsetExportTask> {

    @Insert("""
            INSERT INTO sys_pre_defense_export
              (task_id, isolation_ratio, status, progress, owner_instance_id, lease_until,
               create_by, update_by, create_time, update_time)
            VALUES
              (#{taskId}, #{isolationRatio}, 'pending', 0, #{ownerInstanceId}, #{leaseUntil},
               #{operator}, #{operator}, NOW(), NOW())
            ON DUPLICATE KEY UPDATE export_id = LAST_INSERT_ID(export_id)
            """)
    int insertIfAbsent(@Param("taskId") Long taskId,
                       @Param("isolationRatio") Integer isolationRatio,
                       @Param("operator") String operator,
                       @Param("ownerInstanceId") String ownerInstanceId,
                       @Param("leaseUntil") LocalDateTime leaseUntil);

    @Select("""
            SELECT * FROM sys_pre_defense_export
            WHERE task_id = #{taskId} AND isolation_ratio = #{ratio}
            LIMIT 1
            FOR UPDATE
            """)
    CleanSubsetExportTask findByTaskAndRatio(@Param("taskId") Long taskId,
                                             @Param("ratio") Integer ratio);

    @Select("""
            SELECT * FROM sys_pre_defense_export
            WHERE status IN ('pending', 'running')
            ORDER BY export_id
            """)
    List<CleanSubsetExportTask> findOpen();

    @Select("""
            SELECT * FROM sys_pre_defense_export
            WHERE task_id = #{taskId}
            ORDER BY export_id DESC
            """)
    List<CleanSubsetExportTask> findByTaskId(@Param("taskId") Long taskId);

    @Update("""
            UPDATE sys_pre_defense_export
            SET owner_instance_id = #{instanceId}, claim_token = NULL,
                lease_until = #{leaseUntil}, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'pending'
            """)
    int assignPendingOwner(@Param("exportId") Long exportId,
                           @Param("instanceId") String instanceId,
                           @Param("leaseUntil") LocalDateTime leaseUntil);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'running', progress = 1, start_time = #{startTime},
                end_time = NULL, file_path = NULL, metadata_path = NULL,
                error_code = NULL, failure_reason = NULL, zip_sha256 = NULL,
                owner_instance_id = #{ownerInstanceId}, claim_token = #{claimToken},
                lease_until = #{leaseUntil}, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'pending'
              AND (owner_instance_id IS NULL OR owner_instance_id = #{ownerInstanceId})
              AND (lease_until IS NULL OR lease_until > #{startTime})
            """)
    int claimForExecution(@Param("exportId") Long exportId,
                          @Param("ownerInstanceId") String ownerInstanceId,
                          @Param("claimToken") String claimToken,
                          @Param("leaseUntil") LocalDateTime leaseUntil,
                          @Param("startTime") LocalDateTime startTime);

    @Update("""
            UPDATE sys_pre_defense_export
            SET progress = #{progress},
                lease_until = GREATEST(COALESCE(lease_until, #{leaseUntil}), #{leaseUntil}),
                update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'running'
              AND claim_token = #{claimToken}
            """)
    int updateProgress(@Param("exportId") Long exportId,
                       @Param("claimToken") String claimToken,
                       @Param("progress") Integer progress,
                       @Param("leaseUntil") LocalDateTime leaseUntil);

    @Update("""
            UPDATE sys_pre_defense_export
            SET lease_until = GREATEST(COALESCE(lease_until, #{leaseUntil}), #{leaseUntil}),
                update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'running'
              AND claim_token = #{claimToken}
            """)
    int renewLease(@Param("exportId") Long exportId,
                   @Param("claimToken") String claimToken,
                   @Param("leaseUntil") LocalDateTime leaseUntil);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'success', progress = 100, file_path = #{filePath},
                metadata_path = #{metadataPath}, zip_sha256 = #{zipSha256},
                end_time = #{endTime}, lease_until = NULL, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'running'
              AND claim_token = #{claimToken}
            """)
    int markSuccess(@Param("exportId") Long exportId,
                    @Param("claimToken") String claimToken,
                    @Param("filePath") String filePath,
                    @Param("metadataPath") String metadataPath,
                    @Param("zipSha256") String zipSha256,
                    @Param("endTime") LocalDateTime endTime);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'failed', progress = 0, error_code = #{errorCode},
                failure_reason = #{reason}, end_time = #{endTime},
                lease_until = NULL, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'running'
              AND claim_token = #{claimToken}
            """)
    int markFailed(@Param("exportId") Long exportId,
                   @Param("claimToken") String claimToken,
                   @Param("errorCode") String errorCode,
                   @Param("reason") String reason,
                   @Param("endTime") LocalDateTime endTime);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'pending', progress = 0, start_time = NULL, end_time = NULL,
                file_path = NULL, metadata_path = NULL, error_code = NULL,
                failure_reason = NULL, zip_sha256 = NULL, owner_instance_id = NULL,
                claim_token = NULL, lease_until = NULL, update_time = NOW()
            WHERE export_id = #{exportId} AND status = #{previousStatus}
              AND status IN ('failed', 'success')
            """)
    int resetForRetry(@Param("exportId") Long exportId, @Param("previousStatus") String previousStatus);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'failed', progress = 0, error_code = #{errorCode},
                failure_reason = #{reason}, end_time = #{endTime}, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'pending'
            """)
    int failBeforeExecution(@Param("exportId") Long exportId,
                            @Param("errorCode") String errorCode,
                            @Param("reason") String reason,
                            @Param("endTime") LocalDateTime endTime);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'failed', progress = 0, error_code = #{errorCode},
                failure_reason = #{reason}, end_time = #{endTime},
                lease_until = NULL, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'running'
            """)
    int failOrphaned(@Param("exportId") Long exportId,
                     @Param("errorCode") String errorCode,
                     @Param("reason") String reason,
                     @Param("endTime") LocalDateTime endTime);

    /**
     * Startup recovery may only fail an export owned by this instance, or one whose lease
     * has expired. An active export owned by another API instance must remain untouched.
     */
    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'failed', progress = 0, error_code = #{errorCode},
                failure_reason = #{reason}, end_time = #{endTime},
                lease_until = NULL, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'running'
              AND (owner_instance_id IS NULL OR owner_instance_id = #{instanceId}
                   OR lease_until IS NULL OR lease_until <= #{now})
            """)
    int failOrphanedOwned(@Param("exportId") Long exportId,
                          @Param("instanceId") String instanceId,
                          @Param("errorCode") String errorCode,
                          @Param("reason") String reason,
                          @Param("endTime") LocalDateTime endTime,
                          @Param("now") LocalDateTime now);

    @Update("""
            UPDATE sys_pre_defense_export
            SET status = 'failed', progress = 0, error_code = #{errorCode},
                failure_reason = #{reason}, end_time = #{endTime},
                lease_until = NULL, update_time = NOW()
            WHERE export_id = #{exportId} AND status = 'pending'
              AND (owner_instance_id IS NULL OR owner_instance_id = #{instanceId}
                   OR lease_until IS NULL OR lease_until <= #{now})
            """)
    int failBeforeExecutionOwned(@Param("exportId") Long exportId,
                                 @Param("instanceId") String instanceId,
                                 @Param("errorCode") String errorCode,
                                 @Param("reason") String reason,
                                 @Param("endTime") LocalDateTime endTime,
                                 @Param("now") LocalDateTime now);
}
