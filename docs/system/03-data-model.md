# 03 数据模型设计

**本篇解决**：论文 4.3 节"数据库设计"怎么写。核心不是把 48 张表全列一遍，而是讲清**哪些表是事实源、哪些表是账本、哪些表是缓存/附属**，以及每张核心表为什么要这么设计。

---

## 1. 设计原则

这个系统的数据模型有五条原则，写论文时先用一段话交代，再看表。

| 原则 | 含义 | 体现 |
| --- | --- | --- |
| 单一事实源 | 任务状态只以 MySQL 为准 | Redis 只做缓存；RabbitMQ 只传事件 |
| 身份可定位 | 每个执行对象都有稳定身份 | `taskId`、`runId`、`attempt`、`leaseToken`、`messageId` |
| 条件更新 | 状态推进必须带前置条件 | `WHERE status=? AND current_run_id=?` |
| 账本化 | 关键动作留有可重放的记录 | 派发意图、Outbox、消费账本、幂等记录、审计 |
| 快照优先 | 运行时读快照，不回读可变资源 | `execution_snapshot` 冻结路径与参数 |

### 1.1 为什么不把所有东西塞进 `sys_pre_defense`

任务表只回答"这条实验现在是什么状态"。它不负责：

- 这一轮请求的完整副本（在 `sys_task_dispatch_intent.request_json`）；
- 消息有没有发出去（在 `sys_dispatch_outbox`）；
- Worker 有没有消费（在 `sys_dispatch_consumption`）；
- GPU 现在被谁占着（在 `sys_gpu_lease`）；
- 这个请求是不是重复的（在 `sys_request_idempotency`）。

拆开的好处是每个问题都有独立的写入点和独立的状态，排障时可以逐层定位；代价是事务边界变多，必须靠"同事务写入"和"条件更新"保证一致。

---

## 2. ER 关系

```mermaid
erDiagram
    sys_user ||--o{ sys_pre_defense : owns
    sys_dataset ||--o{ sys_pre_defense : input
    sys_algorithm ||--o{ sys_pre_defense : uses
    sys_hyper ||--o{ sys_pre_defense : template
    sys_pre_defense ||--o{ sys_task_dispatch_intent : dispatches
    sys_task_dispatch_intent ||--|| sys_dispatch_outbox : publishes
    sys_dispatch_outbox ||--o| sys_dispatch_consumption : consumed
    sys_pre_defense ||--o{ sys_pre_defense_export : exports
    sys_pre_defense ||--o{ security_operation_audit : audits
    sys_gpu_lease ||--o| sys_pre_defense : holds
    sys_user ||--o{ sys_request_idempotency : requests
    sys_user ||--o{ sys_knowledge_document : owns
    sys_knowledge_document ||--o{ sys_knowledge_chunk : contains
    sys_user ||--o{ sys_assistant_session : chats
    sys_assistant_confirmation }o--|| sys_user : confirms
```

> 注意：`sys_gpu_lease` 与任务不是数据库外键关系，而是通过 `task_id/run_id` 的逻辑关联。原因是租约行必须在任务行删除后仍可审计，且单槽租约是"设备状态"，不是任务子表。

---

## 3. 核心表清单

初始化脚本共创建 48 张表（含 ELADMIN 基础表）。真正与系统章节相关的是下面 18 张，按职责分四组。

### 3.1 资源与任务

| 表 | 作用 | 主键/唯一键 | 关键字段 |
| --- | --- | --- | --- |
| `sys_user` | 用户与管理员标识 | `user_id`；`username` 唯一 | `username`、`password`、`is_admin`、`enabled` |
| `sys_dataset` | 数据集登记与验证结果 | `dataset_id`；`dataset_name` 唯一 | `dataset_type`、`file_path`、`sample_count`、`class_count`、`parse_status` |
| `sys_algorithm` | 算法登记 | `algorithm_id`；`algorithm_name` 唯一 | `defense_stage`、`implementation_path`、`default_config`、`config_schema` |
| `sys_hyper` | 超参数模板 | `template_id` | `algorithm_id`、`parameter_config`、`parameter_schema`、`is_default` |
| `sys_pre_defense` | 任务事实与当前状态 | `task_id` | `status`、`current_run_id`、`current_attempt`、`execution_snapshot`、`owner_user_id` |

### 3.2 派发与资源账本

