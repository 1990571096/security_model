# 11 部署、测试与验收

**本篇解决**：论文"系统实现/系统测试"章节的证据怎么写。核心原则是：**部署写清边界，测试写清口径，验收写清能证明什么、不能证明什么。**

---

## 1. 部署形态

### 1.1 db 模式（默认）

```text
浏览器
  │
  ├─ 静态前端 :8014 / :18220
  │     └─ /api 反向代理
  ├─ Spring Boot API :8100
  │     ├─ MySQL :3306
  │     ├─ Redis :6379（可选）
  │     └─ Python 子进程（每次 attempt 一个）
  └─ 文件系统 workspace
```

- 单 JVM；
- 执行线程池在 API 进程内；
- 不依赖 RabbitMQ；
- Redis 不可用时回源 MySQL。

### 1.2 rabbit 模式（可选）

```text
API :8100 ── Outbox ── Relay ── RabbitMQ :5672 ── Worker :8101
   │                                              │
   └────────────── MySQL ─────────────────────────┘
                                                  └─ Python 子进程
```

- 两个 JVM：API + Worker；
- API 只写账本，不执行任务；
- Worker 消费并执行；
- 需要 RabbitMQ 与独立 Worker 配置。

### 1.3 端口

| 组件 | 默认端口 |
| --- | --- |
| 后端 API | 8100 |
| Worker | 8101 |
| Vite 开发服务器 | 8014 |
| 前端静态托管脚本 | 18220（可 `-StaticPort 8014` 覆盖） |
| MySQL | 3306（隔离实例常用 3307） |
| Redis | 6379 |
| RabbitMQ | 5672 / 15672 |

---

## 2. 初始化与配置

### 2.1 数据库隔离

初始化脚本只允许 `security_model` 前缀库，拒绝 `eladmin`：

```text
DB_NAME 默认 security_model
SchemaName 必须 security_model_* 
```

**为什么强制前缀？**
这个项目源自 ELADMIN 脚手架，历史脚本可能指向 `eladmin` 生产库。强制前缀 + 拒绝 `eladmin` 是防止"初始化把生产库清掉"的硬边界。

### 2.2 必需配置

| 变量 | 要求 | 缺失后果 |
| --- | --- | --- |
| `SECURITY_MODEL_JWT_SECRET` | ≥ 32 字节 | 拒绝启动 |
| `DB_HOST` | 可连接 | 启动失败 |
| `DB_PORT` | 正确 | 启动失败 |
| `DB_NAME` | `security_model*` | 初始化脚本拒绝 |
| `DB_USER` / `DB_PWD` | 有权限 | 启动失败 |

### 2.3 执行器配置

| 变量 | 作用 | 注意 |
| --- | --- | --- |
| `SECURITY_MODEL_EXECUTOR_PYTHON_EXECUTABLE` | Python 解释器 | 必须是训练环境 |
| `SECURITY_MODEL_EXECUTOR_PYTHON_SCRIPT` | `algorithm_entry.py` 绝对路径 | 为空则 db 模式拒绝启动 |
| `SECURITY_MODEL_EXECUTOR_WORKSPACE` | Java 侧工作区 | 与下一项必须同一目录 |
| `SECURITY_MODEL_EXECUTOR_PYTHON_WORKSPACE` | Python 侧工作区 | 不一致会导致 attempt 目录校验失败 |
| `SECURITY_MODEL_EXECUTOR_PYTHON_TIMEOUT_SECONDS` | 训练超时 | 默认 3600 |
| `SECURITY_MODEL_VAB_ROOT` | VaB 根目录 | 适配器定位脚本与锁 |

**真实踩过的坑**：只设置 Java workspace、不设置 Python workspace，`AttemptProcessRegistry.requireInsideWorkspace` 会拒绝 attempt 目录，任务失败 `PROCESS_RECORD_FAILED`。这两个变量必须指向同一受控目录。

### 2.4 资源与配额

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `executor.task-pool.core-size` | 2 | 常驻线程 |
| `executor.task-pool.max-size` | 4 | 最大并发 |
| `executor.task-pool.queue-capacity` | 20 | 等待队列 |
| `executor.quota.max-running-tasks` | 4 | 系统运行上限 |
| `executor.quota.max-running-tasks-per-user` | 2 | 单用户上限 |
| `executor.quota.max-task-timeout-seconds` | 3600 | 最大超时 |
| `executor.gpu.slot-id` | `default-gpu-0` | 单槽 |
| `executor.gpu.lease-ttl-seconds` | 300 | 租约 TTL |
| `executor.gpu.heartbeat-interval-ms` | 60000 | 心跳 |
| `executor.gpu.blocked-probe-interval-ms` | 60000 | 隔离探测 |

