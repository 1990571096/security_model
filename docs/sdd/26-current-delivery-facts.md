# 当前交付事实（唯一权威入口）

## 2026-12-10 M4 签收状态（当前基线）

M4-01 至 M4-04 均有实测证据并通过复审，**M4 工程验收已签收**：`c6c0939`（`c6c09392fc0bd38e36b58efd0cba9194cdabd6b2`，分支 `feature/m3-dual-worker`）**冻结为毕业设计平台工程基线**，M1–M4 开发与验收收口；候选 CI `48266731276` 五个 Job 全绿并沿用，未重跑全套测试。签收范围是单机多实例、虚拟槽与协议桩执行器下的派发/幂等/故障恢复/备份还原/配置回退；跨物理机高可用、真实多 GPU、算法效果对比属独立验证，M4-04 人工口述彩排留到答辩准备阶段。复审确认此前唯一 P1（同一执行轮次、消息丢失 → 同 messageId 补派 → 原 attempt 执行成功）已关闭，无新的签收阻断项。脱敏归档证据见 [evidence/m4-20261210/](evidence/m4-20261210/README.md)（`manifest.json` 记录 18 个文件的路径、字节数与 SHA-256）。

本轮只改交付文档与脱敏证据，未改源码；未打 Tag。

- **M4-02 补齐三项实测**：数据库恢复沿用备份 `tmp/m4-backup-fixture-20261209.sql`（757,937 B，SHA-256 `22D819…77C3D`）恢复到新 schema（52 表，2.68 s）；共享产物按「源 → 备份 → 恢复」两跳复制到 `tmp/m4-final-20261210/restore-artifacts/`，**8 文件 / 324 B，相对路径集合与逐文件 SHA-256 完全一致**；恢复后经业务接口读取报告 `200`、预览 `200`（70 B，SHA-256 `4977909…e1581`），跨用户报告/预览均 `403`。
- **在途记录处置**：`published` 未消费 Outbox 保持不重投（终态任务、账本 0 行、attempt 未变）；悬挂意图收敛为 `abandoned / DISPATCH_TASK_NOT_RUNNING`（09:56:08）；在途导出收敛为 `failed / EXPORT_INTERRUPTED`（09:48:40）。另以任务 `2130843424855232514` 完成**同一 attempt** 的定向补跑：对齐 `fingerprint-workspace` 后造「已发布未消费」并清空队列模拟消息丢失，加严探针断言任务 `running`、runId/attempt 匹配、该 messageId 无账本，UPDATE 以 `task_id/run_id/attempt` 约束且恰好影响 1 行；以原 messageId 重投（`publish_attempts` 1→2，`09:55:17.729` 确认），任务 `attempt=1`、runId 不变、`success`，Python 仅启动 1 次（pid 12232，3.009 s），消费账本仅 1 条 `terminal/success`。上一轮因 `fingerprint-workspace` 未对齐而重试到 attempt 3 的演练仅作历史说明，不再作为结论。
- **配置回退**：`R4.DrainCheck` 判定 `pass=true`（`runningTasks=0`、`intentActive=0`、未发布 Outbox 0、活跃租约 0、队列全部 0/0）后停止 Rabbit 拓扑，以 `db/api` 启动同一隔离库；`mode=db`、`workerConsumerStarted=false`，历史任务报告/预览可读，新任务 `2130831213969571841` `pending→success`（attempt 1），停止后 `31381/31382/5673/15672` 无监听、无残留 Java 进程。
- **M4-04 工程走查**：十分钟路线 6 步实跑合计 **28.43 s**（不含讲解），覆盖同键重放、账本视图、API 故障切换、双 Worker/双虚拟槽并发；另完成 Outbox 发布确认异常实测（两次 `RABBIT_PUBLISH_FAILED` 退避 5 s/30 s，第 3 次确认成功后单次执行）。Worker 失联与槽位恢复复用 [38-m3-06-acceptance.md](38-m3-06-acceptance.md)（34/34、`passed=true`）。人工口述彩排留到答辩准备阶段，不阻断工程签收。
- **M4-01 / M4-03 复用**：干净检出默认 Rabbit 单 Worker（任务 `2130600190392467458`）与候选 CI `48266731276` 证据未失效，本轮无源码改动，未复跑。

