# M3-04 同节点 Worker 崩溃恢复验收

- 状态：**待签收**（实现提交见第 9 节，签收后回填基线）
- 验收日期：2026-12-08（Asia/Shanghai）
- 分支：`feature/m3-dual-worker`
- 基线：M3-03 `e421611`（实现 `ddbaf47`）
- 范围：同机双 JVM、双虚拟槽、60 秒短桩。只终止 W1 的 JVM，**保留其 Python 进程**；另一轮把恢复节点的执行器工作目录换成空目录，模拟「恢复方看不到本机进程记录」。不验证容器/物理机网络命名空间隔离、真实 GPU 多实例与跨机共享存储。

## 1. 结论

M3-04 通过（25 项检查全绿，全部任务终态收敛）。两段演练分别是「同节点回收」和「无法确认旧进程」：

1. **同节点回收**。A1 在 W1 的 `m3-slot-a` 启动 Python 后只 `taskkill /F` 掉 W1 JVM（`pid=39676`），**不加 `/T`**，Python `pid=9984` 存活到回收阶段。W1 重启后仍看到同一租约（`lease_token=dddf0e24…`、`fencing_token=1`、未释放未隔离）。队列里的新任务在这段时间被 `LEASE_EXPIRED` 隔离挡在槽外，没有第二个 Python 启动。W1 的隔离探测按本地进程记录核对后**强制终止整棵进程树**（日志 `Killed orphaned executor process tree … pid=9984, known=1`，`outcome=REAPED`），终止与释放相差 5 毫秒；A1 的 marker 只有 `start` 没有 `end`，符合被强杀的事实。释放后同槽被新任务以 `fencing_token=2`、新 token `222eaf77…` 取得并执行成功。
2. **无法确认旧进程**。E1 在 W1 启动 Python 后再次只杀 JVM；重启时把执行器工作目录指向空目录，`records=[]`，恢复方看不到 `process.json`。槽位被隔离后**连续两轮探测都是 `outcome=UNKNOWN`**：不杀进程、不释放租约、不放行队列任务，隔离持续 22 秒以上。仍然存活（pid 已消失、记录不可读）的状态一直保持到持有真实记录的 W1 重新起来：19:07:59.977 由 `outcome=EXITED` 解除隔离，从重新拉起到观察到可复用 **29.73 秒**，在 120 秒门禁内。
3. 两轮 A1 与 E1 的 Python 都只启动一次，`attempt` 恒为 1，最终都显式收敛为 `failed`（意图 `abandoned` / `DISPATCH_UNCERTAIN_RECOVERY`，账本 `terminal/failed`），没有隐式重试轮次。W2 全程用自槽 `m3-slot-b` 正常收发任务。

## 2. 拓扑与配置

| 项目 | 取值 |
| --- | --- |
| 拓扑 | DualSlot，双 JVM，虚拟槽 `m3-slot-a`（W1）/ `m3-slot-b`（W2） |
| 端口 | LB 31080，API A 31081，API B 31082，Worker1 31083，Worker2 31084 |
| schema | `security_model_r4_m3_20261208o` |
| vhost / 用户 | `security_model_r4_m3clean5_20261208` / `r4_m3_20261208h` |
| 数据库入口 | API、W1、W2 全部 `127.0.0.1:3306`（本轮不断网） |
| GPU 租约 TTL | `lease-ttl-seconds=25` |
| 租约心跳 / 隔离探测 | `heartbeat-interval-ms=5000`；`blocked-probe-interval-ms=8000`，初始延迟 8000 |
| 归属心跳 / 领取 TTL | `ownership-heartbeat-ms=5000`；`consumption-claim-seconds=15` |
| 派发重试 | `max-retries=60`，`gpu-busy-retry-delay-seconds=1`（隔离期内的任务持续排队而不是提前耗尽） |
| 桩时长 | `m3_01_stub.py` 60 秒 |
| 数据集 / 算法 | datasetId 6 / algorithmId 14 |

## 3. 故障注入方式

