# M4 候选交付验收记录

日期：2026-12-10
候选源码：`c6c09392fc0bd38e36b58efd0cba9194cdabd6b2`（`c6c0939`，分支 `feature/m3-dual-worker`）
候选 CI：`48266731276`，五个 Job 全部成功
签收状态：**已签收**（2026-12-10 复审通过，`c6c0939` 冻结为毕业设计平台工程基线）

## 结论

M4-01 至 M4-04 四项均有实测证据并通过复审，**M4 工程验收已签收**，`c6c0939` 冻结为毕业设计平台工程基线，M1–M4 开发与验收收口。签收范围是**单机多实例**：虚拟槽、Outbox + Relay + 独立 Worker、跨实例幂等、共享产物跨 API 读取、故障恢复、备份还原与配置回退，全部在协议桩执行器下验证。

复审确认的关键点：原 messageId 补派成立（同一 attempt）、条件更新恰好影响 1 行、`runId` 与 `attempt=1` 不变、Python 仅启动 1 次、任务 `success` 且进度 100%、消费账本仅 1 条成功终态；候选 CI `48266731276` 沿用，未重跑全套测试（本轮只改探针与文档）。

不在本次签收范围内、属独立验证：跨物理机高可用、真实多 GPU 多实例、真实训练时长与算法效果对比（论文实验阶段单独验收）；M4-04 的人工口述彩排留到答辩准备阶段完成，不影响工程签收结论。

本轮只改交付文档与脱敏证据，未改源码、配置和用户数据；未打 Tag。

## 证据摘要

| 验收项 | 结果 | 关键证据 |
| --- | --- | --- |
| M4-01 | 通过（复用） | 干净检出 `tmp/m4-clean-c6c0939` 启动默认 Rabbit 单 Worker，任务 `2130600190392467458` 完成 `pending -> success`，报告与清洗产物可读；双 API/双 Worker 演练后 `31110–31114` 全部释放。证据目录 `tmp/m4-default-stack-2026120910` |
| M4-02 | 通过 | 数据库恢复（52 表/2.68 s）、共享产物恢复（8 文件/324 B，逐文件 SHA-256 一致）、业务接口读取与跨用户 403、三类在途记录处置、同 attempt 补派、Rabbit 单 Worker → 显式 `db/api` 回退。现场 `tmp/m4-final-20261210`，脱敏归档 [`evidence/m4-20261210/`](evidence/m4-20261210/README.md) |
| M4-03 | 通过（复用） | 候选 CI `48266731276` 五 Job 全绿；本地 426 单测、150/150 集成、Python 12/12、前端构建、部署脚本回归与 `git diff --check` 通过；本轮无源码改动，证据未失效 |
| M4-04 | 通过（工程走查） | 十分钟路线 6 步实跑合计 **28.43 s**（不含讲解），覆盖同键重放、Outbox 发布确认异常、API 故障切换、双槽并发；Worker 失联与槽位恢复复用 M3-06 已签收证据（34/34）。证据 `tmp/m4-final-20261210/demo-walkthrough/` |

## M4-02 细则

### 1. 数据库恢复（复用既有备份证据）

- 备份：`tmp/m4-backup-fixture-20261209.sql`，757,937 B，SHA-256 `22D819…77C3D`，生成时间点 2026-12-09。
- 恢复目标：新 schema `security_model_r4_m4restore_if_20261210`，独立 StateRoot `tmp/m4-final-20261210/restore-inflight`，独立 vhost `security_model_r4_m4restore_final_20261210`，独立端口 `31281/31282`。
- 恢复结果：52 张表，耗时 **2,678 ms**；关键行与备份一致——4 条历史任务（`1`、`2` `success`；`3`、`4` `failed`）、1 条 `published` Outbox（task 1 / attempt 1 / `publish_attempts=1`）、1 条 `pending` 意图（task 1）、1 条 `running` 导出（task 1 / progress 30）、0 条活跃租约。
- 隔离确认：启动前逐项设置 schema、vhost、StateRoot、端口与队列名；演练期间 MySQL 只出现 `security_model_r4_*` 隔离库操作，未访问用户业务库，未复用候选/生产配置与队列。

### 2. 共享产物备份与恢复