验收记录与机器可读汇总见 [40-m4-acceptance.md](40-m4-acceptance.md)、[40-m4-acceptance.json](40-m4-acceptance.json)。残余风险：无运维级补派接口、API 与 Worker 必须共享 `fingerprint-workspace`、恢复后必须改写产物根、M3 启动脚本在本机需显式 `-PythonExecutable`。

## 2026-12-09 工程收尾状态（历史快照）

当前工程候选工作区位于 `feature/m3-dual-worker`，候选 HEAD 为 `c6c0939`，工作区干净。M1、M2、M3-01 至 M3-07 已完成阶段验收；M4-01、M4-03 已通过，M4-02 尚缺共享产物恢复与配置回退实测，M4-04 尚缺现场计时彩排，整体交付暂未签收。本文件记录的是单机多实例候选交付事实，不等同于真实 GPU 多实例或论文效果验收。

2026-12-09 候选版本复跑：后端单测 **426 项通过**；启用 MySQL、RabbitMQ、Redis 后 Failsafe **150/150 通过**；Python **12/12**、前端生产构建、部署脚本回归和 `git diff --check` 通过。候选 CI run `48266731276` 五个 Job 全绿。M4-01 干净检出和 M3-07 多实例产物验收已完成；M4-02 已完成数据库恢复与在途记录核对，尚缺共享产物恢复和配置回退；M4-04 尚缺现场计时彩排。M4 验收记录见 [40-m4-acceptance.md](40-m4-acceptance.md)。

## 2026-11-25 源码核对

文档按当前工作区核对（已推送 `HEAD=4f304b6`，包含 2026-11-25 未提交的数据集格式与文档改动）。平台的真实执行范围为训练前 LDD。默认 `db/api`，可选单机 `rabbit` 双进程。当前登录使用用户名、密码和图形验证码，创建之后需要单独确认启动。运行入口见 [仓库说明](../../README.md)，业务案例见 [贯穿教程](../learning/00-one-experiment.md) 与 [业务流程详解](../project-business-flows.md)。

| 日期与版本 | 对应证据 | 结论范围 |
| --- | --- | --- |
| 2026-11-18 `4c544c4` | 正式 5 epochs 记录 | VaB/LDD 工程执行、环境快照、产物和运行收尾 |
| 2026-11-19 `907e30e` | 单机短验收 | 隔离库、协议短桩、接口、配置和前端闭环 |
| 2026-11-19 `449d4c1` | `delivery-single-node-20261119` 所指提交，CI run `44454824883` | 对应发布测试修复与 CI 记录。后端 351 单测、126 集成测试 |
| 2026-11-25 `4f304b6` 工作区 | 数据集格式扩展、文档与回归 | 四条真实路径登记验证通过；GTSRB/Tiny 格式测试通过；当前 Surefire **390 项、0 失败、0 错误、0 跳过**；前端生产构建通过 |
| 2026-11-23 `a674a04` 工作区（历史） | 上一轮文档核对与回归 | 357 项后端测试、11 项 Python 适配器测试，均通过 |

本轮执行 `mvn -q test`（当前报告 390 项）和 `npm run build`。四条路径通过 API 登记并验证：CIFAR-10 50,000/10,000/10、CIFAR-100 50,000/10,000/100、GTSRB 39,209/12,630/43、Tiny ImageNet 100,000/10,000/200。参数预览把前三者推断为 `cifar10/cifar100/gtsrb`，Tiny 返回 `DATASET_RUNTIME_UNSUPPORTED`。真实 GPU、隔离 MySQL / Redis / RabbitMQ 集成和整栈浏览器验收沿用上表对应版本的历史记录，未在本轮重新执行。

真实训练记录支持工程运行结论。论文效果对比、跨节点 GPU 调度、生产数据库迁移与外部模型生产联调需各自的验收证据。以下保留各轮次报告全文。

## 历史记录

<!-- knowledge:historical -->
> 本文件是当前交付状态、测试口径和验收边界的唯一权威入口。
> 其他文档只链接本文件，不各自维护容易过期的“最新数字”。
> 历史状态保留在 `09-project-status.md`、`21-r4-outbox-rabbitmq-design.md`、
> `24-stage3-single-node-deployment.md` 等文件中，但必须标注为历史快照。

## 1. 交付口径

