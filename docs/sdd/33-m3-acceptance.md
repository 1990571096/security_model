# M3-01 双 Worker、双虚拟槽与同槽竞争验收

- 状态：**回退采样与 `.1s` DrainCheck 修复后待复审；未签收，M3-02 未启动**
- 验收日期：2026-12-08（Asia/Shanghai）
- M2 签收基线：`94d8851`；M3 开发起点：`84785a5`；上一轮复审头：`002e441`
- 上一轮源码提交：`1f61a03`；本轮修复提交：`bf8c04c`；文档提交见仓库当前头
- 分支：`feature/m3-dual-worker`
- 范围：只验证双 Worker、双虚拟槽、同槽竞争与单 Worker 回退；不验证跨 Worker 重投、失联旧实例写回、取消传播、槽位恢复和真实 GPU

## 1. 本轮修复

复审指出的两个 P1 和一个 P2 均已落到源码：

| 问题 | 修复 | 证据 |
| --- | --- | --- |
| 1 秒重试队列未声明 | `RabbitDispatchConfiguration` 新增 `<retry-prefix>1s`，TTL 1000ms，死信回到派发 exchange | `DispatchConfigBoundaryRabbitIT.retryTopologyDeclaresOneSecondQueue`；同槽实跑向 `.1s` 发布 26 次 |
| M3 未隔离 M2 流量 | M3 每次运行生成唯一 exchange、routing key、retry prefix、DLX、DLQ；M2 保留默认拓扑 | 绑定检查显示 M3 exchange 只绑定 M3 Worker 队列，默认 exchange 只绑定 `security-model.dispatch.worker` |
| 执行工作区共享、启动覆盖配置 | 每个 Worker 使用 `<stateRoot>/executor`；`Start-SecurityModelStack.ps1` 在未显式传参时保留已有 workspace 环境变量；API 与 Worker 共用逻辑 fingerprint workspace | 两个 Worker 命令行包含不同 executor 路径和相同的 `fingerprint-workspace=worker-local/<schema>` |
| 回退快照查错 vhost | `m3_01_acceptance.py` 的 `rabbitctl_json` 固定传 `-p <vhost>`；六条 M3 目标队列缺一条即失败；逐条要求前后增量 `== 0`；启动后核对 `topology.json` 的实际 host/port/vhost | 新回退任务 `2130200721066860545`，六队列快照 0→0，`m2ConnectionTarget` 与预期一致；错 vhost 负例拒绝 |
| DrainCheck 漏检 `.1s` | `R4.DrainCheck.ps1` 的必检重试后缀改为 `1s/5s/30s/120s`，缺失或 `ready+unacked>0` 均拒绝放行 | 缺 `.1s` 和 `.1s` 积压 1 条两个实栈负例均退出 1；脚本回归通过 |

`ExecutionFingerprintService` 仍以真实 workspace 执行 Python，只把 `fingerprint-workspace` 用于运行时快照。这样两个 Worker 可以使用不同本地目录，又不会因目录不同触发 `DISPATCH_SNAPSHOT_CHANGED`。

## 2. 拓扑与配置

两个 Worker 是两个独立 JVM 进程。M3-01 使用独立端口、独立 Spring 上下文、独立 state root、独立 `worker.id`、独立归属锁和独立执行目录；两者共享同一个 MySQL schema 和同一个 Rabbit M3 队列。没有使用真实 GPU，`gpuSlotId` 是数据库租约中的虚拟槽。

| 项目 | 双槽拓扑 | 同槽拓扑 |
| --- | --- | --- |
| Worker 1 | `worker-m3-w1`，端口 31083，槽 `m3-slot-a`，锁 `security_model_r4_worker_w1` | `worker-m3-w1`，槽 `m3-slot-shared` |
| Worker 2 | `worker-m3-w2`，端口 31084，槽 `m3-slot-b`，锁 `security_model_r4_worker_w2` | `worker-m3-w2`，槽 `m3-slot-shared` |
| API | 31081/31082，LB 31080 | 同左 |
| 队列 | 每次运行独立 `security-model.m3.dispatch.worker.<stamp>` | 同左 |
| Exchange | 每次运行独立 `security-model.m3.dispatch.exchange.<stamp>` | 同左 |
| Routing key | 每次运行独立 `task.m3.<stamp>.dispatch` | 同左 |
| 重试 | `1s/5s/30s/120s`，M3 的 `GPU_BUSY` 使用 1 秒 | 同左 |
| 配额 | 全局 10、每用户 10 | 同左 |
| 执行器 | `scripts/dev/m3_01_stub.py`，每条固定 3 秒 | 同左 |

