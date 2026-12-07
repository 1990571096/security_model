# M1 第三轮复修验收记录：RabbitMQ 默认交付与单 Worker 可靠性

- 阶段：M1（第三轮复修送审）
- 状态：**门禁目标绑定、完整重试队列校验与证据补齐完成；阶段待评审**
- 拓扑：1 API + 1 Worker（未进入 M2/M3）
- 验收日期：2026-12-07（Asia/Shanghai）
- 机器可读清单：[31-m1-acceptance.json](31-m1-acceptance.json)

## 1. 阶段与版本

| 项目 | 值 |
| --- | --- |
| 计划基线 | `a52fba09ada0fc644f4e897197f380071f790b06` |
| 分支 | `feature/r3-dispatch-idempotency` |
| 本轮送审源码 SHA | `2186a7cd6179c3490d46f3331d9c4964877560a1` |
| 源码提交 | `2186a7c fix(m1): bind ack and drain gates to worker broker target` |
| 上一轮源码 | `e8229285f88ff3e47d408896406b9d54a5df8816` |
| 验收文档 | 本文件与 `31-m1-acceptance.json` 的 docs 提交，位于 `2186a7c` 之后；文档提交只改验收材料，不改变 Java 业务代码 |
| 远端 CI | run `47729763362`，head `2186a7cd6179c3490d46f3331d9c4964877560a1`，见 §5.2 |
| 运行 jar | `migration-backend/target/security-model-backend-0.1.0-SNAPSHOT.jar`；Java 业务代码与 `dc28f01` 一致，本轮只改部署/验收脚本 |

本轮修改 `scripts/r4/R4.Common.ps1`、`scripts/r4/R4.AckBudgetCheck.ps1`、`scripts/r4/R4.DrainCheck.ps1` 和 `scripts/dev/Start-SecurityModelStack.ps1`，没有新增表、字段、迁移或 Java 业务逻辑。M1-02、M1-03 和 M1-07 的账本失败路径继续引用可定位的历史真实栈证据，并标明实际执行基线；M1-04、M1-05、M1-06 使用本轮真实栈重新实测。

## 2. 配置与环境

| 组件 | 实际值 |
| --- | --- |
| OS / Shell | Windows 11；PowerShell 7.6.4 |
| JDK / Maven | 本机 JDK 20，项目编译目标 17；Maven 3.8.1 |
| MySQL | 8.0.43，`127.0.0.1:3306` |
| RabbitMQ A（实际 Worker） | 4.1.8，Erlang OTP 27，节点 `r4test@localhost`，AMQP `127.0.0.1:5673`，management `15672`，`consumer_timeout=7200000ms` |
| RabbitMQ B（错配/低超时负例） | 4.1.8，节点 `r4peer@localhost`，AMQP `127.0.0.1:5674`，management `15673`，`consumer_timeout=60000ms` |
| 双 Broker vhost | 均为 `security_model_r4_m1_20261206`，同名工作/重试/DLQ 队列 |
| Redis | 8.4.0，`127.0.0.1:6379` |
| Python 桩 | Python 3.13.18，`pika 1.5.1`，`scripts/r4/r4_python_stub.py` |
| 修复 schema | `security_model_r4_m1_fix_20261206` |
| 同 Worker 故障 schema | `security_model_r4_m1_sameworker_20261206221525` |
| 三轮批次 schema | `security_model_r4_m1_batch_20261207085322` |
| 切换最终 schema | `security_model_r4_m1_switchfinal_20261207093104` |
| M1-07 历史 schema | `security_model_r4_m1_switch_20261206` |
| 主队列 | `security-model.dispatch.worker` |
| 重试队列 | `security-model.dispatch.retry.5s / 30s / 120s`，必须三条同时存在 |
| 死信队列 | `security-model.dispatch.dlq`（历史 1 条保留） |
| 消费领取 TTL | 标准 `300s`；重复投递专项使用 `20s` |
| 执行超时 | 标准 `3600s`；ACK 预算要求队列有效超时至少 `3690000ms` |
| 预取 / 并发 | 单 Worker、每消费者预取 1、单执行槽 |