- 交付物：**单机实验平台工程交付版**。
- 当前结论：**单机多实例交付版已签收，工程基线为 `c6c0939`（M1–M4 开发与验收收口）；真实 GPU 多实例、跨物理机高可用与论文效果验收不在该基线范围内。**
- 本文件所在的证据更新提交只修改交付文档，不改变冻结代码。
- 正式 5 epochs 验收只支持以下结论：工程执行链路、配置快照、产物、GPU 租约、进程收尾和验收脚本闭环。
- 不得据此宣称：论文效果验证完成、跨物理机生产高可用完成、真实 GPU 多实例完成、真实外部模型生产联调完成、生产库 `eladmin` 已迁移。

## 2. 当前代码与运行事实

| 项 | 当前事实 |
|---|---|
| 后端 | Java 17 编译目标、Spring Boot 3.5、Spring Security 6、JWT、MyBatis-Plus |
| 前端 | Vue 3、Vite 6、Element Plus、Pinia、Vue Router 4 |
| 事实数据源 | MySQL；任务、状态机、快照、租约、Outbox 账本均以数据库为准 |
| 缓存 | Redis；资源目录缓存和可选知识向量检索，缓存不可用时回源 MySQL |
| 派发 | 默认 `dispatch.mode=db`，事务提交后由进程内有界执行池调度 |
| RabbitMQ | 可选 `dispatch.mode=rabbit`；Outbox + Relay + 独立 Worker + 手动 ACK；默认不启用 |
| Python 执行器 | `PythonLddTaskExecutor` 调用 `algorithm-runtime/vab/algorithm_entry.py`，真实 VaB 目录在仓库外 |
| 数据库默认 | `DB_NAME` 默认 `security_model`；初始化/启停脚本只接受 `security_model` 前缀隔离库，拒绝 `eladmin` |
| 认证 | `SECURITY_MODEL_JWT_SECRET` 至少 32 字节，缺失或过短时拒绝启动 |
| 冻结代码提交 | `907e30e1c5354aa3445d1a2e6548dd290a3de44e` |

## 3. 正式 5 epochs 工程验收

| 项 | 结果 |
|---|---|
| 任务 | `2122901116713205761` |
| run / attempt | `37204a64-2b3d-4c72-8cb1-5b7bc2617dd9` / 1 |
| 状态 | `success`、`progress=100` |
| 时间 | 2026-11-18 17:03:48.372 至 17:09:12.986（UTC+8），约 324.6 秒 |
| 实际轮数 | 原始日志含 `Epoch: 0..4` |
| 验收 | `acceptance.state=passed`，80 项检查，0 失败 |
| 产物 | 16 个文件、46,351,536 B；模型 `0.1.pth` 44,767,430 B |
| 指标 | clean_purity 5%–30% 为 100.00%，35%–60% 为 99.99% |
| GPU 租约 | `default-gpu-0`，17:03:47.786 获取，17:09:13.513 释放，`blocked_at=NULL` |
| 运行期资源 | 最低空闲 RAM 4.13 GB；GPU 峰值 1,153 MiB；利用率峰值 100% |
| 证据包 | `F:\security-model-data\ldd-acceptance-20261118\formal-freeze-20261118\formal-run-20261118` |

关键证据文件：

- `formal-5epochs-run-summary.json`
- `report-final.json`
- `logs-final.json`
- `runtime-samples.csv`
- `artifact-sha256.json`

验收汇总：`F:\Study\postgraduate\毕业论文\security_model\tmp\ldd-formal-5epochs-20261118-run1\run-summary.json`。

正式运行代码为 `4c544c4`；文档提交为 `3c86a12`；对应 CI run `44274820789` 的五个 job 全部成功：
<https://github.com/1990571096/security_model/actions/runs/44274820789>。
该 CI 是正式冻结时的记录，不是本轮文档修改后的 CI 结果。

## 4. 本轮（2026-11-19）单机交付短验收

### 4.1 候选提交链

