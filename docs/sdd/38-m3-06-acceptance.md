# M3-06 单 Worker 数据库断连 10 分钟验收记录

- 日期：2026-12-09
- 起点基线：`10217d0`（M3-05 签收基线）
- 验收矩阵条目：`30-reliable-multi-instance-development-plan.md` 第 144 行
- 原始记录：`38-m3-06-acceptance.json`（机器可读汇总）、探针原始输出 `tmp/m3-06-acceptance6.json`、`tmp/deploy-stack/security_model_r4_m3_20261209g/m3-06-outage/`（双 Worker 日志、进程事件、`state.json`、`topology.json`）、代理事件 `events.jsonl`
- 判定：**复审通过；34/34 断言通过**，`passed=true`
- 验收基线：`b91c2c0`（文档与证据提交，CI 五个 Job 全绿）
- 实现提交：`3d616c1`（起点基线 `10217d0`）
- CI：`3d616c1` 的 `Migration Quality` 五个 Job 全绿（`backend` / `python` / `frontend` / `init-scripts` / `deployment-scripts`），run `48234802522`；记录 CI 的文档提交另见第 9 节。

## 1. 演练范围

同机双 JVM（`worker-m3-w1` / `worker-m3-w2`）、虚拟槽（`m3-slot-a` / `m3-slot-b`）、桩执行器（`m3_01_stub.py`，`StubSeconds=60`），Rabbit 模式，schema `security_model_r4_m3_20261209g`，vhost `security_model_r4_m3clean5_20261208`。端口：LB `31080`、API A `31081`、API B `31082`、W1 `31083`、W2 `31084`。

只有 W1 经可切断的 TCP 代理（`scripts/dev/m3_mysql_proxy.py`，`13306 → 3306`）连 MySQL；两个 API 与 W2 直连 `3306`。故障注入即「持续 10 分钟只切断 W1→MySQL」，不停止 W1 进程、不动 W2。

有界接收批次按 `application.yml` 的既有配置生效：`prefetch=1`、`intent scan-batch-size=20`、`outbox batch-size=5`、`pending-expire-seconds=300`。

本次签收范围仅覆盖「同机双 Worker + 虚拟槽 + 桩执行器下的单 Worker 数据库断连恢复」，不包含真实 GPU 执行、跨物理机断连或真实训练进程。

## 2. 本轮修复：释放租约时不能留下永久隔离标记

第 3 次试跑暴露一处阻断缺陷：W1 恢复数据库连接后**永久不再消费**。现场为 `dispatchReady=false`、`workerConsumerStarted=false`，持续 10 分钟以上。

根因链：worker 在进程确认退出后对受害者租约发起 `pendingReleases` 重试，重试落在按 `lease_token` 释放的 SQL 上；该 SQL 只清 `owner` 字段、不清隔离位，于是「租约已释放」与「`blocked_at` 仍在」并存。`DispatchRecoveryCoordinator.blockedSlots()` 只要看到未释放行与隔离位就判定 `safeToConsume=false`，调度门被这行陈旧标记永久关闭。

修复（只改这一处语义，不重开已签收范围）：

- `GpuLeaseMapper.release`（按 token 释放）在置 `released_at` 的同时清 `blocked_at = NULL, blocked_reason = NULL`，避免「释放了 owner 却留下隔离位」。
- 新增 `GpuLeaseMapper.unblockReleased(slotId)`（仅 `released_at IS NOT NULL` 才清标记）与 `GpuLeaseService.clearReleasedBlock(slotId)`，`GpuLeaseBlockedProbe.probe()` 对已释放行先清陈旧标记再跳过进程探测，日志 `GPU 槽位隔离标记已清理`。
- `DispatchRecoveryCoordinator.blockedSlots()` 追加 `filter(lease -> lease.getReleasedAt() == null)`：已释放行不再长期关闭调度门。
- 回归：`GpuLeaseMySqlIT` 新增 `releaseByTokenClearsQuarantineSoTheSlotIsNotLost`、`leftoverBlockMarkerOnAReleasedRowIsClearedBeforeItBlocksTheGate`；`GpuLeaseBlockedProbeTest` 新增 `clearsTheMarkerWhenTheRowNoLongerOwnsAnExecution`。