隔离凭据只通过 `MYSQL_IT_PASSWORD`、`SECURITY_MODEL_JWT_SECRET` 和脚本参数传入，文档不打印凭据文件内容。

新增前置依赖：`R4.Common.ps1` 使用与 `rabbitmqctl` 同目录的 `rabbitmq-diagnostics.bat` 读取节点监听端口。标准部署必须保证该命令可执行，否则 ACK/Drain 门禁会拒绝放行，而不是降级为 TCP 探测。

### 2.1 关键复现命令

以下命令都在仓库根目录执行，敏感值使用环境变量。

```powershell
# 全量门禁（真实 MySQL、RabbitMQ、Redis）
$env:MYSQL_IT_HOST='127.0.0.1'; $env:MYSQL_IT_PORT='3306'
$env:MYSQL_IT_USERNAME='root'; $env:MYSQL_IT_PASSWORD='<从凭据文件读取，勿写入仓库>'
$env:RABBIT_IT='true'; $env:RABBIT_IT_HOST='127.0.0.1'; $env:RABBIT_IT_PORT='5673'
$env:RABBIT_IT_USER='guest'; $env:RABBIT_IT_PASSWORD='guest'; $env:RABBIT_IT_VHOST='/'
$env:REDIS_IT='true'
mvn -B -f migration-backend/pom.xml verify -Pmysql-it

# 标准启动：不传 -Mode、不传 -Role，默认 rabbit/all
.\scripts\dev\Start-SecurityModelStack.ps1 `
  -SchemaName security_model_r4_m1_fix_20261206 `
  -ApiPort 30849 -WorkerPort 18302 `
  -DbPassword $env:MYSQL_IT_PASSWORD `
  -RabbitHost 127.0.0.1 -RabbitPort 5673 `
  -RabbitUser $env:RABBITMQ_USERNAME -RabbitPassword $env:RABBITMQ_PASSWORD `
  -RabbitVhost security_model_r4_m1_20261206 `
  -RabbitNode r4test@localhost `
  -RabbitCtl tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -JwtSecret $env:SECURITY_MODEL_JWT_SECRET `
  -StateRoot tmp\deploy-stack\security_model_r4_m1_fix_20261206\rabbit-gate-positive

# 显式 DB 回退：只启动 API
.\scripts\dev\Start-SecurityModelStack.ps1 -Mode db -Role api `
  -SchemaName security_model_m101_default_20261206 `
  -ApiPort 18310 -DbPassword $env:MYSQL_IT_PASSWORD `
  -JwtSecret $env:SECURITY_MODEL_JWT_SECRET `
  -StateRoot tmp\m1-db-api-state

# ACK 预算核验：节点监听、AMQP 端点、vhost、队列必须指向同一个 Broker
.\scripts\r4\R4.AckBudgetCheck.ps1 `
  -RabbitCtl tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -NodeName r4test@localhost -Vhost security_model_r4_m1_20261206 `
  -Queue security-model.dispatch.worker -AmqpHost 127.0.0.1 -AmqpPort 5673 `
  -ExecutionTimeoutSeconds 3600

# 切换门禁：复用实际部署 state；密码参数是 -RootPassword（或 MYSQL_IT_PASSWORD）
.\scripts\r4\R4.DrainCheck.ps1 `
  -SchemaName security_model `
  -StatePath tmp\deploy-stack\security_model\rabbit\state.json `
  -RootPassword $env:MYSQL_IT_PASSWORD `
  -AllowDeploymentTargets -AsJson
```

`R4.AckBudgetCheck.ps1` 先校验 `rabbitmqctl` 节点监听端口与应用 AMQP 端点一致，再读取节点 `consumer_timeout`、队列策略 `consumer-timeout` 和队列参数 `x-consumer-timeout`，取较低有效值；标准启动在 API 声明队列后、Worker 启动前执行该核验。`R4.DrainCheck.ps1` 从 `state.json` 复用 schema、DB host/port、vhost、工作队列、重试前缀和 Broker 节点，并对完整 `5s/30s/120s` 集合逐条校验。