| 提交 | 内容 |
|---|---|
| `c8fe24935bca84391a7c023358a2a17f5f10c68c` | 文档收口：README 拆“只启动看界面 / 跑通短桩任务”两条路径；新增 `docs/learning/README.md`；新增本文件；默认库名改为 `security_model`；`06`、`22` 的 `eladmin` 标注历史 |
| `5469f99a8188153874a4ea21cfee79e692d04fb9` | 修正 README 执行器变量：补齐 `SECURITY_MODEL_EXECUTOR_PYTHON_WORKSPACE`，并说明它必须与 `SECURITY_MODEL_EXECUTOR_WORKSPACE` 指向同一受控目录 |
| `907e30e1c5354aa3445d1a2e6548dd290a3de44e` | 前端最小修复：终态任务不再显示残留运行进度面板；“当前进度”在终态使用任务详情接口的 `progress` |

`5469f99` 的来源是一次真实失败：第一次短桩任务 `2123247204292915201` 返回
`failed`、`progress=0`、`error_code=PROCESS_RECORD_FAILED`，后端堆栈为
`AttemptProcessRegistry.requireInsideWorkspace` 拒绝 attempt 目录。根因是 README 只设置了
`SECURITY_MODEL_EXECUTOR_WORKSPACE`（进程记录边界），没有设置
`SECURITY_MODEL_EXECUTOR_PYTHON_WORKSPACE`（attempt 目录根），两者落点不一致。
失败 schema `security_model_delivery_demo` 保留为失败证据，不用于最终验收。

### 4.2 干净检出与环境

- 最终 clean worktree：`tmp/delivery-acceptance-20261119-final`。
- 先以 detached HEAD `5469f99` 检出，修复 UI 后切到 `907e30e`；`git status --short` 为空。
- 隔离 MySQL 数据目录：`F:\security-model-data\acceptance-mysql-20261119`，端口 `3307`。
- 最终 schema：`security_model_delivery_final`，初始化 **48 张表**；未传 `-VabDatasetRoot`，因此没有种子数据集。
- 后端实际连接库经 `information_schema.processlist` 核对，仅为 `security_model_delivery_final`，没有 `eladmin`。
- 测试 JWT 为本地临时值；现有业务库和真实实验环境未参与本轮验收。

### 4.3 构建与测试

| 验证 | 结果 | 证据 |
|---|---|---|
| 最终干净 worktree 后端单测 | **351 项，0 失败、0 错误、0 跳过** | `tmp/final-backend-test.log` |
| 最终后端打包 | **BUILD SUCCESS**，生成可执行 jar | `tmp/final-backend-package.log` |
| Python 适配器测试 | **11 项通过** | `tmp/final-python-tests.log` |
| 前端依赖安装 | **97 packages** | `tmp/final-frontend-ci.log` |
| 前端构建（`5469f99`） | Vite 构建成功，`✓ built in 12.75s` | `tmp/final-frontend-build.log` |
| 前端构建（`907e30e`） | Vite 构建成功，`✓ built in 12.88s` | `tmp/final-ui-build.log` |
| Markdown 相对链接 | **154 条，0 broken** | `tmp/check_md_links.py` |
| 空库初始化 | **48 张表**，LDD 算法和默认超参模板已注册 | `tmp/final-init.log` |

### 4.4 端到端路径

最终后端：

- 启动参数：`--security-model.dispatch.mode=db --security-model.dispatch.role=api --server.port=8100`。
- 进程：PID `37880`，API 端口 `8100`。
- `/healthz`、readiness、scheduling readiness 均为 `UP`。
- 执行器环境：`SECURITY_MODEL_EXECUTOR_PYTHON_EXECUTABLE=python`，
  `SECURITY_MODEL_EXECUTOR_PYTHON_SCRIPT=...\scripts\r4\r4_python_stub.py`，
  `SECURITY_MODEL_EXECUTOR_PYTHON_WORKSPACE` 与 `SECURITY_MODEL_EXECUTOR_WORKSPACE`
  同为 `...\runtime\executor`。

前端：

- 最终静态构建托管在 `8014`，代理目标 `http://127.0.0.1:8100`。
- `/healthz` 返回 `200`，`/` 返回 `200`。
- 浏览器访问 `http://127.0.0.1:8014/login`，使用本地种子账号 `admin / 123456` 和验证码 `5712` 登录，成功进入 `/dashboard`。
- 旧前端实例先停止（PID `16996`），最终实例状态文件为
  `tmp/deploy-stack/frontend-final2/state.json`。

数据集：

