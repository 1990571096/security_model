# M3-03 单 Worker 失联恢复验收

- 状态：**已签收（2026-12-08）；签收基线 `e421611`（实现 `ddbaf47`）**
- 验收日期：2026-12-08（Asia/Shanghai）
- 分支：`feature/m3-dual-worker`
- 签收基线：M3-02 `443d5dc`（签收记录 `ae32dc3`）
- 实现提交：`ddbaf47`
- 范围：同机双 JVM、双虚拟槽、40 秒短桩，只切断 W1→MySQL 一条链路。验证「旧 Python 存活期间的槽位隔离、无重复执行、陈旧写回 0 行、进程确认退出后才恢复槽位」。不验证跨物理机容器网络隔离与真实 GPU 多实例。

## 1. 结论

M3-03 通过（16 项检查全绿）。W1 启动 Python 后只断掉 W1 到 MySQL 的链路：

1. 断链后旧 Python 仍在运行（`pid=35648` 在断链时刻存活，进程在 40 秒桩结束时才退出），系统在 **8 秒**内识别失联（归属租约丢失 + 调度门关闭 + 就绪 503），租约心跳只把归属标记为「未证明」，**不杀进程**。
2. 旧进程存活期间 W1 的槽位没有被重新分配（`m3-slot-a` 仍由任务 A 的 `lease_token` 持有、`released_at` 为空、`fencing_token` 未变），W2 用自己的槽 `m3-slot-b` 完成了一条新任务。
3. 旧 token 的进度、终态、失败三类围栏写回与旧释放请求 **影响行数全部为 0**，当时持有槽位的新租约完全未被改动。
4. 旧 Python 退出后槽位才被释放（退出 17:30:17 → 释放 17:30:43），随后新任务以**新 `lease_token` 和更高的 `fencing_token`** 重新拿到同一个槽并执行成功。

全程任务 A 的 Python 只启动一次，`attempt` 恒为 1，没有隐式重试轮次，任务最终显式收敛为 `failed`（`DISPATCH_UNCERTAIN_RECOVERY`），账本 `terminal/failed`。

## 2. 拓扑与配置

| 项目 | 取值 |
| --- | --- |
| 拓扑 | DualSlot，双 JVM，虚拟槽 `m3-slot-a`（W1）/ `m3-slot-b`（W2） |
| 端口 | LB 31080，API A 31081，API B 31082，Worker1 31083，Worker2 31084 |
| schema | `security_model_r4_m3_20261208j` |
| vhost / 用户 | `security_model_r4_m3clean5_20261208` / `r4_m3_20261208h` |
| exchange / routing key | `security-model.m3.dispatch.exchange.20261208172720` / `task.m3.20261208172720.dispatch` |
| 工作队列 / 重试队列 | `security-model.m3.dispatch.worker.20261208172720` / `<prefix>1s/5s/30s/120s` |
| 死信 | `security-model.m3.dlq.20261208172720` |
| 数据库入口 | W1 → 可切断代理 `127.0.0.1:3307`；API、W2 → `127.0.0.1:3306` |
| GPU 租约 TTL | `security-model.executor.gpu.lease-ttl-seconds=40` |
| 租约心跳 / 隔离探测 | `heartbeat-interval-ms=5000`；`blocked-probe-interval-ms=5000`，初始延迟 5000 |
| 归属心跳 | `security-model.dispatch.worker.ownership-heartbeat-ms=5000` |
| 领取 TTL | `security-model.dispatch.worker.consumption-claim-seconds=15` |
| 桩时长 | `m3_01_stub.py` 40 秒 |
| 数据集 / 算法 | datasetId 6 / algorithmId 14 |

## 3. 故障注入方式

`scripts/dev/m3_mysql_proxy.py` 是一个可切断的 MySQL TCP 转发器：默认把 `127.0.0.1:3307` 转发到 `127.0.0.1:3306`，控制文件写 `sever` 时关闭全部活动连接并拒绝新连接，写 `forward` 时恢复；每次状态切换与连接事件都写入 `events.jsonl`。