## 3. 逐项验收

结论只使用「通过 / 失败 / 未执行 / 阻塞」。`历史证据` 表示评审前已在真实栈执行、本轮未重跑；`本轮实测` 表示 `2186a7c` 工作树上的实际运行。

### 3.1 部署门禁

| 项目 | 结论 | 注入与实测值 | 断言 | 证据 |
| --- | --- | --- | --- | --- |
| P1-ACK 查错 Broker | **通过（本轮实测）** | A 节点 `r4test@localhost` + A 端点 `127.0.0.1:5673`：`matchedListener=127.0.0.1:5673`、`matchKind=listener-interface`、有效 `7200000ms`、要求 `3690000ms`、余量 `3510000ms`、`pass=true`。A 节点 + B 端点 `5674`：exit 1，报“Broker 目标不一致…应用配置 127.0.0.1:5674”。B 节点 + B 端点、低预算：有效 `60000ms`、要求 `4000ms`、余量 `56000ms`、`pass=true`；B 节点 + B 端点、标准预算：余量 `-3630000ms`、exit 1 | 节点监听与应用 AMQP 端点绑定；两端点同名拓扑时不能用 A 的队列/超时为 B 放行；低超时即使端点正确也拒绝标准预算 | `tmp/r4-m1-evidence/M1-gates-binding-20261207/ack-positive-A.log`、`ack-wrong-target-A-to-B.log`、`ack-positive-B-low-budget.log`、`ack-peer-budget-negative.log` |
| P1-ACK 标准部署拒绝 | **通过（本轮实测）** | ① 节点 A + Worker 配置 B `5674`：API 健康后 ACK 预检 exit 1，API 已停止，Worker 未启动，未写 `state.json`，`30850/30851` 无监听。② 节点 B + Worker 配置 B `5674`、队列有效超时 `60000ms`：API 健康后 ACK 预检 exit 1，报“ACK 预算不足 effective=60000ms…required=3690000ms”，API 已停止，Worker 未启动，未写 state，`30854/30855` 无监听。③ 正确 A 节点 + A 端点：预检 `pass`，state `ackBudgetChecked=true`，DrainCheck `pass=true` | 标准入口在 Worker 启动前失败关闭；不是只对脚本参数做负例 | `tmp/r4-m1-evidence/M1-gates-binding-20261207/standard-start-wrong-target.log`、`standard-start-low-timeout.log`、`standard-start-positive.log`、`standard-start-positive-current.state.json`、`standard-positive-drain.json` |
| P1-Drain 查错 Broker | **通过（本轮实测）** | state 为 B（`r4peer@localhost`、`127.0.0.1:5674`）；显式 `-NodeName r4test@localhost` 直接报“状态文件 brokerNode=r4peer@localhost 与 -NodeName=r4test@localhost 不一致”。state 缺 `rabbitHost/rabbitPort` 且未显式传参：拒绝；state 缺 broker node 且未显式传参：拒绝。B 正例 `brokerChecked=true`、`retryQueueCount=3`、`pass=true`；B 工作队列 `ready=1` 时阻断项为 `queue:security-model.dispatch.worker ready=1 unacked=0` | 不允许显式节点覆盖 state；目标字段缺失明确报错；查询目标与 state 绑定；积压不放行 | `tmp/r4-m1-evidence/M1-gates-binding-20261207/drain-node-conflict.log`、`drain-state-missing-target.log`、`drain-state-missing-node.log`、`drain-peer-positive.log`、`drain-peer-backlog.log` |
| P2-Drain 完整重试队列 | **通过（本轮实测）** | 标准前缀下删除 `retry.120s`：exit 1，报缺少 `security-model.dispatch.retry.120s`，并列出完整 `5s/30s/120s` 集合。自定义工作队列 + 自定义前缀完整声明三条：`pass=true`；删除自定义 `retry.custom.30s`：exit 1，报缺少 `security-model.dispatch.retry.custom.30s` | 不再只要求“至少一个前缀匹配”；标准与自定义前缀都校验完整集合 | `tmp/r4-m1-evidence/M1-gates-binding-20261207/drain-missing-retry.log`、`drain-custom-positive.log`、`drain-custom-missing.log` |
| P2-切换文档可复现 | **通过** | §6.2 命令补 `-SchemaName`、`-RootPassword`、`-AllowDeploymentTargets`；停止命令改为实际 stack state 目录；步骤改为先冻结新写入、保留 Relay/Worker 处理存量，门禁通过后才停旧栈 | 复制命令可直接执行；不在有积压时先停消费方 | 本文件 §6.2 |