最终复验使用干净 schema `security_model_r4_m3_20261208e` 和干净 vhost `security_model_r4_m3clean3_20261208`。

## 3. 可复现命令

```powershell
$env:MYSQL_IT_PASSWORD = (Get-Content .\tmp\r4-m1-secrets.json -Raw | ConvertFrom-Json).mysqlRootPassword
$env:SECURITY_MODEL_JWT_SECRET = (Get-Content .\tmp\r4-jwt-secret.txt -Raw).Trim()

mvn -f migration-backend/pom.xml -DskipTests package
.\scripts\r4\R4.PrepareDatabase.ps1 -SchemaName security_model_r4_m3_20261208e `
  -RootPassword $env:MYSQL_IT_PASSWORD -DbUser root `
  -VabDatasetRoot 'F:\Study\AI\learn_Pytorch\data_set'
```

创建干净 vhost 后启动双槽：

```powershell
rabbitmqctl -n r4test@localhost add_vhost security_model_r4_m3clean3_20261208
rabbitmqctl -n r4test@localhost set_permissions -p security_model_r4_m3clean3_20261208 guest '.*' '.*' '.*'

.\scripts\dev\Start-SecurityModelM3.ps1 -Topology DualSlot `
  -SchemaName security_model_r4_m3_20261208e `
  -PythonExecutable 'D:\Anaconda\python.exe' `
  -RabbitVhost security_model_r4_m3clean3_20261208 `
  -RabbitNode r4test@localhost `
  -RabbitCtl .\tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat

$env:M3_STATE_ROOT = (Resolve-Path .\tmp\deploy-stack\security_model_r4_m3_20261208e\m3-dual-slot)
$env:M3_API_PORTS = '31081,31082'
$env:M3_DB = 'security_model_r4_m3_20261208e'
$env:M3_DB_USER = 'root'
$env:M3_DB_PASSWORD = $env:MYSQL_IT_PASSWORD
$env:M3_TOPOLOGY = 'DualSlot'
$env:M3_OUT = '.\tmp\m3-01-dual-slot-final.json'
$env:M3_VHOST = 'security_model_r4_m3clean3_20261208'
$env:M3_RABBIT_NODE = 'r4test@localhost'
$env:M3_RABBIT_CTL = '.\tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat'
$env:M3_JWT_SECRET = $env:SECURITY_MODEL_JWT_SECRET
$env:M3_RUN_FALLBACK = 'true'
& 'D:\Anaconda\python.exe' .\scripts\dev\m3_01_acceptance.py
```

同槽将 `-Topology` 改为 `SameSlot`、state root 改为 `m3-same-slot`、输出改为 `m3-01-same-slot-final.json`，并把 `M3_RUN_FALLBACK` 设为 `false`。探针结束时自动停止栈，并记录停止时间和退出码。

## 4. 双槽证据

双槽 6 条任务全部 `success`，每条恰好一次 start/end，且 `workerId/runId/attempt/PID/gpuSlotId` 一致；两个 Worker 各执行 3 条；槽位峰值总占用 **2**，单槽峰值 **1**；首两条任务实际执行区间重叠。

| 任务 | Worker | 槽 | 启动/结束 | 开始（CST） | 结束（CST） |
| --- | --- | --- | ---: | --- | --- |
| 2130194388972261377 | w1 | m3-slot-a | 1/1 | 14:54:58.192 | 14:55:01.202 |
| 2130194390192803842 | w2 | m3-slot-b | 1/1 | 14:54:58.394 | 14:55:01.405 |
| 2130194390368964610 | w2 | m3-slot-b | 1/1 | 14:55:02.026 | 14:55:05.042 |
| 2130194390561902594 | w1 | m3-slot-a | 1/1 | 14:55:01.861 | 14:55:04.872 |
| 2130194390691926017 | w1 | m3-slot-a | 1/1 | 14:55:05.497 | 14:55:08.506 |
| 2130194390821949441 | w2 | m3-slot-b | 1/1 | 14:55:05.665 | 14:55:08.678 |

- `slotOccupancy` 以 0.2 秒间隔轮询，共 **68** 个样本，峰值 **2**，两个槽各自峰值 **1**。
- 从首批提交到全部终态 **14.498 秒**，低于 60 秒门限。
- 队列 `security-model.m3.dispatch.worker.20261208145340`，Worker PID 为 2956/30136。
- 证据：`tmp/m3-01-dual-slot-final.json`、`tmp/deploy-stack/security_model_r4_m3_20261208e/m3-dual-slot/worker-*-events.jsonl`。

## 5. 同槽证据

同槽 6 条任务全部 `success`，每条恰好一次 start/end；两个 Worker 都实际获得过槽位（w1 3 条、w2 3 条）；槽位峰值总占用 **1**，任意两条执行区间不重叠。

| 任务 | Worker | 启动/结束 | 开始（CST） | 结束（CST） |
| --- | --- | ---: | --- | --- |
| 2130195167032451073 | w1 | 1/1 | 14:58:03.486 | 14:58:06.501 |
| 2130195168420708353 | w2 | 1/1 | 14:58:07.174 | 14:58:10.189 |
| 2130195169217683458 | w2 | 1/1 | 14:58:10.988 | 14:58:14.002 |
| 2130195168693395457 | w1 | 1/1 | 14:58:14.520 | 14:58:17.531 |
| 2130195169020493826 | w2 | 1/1 | 14:58:18.213 | 14:58:21.224 |
| 2130195169351843842 | w1 | 1/1 | 14:58:22.098 | 14:58:25.108 |

- 共 **117** 个槽位样本，峰值 **1**。
- 日志中 `GPU_BUSY` **26** 次，向 `security-model.m3.dispatch.retry.20261208145642.1s` 的发布确认 **26** 次；`NO_ROUTE`/`RABBIT_UNROUTABLE` **0** 次，`DISPATCH_RETRY_EXHAUSTED` **0** 次。
- Broker 上同时存在该运行的 `1s/5s/30s/120s` 四个重试队列，主队列和 DLQ。
- 从首批提交到全部终态 **25.063 秒**，低于 60 秒门限。
- 证据：`tmp/m3-01-same-slot-final.json`、`tmp/deploy-stack/security_model_r4_m3_20261208e/m3-same-slot/worker-*-events.jsonl`。

## 6. M2 单 Worker 回退与流量隔离

上一轮回退证据的 `rabbitmqctl list_queues` 没有带 `-p <vhost>`，六条 M3 目标队列不在快照里，脚本把缺失按 0 处理，因此 `onlyM2Queue=true` **不能作为零增量证据**。本轮已修正采样并定向复跑一条回退任务。

修正后的采样：

- `queue_counts(vhost)` 通过 `rabbitmqctl -q -n <node> -p <vhost> list_queues` 查询，不再落到默认 vhost。
- 回退前后都要求六条 M3 目标队列全部存在；缺任意一条直接失败，不按 0 补齐。
- 六条目标队列逐条要求 `after - before == 0`，`delta <= 0` 不再放行。
- M2 入口显式传 `-RabbitHost/-RabbitPort/-RabbitVhost`；启动后读取 `topology.json` 的 `rabbit`，核对实际连接目标。
- 同时记录前后 `list_bindings`，核对 M3 exchange/DLX 只绑定 M3 队列，M2 exchange 只绑定 M2 队列。

复跑结果：

- 回退任务 `2130200721066860545` 经 M2 入口创建并启动，状态 `success`，恰好一次 start/end，身份一致；`workerId=worker-m2`，`gpuSlotId=default-gpu-0`，PID 6904。
- 实际连接目标：`127.0.0.1:5673`，vhost `security_model_r4_m3clean3_20261208`，与 M3 双槽/同槽使用同一个 Broker 和 vhost。
- 前后快照均包含 M3 主队列、DLQ 和 `1s/5s/30s/120s` 四条重试队列，六条计数均为 `0 → 0`；vhost 总队列数 `18 → 18`。
- 绑定检查：`security-model.m3.dispatch.exchange.20261208145340` 只绑定 `security-model.m3.dispatch.worker.20261208145340`；`security-model.m3.dlx.20261208145340` 只绑定 DLQ；`security-model.dispatch` 只绑定 `security-model.dispatch.worker`。
- 负例：用默认 vhost `/` 查询同一组目标队列时，六条全部缺失并抛错，未出现“缺失即 0”的假通过。

证据：`tmp/m3-01-fallback-final.json`、`tmp/m3-01-fallback-negative.json`、`tmp/deploy-stack/security_model_r4_m3_20261208e/m2-fallback-1796714342/`。

## 6.1 DrainCheck 的 `.1s` 完整性门禁

`R4.DrainCheck.ps1` 的标准重试队列从三条扩展为 `1s/5s/30s/120s`。两个实栈负例：

- 临时 vhost 只声明 `5s/30s/120s`，缺少 `.1s`：退出码 1，报“缺少预期重试队列 [security-model.dispatch.retry.1s]”。
- 声明 `.1s` 并保留 1 条消息：退出码 1，`blocking` 为 `queue:security-model.dispatch.retry.1s ready=1 unacked=0`。

`Test-SecurityModelStackScripts.ps1` 已增加断言，防止必检集合退回三条；脚本回归退出 0。证据：`tmp/m3-draincheck-1s-negative.json`、`tmp/m3-draincheck-missing-1s.log`、`tmp/m3-draincheck-backlog-1s.log`、`tmp/m3-draincheck-script-tests.log`。

## 7. 判定口径与测试门禁

- 不以任务 `success` 单独判定。每条任务必须同时满足：数据库 `success`、恰好一对匹配的 start/end、唯一 Worker/slot。
- 双槽：`peakTotal=2`、两个槽均出现、`maxOverlapAll>=2`、单槽峰值均为 1。
- 同槽：`peakTotal<=1`、`maxOverlapAll<=1`、两个 Worker 均执行过、单槽峰值为 1。
- 同槽重试：必须有真实 `GPU_BUSY` 发布到 `.1s`，且不可路由和重试耗尽均为 0。
- 回退：新任务成功、恰好一对 start/end；六条 M3 目标队列必须全部出现在前后快照中，且逐条增量为 0。
- DrainCheck：`.1s/5s/30s/120s` 四条重试队列必须齐全；任一队列缺失或 `ready+unacked>0` 均拒绝放行。

本轮干净 schema 新增 14 条任务（12 条 M3 + 2 条回退），全部 `success`，新增非 success 为 0；schema 中另有 2 条初始化种子历史 `failed`，不计入本轮。活跃租约 0、阻塞租约 0、未释放配额预留 0。

本地门禁：

```text
mvn -B -f migration-backend/pom.xml verify -Pmysql-it
Tests run: 411, Failures: 0, Errors: 0, Skipped: 0   (unit)
Tests run: 148, Failures: 0, Errors: 0, Skipped: 0   (integration)
BUILD SUCCESS
```

日志：`tmp/m3-fix-verify.log`。新增的 `retryTopologyDeclaresOneSecondQueue` 已实际执行并通过。

## 8. CI 结果

修复提交 `bf8c04c` 触发的 Migration Quality（run `48010324942`）已完成，五个 Job 全部成功：

| Job | 结果 |
| --- | --- |
| backend | success |
| python | success |
| frontend | success |
| init-scripts | success |
| deployment-scripts | success |

运行页：`https://github.com/1990571096/security_model/actions/runs/48010324942`。

本轮只修改 Python/PowerShell 验收与门禁脚本，未改 Java 业务代码；411 单测 + 148 集成测试沿用上一轮 `tmp/m3-fix-verify.log`。最终文档提交会再触发一次同一工作流，结论以仓库当前头的 Actions 记录为准。

## 9. 限制与未覆盖项

- 两个 Worker 在同一台 Windows 主机上以独立 JVM 运行，没有容器网络命名空间隔离；这是 M3-01 的测试边界。
- 只使用虚拟槽和 3 秒 Python 桩，没有启动真实 GPU、训练或数据集解析。
- M2 回退只验证单 Worker 接收和队列隔离，不代表跨物理机高可用。
- M3-02 至 M3-07 未启动；本轮不是 M3 阶段签收。