- 源：`tmp/m4-m3-stack-2026120910/shared-artifacts`（M3-07 演练产物，只读保留）。
- 新增隔离备份副本与恢复副本：`tmp/m4-final-20261210/restore-artifacts/backup`、`…/restored`，按「源 → 备份 → 恢复」两跳复制。
- 清单对比（`artifact-restore-summary.json`）：源与恢复均为 **8 个文件 / 324 B**，相对路径集合完全一致，逐文件 SHA-256 全部一致（`sourceVsRestored.sameFileSet=true`、`sameBytes=true`、`allSha256Match=true`）。
- 非空文件摘要：`task-2130601300754718721/…/attempt-1/preview.png` 70 B `4977909…e1581`、`stdout.log` 92 B `7FDCC87…DFBC9`；`task-2130601301140578305/…/attempt-1/preview.png` 70 B `4977909…e1581`、`stdout.log` 92 B `B77C282…FBEC19`。
- 恢复库：由 `security_model_r4_m4_m3_20261209` 逻辑备份（788,833 B，SHA-256 `4089A1…`）恢复到新 schema `security_model_r4_m4restore_art_20261210`，耗时 **2,393 ms**，52 表、6 任务、2 Outbox、2 意图、4 用户，与源库逐项一致。
- 恢复手册步骤：把恢复库中 `cleaning_result` 记录的产物根从源目录改写为恢复目录（实测改写 2 行）。未改写时接口按记录中的源路径解析，灾难场景下源目录不可用即无法预览；因此「改写产物根」是本轮确认的必要恢复动作。

### 3. 恢复后业务接口读取与跨用户拒绝

- `GET /api/pre-defense/report/2130601300754718721` → `200`；`recordedArtifactRoot` 指向恢复目录 `…/restore-artifacts/restored/task-2130601300754718721/…/attempt-1`。
- `GET /api/pre-defense/artifact-preview/2130601300754718721?artifactPath=…` → `200`，70 B，SHA-256 `4977909…e1581`，与恢复清单逐字节一致。
- 同任务同接口换用另一个普通账号 → 报告 `403`、预览 `403`，跨用户拒绝成立。

### 4. 在途记录处置

| 记录 | 处置前（备份点） | 处置后 | 是否重复执行 |
| --- | --- | --- | --- |
| `published` 未消费 Outbox（task 1 / messageId `…` / attempt 1） | `published`，`publish_attempts=1` | 保持 `published`，未重投；消费账本 0 行；task 1 `attempt=1` 不变 | 否（终态任务不重投） |
| 悬挂意图（task 1 / attempt 1 / 无账本） | `pending` | `abandoned`，`DISPATCH_TASK_NOT_RUNNING`（2026-12-10 09:56:08，Worker pending 扫描） | 否 |
| 在途导出（task 1 / progress 30） | `running` | `failed`，`EXPORT_INTERRUPTED`（`update_time=2026-12-10 09:48:40`），未生成 ZIP | 否 |

### 5. 丢失投递消息后的对账补派（同一 attempt，2026-12-10 定向补跑通过）

- 选定方案：Broker 队列内容不在备份范围，故不做「队列从备份点恢复」，而采用**账本对账 + 按原 messageId 重投**。判定条件为「Outbox `published` + 消费账本无该 messageId 行 + 任务仍 `running` 且 runId/attempt 与 Outbox 一致」。
- 前置对齐：本轮先在隔离环境把 API 与 Worker 的 `fingerprint-workspace` 统一为 `m4-restore-local/security_model_r4_m4restore_if_20261210`；不对齐时的失败模式已在上一轮实测为 `DISPATCH_SNAPSHOT_CHANGED`（见「残余风险」第 2 条），本轮不再重复踩。
- 演练任务 `2130843424855232514`（runId `a78ab351-226c-4c9e-8852-2baba01949c0`、attempt 1、messageId `c7a6b0fb-fb58-4aaa-bca9-8a2110389890`）：Worker 停止时创建并显式启动 → Outbox `published`、`publish_attempts=1`、投递队列 `ready=1 / consumers=0`；首次发布确认时间 `09:53:58.944`。随后清空该队列模拟消息丢失（`ready=0`），任务保持 `running`、attempt 仍为 1、Python 0 次。
- 探针加严（`tmp/m4-final-20261210/scripts/03-inflight-dispositions.py` 的 `strict-republish`）：执行 UPDATE 前逐项断言——任务 `status=running`、`current_run_id`/`current_attempt` 与目标一致、该 run/attempt 恰好 1 条意图且 1 条 Outbox、Outbox `published`、该 messageId 消费账本 0 行、队列 `ready=0`；任一不满足即中止并落盘证据。
- 补派动作：`UPDATE … WHERE outbox_id=5 AND task_id=2130843424855232514 AND run_id='a78ab351-…' AND attempt=1 AND status='published'`，同时置 `status=failed`、`next_at=now+1s`、`last_error=M4RESTORE_LEDGER_REPUBLISH_STRICT`，并断言 **`row_count()=1`**（实测 1 行）。Relay 以同一 messageId 重投，`09:55:17.729` 发布确认成功（同一 `businessMessageId`），`publish_attempts` 由 1 变 2。
- 执行结果：`09:55:17.847` Worker `worker-m4-restore-w1` / `m4-restore-slot-a` 启动 Python（pid 12232），`09:55:20.856` 结束；任务 `success`、`progress=100`、**`current_run_id` 未变、`current_attempt` 仍为 1**（`update_time=09:55:20`）。
- 断言汇总（`restore-inflight/republish-strict.json`，`passed=true`）：`taskSuccess`、`runIdUnchanged`、`attemptUnchanged`、`pythonStartedOnce`、`singleTerminalSuccessLedger`、`affectedExactlyOneRow` 六项全部为 true；该 messageId 消费账本恰好 1 条 `terminal / success / TASK_SUCCESS`，未见重复执行。
- 历史说明：上一轮（2026-12-10 上午）因 API 与 Worker 的 `fingerprint-workspace` 不一致，首次重投被以 `DISPATCH_SNAPSHOT_CHANGED` 拒绝，靠用户显式重试到 attempt 3 才成功，因此「同一执行轮次内完成补派」当时未成立；本轮定向补跑把该缺口补齐，同轮次结论以本节为准。