### 3.2 M1 验收矩阵

| 验收ID | 结论 | 故障注入 / 动作 | 实测值 | 断言 | 证据位置 |
| --- | --- | --- | --- | --- | --- |
| M1-01 | **通过（默认入口历史复验；任务路径沿用已关闭证据）** | 不传 `-Mode/-Role` 启动标准脚本；核对 state 中模式、角色和两个进程；任务创建/start 路径沿用上一轮干净检出证据 | 默认 `mode=rabbit role=all`，API PID `13900`/端口 `30849`，Worker PID `29944`/端口 `18302`，两者健康；state `ackBudgetChecked=true`、有效超时 `7200000ms`。历史任务 `2129551853114195970` 创建 `pending`、显式 start 后 success、attempt 1、报告 200、Python 1；DB 回退任务 `2129553094024126466` success、`mode=db role=api` | 默认单 API + 单 Worker；创建仍为 pending，只有显式 start 才进入派发；显式 DB 回退保留 | `tmp/r4-m1-evidence/M1-gates-fix-20261206/standard-start-default.json`、`standard-start-default.state.json`；`tmp/r4-m1-evidence/M1-01-fix/*` |
| M1-02 | **通过（历史证据，基线 `9e9f44b`）** | 启动事务内回滚；mandatory 发布不可路由；在 `dead` 与任务收敛之间注入失败 | 回滚后 start HTTP 500，任务仍 `pending`，run/attempt NULL，Outbox/意图/账本 0，Python 未变；不可路由任务 failed，Outbox `dead attempts=1 published_at NULL RABBIT_UNROUTABLE`，意图 abandoned；`DispatchOutboxConvergenceIT 5/5` | 回滚无残留；收敛事务整体回滚；恢复后 dead 可重放；旧 token/旧轮次不能改写新状态 | `tmp/r4-m1-evidence/M1-02-rollback.txt`、`M1-02-unroutable.txt`；`DispatchOutboxConvergenceIT` |
| M1-03 | **通过（历史证据，基线 `9e9f44b`；重复投递子项由 P1-1 证据覆盖）** | Broker 重试耗尽前恢复；确认延迟 7 秒至耗尽；已发布消息重复投递；停 Worker 取消息后 replay | 重复投递任务 `2129524003883503617` success，Python 仅增加 1，账本 terminal，`duplicate=1 redelivered=1 ack=2`；死信任务 `2129524328052895745` `dead attempts=3` 后 replay 同 run/attempt success，Python 仅增加 1；短故障任务 `2129524635126259714` 自动发布后 success；确认耗尽任务 `2129530409156087810` success，Outbox dead attempts=3，replay 被拒 `DLQ_REPLAY_REQUIRES_NEW_ATTEMPT`；停 Worker 任务 `2129531437574299649` 重启后 success，4 条消息 ACK，Python 仅增加 1 | 超时记录完整；短故障自动恢复；耗尽可重放；同 run/attempt 至多一次 Python | `tmp/r4-m1-evidence/M1-03-duplicate.txt`、`M1-03-broker-dead.txt`、`M1-03-replay.json`、`M1-03-short-outage.txt`、`M1-03-confirm-exhaust-replay.json`、`M1-03-confirm-replay.json` |
| M1-04 | **通过（本轮实测；含同一 Worker 下一条任务）** | ① 75 秒 Python 执行中断开 Worker 的 MySQL 代理 18 秒，恢复后等待终态；② 原 Worker 不重启，直接提交下一条任务；③ 保留重复投递、延迟转发失败和 ACK 预算证据 | 故障任务 `2129580616635994113`，run `f3919b5c-a5ce-447e-849e-3ad8d0dddefe`，attempt 1，Python PID `33180`；断链时任务 `running`、账本 `processing`；故障任务 75.1 秒 success、账本 terminal/success、Python 仅 1；Worker PID `7728` 前后未变；下一条任务 `2129580938121007106` 在同一 Worker `7728` 上 success、Python 1，租约 `f675e6a0...` 已释放（释放时间 `22:18:32.897`）；API PID `22200` | 原投递不提前 ACK；恢复后 120 秒内明确终态；Python 至多 1；槽位释放后同一 Worker 完成下一条任务；重复投递和延迟转发保留既有证据 | `tmp/r4-m1-evidence/M1-04-same-worker-20261206/same-worker.json`、`run.log`、`workspace/.../result.json`；`tmp/r4-m1-evidence/M1-04-fix/*`；`M1-04-delay-publish-fail/*` |
| M1-05 | **通过（本轮实测，3 秒桩三轮）** | 单 Worker、单槽，每轮并发提交 6 条 3 秒短桩，连续 3 轮；逐秒采样 | schema `...batch_20261207085322`，API PID `14792`、Worker PID `11608`，API 就绪 `14.82s`；三轮耗时 `24.76 / 20.81 / 20.71s`；每轮 6 条 success、6 条 terminal/success、每任务 Python 1；三轮峰值活跃租约均 1、峰值 Python 进程均 1；逐秒采样数 `26 / 22 / 22`；每任务记录 create/start 请求耗时 | 每轮 90 秒内全部完成；任一采样时刻至多 1 个活跃租约；执行进程峰值 1；等待可观测并归零 | `tmp/r4-m1-evidence/M1-05-three-rounds-3s-20261207/three-rounds.json`、`run.log` |
| M1-06 | **通过（本轮最终脚本实测）** | 真实栈执行 `db → rabbit → db`，每段各一条任务；Rabbit 段任务启动约 700ms 时执行 DrainCheck 负例，完成后再次 DrainCheck；核对 legacy 队列 | schema `...switchfinal_20261207093104`：db 任务 `2129750606493528066` success、Python 1；rabbit 任务 `2129750766149722114` success、Python 1、账本 `terminal:success`；db 回退任务 `2129750870923436034` success、Python 1。DB 模式没有消费账本，空 `ledger` 是预期，不是缺失。busy DrainCheck exit 1，阻断项 `outbox:unpublished=1`、`intent:pending_or_submitting=1`、`queue:security-model.dispatch.worker ready=0 unacked=1`；任务完成后 DrainCheck `pass=true`。legacy 队列切换前后均 `messages=1 ready=1 unacked=0 consumers=0` | 残留未收敛时拒绝切换；drain 后切换无丢失、无双派发；旧队列无新消费者；最终脚本可复现 | `tmp/r4-m1-evidence/M1-06-switch-final-20261207/switch-final.json`、`drain-rabbit-busy.json`、`legacy-before.json`、`legacy-after.json`、`run.log` |
| M1-07-A | **通过（历史证据，M1 初版工作树 `9e9f44b`）** | 任务终态已提交后，注入 `BEFORE UPDATE ON sys_dispatch_consumption` 在 `NEW.status='terminal'` 时 `SIGNAL SQLSTATE '45000'`；原投递进入 `retry.120s`；删除触发器后等待重投 | 任务 `2129528600702320641`，run `ff5133a0-1ce2-41e7-ac9e-ed4ae5720a73`，attempt 1；任务 success、Python 仅 1；账本先 `processing`，触发器仍报错；删除触发器后重投，账本变为 `terminal/success/TASK_SUCCESS`，任务/运行/attempt 不变 | 终态写入失败不丢任务；重投后账本收敛；Python 不重复启动 | `tmp/r4-m1-evidence/M1-07-summary.txt`、`M1-07/before.txt`、`M1-07/after.txt`、`M1-07/late-old.txt` |
| M1-07-B | **通过（历史证据，`dc28f01`）** | attempt 1 已 failed 后，把 attempt 1 账本预置为 `processing`（claim 过期 60 秒、旧 token `11111111-2222-4333-8444-555555555555`），retry 启动 attempt 2，再重投 attempt 1 旧 payload | attempt 1 run `18af1777-927b-4b6b-8b3e-2089a5dd233e` failed；attempt 2 run `fea1bd0b-75b2-45c6-937a-09b68314a5a8` success；旧消息重发、routed=true，attempt 2 完成后消费；旧账本 `terminal/failed/TASK_FAILED`，新账本 `terminal/success/TASK_SUCCESS`；任务 success、`currentAttempt=2`、报告 200、Python 2 次（attempt 1/2 各 1），无第三次 | 旧消费按可核验历史结算；新轮次和报告不被改写；旧 token 不影响新状态；Python 不重复启动 | `tmp/r4-m1-evidence/M1-07-fix/attempt1-markers.json`、`preseed.json`、`attempt2-start.json`、`late-after-attempt2.json`、`final.json` |

