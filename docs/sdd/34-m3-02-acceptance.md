# M3-02 跨 Worker 重投验收

- 状态：**已签收（2026-12-08）；签收基线 `443d5dc`（代码 `827851b`）**
- 验收日期：2026-12-08（Asia/Shanghai）
- M3-01 签收基线：`b557a38`；M3-02 实现提交：`2b0677d`；修复提交：`b40feef`、`827851b`；验收文档提交：`443d5dc`
- 分支：`feature/m3-dual-worker`
- 范围：同机双 JVM、双虚拟槽、75 秒短桩、15 秒领取 TTL，验证「到期后 W2 收到原消息与带新 `messageId` 的同轮重放」的延后结算路径。不验证跨物理机容器、真实 GPU 多实例与 M3-03 起失联写回。

## 1. 结论

M3-02 通过。W1（`worker-m3-w1`）持有 75 秒桩的唯一执行，领取 TTL 15 秒到期后，探针把原消息（同 `messageId`）和带新 `messageId` 的同轮重放注入 M3 exchange。W2（`worker-m3-w2`）实际收到两条消息并把它们都延后到 `.120s` 重试队列，未启动 Python、未提前终结账本或任务；最终任务与两条账本一致收敛为 `success`，全程只有一次 Python 启动、无隐式重试轮次。

## 2. 拓扑与配置

| 项目 | 取值 |
| --- | --- |
| 拓扑 | DualSlot，双 JVM，虚拟槽 `m3-slot-a` / `m3-slot-b` |
| 端口 | LB 31080，API A 31081，API B 31082，Worker1 31083，Worker2 31084 |
| schema | `security_model_r4_m3_20261208h` |
| vhost / 用户 | `security_model_r4_m3clean5_20261208` / `r4_m3_20261208h` |
| exchange / routing key | `security-model.m3.dispatch.exchange.20261208163932` / `task.m3.20261208163932.dispatch` |
| 工作队列 | `security-model.m3.dispatch.worker.20261208163932` |
| 重试队列 | `<prefix>1s/5s/30s/120s` |
| 领取 TTL | `security-model.dispatch.worker.consumption-claim-seconds=15` |
| 桩时长 | `m3_01_stub.py` 固定 75 秒（`R4_PYTHON_SLEEP_SECONDS=75`） |
| 数据集 / 算法 | datasetId 6 / algorithmId 14 |

## 3. 可复现命令

```powershell
# 1) 打包（M3-02 后端改动已含）
mvn -f migration-backend/pom.xml -DskipTests package

# 2) 建库（schema 与种子数据）
.\scripts\r4\R4.PrepareDatabase.ps1 -SchemaName security_model_r4_m3_20261208h `
  -RootPassword '123456' -VabDatasetRoot 'F:\Study\AI\learn_Pytorch\data_set'

# 3) 建 vhost 与 Rabbit 用户
.\scripts\r4\R4.StartRabbit.ps1 -SecretsPath .\tmp\m3-02-secrets.json

# 4) 启动双 Worker 栈（stub=75s，claim=15s）
.\scripts\dev\Start-SecurityModelM3.ps1 -Topology DualSlot `
  -SchemaName security_model_r4_m3_20261208h `
  -DbPassword '123456' `
  -JwtSecret (Get-Content .\tmp\r4-jwt-secret.txt -Raw).Trim() `
  -RabbitUser r4_m3_20261208h -RabbitPassword '<secrets>' `
  -RabbitVhost security_model_r4_m3clean5_20261208 `
  -RabbitNode r4test@localhost `
  -RabbitCtl .\tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -PythonExecutable 'D:\Anaconda\python.exe' `
  -StubSeconds 75 -WorkerClaimSeconds 15 `
  -StateRoot .\tmp\deploy-stack\security_model_r4_m3_20261208h\m3-02-dualslot-final

# 5) 运行验收探针
$env:M3_STATE_ROOT = (Resolve-Path .\tmp\deploy-stack\security_model_r4_m3_20261208h\m3-02-dualslot-final)
$env:M3_DB = 'security_model_r4_m3_20261208h'
$env:M3_DB_PASSWORD = '123456'
$env:M3_RABBIT_USER = 'r4_m3_20261208h'
$env:M3_RABBIT_PASSWORD = '<secrets>'
$env:M3_AMQP_JAR = 'C:\Users\Jin\.m2\repository\com\rabbitmq\amqp-client\5.25.0\amqp-client-5.25.0.jar'
$env:M3_SLF4J_API_JAR = 'C:\Users\Jin\.m2\repository\org\slf4j\slf4j-api\1.7.36\slf4j-api-1.7.36.jar'
$env:JAVA_HOME = 'C:\Program Files\Java\jdk-20'
$env:M3_STUB_SECONDS = '75'; $env:M3_CLAIM_SECONDS = '15'
$env:M3_OUT = '.\tmp\m3-02-acceptance.json'
& 'D:\Anaconda\python.exe' .\scripts\dev\m3_02_acceptance.py
```