### 6. Rabbit 单 Worker → 显式 db/api 回退

- 冻结写入并排空后用 `R4.DrainCheck.ps1` 判定 **pass=true**（`runningTasks=0`、`intentActive=0`、`outbox.unpublished=0`、`dead=0`、`activeLeases=0`、工作队列与 4 个重试队列 `ready=0/unacked=0`），证据 `restore-artifacts/drain-before-rollback.json`。
- 停止 Rabbit 拓扑：节点 `r4test@localhost` 正常关闭，`5673`、`15672` 停止监听；再以 `db/api` 启动同一隔离库（`restore-artifacts/db-start-params.json`）。
- 回退后核对（`restore-artifacts/db-rollback-verify.json`）：`mode=db`、`role=api`、`workerConsumerStarted=false`、`workerOwned=false`；历史任务 `2130601300754718721` 报告 `200`、预览 `200`（SHA 与恢复清单一致）；新任务 `2130831213969571841` 创建 `pending` → 显式启动 `200` → `success`、`progress=100`、`attempt=1`、产物写入恢复目录；无 Rabbit Worker 消费。
- 停止后核对：`31381`、`31382`、`5673`、`15672` 均无监听，无残留 Java 进程。

## M4-04 细则

十分钟路线的工程计时走查（拓扑：LB `31480` + API `31481/31482` + Worker `31483/31484`，schema `security_model_r4_m4demo_20261210`），明细见 `demo-walkthrough/walkthrough-timing.json`：

| 步骤 | 内容 | 耗时 | 关键结果 |
| --- | --- | --- | --- |
| 01 | 拓扑事实 | 0.10 s | 两台 API `mode=rabbit`、`workerConsumerStarted=false`（消费者只在 Worker） |
| 02 | 同键重放（创建） | 0.24 s | 同一 `Idempotency-Key` 两次均 `201` 且返回同一 `taskId`，任务表 1 行 |
| 03 | 同键重放（启动）→ 执行 | 5.60 s | 两次启动同键，`attempt=1`、`success`，1 条 Outbox、1 条意图、1 条 `terminal/success` 账本、Python 1 次 |
| 04 | 账本/Outbox 视图 | 0.03 s | `outboxNew=0`、`outboxDead=0`、`consumptionProcessing=0` |
| 05 | API 故障切换 | 4.62 s | 停止 api-a 后 api-b 报告稳定摘要一致、预览 `200`、跨用户 `403` |
| 06 | 双 Worker / 双虚拟槽 | 16.55 s | 两个任务由 `worker-m3-w1/m3-slot-a` 与 `worker-m3-w2/m3-slot-b` 在 0.215 s 内分别启动，均 `success`，槽位与 Worker 各 2 个 |

Outbox 发布确认异常（`demo-walkthrough/outbox-anomaly.json`）：Rabbit 节点停机后创建并显式启动任务 `2130834695518769153`，`09:19:23.944`（attempt 1，退避 5 s）与 `09:19:30.006`（attempt 2，退避 30 s）两次 `RABBIT_PUBLISH_FAILED`；节点恢复后 `09:20:00.426` 第 3 次发布确认成功，`09:20:00.533` 单次执行结束于 `09:20:03.553`，任务 `success`、`attempt=1`、账本仅 1 条 `terminal/success`。

Worker 失联与槽位恢复：复用 [38-m3-06-acceptance.md](38-m3-06-acceptance.md)（34/34 断言、`passed=true`；W1 数据库断连 10 分钟、归属租约丢失停消费、恢复后 `scheduled` 扫描与槽位隔离解除），原始现场 `tmp/deploy-stack/security_model_r4_m3_20261209g/m3-06-outage/`。该证据属于 M3-06 签收范围，不是本轮重跑。

