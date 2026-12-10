-- M2: cross-instance quota reservations, export ownership and relay leadership.
-- Idempotent migration: safe to run after the M1 schema on an existing database.

SET @schema_name = DATABASE();

CREATE TABLE IF NOT EXISTS `sys_task_quota_capacity` (
  `scope_key` varchar(64) NOT NULL COMMENT 'global 或 user:<stable user id>',
  `reserved_count` int NOT NULL DEFAULT 0 COMMENT '当前已预留但未终态的额度',
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`scope_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='跨 API 实例的事务配额计数行';

CREATE TABLE IF NOT EXISTS `sys_task_quota_reservation` (
  `reservation_id` bigint NOT NULL AUTO_INCREMENT,
  `task_id` bigint NOT NULL,
  `run_id` varchar(64) NOT NULL,
  `attempt` int NOT NULL,
  `owner_user_id` bigint DEFAULT NULL,
  `status` varchar(16) NOT NULL DEFAULT 'reserved' COMMENT 'reserved, released',
  `release_reason` varchar(64) DEFAULT NULL,
  `created_at` datetime NOT NULL,
  `released_at` datetime DEFAULT NULL,
  PRIMARY KEY (`reservation_id`),
  UNIQUE KEY `uk_task_quota_run` (`task_id`, `run_id`, `attempt`),
  KEY `idx_task_quota_status` (`status`, `created_at`),
  KEY `idx_task_quota_owner` (`owner_user_id`, `status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='每个运行轮次的配额预留；由唯一键和条件更新保证只释放一次';

CREATE TABLE IF NOT EXISTS `sys_dispatch_relay_lease` (
  `lease_id` tinyint NOT NULL,
  `holder_id` varchar(128) DEFAULT NULL,
  `generation` bigint NOT NULL DEFAULT 0,
  `lease_until` datetime DEFAULT NULL,
  `updated_at` datetime NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`lease_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_general_ci
  COMMENT='Relay 单逻辑发布者的 MySQL 持久租约';

INSERT INTO `sys_dispatch_relay_lease` (`lease_id`, `holder_id`, `generation`, `lease_until`)
VALUES (1, NULL, 0, NULL)
ON DUPLICATE KEY UPDATE `lease_id` = VALUES(`lease_id`);

-- Add export ownership columns without failing on a database that already has them.
DROP PROCEDURE IF EXISTS `m2_add_column_if_missing`;
DELIMITER $$
CREATE PROCEDURE `m2_add_column_if_missing`(
    IN p_table varchar(64), IN p_column varchar(64), IN p_definition varchar(500))
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = DATABASE() AND table_name = p_table AND column_name = p_column
    ) THEN
        SET @ddl = CONCAT('ALTER TABLE `', p_table, '` ADD COLUMN `', p_column, '` ', p_definition);
        PREPARE stmt FROM @ddl;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END IF;
END$$
DELIMITER ;

CALL `m2_add_column_if_missing`('sys_pre_defense_export', 'owner_instance_id',
    'varchar(128) DEFAULT NULL COMMENT ''当前领取导出的 API 实例''');
CALL `m2_add_column_if_missing`('sys_pre_defense_export', 'claim_token',
    'varchar(64) DEFAULT NULL COMMENT ''领取租约令牌，迟到写回必须匹配''');
CALL `m2_add_column_if_missing`('sys_pre_defense_export', 'lease_until',
    'datetime DEFAULT NULL COMMENT ''导出领取租约到期时间''');
CALL `m2_add_column_if_missing`('sys_pre_defense_export', 'zip_sha256',
    'char(64) DEFAULT NULL COMMENT ''成功 ZIP 的 SHA-256''');
DROP PROCEDURE IF EXISTS `m2_add_column_if_missing`;

-- Index creation is also guarded for existing databases.
SET @index_exists = (
    SELECT COUNT(*) FROM information_schema.statistics
    WHERE table_schema = DATABASE() AND table_name = 'sys_pre_defense_export'
      AND index_name = 'idx_pre_defense_export_lease'
);
SET @ddl = IF(@index_exists = 0,
    'ALTER TABLE `sys_pre_defense_export` ADD KEY `idx_pre_defense_export_lease` (`status`, `lease_until`)',
    'SELECT 1');
PREPARE stmt FROM @ddl;
EXECUTE stmt;
DEALLOCATE PREPARE stmt;

-- Existing running tasks are already consuming quota at migration time.
INSERT INTO `sys_task_quota_reservation`
  (`task_id`, `run_id`, `attempt`, `owner_user_id`, `status`, `created_at`)
SELECT t.`task_id`, t.`current_run_id`, COALESCE(t.`current_attempt`, 0),
       t.`owner_user_id`, 'reserved', NOW()
FROM `sys_pre_defense` t
WHERE t.`status` = 'running'
  AND t.`current_run_id` IS NOT NULL
  AND t.`current_run_id` <> ''
ON DUPLICATE KEY UPDATE `reservation_id` = `reservation_id`;

INSERT INTO `sys_task_quota_capacity` (`scope_key`, `reserved_count`, `updated_at`)
SELECT 'global', COUNT(*), NOW()
FROM `sys_task_quota_reservation` WHERE `status` = 'reserved'
ON DUPLICATE KEY UPDATE `reserved_count` = VALUES(`reserved_count`), `updated_at` = NOW();

INSERT INTO `sys_task_quota_capacity` (`scope_key`, `reserved_count`, `updated_at`)
SELECT CONCAT('user:', `owner_user_id`), COUNT(*), NOW()
FROM `sys_task_quota_reservation`
WHERE `status` = 'reserved' AND `owner_user_id` IS NOT NULL
GROUP BY `owner_user_id`
ON DUPLICATE KEY UPDATE `reserved_count` = VALUES(`reserved_count`), `updated_at` = NOW();

-- The task terminal transition is the authoritative release point. A trigger keeps the
-- release atomic with every existing and future terminal path, including Python completion,
-- cancellation, pre-execution failure and orphan recovery.
DROP TRIGGER IF EXISTS `trg_pre_defense_quota_release`;
DELIMITER $$
CREATE TRIGGER `trg_pre_defense_quota_release`
AFTER UPDATE ON `sys_pre_defense`
FOR EACH ROW
BEGIN
    DECLARE v_released int DEFAULT 0;
    IF NEW.`status` IN ('success', 'failed', 'canceled') AND OLD.`status` = 'running' THEN
        UPDATE `sys_task_quota_reservation`
        SET `status` = 'released', `release_reason` = 'TASK_TERMINAL', `released_at` = NOW()
        WHERE `task_id` = NEW.`task_id`
          AND `run_id` = OLD.`current_run_id`
          AND `attempt` = COALESCE(OLD.`current_attempt`, 0)
          AND `status` = 'reserved';
        SET v_released = ROW_COUNT();
        IF v_released = 1 THEN
            INSERT INTO `sys_task_quota_capacity` (`scope_key`, `reserved_count`, `updated_at`)
            VALUES ('global', 0, NOW())
            ON DUPLICATE KEY UPDATE `reserved_count` = IF(`reserved_count` > 0, `reserved_count` - 1, 0),
                                    `updated_at` = NOW();
            IF OLD.`owner_user_id` IS NOT NULL THEN
                INSERT INTO `sys_task_quota_capacity` (`scope_key`, `reserved_count`, `updated_at`)
                VALUES (CONCAT('user:', OLD.`owner_user_id`), 0, NOW())
                ON DUPLICATE KEY UPDATE `reserved_count` = IF(`reserved_count` > 0, `reserved_count` - 1, 0),
                                        `updated_at` = NOW();
            END IF;
        END IF;
    END IF;
END$$
DELIMITER ;