探针结束后自动 `Stop-SecurityModelMultiInstance.ps1 -Force`，栈与端口释放。

## 4. 逐项证据

| 验收项 | 实测结论 | 实测值 | 证据位置 |
| --- | --- | --- | --- |
| W2 收到原消息并延后 | 通过 | W2 日志把 `27c5866c` 发布到 `.120s`（`CLAIM_IN_PROGRESS` 延后） | `m3-02-acceptance.json.workerLogEvidence.worker-m3-w2` |
| W2 收到同轮重放并延后 | 通过 | W2 日志把 `c3c904b6` 发布到 `.120s`，账本 `retry` + `DISPATCH_EXECUTION_ALIVE_REMOTE` | 同上 + `midSnapshot.replayLedger` |
| 同一轮 Python 只启动一次 | 通过 | `totalPythonStarts=1`，只有 `worker-m3-w1` 有 start marker | `workerStartCounts` |
| W2 不提前结算账本/任务 | 通过 | 中段任务 `running`、M0 仍 `processing`（owner W1、claim 未抢占）、M1 `retry` | `midSnapshot` |
| 不产生隐式重试轮次 | 通过 | attempt 恒为 `1`，M1 延后用同 `retryCount`，无新增 `messageId` | `checks.attemptUnchanged` |
| 任务最终收敛 | 通过 | 桩 75 秒后 `success`（实测 75.5s） | `taskSuccessAfterSeconds` |
| 两条账本最终一致 | 通过 | M0/M1 均 `terminal success`（`TASK_SUCCESS`，143.8s 内） | `finalSnapshot` / `settledAfterSeconds` |
| 注入可路由 | 通过 | 两次注入 `unroutable=0` | `injection` |

任务 `2130221060735926274`，runId `4456c2b9-ce5a-4c03-b66f-c7b715ae3db8`，attempt 1。中段快照以可观测字段证明 M0 未被抢占：`claim_owner` 仍为 W1、`claim_until` 已过期而行仍为 `processing`。探针未采集 `claim_token`（`sys_dispatch_consumption.claim_token` 存在但未纳入快照），因此本轮不以 token 相等作为判据，改以「持有者 + 领取到期时间 + 行状态」三字段为准；如需 token 级证据，留待 M3-03 起的探针补齐。M1 的 `DISPATCH_EXECUTION_ALIVE_REMOTE` 只能由「非本机 accepted 且租约存活」的 W2 产生，证明跨 Worker 收到并正确延后。

## 5. 后端改动与测试

- `DispatchMessageHandler.process()` 拆开 `SUBMITTING` 与 `SUBMITTED/ABANDONED`：`SUBMITTING` 且本地未 accepted 但 GPU 租约存活时走 `deferRemoteExecution()`（`releaseForRetry` code=`DISPATCH_EXECUTION_ALIVE_REMOTE` + `publishRetryAfter(retryCount 不变, 120)`）。
- `TaskDispatchConsumptionService.claim()` 在 `reclaimExpired` 前先查 `GpuLeaseService.isExecutionOwnedByLiveWorker`，存活则返回 `IN_PROGRESS` 不抢占。
- `GpuLeaseService.isExecutionOwnedByLiveWorker(taskId, runId, now)` 用 `findActive(now)`（`lease_token` 非空、未释放、未过期）判定原执行仍存活。
- 新增单测：handler `submittingRedeliveryWithLiveRemoteExecutionDefers...`、`submittingRedeliveryWithoutLiveExecutionConvergesToFailure`；consumption `expiredProcessingRowIsNotReclaimedWhileRemoteExecutionIsAlive`；并适配 4 个测试类构造器。

## 6. CI 与门禁

- 代码头 `827851b` 的 GitHub Actions run `48021556560`：5 个 Job 全绿（`init-scripts` / `frontend` / `python` / `deployment-scripts` / `backend`）。
- 本地后端定向测试通过：`DispatchMessageHandlerTest`、`TaskDispatchConsumptionServiceTest`、`DispatchConfigBoundaryIT`、`MySqlTaskPersistenceIT`（IT 需 `MYSQL_IT_USERNAME=root MYSQL_IT_PASSWORD=123456`）。

## 7. 残余风险与未执行项

- 本机无 Docker，按 M3-01 已签收口径用「同机双 JVM、双虚拟槽」实现；未验证真正的容器网络命名空间隔离。
- `claim()` 的活执行检查用 JVM 时钟 `LocalDateTime.now()`，未用数据库时钟判定共享 TTL，属阶段收尾口径。
- M3-03 起（失联旧实例写回、取消传播、槽位恢复）未执行，保持暂停。