- **只杀 JVM**：`taskkill /F /PID <w1-jvm>`，不带 `/T`，因此 Python 子进程不会被级联终止；探针在杀之前先确认端口在监听，杀之后确认端口释放，用「有 `start` marker、无 `end` marker、pid 已消失」三条作为强制终止的行为证据（Worker 日志在重定向下有 8 KB 缓冲，JVM 崩溃时缓冲内容丢失，不能作为实时断言依据）。
- **单 Worker 重启**：`scripts/dev/Restart-SecurityModelM3Worker.ps1` 从 `topology.json` 重建参数调用 `Start-SecurityModelStack.ps1 -Role worker`；先断言端口无人监听（即崩溃已确认），把旧 `state.json` 改名为 `state-crashed-<ts>.json` 后启动，末尾输出一行 JSON 摘要（worker / pid / port / workspace / restartedAt）。
- **模拟「另一节点看不到记录」**：给重启脚本传 `-ExecutorWorkspaceOverride` 指向空目录 `worker-1-remote-sim`，JVM 仍在同一端口同一库，但 `AttemptProcessRegistry` 在其工作目录下找不到 `pre_defense-<taskId>/attempt-<n>/process.json`，因此只能给出 `UNKNOWN`。

## 4. 可复现命令

```powershell
# 1) 建库（M3-04 无后端改动，jar 沿用 M3-03 构建产物）
.\scripts\r4\R4.PrepareDatabase.ps1 -SchemaName security_model_r4_m3_20261208o `
  -RootPassword '123456' -VabDatasetRoot 'F:\Study\AI\learn_Pytorch\data_set'

# 2) 起双 Worker 栈
.\scripts\dev\Start-SecurityModelM3.ps1 -Topology DualSlot `
  -SchemaName security_model_r4_m3_20261208o -DbPassword '123456' `
  -JwtSecret (Get-Content .\tmp\r4-jwt-secret.txt -Raw).Trim() `
  -RabbitUser r4_m3_20261208h -RabbitPassword '<secrets>' `
  -RabbitVhost security_model_r4_m3clean5_20261208 -RabbitNode r4test@localhost `
  -RabbitCtl .\tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -PythonExecutable 'D:\Anaconda\python.exe' -StubSeconds 60 -WorkerClaimSeconds 15 `
  -GpuLeaseTtlSeconds 25 -GpuHeartbeatMs 5000 -GpuBlockedProbeMs 8000 `
  -GpuBlockedProbeInitialDelayMs 8000 -OwnershipHeartbeatMs 5000 `
  -StateRoot .\tmp\deploy-stack\security_model_r4_m3_20261208o\m3-04-crash5