门禁：`mvn -o -f migration-backend/pom.xml test` 通过；`-Pmysql-it verify` 为 **150 例 / 0 失败 / 12 跳过 / BUILD SUCCESS**（含 2 例新集成）。

修复后同一演练的恢复时延由「永久不消费」变为 **4.99 秒**重新开放消费，且不再依赖人工干预。

## 3. 演练步骤与可复现命令

1. 初始化隔离库：`pwsh -File scripts/r4/R4.PrepareDatabase.ps1 -SchemaName security_model_r4_m3_20261209g`（成功输出 `tables=52`）。
2. 启动代理（`forward` 起始）：`python scripts/dev/m3_mysql_proxy.py --listen-port 13306 --target-port 3306 --control control.txt --events events.jsonl --state state.json`。
3. 起栈（必须带 `-Worker1DbPort 13306`，后台运行）：
   `pwsh -File scripts/dev/Start-SecurityModelM3.ps1 -Topology DualSlot -SchemaName security_model_r4_m3_20261209g -Worker1DbPort 13306 -StateRoot tmp/deploy-stack/security_model_r4_m3_20261209g/m3-06-outage`（其余参数与 M3-05 相同：`StubSeconds=60`、`WorkerClaimSeconds=15`、`GpuLeaseTtlSeconds=25`、`GpuHeartbeatMs=5000`、`GpuBlockedProbeMs=8000`、`OwnershipHeartbeatMs=5000`）。
4. 跑探针：`python scripts/dev/m3_06_acceptance.py`，环境变量 `M3_STATE_ROOT`、`M3_DB=security_model_r4_m3_20261209g`、`M3_PROXY_{CONTROL,STATE,EVENTS}`、`M3_OUT=tmp/m3-06-acceptance6.json`。
5. 探针自行完成：提交 V0 → 等 W1 在槽 A 起桩 → 写 `sever` → 600 秒内每 30 秒采样并每 30 秒提交一条 → 窗口结束补「配额压力」提交直到出现拒绝 → 写 `forward` → 120 秒内判定可解释 → 排空 → 提交新任务要求回到槽 A → 停栈。

## 4. 时间线（本机 +08:00）

| 时刻 | 事件 | 证据 |
| --- | --- | --- |
| 12:56:19.6 | 栈就绪，W2 启动恢复扫描 `scanned=0, safeToConsume=true` | `worker-2.log` |
| 12:56:42.738 | V0（`2130527027650486274`）在槽 A 取得租约 `fencing_token=1`、`lease_token=206a3f33…` | `leaseBeforeSever` |
| 12:56:43.144 | W1 启动桩进程 pid `13152`（本任务唯一一次 Python 启动） | `worker-1-events.jsonl` `event=start` |
| 12:56:47.385 | 代理写 `sever`：关闭 5 条活动连接并拒绝新建 | `events.jsonl` `event=sever` |
| 12:56:51.5 | `/api/observability/dispatch` 返回 **503**，判定断链生效（4.08 秒） | `severDetected` |
| 12:57:43.152 | 桩 60 秒结束、进程退出（**断链期间 Python 存活 55.8 秒**） | `worker-1-events.jsonl` `event=end` |
| 12:57:44.1 | W1 归属租约丢失，停止消费并关闭调度门（窗口内 3 次丢锁、2 次关闸） | `Worker 归属租约已丢失，停止消费并关闭调度门` |
| 12:57:55.764 | 该轮重投被 **W2** 消费：执行状态无法证实 → 槽 A 置 `blocked_at / EXECUTION_UNPROVEN`，任务显式收敛 `failed / DISPATCH_UNCERTAIN_RECOVERY`，意图 `abandoned` | `sys_gpu_lease.blocked_at`、`cleaning_result.finished_at=12:57:55.771`、`sys_task_dispatch_intent` |
| 12:58:03 → 13:06:51.9 | W2 侧 `GPU 槽位仍隔离 … outcome=UNKNOWN` 共 **67** 行；槽 A 全程不可被任何任务领取 | `worker-2.log` |
| 13:06:53.130 | 代理写 `forward`；实测断链 **605.7 秒**（探针名义窗口 600 s） | `events.jsonl`、`outageActualSeconds` |
| 13:06:54.948 | W1 依据本地进程记录 `outcome=EXITED` 记 `GPU 槽位隔离解除`（恢复后 **1.91 秒**） | `worker-1.log` |
| 13:06:57.312 | W1 重新取得归属租约 | `Worker 归属租约已取得` |
| 13:06:57.385 | 恢复扫描 `scanned=10, replayed=0, converged=9, deferred=1, errors=0, safeToConsume=true, quarantined=0` | `worker-1.log` |
| 13:06:57.390 | 消费重新开放（探针以 13:06:53.039 确认为起点计 **4.99 秒**；以代理实际切回 13:06:53.130 计 **4.26 秒**，门禁 120 秒） | `workerRecoveredWithinBudget` |
| 13:06:57.417 | 排队中的 `2130528378354786305` 在槽 A 取得租约 `fencing_token=2` | `slotAAfterRecovery` |
| 13:12:01 | 19 条受理任务全部终态，队列 0、配额 0/0、开放意图 0 | `drained` |
| 13:12:2x | 恢复后新任务 `2130530900142317569` 在 W1 槽 A 启动（`fencing_token=7`）并成功 | `slotAReusedAfterRecovery` |
| 13:13:05 | 停栈完成（9.2 秒），端口释放 | `stopped` |