| 表 | 作用 | 主键/唯一键 | 关键字段 |
| --- | --- | --- | --- |
| `sys_task_dispatch_intent` | 本轮派发意图与请求副本 | `intent_id`；`(task_id, run_id, attempt)` 唯一 | `status`、`request_json`、`request_hash`、`runtime_hash`、`submitted_at` |
| `sys_dispatch_outbox` | 事务性发件箱 | `outbox_id`；`message_id` 唯一；`(task,run,attempt,event)` 唯一 | `status`、`payload_json`、`claim_owner`、`claim_until`、`claim_token`、`next_at` |
| `sys_dispatch_consumption` | Worker 消费账本 | `consumption_id`；`message_id` 唯一 | `status`、`outcome`、`worker_id`、`claim_until`、`terminal_at` |
| `sys_gpu_lease` | 单槽 GPU 租约 | `slot_id` | `lease_token`、`fencing_token`、`task_id`、`run_id`、`expires_at`、`blocked_at` |
| `sys_request_idempotency` | HTTP 请求幂等 | `record_id`；`(owner,operation,key)` 唯一 | `request_hash`、`response_code`、`response_body`、`expires_at` |

### 3.3 报告、导出与审计

| 表 | 作用 | 主键/唯一键 | 关键字段 |
| --- | --- | --- | --- |
| `sys_pre_defense_export` | 清洗子集导出任务 | `export_id`；`(task_id,isolation_ratio)` 唯一 | `status`、`progress`、`file_path`、`metadata_path`、`error_code` |
| `security_operation_audit` | 业务操作审计 | `audit_id` | `resource_type`、`resource_id`、`action`、`operator`、`before_status`、`after_status`、`request_snapshot` |

### 3.4 知识与助手

| 表 | 作用 | 主键/唯一键 | 关键字段 |
| --- | --- | --- | --- |
| `sys_knowledge_document` | 文档版本与可见性 | `document_id`；`(source_key,version)` 唯一 | `visibility`、`owner_user_id`、`content_hash`、`status`、`vector_cleanup_status` |
| `sys_knowledge_chunk` | 文档切片 | `chunk_id`；`(document_id,chunk_index)` 唯一 | `section_path`、`content`、`start_line`、`end_line` |
| `sys_assistant_session` | 助手会话与逐轮历史 | `session_id` | `user_id`、`title`、`status`、`summary_json`、`expires_at` |
| `sys_assistant_usage_daily` | 助手每日配额计数 | `(user_id,usage_date)` 联合主键 | `request_count`、`updated_at` |
| `sys_assistant_confirmation` | 写操作预览与一次性凭据 | `confirmation_id`；`token_hash` 唯一 | `user_id`、`operation`、`context_hash`、`request_json`、`preview_json`、`status`、`expires_at` |
| `sys_assistant_tool_audit` | 助手工具调用审计 | `audit_id` | `tool_name`、`result_code`、`duration_ms`、`target_task_id` |

---

## 4. `sys_pre_defense`：任务事实表

这是全系统最重要的表。字段分成五组理解。

### 4.1 配置组（创建时写入，之后不随资源变化）

| 字段 | 类型 | 含义 | 设计说明 |
| --- | --- | --- | --- |
| `task_id` | bigint | 任务身份 | 自增，用户操作与权限都围绕它 |
| `task_name` | varchar(100) | 任务名 | 用户可读标识 |
| `description` | text | 描述 | 可选 |
| `dataset_id` | bigint | 输入数据集 | 外键，`ON DELETE RESTRICT` 防止资源被删后任务悬空 |
| `algorithm_id` | bigint | 算法 | 同上 |
| `hyper_id` | bigint | 超参数模板 | 可空；新任务可只用算法默认参数 |
| `custom_params` | json | 用户自定义参数 | 原始输入，保留审计价值 |

### 4.2 状态组（每次转换都带条件）

| 字段 | 类型 | 含义 | 合法值 |
| --- | --- | --- | --- |
| `status` | varchar(20) | 任务状态 | `pending`、`running`、`success`、`failed`、`canceled` |
| `progress` | int | 进度百分比 | 0–100，只允许单调推进 |
| `current_run_id` | varchar(64) | 当前轮次 | UUID；创建时为 NULL |
| `current_attempt` | int | 当前尝试序号 | 从 1 开始，重试递增 |
| `start_time` | datetime | 本轮开始 | 领取时写入 |
| `end_time` | datetime | 本轮结束 | 终态时写入 |

### 4.3 结果组

| 字段 | 类型 | 含义 |
| --- | --- | --- |
| `cleaning_result` | json | 结果投影：指标、产物、环境、错误 |
| `output_dataset_id` | bigint | 清洗后数据集（当前 LDD 不落新数据集，保留字段） |

### 4.4 快照组