- API 新建 `Stub Demo Dataset`，ID `2123248796094193665`。
- 路径：`...\delivery-acceptance-20261119-final\runtime\demo-dataset`，目录非空。
- 创建后 `parseStatus=pending`；可用列表 `AVAILABLE_BEFORE=1, CONTAINS=False`。
- 调用 `POST /api/dataset/2123248796094193665/validate` 后 `parseStatus=success`，
  返回 `路径验证通过：存在且可读`；可用列表 `AVAILABLE_AFTER=1, CONTAINS=True`。

任务：

- 通过前端“新建防御任务”创建 `Final Delivery Stub Task`，选择 `Stub Demo Dataset` 和 `LDD (VaB)`，点击“创建并启动”。
- 任务 ID `2123248940453748738`，status `success`，progress `100`，attempt `1`，
  runId `304e59b0-6481-4c0a-bde1-79a0042813f2`。
- 数据库行核对：`sys_pre_defense` 中 `task_id=2123248940453748738, status=success, progress=100`。
- 参数快照 hash：`0df67e2b58d2eed6e0fd58d06363670df6f5d5fa44a6d93773c512eb1d95a739`。
- `cleaningResult` 显示 `executor=r4-python-stub`、`message=R4 short protocol stub`、
  `artifacts.marker=r4-python-invocations.jsonl`。

产物：

- marker：`...\runtime\executor\r4-python-invocations.jsonl`。
  最后一行含 `taskId=2123248940453748738`、`runId=304e59b0-...`、`mode=success`、`pid=32200`。
- 任务目录：`...\runtime\executor\pre_defense-2123248940453748738`，包含
  `manifest.json`、`process.json`、`progress.json`、`python-children.json`、
  `request.json`、`result.json`、`stdout.log`、`stderr.log` 和 `attempt-1` 子目录。
- `stdout.log`、`stderr.log` 均为 0 字节，短桩没有写日志。

### 4.5 报告与界面

- `GET /api/pre-defense/report/2123248940453748738` 返回 `200`。
- 报告包含 `taskInfo`、`dataset`、`algorithm`、`executionSnapshot`、`cleaningResult`、
  `cleanDatasetDownload`、`cleanDatasetExports`、`reportGeneratedAt`。
- 前端“导出报告 JSON”已实际下载：
  `D:\Doubao\DownLoads\task-2123248940453748738-report.json`，14,457 B；
  解析后 `taskInfo.status=success`、`taskInfo.progress=100`、
  `cleaningResult.artifacts.marker=r4-python-invocations.jsonl`、
  `cleaningResult.executor=r4-python-stub`、
  `executionSnapshot.attempts[0].runId=304e59b0-...`。
- UI 修复前：任务状态“成功”，但详情弹窗显示“当前进度 10%”“任务执行中”“等待进度”；
  根因是 `loadLogs()` 把日志接口残留的 `progress=10` 覆盖了详情接口的 `100`。
- UI 修复后：任务详情显示“任务状态 成功 / 当前进度 100%”，终态不再出现运行进度面板。
- 日志接口对短桩返回 `available=false`、`logs=[]`，这是短桩没有 stdout 的预期边界。
- `artifact-preview` 要求 `artifactPath` 且目标必须以 `.png` 结尾、位于
  `cleaningResult.artifacts.path` 下；短桩只有 JSONL marker，没有 PNG，因此没有可预览 PNG。
  报告 JSON 和 marker 文件已作为产物核验，不把该接口的 500 当作产物失败。

### 4.6 MySQL / Redis / RabbitMQ 集成门禁

| 门禁 | 执行方式 | 结果 |
|---|---|---|
| MySQL | 隔离 MySQL `127.0.0.1:3307`，`mvn -B -f migration-backend/pom.xml verify -Pmysql-it` | 单测 **351/0/0/0**；IT **126 项，实际执行 116、跳过 10、0 失败、0 错误**；`BUILD SUCCESS`；日志 `tmp/final-mysql-it.log` |
| Redis | `REDIS_IT=true`，选中 `ResourceCatalogCacheRedisIT` | **1 项，0 失败、0 错误、0 跳过**；`BUILD SUCCESS`；日志 `tmp/final-redis-it.log` |
| RabbitMQ | 隔离 RabbitMQ 4.1.8，`5673`，独立 vhost `security_model_r4_delivery20261119`；`RABBIT_IT=true` | `RabbitDispatchBrokerIT` **2 项** + `DispatchConfigBoundaryRabbitIT` **1 项**，合计 **3/0/0/0**；`BUILD SUCCESS`；日志 `tmp/final-rabbit-it.log` |