### 3.3 关键项补充说明

**ACK 的 Broker 目标绑定。** `R4.Common.ps1` 通过 `rabbitmq-diagnostics -n <node> listeners` 读取节点实际 AMQP 监听，要求监听端口与 `-AmqpPort` 一致，并匹配监听地址与应用 `-AmqpHost`。匹配方式包括精确接口、loopback、通配 loopback 和通配节点地址；通配 loopback 还要求节点名本身属于本机，避免远端节点用 `0.0.0.0:同端口` 冒充本地 Broker。匹配失败时输出双方监听并拒绝，不再只做 TCP 可达检查。`Start-SecurityModelStack.ps1` 把预检解析出的 `brokerNode` 写入 state，后续 DrainCheck 复用同一节点。

**Drain 的目标与完整队列集合。** `R4.DrainCheck.ps1` 读取 state 的 `rabbitHost/rabbitPort/rabbitNode`，显式 `-NodeName` 与 state 冲突直接报错；state 缺 host/port 或节点且未显式补齐时拒绝。Broker 检查先执行同一套端点绑定，再读取工作队列和 `5s/30s/120s` 三条重试队列；缺少任一条立即报出完整预期集合。自定义 `-RetryQueuePrefix` 使用同一逻辑。`-AsJson` 失败时先输出 JSON 再 `exit 1`，便于机器读取。