`execution_snapshot` 是一个版本化 JSON，保存**每一轮**的完整执行上下文，而不是只保存最后一次。结构如下（字段名与 `appendExecutionSnapshot` 一致）：

```json
{
  "version": 2,
  "attempts": [
    {
      "attempt": 1,
      "runId": "37204a64-2b3d-4c72-8cb1-5b7bc2617dd9",
      "launchedAt": "2026-11-18T17:03:47",
      "request": {
        "taskId": 2122901116713205761,
        "taskName": "LDD formal 5 epochs",
        "stage": "pre_defense",
        "dataset": { "id": 7, "name": "VaB CIFAR-10 Runtime Root", "type": "image", "path": "F:/VaB-main/dataset" },
        "algorithm": { "id": 9, "name": "LDD (VaB)", "type": "data_cleaning", "path": "vab://pre-defense/ldd", "configJson": "..." },
        "customParams": "{\"dataset\":\"cifar10\",\"trigger_type\":\"SIG\",\"poisoned_portion\":0.1}",
        "gpuSlotId": "default-gpu-0",
        "gpuFencingToken": 12
      },
      "runtime": {
        "snapshotSchema": "security-model.execution.v2",
        "javaVersion": "17.0.x",
        "osName": "Windows 11",
        "pythonExecutable": "python",
        "pythonScript": ".../algorithm_entry.py",
        "datasetFingerprint": { "resourceId": 7, "kind": "directory", "realPath": "...", "available": true },
        "algorithmFingerprint": { "resourceId": 9, "kind": "logical_uri", "available": true }
      },
      "quota": { "maxConcurrentPerUser": 2, "maxRunningPerUser": 2 },
      "gpuLease": { "slotId": "default-gpu-0", "fencingToken": 12, "expiresAt": "..." },
      "snapshotHash": "..."
    }
  ],
  "terminalAttempts": {
    "1": { "runId": "...", "status": "failed" }
  }
}
```

**为什么快照里还要放 request？**
因为资源行会变：数据集路径可能被管理员改、算法默认参数可能被更新、模板可能被禁用。任务一旦启动，必须按"启动那一刻"的配置执行。快照是启动时刻配置的不可变审计副本，也是重试与答辩追溯的依据；本次执行请求与快照由同一个 `plan` 构建，实际下发的请求副本另存于派发账本的 `request_json`。任务表的 `dataset_id/algorithm_id` 只用于展示与关联。

### 4.5 归属组（多用户）

| 字段 | 类型 | 含义 | 取值 |
| --- | --- | --- | --- |
| `owner_user_id` | bigint | 授权唯一依据 | `sys_user.user_id` |
| `data_origin` | varchar(16) | 数据来源 | `user`、`legacy`、`demo` |
| `owner_backfill_status` | varchar(16) | 历史归属回填 | `matched`、`unattributed` |

**关键设计**：授权只看 `owner_user_id`，不看 `create_by`。`create_by` 是字符串，可伪造、可重名；`owner_user_id` 是外键，稳定且可索引。`data_origin='demo'` 的行永远不可写，即使有 owner。

### 4.6 索引

| 索引 | 支撑的查询 |
| --- | --- |
| `idx_status` | 任务中心按状态筛选、恢复扫描 `status='running'` |
| `idx_owner_status(owner_user_id,status)` | 用户任务列表 + 状态过滤 |
| `idx_current_run_id` | 按轮次反查、结果回写 |
| `idx_create_time` | 默认排序 |
| `idx_dataset_id`、`idx_algorithm_id` | 资源引用检查 |

---

## 5. 派发账本三表

### 5.1 `sys_task_dispatch_intent`：我打算派发什么

| 字段 | 含义 | 为什么需要 |
| --- | --- | --- |
| `status` | `pending`/`submitting`/`submitted`/`accepted`/`failed`/`abandoned` | 区分"未提交"与"可能已提交" |
| `request_json` | 完整请求副本 | 恢复时不需要重新读资源，避免配置漂移 |
| `request_hash` | 请求摘要 | 校验请求未被篡改 |
| `runtime_hash` | 运行时快照摘要 | 校验环境一致 |
| `submitted_at` | 提交时间 | 判断是否为"提交中"超时 |

**唯一键 `(task_id, run_id, attempt)`** 保证一轮只有一个意图，重复派发只能更新同一行。

### 5.2 `sys_dispatch_outbox`：消息有没有发出去