MySQL 门禁的 10 项跳过按用例拆分如下：

| 跳过用例 | 跳过数 | 本轮处理 |
|---|---:|---|
| `KnowledgeRetrievalMySqlIT` | 3 | **未复跑**；属于知识检索专项 |
| `KnowledgeVectorStoreRedisIT` | 3 | **未复跑**；属于 Redis 向量专项 |
| `RabbitDispatchBrokerIT` | 2 | 专项补跑，已通过 |
| `DispatchConfigBoundaryRabbitIT` | 1 | 专项补跑，已通过（补注入 `MYSQL_IT_*`） |
| `ResourceCatalogCacheRedisIT` | 1 | 专项补跑，已通过 |

因此本轮专项补跑覆盖其中 **4 项**（Redis 1 + RabbitMQ 3），另有 **6 项知识检索/向量测试未复跑**。
这 6 项不得写成“本轮通过”；它们没有阻断单机交付，但属于远端完整 CI 必须核对通过/跳过项的未闭合证据。
- RabbitMQ 首次专项运行 `DispatchConfigBoundaryRabbitIT` 时，因该命令未注入
  `MYSQL_IT_*` 而报 `Access denied ... (using password: NO)`；补上隔离 MySQL 凭据后
  同一用例通过，最终三门禁均为 0 失败。

### 4.7 停止与端口释放

- 后端停止：`Stop-SecurityModelStack.ps1` 先确认任务排空 `running=0`，再停止 PID `37880`；
  停止证据 `tmp/deploy-stack/security_model_delivery_final/db/state-stopped-20261119-111015914.json`。
- 前端停止：`Stop-FrontendStatic.ps1` 停止 PID `5044`；
  停止证据 `tmp/deploy-stack/frontend-final2/state-stopped-20261119-111019104.json`。
- RabbitMQ 停止：节点 `r4test@localhost` PID `32972` 正常关闭。
- 端口核对：`8100 LISTEN=False`、`8014 LISTEN=False`、
  `5673/5672/15672 LISTEN=False`。
- 隔离 MySQL 数据目录保留；验收结束后服务已关闭，`3307` 不再监听。

### 4.8 文档一致性收口

- 根 `README.md`：
  - **路径 A：只启动看界面**：只要求初始化、启动后端和前端；不创建任务，不要求数据集 `success`。
  - **路径 B：跑通短桩任务**：准备非空演示目录、设置四个执行器变量、启动、登录、
    登记并验证数据集、创建 LDD 任务、查看报告/产物、停止并确认端口释放。
  - 两个 workspace 变量必须指向同一目录；否则会重现 `PROCESS_RECORD_FAILED`。
- `docs/sdd/06-mvp-runbook.md`：原“当前默认仍是 `DB_NAME=eladmin`”已标为 2026-11-17 历史快照；
  当前 2026-11-19 默认是 `${DB_NAME:security_model}`。
- `docs/sdd/22-database-boundary-and-convergence-plan.md`：当前默认改为
  `${DB_NAME:security_model}`，旧 `eladmin` 标注为历史；启动后仍需核对实际连接库。

## 5. R4 与单机部署的当前结论

- **R4 实现验收**：2026-11-16 在真实 RabbitMQ 4.1.8、隔离 schema/vhost、双 JVM、
  短 Python 桩下完成 R4-01..08；包括 publisher confirm 丢失/延迟、重复投递、
  DB 中断恢复、取消、死信重放、replay 与新 attempt 竞争。
- **R4 三项精确证据**：7 秒 confirm 延迟（任务 `2122269157720920066` 未误判成功）；
  replay 与取消并发（终态 `canceled`、Python 0 次）；新 attempt 启动后拒绝旧 replay
  （HTTP 400 `DLQ_REPLAY_IDENTITY_MISMATCH`）。详见
  `21-r4-outbox-rabbitmq-design.md` §16.1。
- **单机部署验收**：2026-11-18 完成 `db` 与 `rabbit` 两种模式的启动、停止、重启、
  排空、端口释放、前端静态托管和健康检查演练。
