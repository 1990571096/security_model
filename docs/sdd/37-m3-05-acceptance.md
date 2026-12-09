# M3-05 取消演练验收记录

- 日期：2026-12-09
- 起点基线：`36973c0`（M3-04 签收基线）
- 验收矩阵条目：`30-reliable-multi-instance-development-plan.md` 第 143 行
- 原始记录：`37-m3-05-acceptance.json`（探针输出）、`tmp/deploy-stack/security_model_r4_m3_20261209b/m3-05-cancel/`（双 Worker 日志、进程事件、`state.json`）
- 判定：**20/20 断言通过**，`passed=true`
- CI：`d64efe6` 的 `Migration Quality` 五个 Job 全绿（`backend` / `python` / `frontend` / `init-scripts` / `deployment-scripts`），run `48205502254`

## 1. 演练范围

同机双 JVM（`worker-m3-w1` / `worker-m3-w2`）、虚拟槽（`m3-slot-a` / `m3-slot-b`）、桩执行器（`m3_01_stub.py`，`StubSeconds=60`），Rabbit 模式，schema `security_model_r4_m3_20261209b`，vhost `security_model_r4_m3clean5_20261208`。盘点：LB `31080`、API A `31081`、API B `31082`、W1 `31083`、W2 `31084`。

本次签收范围仅覆盖「同机双 Worker + 虚拟槽 + 桩执行器下的用户取消」，不等于真实 GPU 多实例取消，也不等于跨物理机取消。

## 2. 本轮修复：取消巡检不再依赖全局「最新 N 条」

原实现（`WorkerCancellationMonitor.scan`，`PreDefenseTaskMapper.findCanceledSince`）每轮取 `status='canceled'` 按 `update_time DESC` 的最新 50 条全局记录，再与本机执行集合求交。当本机目标被 50 条更新的取消记录挤出窗口时，取消延迟取决于全局取消流量，可能持续漏掉。

改为按本机正在执行的精确身份查询：

- `AttemptProcessRegistry` 由 `Set<String>`（`taskId|runId|attempt` 拼串）改为 `Set<LocalAttempt>`，新增 `record LocalAttempt(Long taskId, String runId, Integer attempt)` 与 `localAcceptedAttempts()`，巡检可枚举本机执行的精确身份。
- `PreDefenseTaskMapper` 删除 `findCanceledSince(cutoff, limit)`，新增 `findCanceledAttempt(taskId, runId, attempt)`：`status='canceled' AND task_id=? AND current_run_id=? AND current_attempt=?`。
- `scan()` 遍历本机接受集合，逐条复核 `isLocallyAccepted` 后再查询，命中才 `executor.cancelPreDefense(taskId, runId)`；用 `signaled`（键 `taskId|runId|attempt`）+ 每轮 `retainAll(active)` 保持幂等并收敛内存。
- `application.yml` 移除 `cancel-lookback-seconds`；扫描间隔 `cancel-scan-interval-ms: 2000` 不变。设计文档 `21-r4-outbox-rabbitmq-design.md` 第 359 行同步改写。
- 新增单测 `WorkerCancellationMonitorTest`（7 例），覆盖逐身份查询、非全局窗口、幂等、扫描中已结束的 attempt 跳过、`runsConsumer=false` 不触碰依赖。

回归：后端单测 424 例全绿零跳过；集成 148 例零失败（12 例因本机默认端口无 Redis/Rabbit 条件跳过，与基线一致）。

## 3. 演练步骤

1. 经 LB 创建并启动任务 A（实际由 **api-b** 承接），A 在 W1 取得槽 A，`fencing_token=1`，桩进程 pid `14632`。
2. 经 LB 创建并启动任务 B，B 在 W2 取得槽 B。
3. 等待 A 的桩进程平稳运行后，把取消请求打到 **api-a**（与创建实例 api-b 不同实例），以取消事务提交为计时起点。
4. 取消事务提交后立即插入 **60 条**更新的 `status='canceled'` 记录（`update_time` 依次后移 1–60 秒），并用旧窗口 SQL 回放，确认目标已被挤出「最新 50 条」。
5. 观测：W1 是否在 10 秒内发出本轮中断信号、桩进程是否死亡、迟到写回是否 0 行、槽位是否在进程退出后才释放、W2 的独立任务是否正常完成。

## 4. 时间线（本机 +08:00）

| 时刻 | 事件 | 证据 |
| --- | --- | --- |
| 09:27:13.4 | 任务 A 创建并启动（api-b 承接），`start_time=09:27:13` | `timeline: task-submitted A1` |
| 09:27:15.5 | W1 取得槽 A 租约，`fencing_token=1`，`expires_at=09:27:42.93` | `sys_gpu_lease`（`leaseBeforeCancel`） |
| 09:27:15.9 | W1 启动桩进程 pid `14632`（本轮唯一一次 Python 启动） | `worker-1-events.jsonl` `event=start` |
| 09:27:16.2 | 任务 B 创建并启动，落在 W2 槽 B | `timeline: task-submitted B1` |
| 09:27:21.4 | 取消请求发往 api-a（创建方为 api-b） | `timeline: cancel-committed` |
| 09:27:21.59 | 取消事务提交：`status=canceled`、写 `cleaning_result`、释放配额、`abandon(TASK_CANCELED)` | `update_time=09:27:21`、`cleaning_result.finished_at=09:27:21.591` |
| 09:27:21.9 | 插入 60 条更新的取消记录；旧窗口 50 条内**不含目标** | `legacyWindowExcludesTarget` |
| 09:27:22.550 | W1 巡检发出中断信号 `terminatedProcess=true` | `WorkerCancellationMonitor - Worker 取消信号` |
| 09:27:22.6 | 桩进程 `14632` 已不存在（请求后 1.14 s 观测） | `interrupt.pid/died` |
| 09:27:22.617 | 槽 A 释放（`released_at`），探针侧距确认死亡 0.68 s | `sys_gpu_lease.released_at` |
| 09:27:22.6 | 迟到写回三句（进度/结果/失败）各 **0 行**，对照查询命中 1 行 | `lateWriteback` |
| 09:28:19.2 | 任务 B 在 W2 成功，账本 `terminal/success` | `independentFinal` |