# 3) 跑验收探针（两阶段：同节点回收 + 无法确认旧进程，结束时停栈）
$env:M3_STATE_ROOT = '.\tmp\deploy-stack\security_model_r4_m3_20261208o\m3-04-crash5'
$env:M3_DB = 'security_model_r4_m3_20261208o'; $env:M3_DB_PASSWORD = '123456'
$env:M3_JWT_SECRET = (Get-Content .\tmp\r4-jwt-secret.txt -Raw).Trim()
$env:M3_RABBIT_PASSWORD = '<secrets>'
$env:M3_STUB_SECONDS = '60'; $env:M3_KILL_AFTER_SECONDS = '6'
$env:M3_REUSE_BUDGET_SECONDS = '120'; $env:M3_PROBE_SECONDS = '8'
$env:M3_OUT = '.\tmp\m3-04-acceptance.json'
& 'D:\Anaconda\python.exe' .\scripts\dev\m3_04_acceptance.py
```

只跑其中一段时设 `M3_PHASE=same-node` 或 `M3_PHASE=unprovable`（两段共用同一栈与同一 schema，按顺序执行）。

## 5. 实测时间线

### 5.1 同节点回收（阶段 A）

| t（秒） | 事件 | 观测值 |
| --- | --- | --- |
| 1.3 | A1 创建 | `2130257319332278274`，经 API B |
| 4.9 | Python A 运行 | W1 / `m3-slot-a`，pid 9984，token `dddf0e24…`，`fencing_token=1` |
| 11.2 | **只终止 W1 JVM** | `taskkill /F` pid 39676（不加 `/T`），1.3 秒内端口释放 |
| 12.7 | 杀 JVM 后 Python 存活 | 同一 pid 9984 |
| 33.9 | W1 重启完成 | 新 JVM pid 16568，20.94 秒，就绪 200 |
| 34.2 | 重启后 Python 仍存活 | 同一 pid 9984 |
| 34.4 / 35.3 | 提交 C1 / C2 | C1 `2130257458235043841` 由 W2 领走；C2 `2130257462152523778` 排队 |
| 38.4 | **槽位被隔离** | `blocked_at=19:05:34.618`，原因 `LEASE_EXPIRED`，此时 Python 仍存活 |
| 39.4 | 强制回收并释放 | 日志 `Killed orphaned executor process tree: taskId=2130257319332278274, attempt=1, pid=9984, known=1`；`GPU 槽位隔离解除 … outcome=REAPED`；`released_at=19:05:35.551`（重启后 5.16 秒） |
| 39.8 | 同槽被新任务取得 | C2 在 `m3-slot-a` 启动，pid 28356，新 token `222eaf77…`，`fencing_token=2` |
| 99.9 | C2 成功 | `success`，progress 100 |
| 251.8 | A1 收敛 | `failed`，attempt 1，progress 0，意图 `abandoned / DISPATCH_UNCERTAIN_RECOVERY`，账本 `terminal/failed` |

### 5.2 无法确认旧进程（阶段 B）

| t（秒） | 事件 | 观测值 |
| --- | --- | --- |
| 100.0 | E1 创建 | `2130257733704347649`，W1 / `m3-slot-a`，pid 33484，token `96cd48eb…`，`fencing_token=3` |
| 108.3 | **只终止 W1 JVM** | pid 16568 |
| 109.4 | 提交 F1 | `2130257772849786881`，由 W2 在 `m3-slot-b` 执行并成功（19:07:48 起 60 秒桩） |
| 130.4 | **W1 以空工作目录重启** | 新 JVM pid 37712，`worker-1-remote-sim`，`records=[]` |
| 130.6 | 提交 G1 | `2130257861739671553` |
| 132.2 | **槽位被隔离** | `blocked_at=19:07:08.816`，`LEASE_EXPIRED` |
| 141–150 | 两轮探测均无法确认 | `GPU 槽位仍隔离 … outcome=UNKNOWN`（19:07:21.869 / 19:07:29.877），未杀进程、未释放、G1 未在槽上启动 |
| 154.6 | 隔离保持复核 | 22 秒后租约仍是 E1 的 token，`released_at` 为空 |
| 156.9 | 停掉模拟远端实例 | 端口释放（同一端口要交还给真实节点） |
| 186.5 | **真实记录回到位** | W1 重启完成（29.63 秒），恢复扫描：`deferred=2, quarantined=1`，消费保持关闭 |
| 186.9 | **依据退出证据解除隔离** | `GPU 槽位隔离解除 … outcome=EXITED`（19:07:59.984），`released_at=19:07:59.977`；重新拉起至可复用 **29.73 秒**，且解除发生在就绪之前 |
| 187.0 | 提交 H1 | `2130258098466189314` |
| 190.5 | H1 在恢复槽启动 | `m3-slot-a`，pid 33852，`fencing_token=4` |
| 250.6 | H1 成功 | `success`，progress 100 |
| 251.6 | 全部任务终态 | A1/E1 `failed`；C1/C2/F1/G1/H1 `success`；无 running 残留 |

## 6. 逐项证据

### 6.1 只杀 JVM，Python 确实存活

- 杀之前确认 31083 在监听；杀之后端口释放（`w1JvmCrashConfirmed`），同一 pid 9984 在杀后、重启后两次复核都存活（`pythonSurvivedJvmKill`、`pythonStillAliveAfterRestart`）。
- 因 Python 存活，A1 的 marker 只有 `start`（19:05:01.397）没有 `end`；回收时日志给出强制终止记录 `known=1`，随后 `pid` 消失（`orphanForceTerminated`、`orphanGoneAtRelease`）。这是「记录强制终止的事实」，而非靠超时猜测。
- 证据：`checks.w1JvmCrashConfirmed`、`checks.pythonSurvivedJvmKill`、`checks.pythonStillAliveAfterRestart`、`checks.orphanForceTerminated`、`release.killedLines`、`taskAStarts`。

### 6.2 重启后原进程树退出才恢复槽位，同槽新任务成功

- 重启后租约仍是 A1 的 `lease_token=dddf0e24…`、`fencing_token=1`、`released_at` 为空（`leaseAfterRestart`）→ 崩溃不会让槽位自动易主。
- 队列任务在隔离窗口内没有启动第二个 Python：C2 在 `m3-slot-a` 的 `start` 事件时间为 19:05:36.249，晚于 19:05:35.551 的释放（`noSecondPythonWhileQuarantined`）。
- 释放 0.3 秒后同槽被 C2 取得，`fencing_token` 由 1 升到 2、token 全换（`newLeaseTokenAndFencing`），C2 完整跑完 60 秒桩成功（`newTaskSucceeded`）。
- 证据：`leaseAfterRestart`、`leaseAfterReacquire`、`recoveredSlotStart`、`taskCFinal`。

### 6.3 无法确认时不放行，隔离贯穿探测周期

- 空工作目录下 `AttemptProcessRegistry` 只能返回 `UNKNOWN`：两轮探测（间隔 8 秒）都只记 `GPU 槽位仍隔离`，既不 `destroyForcibly` 也不释放。
- 22 秒后复核：`lease_token` 仍是 E1 的、`released_at` 空、`blocked_at` 保持 19:07:08.816（`quarantineHeldAcrossProbeRounds`），G1 在 `m3-slot-a` 上没有 `start`（`noSecondPythonWhileQuarantined`）。
- 需要说明的是：E1 的 Python 在 19:07:38.524 按 60 秒桩自然退出（有 `end` marker），**但隔离并没有因此解除**——恢复方读不到记录，就无权判断进程是否已退出。这正是「跨节点只依据可验证退出证据释放」的预期行为。
- 证据：`checks.unprovableWorkspaceHasNoRecord`、`checks.slotQuarantinedWithoutEvidence`、`checks.quarantineHeldAcrossProbeRounds`、`checks.noSecondPythonWhileQuarantined`、`unprovableProbe.probeLines`。

### 6.4 证据齐备后在 120 秒内复用槽位

- 真实记录回到位后，恢复扫描明确 `deferred=2, quarantined=1`、消费保持关闭（`TaskRecoveryRunner` / `WorkerConsumerLifecycle` 拒绝启动消费），直到隔离解除才 `safeToConsume=true` 并启动消费容器（19:08:11.631）。
- 解除依据是 `outcome=EXITED`：记录可读、pid 已死、子进程无存活。`released_at=19:07:59.977` 早于 19:08:03.178 的就绪时间，因此复用时延按「重新拉起 → 观察到可复用」计 **29.73 秒**（`reuseWithinBudget`，预算 120 秒）。
- 复用后 H1 在同一槽以 `fencing_token=4` 启动并成功（`slotReusableAfterEvidence`、`reuseTaskSucceeded`）；期间 G1 由 W2 在自己的 `m3-slot-b` 执行成功（`healthyWorkerStillWorked` 的 F1 同证）。
- 证据：`checks.slotReleasedAfterEvidence`、`checks.reuseWithinBudget`、`checks.slotReusableAfterEvidence`、`checks.reuseTaskSucceeded`、`evidenceRelease.lines`、`worker1LogTail`。

### 6.5 一次执行、无隐式重试、终态一致

- A1 与 E1 各自只有 1 条 `start` marker，`attempt` 恒为 1（`crashedRunStartedPythonOnce`、`unprovableRunStartedPythonOnce`）。
- 两条任务的收敛路径一致：`.120s` 重投到达时槽位已释放或不属于该轮 → 不启动 Python，显式 `DISPATCH_UNCERTAIN_RECOVERY` 失败，意图 `abandoned`、账本 `terminal/failed`。
- 全部 7 条任务终态可解释，无 `running` 残留（`allSubmittedTasksTerminal`）。
- 证据：`taskAStarts`、`taskEFinal`、`crashedRunFinal`、`finalStatuses`。

### 6.6 按复审阻断口径逐项对应

| 阻断口径 | 实测结论 | 证据 |
| --- | --- | --- |
| 重复执行 | 未发生：A1/E1 各 1 次 Python 启动，`attempt` 恒为 1；隔离窗口内阻塞任务没有启动第二个 Python | `checks.crashedRunStartedPythonOnce`、`checks.unprovableRunStartedPythonOnce`、`checks.noSecondPythonWhileQuarantined` |
| 错误终态 | 未发生：A1/E1 失败均为显式 `DISPATCH_UNCERTAIN_RECOVERY`，账本 `terminal/failed`；其余 5 条 `success`；无 running 残留 | `crashedRunFinal`、`taskEFinal`、`finalStatuses` |
| 槽位或配额泄漏 | 未发生：隔离期间租约不换主；解除后有 `fencing_token` 递增的新持有者；`sys_gpu_lease` 仅两行槽位记录 | `leaseAfterRestart`、`leaseAfterReacquire`、`reuse.lease` |
| 回退串流 | 不适用本轮（未做回退），但崩溃前后 M2/M3 各自工作队列未交叉：隔离期任务只在自槽执行 | `reuse.g`（G1 在 `m3-slot-b`） |
| 证据缺口 | 无：JVM 崩溃有端口释放 + pid 存活，强制终止有 `known=1` 日志 + 无 `end` marker，隔离有 `UNKNOWN` 两轮 + 快照，复用有 DB 时间戳与 marker | `release`、`unprovableProbe`、`evidenceRelease`、`timeline` |

## 7. 代码改动

- 新增 `scripts/dev/Restart-SecurityModelM3Worker.ps1`：单 Worker 崩溃后重启；断言端口已释放，归档旧 `state.json`，支持 `-ExecutorWorkspaceOverride`（空工作目录）与 `-StubSeconds`，输出机器可读摘要。
- `scripts/dev/Start-SecurityModelM3.ps1`：拓扑补充 `ownershipLockName`、`pythonExecutable`、`pythonScript`、`workerClaimSeconds`、`stagingRoot` 与 `rabbit.user/node/ctl`，供重启脚本自洽重建参数；`-WorkerMaxRetries` 由 20 调到 60，使隔离期任务持续排队而不是提前耗尽重试。
- 新增 `scripts/dev/m3_04_acceptance.py`：两阶段探针（同节点回收 / 无法确认），行为证据判定（marker 有无 `end` + pid 存活 + DB 快照），PowerShell 助手改用文件重定向规避 JVM 继承管道导致的阻塞，结束时等待所有任务终态再停栈。
- 本轮**无后端代码改动**：隔离、回收、释放、恢复扫描全部复用 M3-03 已签收的实现（`AttemptProcessRegistry`、`GpuLeaseBlockedProbe`、`DispatchRecoveryCoordinator`、`WorkerConsumerLifecycle`）。

## 8. 测试与 CI

- 后端无改动，本轮未重跑全量单测/集成测试；沿用基线 `e421611` 的结果：单测 417 项零失败零跳过，集成 148 项零失败（12 项因本机默认端口无 Redis/Rabbit 按条件跳过）。
- 新增脚本的语法检查：`Start-SecurityModelM3.ps1`、`Restart-SecurityModelM3Worker.ps1` 通过 PowerShell 解析检查，`m3_04_acceptance.py` 通过 `py_compile`。
- CI：实现提交 `2ff1519`（`feat(m3): same-node worker crash recovery drill and M3-04 acceptance`）的 run `48047190236`，5 个 Job 全绿（`backend` / `python` / `frontend` / `init-scripts` / `deployment-scripts`）。`038e0a7`（M3-03 签收记录）与该提交同批推送，CI 在头提交上执行。补充 CI 记录的提交 `dbb67c0` 的 run `48048208401` 同样 5 个 Job 全绿。

## 9. 证据文件

- `docs/sdd/36-m3-04-acceptance.json`：完整证据（25 项检查、53 条时间线、租约前后快照、marker 计数、两段回收日志行、W1 日志尾）。
- 运行目录：`tmp/deploy-stack/security_model_r4_m3_20261208o/m3-04-crash5`（`topology.json`、`worker-1|worker-2` 日志与 marker、`state-crashed-*.json`、`probe-logs/`、模拟远端目录 `worker-1-remote-sim`）。
- 探针原始输出：`tmp/m3-04-run5.log`。

## 10. 残余风险与口径

- 本机无 Docker，仍是「同机双 JVM、双虚拟槽」；「另一节点看不到记录」用空工作目录模拟，未验证真实跨机共享存储与网络隔离。
- 阶段 A 的隔离由队列任务的 `acquire` 触发（`LEASE_EXPIRED`：TTL 25 秒到期），随后由隔离探测按记录强制回收；因此「隔离」与「回收」在同一次探测周期内完成，日志上表现为先隔离 0.9 秒后解除。这是设计内顺序，不是跳过隔离。
- 阶段 B 的 E1 Python 在隔离窗口内按桩时长自然退出，隔离仍保持到记录可读；也就是说「进程已退出但记录不可见」时槽位不可复用，属于既定跨节点语义，会在监控上表现为该槽不可用，需人工或持有者回归处理。
- 崩溃后未重启的一侧（W1 停机期间）消息由 W2 领走并在自槽执行，验证的是「健康 Worker 继续处理」，不覆盖「同一消息在两节点并发领取」的极端竞态（由 M3-01/M3-02 的互斥与重投证据覆盖）。
- 强制终止依赖 `process.json` 的 pid + `started_at` 身份校验；pid 被复用时按 `EXITED` 处理而不杀，属保守口径。