- **默认运行模式**：`dispatch.mode=db`；不启用 RabbitMQ/Outbox/Worker。
- **未完成边界**：多机 Worker、跨节点 GPU 调度、容器级隔离、长期 Broker 故障压力、
  生产库迁移和生产级高可用均未验收。

历史证据入口：`21-r4-outbox-rabbitmq-design.md` §16、`24-stage3-single-node-deployment.md` §4。

## 6. 当前未完成与不能推断的事项

1. 论文效果评估、基线对照、统计显著性检验未完成；正式 5 epochs 不是论文最终实验。
2. 未做生产级多机部署、Kubernetes、对象存储、跨节点调度和 HA。
3. 未做真实外部模型生产联调；Assistant/RAG 的外部模型默认关闭，需显式配置和预算审批。
4. 生产库 `eladmin` 未迁移、未访问、未修改；`sql/eladmin.sql` 仅作为基础 schema 保留。
5. `screenshots/`、验收证据、测试夹具、历史 SQL 和本机 ignored/untracked 文件均保留，
   本轮未做删除。
6. 代码清理审计：`infrastructure/legacy/LegacyBackendClient.java` 全仓仅命中自身声明/构造器，
   是 Spring `@Component` 但当前无注入引用；因仍有迁移兼容用途且无专项测试覆盖，本轮保留未删。
   `src/`、`.agents` 为空目录，`secrets/`、`runtime/`、`tmp/` 等 ignored/untracked 内容均未移动或删除。
7. 远端发布完成：2026-11-19 首次推送因 GitHub 443 连接失败；重试后
   `3c86a12..be2a8f9` 推送成功。随后完成 CI 修复提交 `449d4c1`，远端 CI run
   `44454824883` 全部 5 个 job 成功：`deployment-scripts`、`frontend`、`init-scripts`、
   `python`、`backend`。backend 实际为 351 单测 / 126 集成测试 / 0 失败 / 0 错误 / 0 跳过。
   前一轮 CI run `44453126790` 的 backend 失败已定位并修复：`DispatchConfigBoundaryIT`
   在共享 schema 中找不到 `default-gpu-0` 行，原因是 `TaskCommandServicePipelineIT`
   清理时按 `task_id` 删除了该行。修复为清理时只清空租约字段，并在边界用例持有租约前
   `INSERT IGNORE` 恢复 bootstrap 行。交付 Tag `delivery-single-node-20261119` 已创建并指向
   `449d4c17cf89761d77a2e44de473038d98dee023`；`git push` 推 Tag 连续两次遇到 GitHub 443
   连接重置，最终通过 GitHub Git refs API 创建同名 annotated Tag。CI 日志保存在
   `tmp/ci-backend-44454824883.log`，前一轮失败日志保存在 `tmp/ci-backend-logs.zip`
   （实际是 UTF-8 文本）。
8. 生产部署、真实外部模型联调、论文效果评估继续作为独立事项，不纳入本次冻结。

## 7. 文档使用规则

- 需要“当前状态/测试数字/验收边界”时，只引用本文件。
- `09-project-status.md` 是历史状态汇编；引用时必须带“历史快照/当时状态”。
- `21-r4-outbox-rabbitmq-design.md` 顶部“部署验收未执行”是 2026-11-16 的历史口径；
  当前结论以本文件 §5 为准。
- `24-stage3-single-node-deployment.md` §4.6/§4.7 的 343/350 单测数字是历史快照；
  当前单测口径以本文件 §4 为准。
- `25-ldd-real-acceptance-checklist.md` 顶部“正式 5 epochs 未启动”是准备阶段历史；
  当前结论以本文件 §3 为准。
- 其他仍出现 `287/106`、`343/126`、`部署验收未执行` 的文档（如 `03`、`05`、`06`、`13`、`14`、
  `16`、`17`、`20`、`22`、`23` 及顶层 `project-*.md`）均已加历史/当前事实入口提示；
  这些数字和状态不是本轮结论，不能单独引用为“当前通过”。
- 干净检出、构建、启动、学习和源码阅读入口见：
  [`../learning/README.md`](../learning/README.md)、[`README.md`](../../README.md)。
<!-- /knowledge:historical -->