`Start-SecurityModelStack.ps1` 新增 `-GpuLeaseTtlSeconds`、`-GpuHeartbeatMs`、`-GpuBlockedProbeMs`、`-GpuBlockedProbeInitialDelayMs`、`-OwnershipHeartbeatMs`；`Start-SecurityModelM3.ps1` 新增 `-Worker1DbPort`，只把 W1 的 `DB_PORT` 指到代理端口，API 与 W2 保持直连。断链因此严格限定在单个 Worker，不是整机断网。

## 4. 可复现命令

```powershell
# 1) 打包（含 M3-03 后端改动）
mvn -f migration-backend/pom.xml -DskipTests package

# 2) 建库
.\scripts\r4\R4.PrepareDatabase.ps1 -SchemaName security_model_r4_m3_20261208j `
  -RootPassword '123456' -VabDatasetRoot 'F:\Study\AI\learn_Pytorch\data_set'

# 3) 起可切断代理（3307 → 3306）
python .\scripts\dev\m3_mysql_proxy.py --listen-port 3307 --target-port 3306 `
  --control .\tmp\m3-03-proxy\control.txt `
  --events .\tmp\m3-03-proxy\events.jsonl --state .\tmp\m3-03-proxy\state.json

# 4) 起双 Worker 栈，仅 W1 走代理
.\scripts\dev\Start-SecurityModelM3.ps1 -Topology DualSlot `
  -SchemaName security_model_r4_m3_20261208j -DbPassword '123456' `
  -JwtSecret (Get-Content .\tmp\r4-jwt-secret.txt -Raw).Trim() `
  -RabbitUser r4_m3_20261208h -RabbitPassword '<secrets>' `
  -RabbitVhost security_model_r4_m3clean5_20261208 -RabbitNode r4test@localhost `
  -RabbitCtl .\tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -PythonExecutable 'D:\Anaconda\python.exe' -StubSeconds 40 -WorkerClaimSeconds 15 `
  -Worker1DbPort 3307 -GpuLeaseTtlSeconds 40 -GpuHeartbeatMs 5000 `
  -GpuBlockedProbeMs 5000 -GpuBlockedProbeInitialDelayMs 5000 -OwnershipHeartbeatMs 5000 `
  -StateRoot .\tmp\deploy-stack\security_model_r4_m3_20261208j\m3-03-loss2