人工口述彩排：留到**答辩准备阶段**完成（本轮完成的是可复现的工程计时走查，讲解节奏与投屏演示未做人工彩排）。该事项不阻断工程签收。

## 复审结论与归档证据

- 复审结论（2026-12-10）：**通过，M4 签收**；此前列出的唯一 P1「同一执行轮次、消息丢失 → 同 messageId 补派 → 原 attempt 执行成功」已由 §5 的定向补跑关闭，未发现新的签收阻断项。
- 复审依据的关键事实：原 messageId 补派、带 `task_id/run_id/attempt` 约束的条件更新恰好影响 1 行、`runId` 与 `attempt=1` 不变、Python 仅启动 1 次、任务 `success` / `progress=100`、账本仅 1 条 `terminal/success`；候选 CI 沿用 `48266731276`，未重跑整套 M4。
- 脱敏归档证据：[`evidence/m4-20261210/`](evidence/m4-20261210/README.md)，入口清单 `evidence/m4-20261210/manifest.json`（18 个文件，含相对路径、字节数与 SHA-256，并记录对应 `tmp` 原始路径与原始摘要）。核心文件：`republish-strict.json`、`snapshots/strict-before-republish.json`、`snapshots/strict-after-republish.json`、`strict-cleanup.json`、`drain-before-rollback.json`、`db-rollback-verify.json`、`artifact-restore-summary.json`、`api-read-{before,after}-remap.json`、`walkthrough-timing.json`、`outbox-anomaly.json`、`topology.json`。
- 未归档内容仍只保留在 `tmp/m4-final-20261210/`（未删除、未修改）：逻辑备份 `m3-schema-backup.sql`（788,833 B）、`secrets.json` / `jwt-secret.txt`、各实例进程日志、`state-*.json`、产物二进制副本与探针脚本；清单见归档目录 `README.md` 的「未归档的大文件」。

## 残余风险

1. 没有运维级「补派」接口：`published` 未消费只能靠账本对账后做 DB 级重投（本轮已实测可行），建议后续补一个受审计的补派入口。
2. API 与 Worker 必须共享同一 `fingerprint-workspace`，否则消费端以 `DISPATCH_SNAPSHOT_CHANGED` 拒绝；启动模板和运行手册需固定该参数（本轮已实证该失败模式及其修复）。
3. 共享产物恢复后必须把 `cleaning_result` 中的产物根改写为恢复目录，否则接口会继续解析源路径；该步骤应写入恢复手册。
4. `Start-SecurityModelM3.ps1` 在本机把 `python` 解析为 WindowsApps 别名时 `Get-Command` 的 `Source` 为空，需显式传 `-PythonExecutable`（本机为 `C:\Users\Jin\AppData\Local\Programs\Python\Python38\python.exe`）。
5. 演练均为协议桩执行器（`m3_01_stub.py`，3 s），不代表真实训练时长、真实 GPU 多实例或跨物理机高可用。

## 清理状态

- 隔离 schema 保留以供复核：`security_model_r4_m4restore_if_20261210`（含定向补跑任务 `2130843424855232514`，共 6 条任务）、`security_model_r4_m4restore_art_20261210`、`security_model_r4_m4demo_20261210`；备份夹具 schema、`m4-m3-stack/shared-artifacts` 源目录未删除、未修改。
- 所有演练进程已停止：`5673/15672/31281/31282/31381/31382/31480–31484` 无监听，无残留 Java / Erlang 进程；RabbitMQ 节点 `r4test@localhost` 已正常关闭，数据目录保留。定向补跑收尾核对见 `tmp/m4-final-20261210/restore-inflight/strict-cleanup.json`（`listeningPorts=[]`、`javaProcesses=0`、`retainedTasks=6`）。
- 凭据：本轮使用独立 `tmp/m4-final-20261210/secrets.json` 与临时 JWT，未改动既有凭据；演练账号只建在隔离库内。
- 源码与工作树：本轮不涉及源码与脚本改动，`migration-backend/frontend/algorithm-runtime/scripts/sql` 无差异；文档与脱敏证据随 `docs(m4): record M4 sign-off baseline c6c0939` 提交并推送到 `feature/m3-dual-worker`，`git diff --check` 通过（仅 CRLF 提示），未创建 Tag。
- 用户数据：未访问用户业务库，未删除 `tmp` 原始证据与隔离 schema。

## 后续阶段

工程签收后按开发计划接入首个防御算法（现有 Python 执行器契约），以真实 CIFAR-10/CIFAR-100 数据、固定随机种子、参数快照和报告导出开展论文实验；算法效果验收独立于本次工程交付验收。
