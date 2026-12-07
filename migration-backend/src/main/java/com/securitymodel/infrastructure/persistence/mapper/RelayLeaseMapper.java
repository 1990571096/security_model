package com.securitymodel.infrastructure.persistence.mapper;

import com.securitymodel.domain.task.RelayLease;
import org.apache.ibatis.annotations.Insert;
import org.apache.ibatis.annotations.Mapper;
import org.apache.ibatis.annotations.Param;
import org.apache.ibatis.annotations.Select;
import org.apache.ibatis.annotations.Update;

import java.time.LocalDateTime;

@Mapper
public interface RelayLeaseMapper {

    @Insert("""
            INSERT IGNORE INTO sys_dispatch_relay_lease
              (lease_id, holder_id, generation, lease_until, updated_at)
            VALUES (1, NULL, 0, NULL, NOW())
            """)
    int ensureRow();

    @Select("""
            SELECT lease_id, holder_id, generation, lease_until
            FROM sys_dispatch_relay_lease WHERE lease_id = 1 FOR UPDATE
            """)
    RelayLease lockRow();

    @Select("""
            SELECT lease_id, holder_id, generation, lease_until
            FROM sys_dispatch_relay_lease WHERE lease_id = 1
            """)
    RelayLease readRow();

    @Update("""
            UPDATE sys_dispatch_relay_lease
            SET holder_id = #{holderId}, generation = #{generation},
                lease_until = #{leaseUntil}, updated_at = NOW()
            WHERE lease_id = 1
            """)
    int takeOver(@Param("holderId") String holderId,
                 @Param("generation") long generation,
                 @Param("leaseUntil") LocalDateTime leaseUntil);

    @Update("""
            UPDATE sys_dispatch_relay_lease
            SET lease_until = #{leaseUntil}, updated_at = NOW()
            WHERE lease_id = 1 AND holder_id = #{holderId} AND generation = #{generation}
            """)
    int renew(@Param("holderId") String holderId,
              @Param("generation") long generation,
              @Param("leaseUntil") LocalDateTime leaseUntil);

    @Update("""
            UPDATE sys_dispatch_relay_lease
            SET holder_id = NULL, lease_until = NULL, updated_at = NOW()
            WHERE lease_id = 1 AND holder_id = #{holderId} AND generation = #{generation}
            """)
    int release(@Param("holderId") String holderId,
                @Param("generation") long generation);
}