### 2.5 派发配置

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `dispatch.mode` | `db` | `db`/`rabbit` |
| `dispatch.role` | `api` | `api`/`worker`/`all` |
| `dispatch.outbox.batch-size` | 5 | Relay 批量 |
| `dispatch.outbox.claim-seconds` | 60 | 发布租约 |
| `dispatch.outbox.max-publish-attempts` | 3 | 超过标 dead |
| `dispatch.outbox.retry-delays-seconds` | 5,30,120 | 退避 |
| `dispatch.worker.max-retries` | 3 | 消费重试 |
| `dispatch.worker.consumption-claim-seconds` | 300 | 消费租约 |

---

## 3. 启动流程

### 3.1 初始化数据库

```powershell
pwsh -File scripts\dev\InitializeSecurityModelDatabase.ps1 `
  -SchemaName security_model_delivery_20261119 `
  -VabDatasetRoot '<VaB 数据集目录>'
```

- 创建 schema；
- 执行基础 schema 与增量迁移；
- 写入 LDD 算法种子；
- 可选登记 CIFAR 数据集。

### 3.2 打包后端

```powershell
mvn -B -f migration-backend\pom.xml package -DskipTests
```

### 3.3 启动 db 模式

```powershell
pwsh -File scripts\dev\Start-SecurityModelStack.ps1 `
  -Mode db -SchemaName security_model_delivery_20261119 -ApiPort 8100
```

健康检查：

```powershell
Invoke-RestMethod http://127.0.0.1:8100/actuator/health/readiness
```

### 3.4 启动 rabbit 模式

```powershell
pwsh -File scripts\dev\Start-SecurityModelStack.ps1 `
  -Mode rabbit -Role all -SchemaName security_model_delivery_20261119 `
  -ApiPort 8100 -WorkerPort 8101
```

### 3.5 前端

```powershell
npm --prefix migration-frontend ci
npm --prefix migration-frontend run build
pwsh -File scripts\dev\Start-FrontendStatic.ps1 -StaticPort 8014 -ApiPort 8100
```

打开 `http://127.0.0.1:8014`。

### 3.6 停止

```powershell
pwsh -File scripts\dev\Stop-SecurityModelStack.ps1 `
  -StateRoot tmp\deploy-stack\security_model_delivery_20261119\db