## 5. 账目：积压、配额、隔离与终态

故障窗口内每 30 秒采样（`samples[]`），下表为代表性切片：

| 时刻 | 链路 | 队列深度 | 意图 open | 账本 open | 配额占用 | 槽 A | 槽 B |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 12:56:37 | forward | 0 | 0 | 0 | 0 | 空闲 | 空闲 |
| 12:57:21 | sever | 2 | 2 | 2 | 2 | V0 `fencing=1` | `fencing=1` |
| 12:57:52 | sever | 2 | 1 | 1 | 1 | V0 + `EXECUTION_UNPROVEN` | `fencing=2` |
| 13:01:23 | sever | 6 | 5 | 1 | 5 | V0 隔离中 | `fencing=5` |
| 13:06:25 | sever | 10 | 10 | 1 | 10 | V0 隔离中 | `fencing=10` |
| 13:06:58 | forward | 10 | 10 | 2 | 10 | `fencing=2`（新任务） | `fencing=11` |
| 13:12:01 | forward | 0 | 0 | 0 | 0 | `fencing=6`，已释放 | `fencing=14`，已释放 |

- **配额**：`sys_task_quota_capacity` 峰值 `global=10 / user:1=10`，与系统上限 10 相等，**未越界**。第 20 条提交 `create=201`、`start=400`、`code=TASK_QUOTA_EXCEEDED`（「当前运行任务数已达到系统上限 10」）；窗口末补的 1 次配额压力提交同样返回该 code。两条拒绝均在 `KNOWN_REJECT_CODES` 内，无 5xx、无未知码。
- **积压**：队列深度 0→10（W1 侧 `prefetch=1` 只持 1 条，其余留在共享队列，W2 每约 60 秒取走下一条），数据库侧开放意图 0→10；outbox 表累计 21 行且 `outboxOpen` **全程为 0**（无未发布残留）。恢复后 308 秒内积压清零。
- **隔离**：槽 A 在 `12:57:55.764` 被置 `EXECUTION_UNPROVEN` 后，直到 `13:06:54.948` 才解除；期间采样中槽 A 的 `taskId` 始终为 V0，`slotANeverLeasedElsewhere=true`，W2 只使用槽 B。
- **健康 Worker**：W2 在断链窗口内完成 **10** 条任务（12:56:55 → 13:06:00，每分钟 1 条，槽 B `fencing_token` 1→10，各自独立 pid）。
- **终态**：`m3-06-%` 任务 23 条 = 20 `success` + 1 `failed`（V0）+ 2 `pending`（见第 8 节归属）。消费账本 21 条全部 `terminal`；意图 20 条 `submitted`（已投递终态）、1 条 `abandoned`（V0，`DISPATCH_UNCERTAIN_RECOVERY`）、0 条 `pending/submitting`。

## 6. 恢复后的正确性