中断时延：以取消事务写入时刻（`finished_at=09:27:21.591`）到巡检日志（`09:27:22.550`）计 **约 0.96 秒**；探针按秒级 `update_time` 计算的口径为 **1.55 秒**。两种口径均远低于 10 秒门禁。

## 5. 断言结果（20/20）

| 断言 | 结果 | 观测值 |
| --- | --- | --- |
| `targetStartedOnW1` | 通过 | W1，pid `14632` |
| `targetLeaseFencingOne` | 通过 | `fencing_token=1` |
| `pythonAliveBeforeCancel` | 通过 | 取消前 pid 存活 |
| `cancelAcceptedByAnotherApi` | 通过 | 创建 api-b，取消 api-a |
| `taskCanceledAtCommit` | 通过 | 提交后 `status=canceled` |
| `decoyWindowFloodsLegacyQuery` | 通过 | 旧窗口取满 50 条 |
| `legacyWindowExcludesTarget` | 通过 | 窗口 50 条不含目标，诱饵 60 条 |
| `pointQueryStillFindsTarget` | 通过 | 身份查询命中 1 行 |
| `pythonKilledWithinCancelBudget` | 通过 | 1.14 s ≤ 10 s |
| `killedRunStartedPythonOnce` | 通过 | 启动事件 1 次 |
| `lateWritebackAffectsZeroRows` | 通过 | 进度/结果/失败均 0 行 |
| `lateWritebackControlNotEmpty` | 通过 | 同身份对照查询 1 行（排除「条件写错」） |
| `taskStillCanceledAfterLateWrite` | 通过 | 仍 `canceled`，`cleaning_result` 未变 |
| `slotReleased` | 通过 | `released_at=09:27:22.617` |
| `slotReleasedAfterProcessExit` | 通过 | 释放晚于进程死亡确认 |
| `healthyWorkerTaskSucceeded` | 通过 | B `success` |
| `canceledTaskLedgerTerminal` | 通过 | `terminal/canceled/TASK_CANCELED` |
| `targetAttemptUnchanged` | 通过 | `attempt=1` |
| `allTasksTerminal` | 通过 | 无 running 残留 |
| `cancelSignalLoggedWithinBudget` | 通过 | 1.55 s ≤ 10 s（秒级口径） |

补充事实：本轮重试队列（`security-model.m3.dispatch.retry.20261209092152.{1s,5s,30s,120s}`）、DLQ 与工作队列消费结束后消息数均为 0，**没有产生隐式重试轮次**；任务 A 的消费账本只有 1 条记录。

## 6. 阻断口径对照

| 口径 | 本轮观测 |
| --- | --- |
| 重复执行 | A 只有一次 Python 启动（`starts=1`），`attempt` 恒为 1，无第二次派发 |
| 错误终态 | A 终态 `canceled`（`TASK_CANCELED`），迟到进度/结果/失败写回均 0 行；B 终态 `success` |
| 槽位或配额泄漏 | 槽 A 在进程退出后释放，`blocked_at` 为空；B 正常取得并释放槽 B；无残留租约 |
| 回退串流 | 取消未触发跨槽重投，重试队列与 DLQ 均为 0 |
| 证据缺口 | 提供了取消事务提交时刻、巡检日志时刻、进程死亡观测、槽位释放时刻与写回行数，均为可复核的原始字段 |

## 7. 残余风险与口径说明

1. **种子任务**：schema 初始化自带 4 条演示任务（`CIFAR-10数据清洗任务` 等）。其中 2 条无 `run_id`/租约的历史 `running` 记录在本次起栈时被既有恢复逻辑收敛为 `failed`，属初始化数据的既有行为，与本轮取消演练无关。
2. **日志缓冲**：`worker.log` 在 JVM 运行期间为 0 字节（logback 只输出 CONSOLE，重定向下有 8 KB 缓冲），取消信号行只能在停栈后读取。因此 10 秒判定同时用进程死亡观测（1.14 s）与日志时刻（1.55 s）两条独立路径，不依赖单一日志。
3. **桩进度**：A 被取消时 `progress=30`，即桩已写入部分进度。迟到写回探针刻意复用 mapper 的围栏 SQL（`status='running'` + 有效租约 `EXISTS`），并加了一条去掉围栏的对照查询命中 1 行，证明 0 行不是条件写错导致。
4. **时间精度**：`sys_pre_defense.update_time` 为秒级，`cleaning_result.finished_at` 为纳秒级，两者相差不到 1 秒；本记录同时给出两种口径，避免把秒级截断当成延迟。
5. **实例归属**：A 由 LB 分发到 api-b 创建，取消则由 api-a 直接承接，验证了取消路径不依赖创建实例的本地状态。
6. **取消语义**：Rabbit 模式下 API 只把任务置 `canceled` 并 `abandon` 派发意图，实际中断由 Worker 巡检执行；本轮未覆盖「API 直接 kill」路径，与设计一致。