# 5) 跑验收探针（自动断链、恢复、写回探针、断言、停栈）
$env:M3_STATE_ROOT = '.\tmp\deploy-stack\security_model_r4_m3_20261208j\m3-03-loss2'
$env:M3_DB = 'security_model_r4_m3_20261208j'; $env:M3_DB_PASSWORD = '123456'
$env:M3_PROXY_CONTROL = '.\tmp\m3-03-proxy\control.txt'
$env:M3_PROXY_STATE = '.\tmp\m3-03-proxy\state.json'
$env:M3_PROXY_EVENTS = '.\tmp\m3-03-proxy\events.jsonl'
$env:M3_STUB_SECONDS = '40'; $env:M3_CUT_AFTER_SECONDS = '6'
$env:M3_OUT = '.\tmp\m3-03-acceptance-final.json'
& 'D:\Anaconda\python.exe' .\scripts\dev\m3_03_acceptance.py
```

## 5. 实测时间线

| t（秒） | 事件 | 观测值 |
| --- | --- | --- |
| 1.6 | 任务 A 创建并启动 | `2130233315963756546`，经 API B |
| 3.6 | Python A 运行 | W1 / `m3-slot-a`，pid 35648，lease `414d97c1…`，`fencing_token=1` |
| 9.7 | **切断 W1→MySQL** | 代理 `mode=sever`，W2/API 不受影响 |
| 10.0 | 断链时旧 Python 存活 | `alive=True`（同一 pid） |
| 17.7 | 系统识别失联 | 归属租约丢失，**断链后 8 秒** |
| 18.6 | 心跳保留进程并标记未证明 | `数据库不可达，保留本地执行并标记归属未证明`，此时 Python 仍存活 |
| 18.6 | W1 就绪 | `/actuator/health/readiness` = **503** |
| 18.7 | 提交任务 B（健康 Worker 新任务） | `2130233388407775233` |
| 21.6 | 任务 B 由 W2 在 `m3-slot-b` 启动 | 未触碰 W1 槽位 |
| 21.9 | 断链期间快照 `m3-slot-a` | 仍属任务 A，`released_at` 空，`fencing_token=1` |
| 61.8 | 任务 B 成功 | `success` |
| 62.2 | Python A 自行结束 | end marker + pid 已消失，退出前一直存活 |
| 62.5 | **恢复 W1→MySQL** | 代理 `mode=forward` |
| 69.4 | `m3-slot-a` 释放 | `released_at=17:30:43.003`（进程退出 17:30:17 之后） |
| 73.1 | 槽位被新任务重新取得 | 任务 C2 `2130233610588446722`，新 token `e9ebda2a…`，`fencing_token=2` |
| 74.0 | 旧 token 写回探针 | 进度 0 / 终态 0 / 失败 0 / 旧轮进度 0 / 释放 0；当前 token 围栏命中 1 |
| 114.5 | 两条新任务都成功 | C1 `m3-slot-b`、C2 `m3-slot-a` |
| 138.4 | 任务 A 显式收敛 | `failed`，attempt 1，progress 0，`DISPATCH_UNCERTAIN_RECOVERY`，账本 `terminal/failed` |

## 6. 逐项证据

### 6.1 断链后旧 Python 存活，且系统在窗口内识别失联

- 断链瞬间 `pid 35648` 仍存在（`pythonAliveAfterCut`），且到 40 秒桩自然结束前没有再被系统杀掉：W1 心跳在数据库不可达时只写「保留本地执行并标记归属未证明」，不再取消进程。
- 识别延迟实测 **8 秒**（归属心跳 5 秒周期），表现为：`Worker 归属租约已丢失，停止消费并关闭调度门` + 就绪端点 503 + `GpuLeaseHeartbeat` 的未证明告警。
- 证据：`checks.pythonAliveAfterCut`、`checks.ownershipLossInWindow`（`ownershipLoss.detectedSecondsAfterCut=8`）、`checks.unprovenRetentionLogged`、`checks.worker1NotReadyDuringOutage`。

### 6.2 旧进程存活期间槽位不重分配，健康 Worker 继续工作

- `m3-slot-a` 在断链期间快照为：`task_id=2130233315963756546`、`lease_token=414d97c1…`、`released_at=NULL`、`blocked_at=NULL`、`fencing_token=1`，与断链前完全一致 → 槽位没有被任何其它任务拿走。
- 任务 B 在断链期间提交，由 **W2** 在 `m3-slot-b` 启动并成功（`success`），槽位 `m3-slot-b` 租约归属任务 B；W1 的槽位未被借用。
- 证据：`checks.slotAHeldWhileOldPythonAlive`、`checks.healthyWorkerCompletedNewTask`、`leaseDuringOutageSlotA`、`leaseDuringOutageSlotB`、`taskBStart`。

### 6.3 旧 token 的写回与释放影响 0 行，有效租约不受影响

写回探针直接执行与 mapper 完全相同的围栏 SQL，并把目标指向**当前正在运行的新任务**（同一行、`status='running'`），这样唯一能拦住它的条件就是旧的 `lease_token`：

| 探针 | 结果 |
| --- | --- |
| `updateRunningProgressFenced`（旧 token，新轮 run） | **0 行** |
| `finishWithResultForAttemptFenced`（旧 token，新轮 run） | **0 行** |
| `failBeforeExecutionFenced`（旧 token，新轮 run） | **0 行** |
| 旧轮（任务 A）自身进度写回 | **0 行** |
| 旧 token 释放 `sys_gpu_lease` | **0 行** |
| 对照：当前 token 命中围栏 | **1**（围栏非空转） |

旧释放执行后 `m3-slot-a` 仍持有新 token `e9ebda2a…`、`released_at` 为空、归属新任务 C2；新任务在探针之后仍在运行、进度未被改成探测值 99。

证据：`checks.staleWritebackAffectsZeroRows`、`checks.validLeaseUntouchedByStaleRelease`、`checks.currentTokenFenceNotEmpty`、`checks.newOwnerNotSettledByStaleWrites`、`staleWriteback`。

### 6.4 旧进程退出后槽位才恢复，并能完成新任务

- 释放发生在进程确认消失之后：Python end marker 17:30:17、`pidGone=True`，槽位 `released_at=17:30:43.003`。释放由执行器「进程树已消失」的延迟释放重试完成（数据库恢复后补写），不是超时猜测。
- 释放后 `m3-slot-a` 被新任务以 `fencing_token=2`、新 token `e9ebda2a…` 重新取得，并在该槽上执行成功；另一条新任务同时用 `m3-slot-b` 成功，两槽并行互不串流。
- 证据：`checks.oldPythonExitedBeforeRelease`、`checks.slotAReacquiredWithNewToken`、`checks.bothNewTasksSucceeded`、`leaseReacquired`、`taskCFinal`。

### 6.5 一次执行、无隐式重试、显式终态

- 任务 A 的 run `4e735edd…` 在所有 Worker 的 marker 中只有 1 条 `start`，没有任何其它任务复用它；`attempt` 恒为 1。
- 跨 Worker 重投路径可追溯：W2 在 17:29:51 把同一 `messageId 4b69324d…` 发布到 `.120s`（当时租约仍存活 → M3-02 延后语义），该副本 120 秒后到达时租约已释放，走 SUBMITTING 非存活分支 → 先尝试隔离该轮仍未释放的租约（此例到达时旧租约已释放，隔离 0 行），再显式收敛为失败（`DISPATCH_UNCERTAIN_RECOVERY`），账本 `terminal/failed`，未再启动 Python。
- 证据：`checks.pythonAStartedOnce`、`checks.noImplicitReplayOfA`、`checks.taskAConvergedExplicitlyFailed`、`messageTrace`、`taskAFailureCode`。

### 6.6 按复审阻断口径逐项对应

| 阻断口径 | 实测结论 | 证据 |
| --- | --- | --- |
| 重复执行 | 未发生：任务 A 全程 1 次 Python 启动，`attempt` 恒为 1；重投副本到达时先尝试隔离未释放租约、再显式失败，不再启动 | `checks.pythonAStartedOnce`、`checks.noImplicitReplayOfA` |
| 陈旧写入成功 | 未发生：旧 token 的进度/终态/失败/释放全部 0 行，同谓词用当前 token 命中 1 | `checks.staleWritebackAffectsZeroRows`、`checks.currentTokenFenceNotEmpty` |
| 槽位提前复用 | 未发生：断链期间槽位快照与断链前逐字段一致；释放只在进程退出之后 | `checks.slotAHeldWhileOldPythonAlive`、`checks.oldPythonExitedBeforeRelease` |
| 健康 Worker 无法继续处理 | 未发生：断链期间 W2 用自槽完成新任务，恢复后两槽并行各完成一条 | `checks.healthyWorkerCompletedNewTask`、`checks.bothNewTasksSucceeded` |
| 足以改变结论的证据缺口 | 无：断链/恢复时刻有代理事件流，进程存活有 pid + end marker，槽位有前后快照，写回有行数，收敛有账本与终态 | `proxyEvents`、`pythonStarts`、`leaseBeforeCut`/`leaseDuringOutageSlotA`/`leaseReacquired`、`staleWriteback`、`taskAFinal`/`taskAConsumption` |

## 7. 代码改动

- 围栏写回：`PreDefenseTaskMapper` 新增 `updateRunningProgressFenced` / `finishWithResultForAttemptFenced` / `failBeforeExecutionFenced`，均要求 `sys_gpu_lease` 中该槽仍由同一 `lease_token` 持有、未释放、未隔离且未过期；`PythonLddTaskExecutor.updateProgress/finish` 在有 token 时改用围栏方法，0 行只记录「陈旧写回被拒绝」。
- 失联语义拆分：`GpuLeaseHeartbeat` 重写——数据库不可达 → 保留进程 + 标记归属未证明（`unprovenLeases()` 供运维查看）；数据库可达但续期 0 行 → 取消进程并用围栏写回收敛，0 行即证明「已失去租约」。
- 跨槽重复执行防护：`GpuLeaseMapper.findUnreleasedByRun/blockByRun` + `GpuLeaseService.quarantineUnprovenRun`；`TaskDispatchCoordinator.consume` 在 claim 前先查「该轮是否仍有未释放租约」，命中则隔离该轮未释放租约并返回 `GPU_LEASE_EXPIRED`（BUSY），不推进意图；`DispatchMessageHandler` 的 SUBMITTING 非存活分支先尝试隔离未释放租约、再收敛。
- 部署通道：`Start-SecurityModelStack.ps1` 与 `Start-SecurityModelM3.ps1` 增加租约 TTL、租约心跳、隔离探测、归属心跳与「仅 W1 的数据库端口」参数；新增 `scripts/dev/m3_mysql_proxy.py`、`scripts/dev/m3_03_acceptance.py`。

## 8. 测试与 CI

- 定向单测：`GpuLeaseHeartbeatTest`（5）、`DispatchMessageHandlerTest`（20）、`TaskDispatchCoordinatorTest`（14）全绿，覆盖「数据库不可达保留进程」「续期 0 行取消 + 围栏收敛」「未释放租约拒绝启动并隔离」「隔离先于收敛」。
- 全量后端单测：`417` 项，`0` 失败、`0` 错误、`0` 跳过。
- 后端集成测试：`148` 项，`0` 失败、`0` 错误；其中 `12` 项因本机未在默认端口提供 Redis / RabbitMQ 而按条件跳过（`KnowledgeVectorStoreRedisIT` 3、`KnowledgeRetrievalMySqlIT` 3、`ResourceCatalogCacheRedisIT` 1、`DispatchConfigBoundaryRabbitIT` 2、`RabbitDispatchBrokerIT` 2、`RabbitConfirmDelayIT` 1）。M3-03 涉及的围栏写回、租约心跳、调度守卫用例全部实际执行并通过。
- CI：`6e2ea81` 的 run `48031234737`（5 个 Job 全绿：`init-scripts`/`backend`/`python`/`deployment-scripts`/`frontend`；两次提交同批推送，CI 在头提交上执行，包含实现提交 `ddbaf47` 的完整改动）。

## 9. 证据文件

- `docs/sdd/35-m3-03-acceptance.json`：完整证据（时间线、前后快照、检查项、代理事件、W1 日志尾）。
- 运行目录：`tmp/deploy-stack/security_model_r4_m3_20261208j/m3-03-loss2`（`topology.json`、`worker-1/worker-2` 日志与 marker）。
- 代理：`tmp/m3-03-proxy/{control.txt,state.json,events.jsonl}`。

## 10. 残余风险与口径

- 本机无 Docker，仍是「同机双 JVM、双虚拟槽」，未验证容器网络命名空间级的隔离。
- 槽位释放先于任务终态收敛：释放只在进程树确认消失后由执行器延迟清理完成，但任务 A 的失败终态要等 `.120s` 重投到达（实测 138.4 秒）。此间同一 attempt 不会被再次启动（意图已是 `SUBMITTING`、租约守卫拒绝、围栏写回 0 行），属设计内「无法确认结果则显式失败 + 槽位隔离」。
- `TaskDispatchConsumptionService.claim()` 的活执行判定仍用 JVM 时钟 `LocalDateTime.now()`，非数据库时钟，属阶段收尾口径。
- 代理只切断 TCP 连接，未模拟只读副本、半开连接、MySQL 侧超时等更细的失联形态。