- **迟到写回**：以旧租约（`206a3f33…`）注入 `status='success'` 的结果写回与释放请求，各影响 **0 行**；V0 在注入后仍为 `failed`，`cleaning_result` 未被覆盖。
- **槽位复用**：槽 A 的重新领取发生在 W1 记录 `outcome=EXITED` 之后（退出 `12:57:43.152` → 解除 `13:06:54.948` → 复用 `13:06:57.417`）。探针把「退出 → 首次重新领取」记为 **554.26 秒**，其中绝大部分是体制要求的剩余故障窗口（解除只能在数据库可读后发生），不是恢复后延迟。
- **无重复执行**：21 条被执行的轮次各只有 1 次 `start` 事件、1 条消费账本、`attempt=1`；`noDuplicateExecution` 无任何多启动任务。
- **恢复后继续处理**：新任务 `2130530900142317569` 在 W1 槽 A 以 `fencing_token=7` 成功，`slotAReuseSucceeded=true`。

## 7. 断言结果（34/34）

| 断言 | 结果 | 观测值 |
| --- | --- | --- |
| `proxyScopedToW1` | 通过 | W1 `dbPort=13306`，W2 `3306` |
| `bothWorkersReadyAtStart` | 通过 | 两 Worker `readiness UP`、调度就绪 |
| `victimStartedOnW1` | 通过 | pid `13152` |
| `victimLeaseOnSlotA` | 通过 | `fencing_token=1`，token `206a3f33…` |
| `victimAliveBeforeSever` | 通过 | 断链前 pid 存活 |
| `severDetected` | 通过 | 4.08 s，HTTP 503 |
| `outageWindowHeld` | 通过 | 探针窗口 600.24 s；代理实测断链 605.7 s |
| `workerRecoveredWithinBudget` | 通过 | 4.99 s（以代理切回计 4.26 s）≤ 120 s |
| `slotAExplainableAfterRecovery` | 通过 | `superseded-by-higher-fencing`，`fencing=2` |
| `slotReleasedOnlyAfterExitEvidence` | 通过 | 退出 `12:57:43.152` → 复用 `13:06:57.417` |
| `lateWritebackRejected` | 通过 | 0 行 |
| `lateReleaseRejected` | 通过 | 0 行 |
| `victimNotOverwrittenAsSuccess` | 通过 | 仍 `failed` |
| `slotAReusedAfterRecovery` | 通过 | `2130530900142317569`，`fencing=7` |
| `slotAReuseFencingIncreased` | 通过 | `fencing=7 ≥ 2` |
| `slotAReuseSucceeded` | 通过 | `success` |
| `slotANeverLeasedElsewhere` | 通过 | 隔离期槽 A 只属于 V0 |
| `slotBlockedDuringOutage` | 通过 | `blocked_at=12:57:55.764`，`EXECUTION_UNPROVEN` |
| `healthyWorkerProcessedDuringOutage` | 通过 | W2 恢复前完成 10 条 |
| `quotaNeverExceeded` | 通过 | 峰值 10 ≤ 上限 10 |
| `rejectionsExplainable` | 通过 | 2 条，均为 `TASK_QUOTA_EXCEEDED`（400） |
| `backpressureObserved` | 通过 | 出现显式拒绝而非静默丢弃 |
| `noDuplicateExecution` | 通过 | 无多启动任务 |
| `attemptsStayedOne` | 通过 | 21 条全为 1 |
| `singleLedgerPerTask` | 通过 | 每任务 1 条账本 |
| `allTasksTerminal` | 通过 | 20 `success` / 1 `failed` / 2 `pending`（未启动） |
| `noUnreleasedLease` | 通过 | 两槽均已释放且 `blocked_at` 为空 |
| `quotaRecycled` | 通过 | `global=0 / user:1=0` |
| `noUnknownRunning` | 通过 | 无 `running` 残留 |
| `victimConvergedUncertain` | 通过 | `failed / DISPATCH_UNCERTAIN_RECOVERY`，`attempt=1` |
| `victimNoSecondExecution` | 通过 | 启动 1 次，pid `13152` |
| `holdObservedByHealthyWorker` | 通过 | W2 `仍隔离` 67 行 |
| `ownershipClosedDuringOutage` | 通过 | 断链期关闭调度门 2 次 |
| `recoveryScanConverged` | 通过 | `safeToConsume=true`，`quarantined=0` |

## 8. 按复审阻断口径逐项对应