**M1-04 同一 Worker 的槽位复用。** 本轮没有重启故障 Worker。故障任务 `2129580616635994113` 在 Python PID `33180` 运行期间断开 MySQL 代理 18 秒，期间任务 `running`、账本 `processing`；恢复后 75.1 秒 success、Python 仅 1。随后在同一 Worker PID `7728` 上提交 `2129580938121007106`，success、Python 1；租约 token 从 `f675e6a0...` 变为空并记录释放时间。

**M1-05 三轮批次。** 三轮均由同一 Worker `11608` 执行，每轮 6 条任务、每任务 Python 1、峰值活跃租约 1、峰值 Python 进程 1；等待时间来自 `sys_dispatch_outbox.created_at` 到 `published_at` 的毫秒差。`apiReadySeconds=14.82` 是 API 健康就绪耗时；`workerReadyAfterApiSeconds=0.19` 是 API 就绪后等待 Worker 健康检查的间隔，不是 Worker 进程启动总耗时，验收表按此口径解释。

**历史证据的 SHA 归属。** M1-02、M1-03 的原始日志时间为 2026-12-06 18:29–18:54，对应 M1 初版工作树，随后提交为 `9e9f44b890a16914646e2af49e7e01f8355b789b`；M1-07-A 属于同一初版工作树。M1-07-B 是上一轮 `dc28f01` 上的实测，二者分列，不再合并为一条“M1-07 通过”。