| 字段 | 含义 |
| --- | --- |
| `message_id` | 消息身份，全局唯一 |
| `payload_json` / `payload_hash` | 消息体与摘要 |
| `status` | `new`、`publishing`、`published`、`failed`、`dead` |
| `claim_owner` / `claim_until` / `claim_token` | 发布租约，防止多个 Relay 重复发布 |
| `publish_attempts` / `next_at` | 重试次数与下次重试时间 |
| `published_at` | 确认发布时间 |

**唯一键 `(task_id, run_id, attempt, event_type)`** 保证同一轮同一事件只入队一次。

### 5.3 `sys_dispatch_consumption`：Worker 有没有处理

| 字段 | 含义 |
| --- | --- |
| `message_id` | 与 Outbox 对应，全局唯一 |
| `worker_id` | 哪个 Worker 领取 |
| `status` | `processing`、`retry`、`terminal` |
| `outcome` | `success`、`failed`、`canceled`、`duplicate`、`stale`、`uncertain` |
| `claim_until` / `claim_token` | 消费租约，Worker 崩溃后可被接管 |
| `terminal_at` | 终态时间 |

**这张表是"至少一次投递"的收敛点**：重复消息进来，先看 `message_id` 是否已有终态记录；有则直接返回 `duplicate`，不再执行。

---

## 6. `sys_gpu_lease`：一行代表一块卡

| 字段 | 含义 | 设计要点 |
| --- | --- | --- |
| `slot_id` | 槽位 | 主键；初始化写入 `default-gpu-0` |
| `lease_token` | 租约令牌 | UUID；释放时必须匹配，防止误释放 |
| `task_id` / `run_id` / `attempt` | 持有者 | 三元组定位 |
| `fencing_token` | 围栏令牌 | 每次获取递增；旧持有者的写入可被识别 |
| `expires_at` | 过期时间 | 心跳续期；过期可被回收 |
| `blocked_at` / `blocked_reason` | 隔离标记 | 进程未确认退出时置位，禁止新任务获取 |

**为什么主键是 `slot_id` 而不是自增 ID？**
因为单机只有一块物理 GPU，用固定槽位行做"单行锁"最简单：`UPDATE ... WHERE slot_id='default-gpu-0' AND (lease_token IS NULL OR expires_at < NOW())`。一条 SQL 就是原子获取，不需要分布式锁。

**`fencing_token` 解决什么？**
租约过期后，旧进程可能还活着。新任务拿到更大的 `fencing_token`；任何带旧 token 的心跳/释放都必须失败。这是"租约 + 围栏"的标准做法，防止幽灵进程继续写状态。

---

## 7. `sys_request_idempotency`：请求级幂等

| 字段 | 含义 |
| --- | --- |
| `owner_user_id` + `operation` + `idempotency_key` | 唯一键；同一用户同一操作同一键只允许一条 |
| `request_hash` | 请求体摘要 |
| `resource_id` | 关联任务 ID |
| `status` | `processing`、`succeeded`、`failed` |
| `response_code` / `response_body` | 成功响应缓存，重复请求直接回放 |
| `expires_at` | 过期时间，避免无限增长 |

**三个行为**：

1. 同键 + 同摘要 + 已完成 → 返回缓存的响应，不再执行。
2. 同键 + 不同摘要 → 409，提示幂等键冲突。
3. 同键 + 执行失败/回滚 → 记录不占用键，允许重试。

---

## 8. JSON 字段的设计

系统有三类 JSON 字段，用途不同：

| 字段 | 写入时机 | 读取者 | 是否可变 |
| --- | --- | --- | --- |
| `execution_snapshot` | 启动领取时追加 | 执行器、恢复、报告 | 只追加，不改历史 |
| `cleaning_result` | 结果回写时 | 报告、助手、导出 | 终态后不再变 |
| `request_json`（intent） | 创建意图时 | 恢复、Worker | 不变 |

### 8.1 为什么用 JSON 而不是拆表

- 快照的结构会随版本演进（`version: 2`），拆表会导致频繁 DDL。
- 快照是"整体读取"的，不需要按字段查询，JSON 足够。
- 保留原始结构有利于审计和问题复现。

### 8.2 JSON 的代价

- 不能直接用 SQL 过滤内部字段，所以关键状态（`status`、`current_run_id`）必须提为独立列。
- 需要版本字段，避免旧快照无法解析。
- 写入前要校验大小，防止单行过大。

---

## 9. 数据生命周期