Get-NetTCPConnection -State Listen -LocalPort 8100 -ErrorAction SilentlyContinue
```

**停止脚本会先确认 `running=0`**，再停进程；不会在训练中途直接杀 JVM。

---

## 4. 测试体系

### 4.1 测试金字塔

| 层 | 工具 | 数量（当前工作区） | 覆盖 |
| --- | --- | --- | --- |
| 后端单元测试 | JUnit 5 + Surefire | **390 项，0 失败/错误/跳过** | 状态机、幂等、租约、Outbox、导出、检索、助手 |
| 后端集成测试 | Failsafe + 隔离 MySQL/Redis/Rabbit | 126 项（历史记录：执行 116、跳过 10） | Mapper SQL、事务、消息、恢复 |
| Python 适配器 | `unittest` | 多组 | 配置合并、AST 改写、结果协议、导出 |
| 前端 | `npm run build` | 构建通过 | 语法、依赖、打包 |
| 端到端 | 手工/脚本 | 短桩 + 真实 5 epochs | UI/API/执行/报告 |

> 数字口径以 [当前交付事实](../sdd/26-current-delivery-facts.md) 为准。历史 CI 记录为 351 单测 + 126 集成；当前工作区 Surefire 为 390 项。论文里写"截至某日、某提交"，不要写"目前共 390"而不带时间。

### 4.2 后端单测

```powershell
mvn -B -f migration-backend\pom.xml test
```

不需要 MySQL。覆盖重点：

- `PreDefenseTaskCommandService` 的状态转换；
- `RequestIdempotencyService` 的回放/冲突/回滚；
- `GpuLeaseService` 的获取/续期/隔离；
- `TaskOutboxRelay` 的 claim/发布/退避；
- `DispatchMessageHandler` 的 ACK 策略；
- `CleanSubsetExportService` 的三态可用性；
- `KnowledgeRetrievalService` 的 ACL 与拒答；
- `AssistantConfirmationService` 的 token/过期/上下文。

### 4.3 集成测试

```powershell
$env:MYSQL_IT_PASSWORD = '<隔离库管理员密码>'
$env:REDIS_IT = 'true'
$env:RABBIT_IT = 'true'
pwsh -File scripts\run-mysql-it.ps1
```

覆盖：

- Mapper 条件更新的真实 SQL 行为；
- 事务回滚与唯一键冲突；
- RabbitMQ 发布/消费/死信；
- 恢复协调器的数据库扫描。

**不要用生产库**。脚本只接受隔离库凭据。

### 4.4 Python 适配器

```powershell
python -m unittest discover -s algorithm-runtime/vab/tests
```

覆盖：

- 配置三层合并与未知键拒绝；
- AST 改写后的脚本可编译；
- `result.json` 协议；
- 导出 ZIP 的索引范围与内容。

### 4.5 前端构建

```powershell
npm --prefix migration-frontend ci
npm --prefix migration-frontend run build
```

构建通过只证明"能打包"，不证明交互正确；交互需要浏览器验收。

---

## 5. 正式 5 epochs 工程验收（2026-11-18）

这是系统章节最重要的证据，但必须准确表述它的边界。

### 5.1 事实

| 项 | 结果 |
| --- | --- |
| 任务 | `2122901116713205761` |
| run / attempt | `37204a64-2b3d-4c72-8cb1-5b7bc2617dd9` / 1 |
| 状态 | `success`，`progress=100` |
| 时间 | 2026-11-18 17:03:48 – 17:09:12（UTC+8），约 324.6 秒 |
| 实际轮数 | 原始日志含 `Epoch: 0..4` |
| 验收 | `acceptance.state=passed`，80 项检查，0 失败 |
| 产物 | 16 个文件、46,351,536 B；模型 `0.1.pth` 44,767,430 B |
| 指标 | clean_purity 5%–30% 为 100.00%，35%–60% 为 99.99% |
| GPU 租约 | `default-gpu-0`，17:03:47.786 获取，17:09:13.513 释放，`blocked_at=NULL` |
| 资源 | 最低空闲 RAM 4.13 GB；GPU 峰值 1,153 MiB；利用率峰值 100% |

证据包在仓库外：

```text
F:\security-model-data\ldd-acceptance-20261118\formal-freeze-20261118\formal-run-20261118
```

关键文件：`formal-5epochs-run-summary.json`、`report-final.json`、`logs-final.json`、`runtime-samples.csv`、`artifact-sha256.json`。

### 5.2 能证明什么

- Java → Python → VaB/LDD 的真实执行链路可跑通；
- 5 个 epoch 实际执行；
- 参数快照、环境快照、产物清单、GPU 租约、进程收尾均可用；
- 报告能读到指标与产物；
- 验收脚本 80 项检查通过。

### 5.3 不能证明什么

- **不能证明 LDD 的防御效果优于基线**：没有基线对照、多随机种子、统计显著性；
- **不能证明生产可用**：单机、单卡、单次运行；
- **不能证明所有数据集都支持**：只跑了 CIFAR-10/SIG；
- **不能证明论文结论**：这是工程验收，不是论文实验。

论文里建议原句：

> 本文于 2026 年 11 月 18 日完成一次 CIFAR-10/SIG、5 epochs 的工程验收，任务耗时约 324.6 秒，80 项检查全部通过。该验收用于验证执行链路、快照、产物与进程收尾的完整性，不构成算法效果的统计验证。

---

## 6. 单机交付短验收（2026-11-19）

### 6.1 内容

- 隔离 schema 初始化；
- 协议短桩任务（不跑真实 GPU）；
- API 创建/启动/报告/日志/导出；
- 前端静态托管与浏览器闭环；
- 启停脚本与端口释放。

### 6.2 关键结果

| 项 | 结果 |
| --- | --- |
| 后端单测 | 351 项，0 失败/错误/跳过 |
| 集成测试 | 126 项，执行 116、跳过 10、0 失败 |
| 短桩任务 | `success`、`progress=100`、attempt=1 |
| 报告 | 200，可下载 JSON |
| 前端 | 构建并托管 8014，登录进入 dashboard |
| 停止 | `running=0` 后停进程，端口释放 |

### 6.3 一次真实失败

短桩第一次失败：`PROCESS_RECORD_FAILED`，根因是 README 只设置了 Java workspace，没设置 Python workspace，attempt 目录被 `requireInsideWorkspace` 拒绝。

**这个失败很有价值**：它证明了路径包含校验不是摆设，也说明部署文档必须把两个 workspace 写成"必须同一目录"。

论文里可以把它写成"部署边界的一次实证"：

> 首次短桩执行因 Java 与 Python 工作目录配置不一致被进程记录校验拒绝，任务以 `PROCESS_RECORD_FAILED` 收敛，未产生不可追踪进程。修正为同一受控目录后，短桩任务完成。该事件验证了工作目录包含校验在真实部署中的必要性。

---

## 7. 证据管理

### 7.1 哪些能进仓库

| 类型 | 是否入库 | 说明 |
| --- | --- | --- |
| 代码、SQL、测试 | 是 | 主体 |
| 配置模板 `.env.example` | 是 | 不含真实密钥 |
| 文档、截图 | 是 | 截图保留审计 |
| `.env`、`secrets/` | 否 | 密钥 |
| 数据库 dump | 否 | 数据 |
| 数据集、权重 | 否 | 体积/版权 |
| 运行日志、`runtime/`、`tmp/` | 否 | 产物 |
| 验收证据包 | 仓库外 | 路径固定，不移动 |

### 7.2 论文引用的证据

建议在附录列一张表：

| 证据 | 路径 | 用途 |
| --- | --- | --- |
| 正式运行摘要 | `formal-5epochs-run-summary.json` | 时间、状态、指标 |
| 最终报告 | `report-final.json` | 报告结构 |
| 日志 | `logs-final.json` | 增量日志 |
| 资源采样 | `runtime-samples.csv` | GPU/RAM |
| 产物哈希 | `artifact-sha256.json` | 完整性 |
| 测试日志 | `tmp/final-backend-test.log` | 单测 |
| 集成日志 | `tmp/final-mysql-it.log` | 集成 |

---

## 8. 论文可写（可直接改写的段落）

**段一：部署形态**

> 系统采用单机部署，默认以单 API 进程运行，任务执行由进程内有界线程池承担；可选 RabbitMQ 模式将 API 与 Worker 拆为两个 JVM，通过事务性发件箱与消费账本交接。MySQL 为唯一事实源，Redis 仅作缓存与可选向量检索，RabbitMQ 仅承担派发。该分级部署使系统在最小依赖下完成闭环，同时为多进程扩展保留契约。

**段二：测试体系**

> 系统测试分为后端单元测试、隔离环境集成测试、Python 适配器测试、前端构建与端到端验收五层。单元测试覆盖状态转换、幂等、租约、发件箱、导出与检索等核心机制；集成测试在隔离 MySQL、Redis 与 RabbitMQ 上验证 SQL 条件更新、事务回滚与消息语义；端到端验收以短桩任务验证 UI/API 闭环，并以真实 5 epochs 运行验证执行链路。

**段三：验收边界**

> 2026 年 11 月 18 日的正式验收完成了 CIFAR-10/SIG、5 epochs 的真实执行，任务耗时约 324.6 秒，80 项检查通过，GPU 租约按预期获取与释放。该验收证明工程链路、快照、产物与进程收尾的完整性，但不构成算法效果的统计验证；基线对照、多随机种子与显著性检验需在论文实验章节另行设计。

---

## 9. 自测

1. **为什么初始化脚本拒绝 `eladmin`？**
   项目源自 ELADMIN 脚手架，历史脚本可能指向生产库；强制 `security_model` 前缀防止误初始化生产数据。

2. **两个 workspace 变量为什么要一致？**
   Java 写 `request.json`、Python 读同一目录；不一致会导致 attempt 目录被包含校验拒绝，任务 `PROCESS_RECORD_FAILED`。

3. **390 项和 351 项哪个是"当前"？**
   390 是 2026-11-25 工作区 Surefire 结果；351 是 2026-11-19 干净 worktree 的记录。论文引用时必须带日期与提交。

4. **正式 5 epochs 能证明算法有效吗？**
   不能。它证明工程链路可执行、快照与产物完整；效果需要基线、多种子、统计检验。

5. **集成测试为什么要隔离库？**
   条件更新、唯一键、事务回滚会改数据；用生产库会污染真实实验数据，也无法重复。
