# M3-01 双 Worker、双虚拟槽与同槽竞争验收

- 状态：**M3-01 已完成实栈验收，停在送审点；M3-02 未启动**
- 验收日期：2026-12-08（Asia/Shanghai）
- M2 签收基线：`94d8851`；本次开发起点：`84785a5`
- 分支：`feature/m3-dual-worker`
- 范围：只验证双 Worker、双虚拟槽、同槽竞争与单 Worker 回退；不验证跨 Worker 重投、失联旧实例写回、取消传播和真实 GPU

## 1. 拓扑与配置

两个 Worker 是两个独立 JVM 进程，不是容器。M3-01 用独立端口、独立 Spring 上下文、独立 state root、独立 `worker.id` 和独立归属锁模拟实例隔离；两者共享同一个 MySQL schema 和同一个 Rabbit 队列。没有使用真实 GPU，`gpuSlotId` 是数据库租约中的虚拟槽。

| 项目 | 双槽拓扑 | 同槽拓扑 |
| --- | --- | --- |
| Worker 1 | `worker-m3-w1`，端口 31083，slot `m3-slot-a`，锁 `security_model_r4_worker_w1` | `worker-m3-w1`，slot `m3-slot-shared` |
| Worker 2 | `worker-m3-w2`，端口 31084，slot `m3-slot-b`，锁 `security_model_r4_worker_w2` | `worker-m3-w2`，slot `m3-slot-shared` |
| API | 31081/31082，LB 31080 | 同左 |
| 队列 | 每次运行独立 `security-model.m3.dispatch.worker.<stamp>` | 同左 |
| 配额 | 全局 10、每用户 10，仅为容纳 6 条验收任务 | 同左 |
| 执行器 | `scripts/dev/m3_01_stub.py`，每条固定 3 秒 | 同左 |
| 重试 | `max-retries=20`，`gpu-busy-retry-delay-seconds=1` | 同左 |

`gpu-busy-retry-delay-seconds` 默认仍是 `0`，即保留 M2 的 5/30/120 秒重试梯；只有 M3 同槽验收显式设为 1 秒。

## 2. 可复现命令

前置环境变量（密码和 JWT 从本机既有测试密钥文件读取，不写入仓库）：

```powershell
$env:MYSQL_IT_PASSWORD = (Get-Content .\tmp\r4-m1-secrets.json -Raw | ConvertFrom-Json).mysqlRootPassword
$env:SECURITY_MODEL_JWT_SECRET = (Get-Content .\tmp\r4-jwt-secret.txt -Raw).Trim()
```

先构建 jar 并初始化隔离库：

```powershell
mvn -f migration-backend/pom.xml -DskipTests package
.\scripts\r4\R4.PrepareDatabase.ps1 -SchemaName security_model_r4_m3_20261208b `
  -RootPassword $env:MYSQL_IT_PASSWORD -DbUser root `
  -VabDatasetRoot 'F:\Study\AI\learn_Pytorch\data_set'
```

启动双槽并运行探针：

```powershell
.\scripts\dev\Start-SecurityModelM3.ps1 -Topology DualSlot `
  -SchemaName security_model_r4_m3_20261208b `
  -PythonExecutable 'D:\Anaconda\python.exe' `
  -StateRoot .\tmp\deploy-stack\security_model_r4_m3_20261208b\m3-dual-slot `
  -RabbitNode r4test@localhost `
  -RabbitCtl .\tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat

$env:M3_STATE_ROOT = (Resolve-Path .\tmp\deploy-stack\security_model_r4_m3_20261208b\m3-dual-slot)
$env:M3_API_PORTS = '31081,31082'
$env:M3_DB = 'security_model_r4_m3_20261208b'
$env:M3_DB_USER = 'root'
$env:M3_DB_PASSWORD = $env:MYSQL_IT_PASSWORD
$env:M3_TOPOLOGY = 'DualSlot'
$env:M3_OUT = '.\tmp\m3-01-dual-slot.json'
& 'D:\Anaconda\python.exe' .\scripts\dev\m3_01_acceptance.py
```

同槽拓扑将 `-Topology` 改为 `SameSlot`、state root 和输出文件改为 `m3-same-slot`，其余相同。探针在结束时自动调用 `Stop-SecurityModelMultiInstance.ps1 -Force`，并在证据 JSON 中记录停止时间和退出码。

## 3. 双槽证据

双槽 6 条任务全部 `success`，每条只启动一次；两个 Worker 各执行 3 条；槽位峰值总占用 **2**，单槽峰值 **1**；两条首任务的实际执行区间重叠 **2.803 秒**。

| 任务 | Worker | 槽 | 启动次数 | 开始（UTC） | 结束（UTC） |
| --- | --- | --- | ---: | --- | --- |
| 2130168639494082562 | w1 | m3-slot-a | 1 | 05:12:37.327 | 05:12:40.335 |
| 2130168640618168321 | w2 | m3-slot-b | 1 | 05:12:37.531 | 05:12:40.539 |
| 2130168640840454145 | w1 | m3-slot-a | 1 | 05:12:40.682 | 05:12:43.688 |
| 2130168641171804162 | w2 | m3-slot-b | 1 | 05:12:40.902 | 05:12:43.909 |
| 2130168641025015809 | w1 | m3-slot-a | 1 | 05:12:44.018 | 05:12:47.023 |
| 2130168641356365825 | w2 | m3-slot-b | 1 | 05:12:44.240 | 05:12:47.245 |

进程时间：W1 JVM `05:11:54.442Z` 启动，W2 JVM `05:12:12.772Z` 启动，整栈 `05:12:55.683Z` 停止。`slotOccupancy` 以 0.2 秒间隔轮询数据库，共 58 个样本，峰值 2；`maxOverlapAllFromStub` 为 2。

证据：`tmp/m3-01-dual-slot.json`、`tmp/deploy-stack/security_model_r4_m3_20261208b/m3-dual-slot/worker-1-events.jsonl`、`worker-2-events.jsonl`。

## 4. 同槽证据

同槽 6 条任务全部 `success`，每条只启动一次；两个 Worker 都实际获得过槽位（w1 2 条、w2 4 条）；槽位峰值总占用 **1**，单槽峰值 **1**，任意两条任务执行区间不重叠。任务因 `GPU_BUSY` 以 1 秒延迟重试，未触发失败收敛。

| 任务 | Worker | 槽 | 启动次数 | 开始（UTC） | 结束（UTC） |
| --- | --- | --- | ---: | --- | --- |
| 2130169050296827905 | w1 | m3-slot-shared | 1 | 05:14:15.667 | 05:14:18.674 |
| 2130169051345342465 | w2 | m3-slot-shared | 1 | 05:14:19.237 | 05:14:22.245 |
| 2130169051601256449 | w2 | m3-slot-shared | 1 | 05:14:22.656 | 05:14:25.662 |
| 2130169052318420993 | w2 | m3-slot-shared | 1 | 05:14:25.981 | 05:14:28.986 |
| 2130169052062629889 | w2 | m3-slot-shared | 1 | 05:14:29.308 | 05:14:32.313 |
| 2130169051869630466 | w1 | m3-slot-shared | 1 | 05:14:37.408 | 05:14:40.414 |

进程时间：W1 JVM `05:13:32.615Z` 启动，W2 JVM `05:13:51.342Z` 启动，整栈 `05:14:49.845Z` 停止。`slotOccupancy` 共 133 个样本，峰值 1；`maxOverlapAllFromStub` 为 1。

证据：`tmp/m3-01-same-slot.json`、`tmp/deploy-stack/security_model_r4_m3_20261208b/m3-same-slot/worker-1-events.jsonl`、`worker-2-events.jsonl`。

## 5. 判定口径

- 不以任务 `success` 单独判定。每条任务必须同时具备：数据库 `success`、恰好一次 stub start/end、唯一 Worker/slot 记录。
- 双槽通过条件：`peakTotal=2`、两个不同槽均出现、`maxOverlapAll>=2`、每条任务 `launchCount=1`、失败/阻塞租约均为 0。
- 同槽通过条件：`peakTotal<=1`、`maxOverlapAll<=1`、两个 Worker 均执行过任务、每条任务 `launchCount=1`、失败/阻塞租约均为 0。
- 结束后数据库检查：18 条 M3-01 任务全部 `success`，0 条非 success；活跃租约 0、阻塞租约 0、未释放配额预留 0。

## 6. M2 单 Worker 回退

M3 入口是新增脚本，M2 的 `Start-SecurityModelMultiInstance.ps1` 默认仍是「LB + 双 API + 单 Worker」，配额 4/2，默认队列 `security-model.dispatch.worker`，归属锁 `security_model_r4_worker_owner`。回退步骤：

1. 停止 M3 拓扑：`.\scripts\dev\Stop-SecurityModelMultiInstance.ps1 -StateRoot <M3 state root> -Force`。
2. 用 M2 入口启动同一 schema：`.\scripts\dev\Start-SecurityModelMultiInstance.ps1 -SchemaName security_model_r4_m3_20261208b -StateRoot <M2 state root> -RabbitNode r4test@localhost -RabbitCtl <rabbitmqctl>`。
3. 检查 `topology.json` 只有 `worker` 一个 Worker，日志出现 `security_model_r4_worker_owner` 归属租约和消费容器启动。
4. M3 使用独立队列，回退后的 M2 Worker 不会消费 M3 队列中的残留消息；无需回滚数据库结构。

本次已用上述入口启动并停止一次 M2 单 Worker 拓扑，运行日志为 `tmp/m3-m2-fallback-start.log` 和 `tmp/m3-m2-fallback-stop.log`。

## 7. 限制与未覆盖项

- 两个 Worker 在同一台 Windows 主机上以独立 JVM 运行，没有容器网络命名空间隔离；这是 M3-01 的测试边界。
- 只使用虚拟槽和 3 秒 Python 桩，没有启动真实 GPU、训练或数据集解析。
- 未验证跨 Worker 重投、旧实例失联后的 fencing 写回、取消传播和槽位恢复；这些属于 M3-02。
- 未验证跨物理机高可用；M3 整体仍不等同于生产多机验收。

## 8. 测试与 CI

- 聚焦单测：`DispatchMessageHandlerTest` 通过，`GPU_BUSY` 断言 `publishRetryAfter(..., 1, 1)` 且不再走通用 `publishRetry`。
- 全量测试：`mvn -B -f migration-backend/pom.xml verify -Pmysql-it`，启用真实 MySQL、RabbitMQ、Redis。最终源码（含 `gpu-busy-retry-delay-seconds` 默认值 0 和测试等待条件）结果为 **411 单测 + 147 集成测试，0 失败、0 错误、0 跳过，BUILD SUCCESS**，日志见 `tmp/m3-full-verify4.log`。
- 此前 `m3-full-verify2.log`、`m3-full-verify3.log` 也均为全绿；`verify4` 是提交前最终源码的结果。
- CI 在源码和文档提交后执行，先固定源码再回填结果。
- 最终送审头 `4c97247` 的 CI run `47996920316`，`python`、`frontend`、`deployment-scripts`、`backend`、`init-scripts` 五个 Job 全部成功；更早的 `05a1756` run `47995476469` 也为五个 Job 成功。此后仅回填 CI 记录，源码未再改动。链接：`https://github.com/1990571096/security_model/actions/runs/47996920316`。