| 数据 | 保留策略 | 依据 |
| --- | --- | --- |
| 任务与快照 | 长期保留 | 实验追溯 |
| 运行产物 | 默认不自动删除；按 `executor.artifacts.*` 配置 | `ExecutorArtifactRetentionJob` |
| 日志 | 单文件超过 `max-log-bytes` 截断保留尾部 | `ExecutorArtifactPolicy` |
| 导出 ZIP | 随导出记录保留，文件失效时状态可查 | 导出查询会校验文件存在 |
| 幂等记录 | 按 `expires_at` 过期 | 避免表无限增长 |
| 知识文档 | 版本化；旧版本 `status` 非 active，不参与检索 | 版本审计 |
| 助手会话 | 按 `expires_at` 过期 | 隐私与容量 |

**论文写法**：不要写"永久保存"，写"任务事实与快照长期保留，运行产物按保留策略管理，幂等与会话记录按过期时间清理"。

---

## 10. 源码与文档锚点

| 内容 | 位置 |
| --- | --- |
| 任务表定义 | `sql/eladmin.sql` 的 `sys_pre_defense` |
| 轮次字段迁移 | `sql/security_model_task_run_context.sql` |
| 归属字段迁移 | `sql/security_model_ownership.sql` |
| 派发意图 | `sql/security_model_task_dispatch.sql` |
| Outbox/消费账本 | `sql/security_model_task_outbox.sql` |
| GPU 租约 | `sql/security_model_gpu_lease.sql` |
| 幂等 | `sql/security_model_request_idempotency.sql` |
| 导出 | `sql/security_model_clean_subset_export.sql` |
| 知识/助手 | `sql/security_model_knowledge.sql`、`sql/security_model_assistant.sql` |
| 快照构建 | `PreDefenseTaskCommandService.appendExecutionSnapshot` |
| 条件更新 | `PreDefenseTaskMapper` |

---

## 11. 论文可写（可直接改写的段落）

**段一：数据模型总述**

> 系统以 MySQL 作为唯一事实源，围绕"任务—轮次—派发—资源"四条主线组织数据。任务表 `sys_pre_defense` 保存实验身份与当前状态；执行快照 `execution_snapshot` 以版本化 JSON 保存每一轮的完整输入、运行环境与配额；派发意图、发件箱与消费账本三张表构成可靠派发链路；GPU 租约表以单行记录设备占用与围栏令牌。缓存与消息队列均不承载事实状态，从而避免多源不一致。

**段二：为什么用条件更新**

> 任务状态的推进不采用"先查后改"的写法，而是将前置状态、当前轮次与目标状态写入同一条 UPDATE 语句的 WHERE 条件。数据库的行锁保证更新原子性，影响行数为零即表示状态已被其他请求改变，调用方据此拒绝本次操作。该方式将并发控制下沉到数据库，避免了应用层锁的可见性与失效问题。

**段三：账本化设计**

> 为解决"消息是否发出、是否被消费、是否重复执行"三个问题，系统将派发过程拆分为意图、发件箱、消费账本三个持久化对象。意图在任务领取的同一事务中写入，保存完整请求副本；发件箱记录待发布事件，并以 `claim_until` 与 `claim_token` 实现发布租约；消费账本以 `message_id` 唯一键记录 Worker 的领取与终态。三者共同支撑至少一次投递下的幂等收敛。

---

## 12. 自测

1. **`execution_snapshot` 为什么是数组，不是单个对象？**
   因为一个任务可以重试多次，每次都有独立的输入、环境与租约。数组保留全部轮次，便于对比与审计；`terminalAttempts` 记录已终止轮次的状态，避免旧轮被误认为当前轮。

2. **`sys_gpu_lease` 为什么不用任务表的一个字段表示？**
   租约是设备状态，不是任务属性。任务结束后租约行仍要保留获取/释放/隔离证据；而且单槽租约需要在任务创建之前独立存在（初始化即插入 `default-gpu-0`）。

3. **Outbox 的 `claim_token` 和消费账本的 `claim_token` 有什么区别？**
   Outbox 的 token 保护"发布"动作，防止多个 Relay 同时发布同一条消息；消费账本的 token 保护"执行"动作，防止多个 Worker 同时消费同一条消息。两者作用域不同，不能复用。

4. **为什么幂等键的作用域是 `(owner_user_id, operation, key)`，不是全局 key？**
   不同用户的客户端可能生成相同的 UUID/时间戳键；按用户隔离避免互相顶掉。同一用户的不同操作（创建/启动/取消）也应能使用相同键而不冲突。

5. **如果让你给 `sys_pre_defense` 再加一个字段，你会加什么？**
   可以讨论"当前阶段"（`current_phase`）或"最后心跳时间"（`last_heartbeat_at`）。但要说明代价：阶段已在 `progress.json`/报告中，心跳在租约表；加字段会引入新的同步点。论文里这种取舍分析比字段本身加分。