## 4. 数据库与文件变更

本轮没有 DDL 或数据迁移。脚本层变更：

- `scripts/r4/R4.Common.ps1`：新增 `rabbitmq-diagnostics` 解析、节点监听读取、本机节点判定和 `Assert-R4BrokerEndpointBinding`。
- `scripts/r4/R4.AckBudgetCheck.ps1`：读取节点/队列超时前先校验 Broker 目标，输出 `brokerBinding`。
- `scripts/r4/R4.DrainCheck.ps1`：state 目标绑定、显式节点冲突拒绝、完整重试队列集合、`-AsJson` 失败退出语义。
- `scripts/dev/Start-SecurityModelStack.ps1`：state 记录预检解析出的 `brokerNode`，后续 DrainCheck 不再使用未经校验的输入节点。
- `README.md` 的三处 DB 回退命令已含 `-Role api`；本轮未改业务 Java 代码。

## 5. 测试门禁与残余风险

### 5.1 本地全量测试

| 项目 | 值 |
| --- | --- |
| 命令 | `mvn -B -f migration-backend/pom.xml verify -Pmysql-it` |
| 日志 | `tmp/r4-m1-rerepair3c-verify.log` |
| 结果 | **BUILD SUCCESS** |
| 单元测试 | 400，失败 0，错误 0，跳过 0 |
| 集成测试 | 142，失败 0，错误 0，跳过 0 |
| 总耗时 | 2:42 |
| 说明 | 首次复跑缺少 `MYSQL_IT_PASSWORD`，140 个集成测试在静态初始化阶段报 `NoClassDefFound`，不是产品代码失败；补齐 MySQL 凭据并设置 `RABBIT_IT=true`、`REDIS_IT=true` 后全量通过。 |

### 5.2 远端 CI

- 本轮 run `47729763362`，head `2186a7cd6179c3490d46f3331d9c4964877560a1`，结论 **success**；backend、python、frontend、deployment-scripts、init-scripts 五个 Job 全部 success。
- 上一轮 run `47662325135`（head `798eae9`）与 `47661946627`（head `652c335`）的五个 Job 均已 success。

### 5.3 残余风险与未执行项

1. **M1-02/M1-03/M1-07-A 为 `9e9f44b` 历史证据。** 相关代码路径在本轮脚本修改中未变；若评审要求所有矩阵项都在 `2186a7c` 重跑，应标记为待复验，而不是本轮通过。
2. **M1-07 两条路径分属不同基线。** A 来自初版工作树，B 来自 `dc28f01`；证据清单分别记录，不能用一个 SHA 覆盖两条路径。
3. **未执行真实 LDD/GPU。** 本轮使用 Python 协议桩验证派发可靠性；未启动真实训练，未进入 M2 双 API 或 M3 双 Worker。
4. **M1-01 任务路径沿用上一轮。** 本轮复验的是默认 `rabbit/all` 启动和 state，不重复创建任务；任务 pending/start 证据来自已关闭的 M1-01 记录。
5. **`rabbitmq-diagnostics` 是新增部署依赖。** 缺失时门禁拒绝放行；生产部署包需与 `rabbitmqctl` 一同提供。

## 6. 启停、切换与回退

### 6.1 默认启动

```powershell
.\scripts\dev\Start-SecurityModelStack.ps1 `
  -SchemaName security_model `
  -DbPassword $env:MYSQL_IT_PASSWORD `
  -RabbitPort 5672 -RabbitUser $env:RABBITMQ_USERNAME -RabbitPassword $env:RABBITMQ_PASSWORD `
  -RabbitVhost / `
  -JwtSecret $env:SECURITY_MODEL_JWT_SECRET