| 阻断项 | 本轮结论 |
| --- | --- |
| 重复执行 | 不成立。21 条执行轮次各 1 次启动、1 条账本、`attempt=1`；V0 未被第二次启动 |
| 陈旧写入成功 | 不成立。旧 token 的结果写回与释放均 0 行，V0 未被覆盖为 `success` |
| 槽位或配额泄漏 | 不成立。两槽 `released_at` 有值且无隔离位，配额回落到 0/0，开放意图 0 |
| 槽位提前复用 | 不成立。槽 A 在断链期始终归属 V0，解除发生在 `EXITED` 证据之后 |
| 健康 Worker 无法继续处理 | 不成立。W2 在窗口内完成 10 条，恢复后继续处理 |
| 足以改变结论的证据缺口 | 无。时间线、采样、日志、DB 四类证据相互吻合；`scanned=10` 与 10 条开放意图一致 |

登记但不阻断的两项：

1. 两条被 `start` 以 `TASK_QUOTA_EXCEEDED` 拒绝的任务（`2130529514243612674`、`2130529570417926145`）停在 `pending`，`current_attempt=NULL`、无租约、从未启动 Python、不占配额。归属：配额拒绝的显式残留；处置：由人工经 API 取消或清理，不计入本轮终态统计。该行为与 M3-05 已登记的同类观察一致，是否需要「拒绝即回收」由后续阶段决定。
2. 意图表 `submitted` 为已投递终态（`pending → submitting → submitted`），因此恢复扫描不计入积压；`intentsOpen` 只统计 `pending/submitting`。该口径本轮已修正到探针里。

## 9. 门禁、试跑与 CI

- 单元测试：`mvn -o -f migration-backend/pom.xml test` 通过。
- 集成测试：`-Pmysql-it verify` 150 例 / 0 失败 / 12 跳过 / BUILD SUCCESS（含 2 例新集成）。
- 演练共 6 次运行，前 5 次均为工具或产品问题，未作为证据：
  1. 作废：`severDetected` 只认 `dispatchReady is False`，而断链后观测接口直接 503。
  2. 作废：探针 `db_snapshot()` 租约查询漏选 `lease_token`，迟到写回段 `KeyError`。
  3. 作废：暴露第 2 节的阻断缺陷（恢复后永久不消费），并误判占位行 `default-gpu-0`。
  4. 通过全部断言，但两处派生指标口径有误（`slotRelease` 用最后一次 `released_at` 作锚点；`intentsOpen` 把 `submitted` 计入积压）。
  5. 作废：`mysql` 客户端输出按 UTF-8 严格解码，遇到存量中文错误信息抛 `UnicodeDecodeError`。
  6. 有效：本文全部数据来自该次运行，34/34 通过。
- CI：`3d616c1` 的 `Migration Quality` run `48234802522` 五个 Job 全绿（`backend` / `python` / `frontend` / `init-scripts` / `deployment-scripts`）。
- 记录 CI 的文档提交 `406a8f5` 触发过一次 `deployment-scripts` 瞬时失败：该 Job 在 25 秒内退出，失败步骤为 `Verify LDD acceptance run script with fake HTTP`（`scripts/dev/Test-LddAcceptanceRun.ps1`，不依赖本次改动的文件），同一脚本内容在 `3d616c1` 通过，其余 4 个 Job 仍全绿。该失败与 M3-06 改动无关，按环境抖动处理并重跑；重跑 run `6ec50cc` 的 `deployment-scripts` 重跑记录见下条。
- 重跑：空提交不触发 `paths` 过滤，故以本文档定稿提交 `b91c2c0` 作为重跑载体，结果五个 Job 全绿，run `48242415525`。同类瞬时失败在本分支已有先例（`862fed8` 的 run `47996085936`）。

## 10. 限制

- 桩执行器与虚拟槽：不覆盖真实 GPU 训练进程、`nvidia-smi` 绑定与显存隔离。
- 单机部署：不覆盖跨物理机、容器编排层或网络分区下的恢复语义。
- 断链由 TCP 代理注入，等价于「MySQL 不可达」，不覆盖慢查询、锁等待、半开连接等退化形态。
- 恢复时延口径以上述观测点为准，不代表生产规模下的 SLA；队列与配额为单 schema、单用户（`user:1`）。