```

不传 `-Mode/-Role` 时默认 `rabbit/all`，即 1 API + 1 Worker。`db` 模式必须显式传 `-Mode db -Role api`。rabbit 模式会在 Worker 启动前执行 ACK 预算预检；节点监听与 AMQP 端点不一致、或队列有效超时不足时拒绝启动 Worker。

### 6.2 停旧栈、切换与回退

1. **只冻结新写入，不先停 Relay/Worker。** 在入口层拒绝新的 create/start 请求（反向代理、防火墙或维护开关）。旧 API 进程、Outbox Relay 和 Worker 继续运行，处理在途任务、重试和延迟队列存量。
2. 观察在途任务、意图、Outbox、消费账本、租约和队列计数下降；不要在仍有积压时停 Worker，否则会失去消费方。
3. 运行 DrainCheck，必须 `pass=true`；任一类 DB 残留、目标节点/AMQP 端点不一致、工作队列或三个重试队列缺失、队列 `ready+unacked` 非零都会 exit 1：

```powershell
.\scripts\r4\R4.DrainCheck.ps1 `
  -SchemaName security_model `
  -StatePath tmp\deploy-stack\security_model\rabbit\state.json `
  -RootPassword $env:MYSQL_IT_PASSWORD `
  -AllowDeploymentTargets -AsJson
```

4. `pass=true` 后记录任务、意图、Outbox、消费账本、租约和队列快照，再停止旧进程。`-StateRoot` 必须是包含该栈 `state.json` 的目录，不是整个 `tmp\deploy-stack`：

```powershell
.\scripts\dev\Stop-SecurityModelStack.ps1 `
  -StateRoot tmp\deploy-stack\security_model\rabbit `
  -DbPassword $env:MYSQL_IT_PASSWORD
```

5. 保留旧 vhost/队列，切换配置到新 schema/vhost；启动新拓扑，提交一条任务，核对创建 `pending`、显式 start 成功、报告可读、Python 1 次、队列清空。
6. 回退时按相反顺序停新栈，恢复旧 schema/vhost 配置，重新执行 DrainCheck 后启动旧拓扑；旧队列保持隔离，不接新消费者。

`-StatePath` 中的 `schema` 必须与 `-SchemaName` 一致；普通部署库使用 `security_model` 时需显式 `-AllowDeploymentTargets`，隔离验收库可省略。state 中的 `rabbitHost/rabbitPort/rabbitNode` 与 `ackBudget.brokerNode` 会参与目标校验，显式参数与 state 冲突会直接报错；state 缺少这些字段时门禁拒绝放行，而不是回退到默认 Broker。

## 7. 收尾状态

- 本轮测试应用端口 `18450/18451`、`18500`–`18504`、`30850`–`30855` 已停止监听；MySQL `3306`、RabbitMQ A `5673`、management `15672`、Redis `6379` 仍在运行。
- 已停止并移除 peer Broker B（节点 `r4peer@localhost`，`5674/15673` 无监听，`tmp/r4-rabbitmq-peer` 已删除）；B 上的自定义队列随之清理。
- 已删除被取代的隔离 schema：`security_model_r4_m1_20261206`、`...batch_20261206222004`、`...batch_20261206222117`、`...switchfinal_20261207090008/090022/090110/090220/090300/090532`。
- 保留隔离资源：`security_model_r4_m1_fix_20261206`、`...sameworker_20261206221525`、`...batch_20261207085322`、`...switch_20261206`、`...switchfinal_20261207093104`、主 vhost 及 DLQ 历史 1 条、legacy 队列 1 条、`tmp/r4-m1-evidence`。
- 未删除隔离验收 schema 或证据；未操作真实 LDD/GPU。

**阶段结论：M1 第三轮复修项已完成并送审；按评审要求停留在 M1，等待复验，不进入 M2。**
