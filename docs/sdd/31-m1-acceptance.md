# M1 第七轮定向复修验收记录：RabbitMQ 默认交付与单 Worker 可靠性

- 阶段：M1（第七轮定向复修送审）
- 状态：**Spring Boot 有效 Broker 端点与 vhost 已固定到规范目标；M1 仍待评审签收**
- 拓扑：1 API + 1 Worker（未进入 M2/M3）
- 验收日期：2026-12-07（Asia/Shanghai）
- 机器可读清单：[31-m1-acceptance.json](31-m1-acceptance.json)

## 1. 阶段与版本

| 项目 | 值 |
| --- | --- |
| 计划基线 | `a52fba09ada0fc644f4e897197f380071f790b06` |
| 分支 | `feature/r3-dispatch-idempotency` |
| 本轮送审源码 SHA | `2e4b7dac4237b11f3e093244a47d12c0d251d270` |
| 源码提交 | `2a641a5 test(m1): cover ambiguous amqp target at the gate`；`2e4b7da fix(m1): pin spring rabbit endpoint and vhost before start` |
| 上一轮源码 | `2a641a575175757c47b369206b88f5deaaf77264` |
| 上一轮文档 | `e970a59a440f690e42d6b0ee9447a91b5819671b` |
| 验收文档 | 本文件与 `31-m1-acceptance.json` 的 docs 提交，位于 `2e4b7da` 之后；文档提交只改验收材料，不改变 Java 业务代码 |
| 远端 CI | run `47765369790`，head `2e4b7dac4237b11f3e093244a47d12c0d251d270`，见 §5.2 |
| 运行 jar | `migration-backend/target/security-model-backend-0.1.0-SNAPSHOT.jar`；Java 业务代码未变，本轮只改启动脚本、公共地址格式函数和脚本回归 |

本轮修改 `scripts/r4/R4.Common.ps1`、`scripts/dev/Start-SecurityModelStack.ps1` 和 `scripts/dev/Test-SecurityModelStackScripts.ps1`。目标是关闭 P1：Spring Boot 的 `spring.rabbitmq.addresses` 优先级高于 `application.yml` 中的 `RABBITMQ_HOST/RABBITMQ_PORT` 占位符，继承的 `SPRING_RABBITMQ_ADDRESSES` 可以让 ACK 检查 A、Worker 实际消费 B。现在标准启动在创建 API/Worker 前把 `spring.rabbitmq.addresses`、`host`、`port`、`virtual-host` 和环境变量全部固定为同一个规范目标，并同时传给 JVM 命令行参数；ACK、state 和 Drain 继续使用同一规范值。

## 2. 配置与环境

| 组件 | 实际值 |
| --- | --- |
| OS / Shell | Windows 11；PowerShell 7.6.4 |
| JDK / Maven | 本机 JDK 20，项目编译目标 17；Maven 3.8.1 |
| MySQL | 8.0.43，`127.0.0.1:3306` |
| RabbitMQ A（实际 Worker） | 4.1.8，Erlang OTP 27，节点 `r4test@localhost`，AMQP `127.0.0.1:5673`，management `15672`，`consumer_timeout=7200000ms` |
| RabbitMQ B（历史错配/低超时负例） | 本轮已停止并删除，`5674/15673` 无监听；上一轮 `r4peer@localhost` 的低超时证据只作为历史记录，不再作为 M1 门禁依赖 |
| 单机直连边界 | M1 只接受 `rabbitmqctl` 节点宿主机可判定为本机、`-RabbitHost/-AmqpHost` 为规范 IPv4/IPv6 地址、且监听规范化后与目标地址精确一致（或通配监听覆盖该地址族和本机目标）的 Broker；远端节点、主机名、缩写 IPv4、前导零 IPv4、IPv4-mapped IPv6、通配目标和回环内不同 IP 一律拒绝 |
| 地址传递链 | 启动脚本在创建 API/Worker 前解析并规范化 `-RabbitHost`；把 `SPRING_RABBITMQ_ADDRESSES`、`SPRING_RABBITMQ_HOST/PORT`、`SPRING_RABBITMQ_VIRTUAL_HOST` 和对应 JVM 命令行参数固定为同一规范目标，覆盖继承的 `SPRING_RABBITMQ_ADDRESSES`；Java 环境、ACK 的 `-AmqpHost`、state 的 `rabbitHost` 和 Drain 均使用同一个规范值 |
| 双 Broker vhost | 历史双 Broker 使用同一 `security_model_r4_m1_20261206` 同名拓扑；本轮不再要求第二 Broker |
| Redis | 8.4.0，`127.0.0.1:6379` |
| Python 桩 | Python 3.13.18，`pika 1.5.1`，`scripts/r4/r4_python_stub.py` |
| 修复 schema | `security_model_r4_m1_fix_20261206` |
| 同 Worker 故障 schema | `security_model_r4_m1_sameworker_20261206221525` |
| 三轮批次 schema | `security_model_r4_m1_batch_20261207085322` |
| 切换最终 schema | `security_model_r4_m1_switchfinal_20261207100036` |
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
  -ApiPort 30983 -WorkerPort 30984 `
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

结论只使用「通过 / 失败 / 未执行 / 阻塞」。`历史证据` 表示评审前已在真实栈执行、本轮未重跑；`本轮实测` 表示 `2e4b7da` 工作树上的实际运行；`上一轮实测` 表示 `0335996` 或 `08f30b7` 上已验证、本轮脚本未改变该分支。

### 3.1 部署门禁

| 项目 | 结论 | 注入与实测值 | 断言 | 证据 |
| --- | --- | --- | --- | --- |
| P1-ACK 查错 Broker | **通过（本轮精确匹配与同机同端口回归）** | 受控诊断 `0.0.0.0:56149`、目标 `[::1]:56149`：exit 1，地址族不符；`127.0.0.1:56149`、目标 `127.0.0.2:56149`：exit 1，回环内不同 IP；同地址同端口 `127.0.0.1:56149`：`verified=true`、`matchKind=listener-interface`；`0.0.0.0:56149` 覆盖 `127.0.0.1` 和 `::` 覆盖 `::1` 的正例通过。真实 A `127.0.0.1:5673` 预检通过，`brokerChecked=true`，DrainCheck `pass=true` | 具体监听按规范化 IP 精确匹配；通配监听按 IPv4/IPv6 实际覆盖范围匹配；目标必须是明确的本机 IP；同机同端口不能拿另一个监听放行 | `tmp/r4-m1-evidence/M1-gates-binding-20261207-p1/wildcard-v4-to-v6.log`、`loopback-wrong-host.log`、`same-address.log`、`wildcard-v4-loopback.log`、`wildcard-v6-loopback.log`、`standard-drain.json` |
| P1-ACK 标准部署拒绝 | **通过（标准启动与 Drain 复验）** | 标准入口 `127.0.0.1:5673`：ACK 预检 `pass`，API PID `3232`、Worker PID `9624` 均健康启动，state `ackBudgetChecked=true`；DrainCheck `brokerChecked=true`、`matchedListener=127.0.0.1:5673`、`pass=true`。上一轮 A 队列 `consumer-timeout=60000` 的低超时负例仍保留：exit 1、Worker 未启动、未写 state；上一轮节点 A + Worker 配置 B `5674` 真栈错配证据保留 | 正确配置能启动 Worker 并通过 Drain；错误目标/不足预算在 Worker 启动前失败关闭 | `tmp/r4-m1-evidence/M1-gates-binding-20261207-p1/standard-start.log`、`standard-start/state-stopped-20261207-111107188.json`、`standard-drain.json`；历史 `standard-start-low-timeout-current.log`、`standard-start-wrong-target.log` |
| P1-ACK/Worker 地址一致性 | **通过（启动负例与正例）** | 启动传 `-RabbitHost 0177.0.0.1`：exit 1，报“拒绝有歧义的 IP 文本”，`stateWritten=false`，`30971/30972` 未监听，输出没有 `api starting/worker starting`；脚本门禁直接调用绑定函数传 `0177.0.0.1` 也拒绝；直接解析 `127.1`、`::ffff:127.0.0.1` 也拒绝；`127.0.0.1` 原样通过。上一轮规范启动后 state `rabbitHost=127.0.0.1`、`ackBudget.amqpHost=127.0.0.1`、API PID `35320`、Worker PID `2612`；DrainCheck `amqpHost=127.0.0.1`、`pass=true` | 有歧义文本在进程启动前失败关闭；Java 环境、ACK、state、Drain 使用同一规范地址 | `tmp/r4-m1-evidence/M1-gates-binding-20261207-p2/ambiguous-start.json`、`ambiguous-start.log`、`standard-start.out.log`、`standard-start/state-stopped-20261207-114319391.json`、`standard-drain.json`、`gate-summary.json`、`tmp/r4-m1-script-gates-binding6.log` |
| P1-Spring Broker 覆盖一致性 | **通过（本轮冲突覆盖与标准正例）** | 继承 `SPRING_RABBITMQ_ADDRESSES=127.0.0.1:5674`、启动参数 `-RabbitHost 127.0.0.1 -RabbitPort 5673`：exit 0，Worker 日志 `Attempting to connect to: [127.0.0.1:5673]`，`Created new connection ... amqp://...@127.0.0.1:5673/security_model_r4_m1_20261206`；state `springRabbitAddresses=127.0.0.1:5673`、`ackBudgetChecked=true`。再继承 `SPRING_RABBITMQ_VIRTUAL_HOST=/definitely-wrong-vhost`：Worker 仍连接上述预期 vhost，Drain `pass=true`、`retryQueueCount=3`。标准正例 Worker 实际连接、ACK、state、Drain 全部指向 `127.0.0.1:5673`、预期 vhost | 标准启动在创建 JVM 前固定 `spring.rabbitmq.addresses/host/port/virtual-host` 及对应环境变量，覆盖继承配置；ACK、state、Drain 与 Worker 实际连接一致 | `tmp/r4-m1-evidence/M1-gates-binding-20261207-p3/gate-summary.json`、`conflict-start.out.log`、`conflict-start/worker.log`、`conflict-vhost.out.log`、`conflict-vhost/worker.log`、`standard-start.out.log`、`standard-start/worker.log`、`standard-drain.json` |
| P1-Drain 查错 Broker / 跳过检查 | **通过（本轮实测）** | DrainCheck 使用同一绑定函数：受控 `0.0.0.0:56149`、state 目标 `[::1]:56149` 时 exit 1，在读取队列前被绑定拒绝。Rabbit state（`mode=rabbit`）加 `-SkipBroker`：exit 1；无 state 但显式传 Rabbit 参数并加 `-SkipBroker`：exit 1；state 与 `-NodeName` 冲突：exit 1；state 缺 host/port 或节点：exit 1。正确 Rabbit state：`brokerChecked=true`、`retryQueueCount=3`、`pass=true` | ACK 与 Drain 共用同一端点绑定；错误监听不能通过 Drain 放行；Rabbit 切换不能跳过队列检查 | `tmp/r4-m1-evidence/M1-gates-binding-20261207-p1/drain-wildcard-v4-to-v6.log`、`standard-drain.json`；`tmp/r4-m1-evidence/M1-gates-binding-20261207/rework4/rabbit-skip-broker.log`、`rabbit-skip-explicit.log`、`rabbit-correct-new.json`；历史 `drain-node-conflict.log`、`drain-state-missing-target.log`、`drain-state-missing-node.log` |
| P2-Drain 完整重试队列 | **通过（上一轮实测，本轮脚本未改）** | 独立 vhost 只声明工作队列、`retry.5s`、`retry.30s`，缺少 `retry.120s`：exit 1，报“缺少预期重试队列 [security-model.dispatch.retry.120s]；标准拓扑必须完整声明 5s, 30s, 120s”。显式 `-RetryQueueSuffixes 5s`：exit 1，报“不能缩小检查范围”。默认集合、三个队列齐全时 `retryQueueCount=3`、`pass=true`。自定义 `-RetryQueuePrefix` 的正例/缺一条负例沿用上一轮证据，前缀逻辑未变 | 标准 Rabbit 切换固定检查三条重试队列；调用参数只能使用完整集合；自定义前缀仍支持 | `rework4/missing-retry.log`、`rework4/retry-suffix-shrink.log`、`rework4/rabbit-correct-new.json`；历史 `drain-custom-positive.log`、`drain-custom-missing.log` |
| P2-切换文档可复现 | **通过（本轮更新）** | §6.2 命令含 `-SchemaName`、`-RootPassword`、`-AllowDeploymentTargets`；步骤明确先冻结新写入，保留 Relay/Worker 处理存量，门禁通过后才停旧栈；停写清单加入 retry 重投和 DLQ replay | 复制命令可直接执行；不在有积压时先停消费方；切换前覆盖所有会重投消息的入口 | 本文件 §6.2 |

### 3.2 M1 验收矩阵

| 验收ID | 结论 | 故障注入 / 动作 | 实测值 | 断言 | 证据位置 |
| --- | --- | --- | --- | --- | --- |
| M1-01 | **通过（默认入口历史复验；任务路径沿用已关闭证据）** | 不传 `-Mode/-Role` 启动标准脚本；核对 state 中模式、角色和两个进程；任务创建/start 路径沿用上一轮干净检出证据 | 默认 `mode=rabbit role=all`，API PID `13900`/端口 `30849`，Worker PID `29944`/端口 `18302`，两者健康；state `ackBudgetChecked=true`、有效超时 `7200000ms`。历史任务 `2129551853114195970` 创建 `pending`、显式 start 后 success、attempt 1、报告 200、Python 1；DB 回退任务 `2129553094024126466` success、`mode=db role=api` | 默认单 API + 单 Worker；创建仍为 pending，只有显式 start 才进入派发；显式 DB 回退保留 | `tmp/r4-m1-evidence/M1-gates-fix-20261206/standard-start-default.json`、`standard-start-default.state.json`；`tmp/r4-m1-evidence/M1-01-fix/*` |
| M1-02 | **通过（历史证据，基线 `9e9f44b`）** | 启动事务内回滚；mandatory 发布不可路由；在 `dead` 与任务收敛之间注入失败 | 回滚后 start HTTP 500，任务仍 `pending`，run/attempt NULL，Outbox/意图/账本 0，Python 未变；不可路由任务 failed，Outbox `dead attempts=1 published_at NULL RABBIT_UNROUTABLE`，意图 abandoned；`DispatchOutboxConvergenceIT 5/5` | 回滚无残留；收敛事务整体回滚；恢复后 dead 可重放；旧 token/旧轮次不能改写新状态 | `tmp/r4-m1-evidence/M1-02-rollback.txt`、`M1-02-unroutable.txt`；`DispatchOutboxConvergenceIT` |
| M1-03 | **通过（历史证据，基线 `9e9f44b`；重复投递子项由 P1-1 证据覆盖）** | Broker 重试耗尽前恢复；确认延迟 7 秒至耗尽；已发布消息重复投递；停 Worker 取消息后 replay | 重复投递任务 `2129524003883503617` success，Python 仅增加 1，账本 terminal，`duplicate=1 redelivered=1 ack=2`；死信任务 `2129524328052895745` `dead attempts=3` 后 replay 同 run/attempt success，Python 仅增加 1；短故障任务 `2129524635126259714` 自动发布后 success；确认耗尽任务 `2129530409156087810` success，Outbox dead attempts=3，replay 被拒 `DLQ_REPLAY_REQUIRES_NEW_ATTEMPT`；停 Worker 任务 `2129531437574299649` 重启后 success，4 条消息 ACK，Python 仅增加 1 | 超时记录完整；短故障自动恢复；耗尽可重放；同 run/attempt 至多一次 Python | `tmp/r4-m1-evidence/M1-03-duplicate.txt`、`M1-03-broker-dead.txt`、`M1-03-replay.json`、`M1-03-short-outage.txt`、`M1-03-confirm-exhaust-replay.json`、`M1-03-confirm-replay.json` |
| M1-04 | **通过（本轮实测；含同一 Worker 下一条任务）** | ① 75 秒 Python 执行中断开 Worker 的 MySQL 代理 18 秒，恢复后等待终态；② 原 Worker 不重启，直接提交下一条任务；③ 保留重复投递、延迟转发失败和 ACK 预算证据 | 故障任务 `2129580616635994113`，run `f3919b5c-a5ce-447e-849e-3ad8d0dddefe`，attempt 1，Python PID `33180`；断链时任务 `running`、账本 `processing`；故障任务 75.1 秒 success、账本 terminal/success、Python 仅 1；Worker PID `7728` 前后未变；下一条任务 `2129580938121007106` 在同一 Worker `7728` 上 success、Python 1，租约 `f675e6a0...` 已释放（释放时间 `22:18:32.897`）；API PID `22200` | 原投递不提前 ACK；恢复后 120 秒内明确终态；Python 至多 1；槽位释放后同一 Worker 完成下一条任务；重复投递和延迟转发保留既有证据 | `tmp/r4-m1-evidence/M1-04-same-worker-20261206/same-worker.json`、`run.log`、`workspace/.../result.json`；`tmp/r4-m1-evidence/M1-04-fix/*`；`M1-04-delay-publish-fail/*` |
| M1-05 | **通过（本轮实测，3 秒桩三轮）** | 单 Worker、单槽，每轮并发提交 6 条 3 秒短桩，连续 3 轮；逐秒采样 | schema `...batch_20261207085322`，API PID `14792`、Worker PID `11608`，API 就绪 `14.82s`；三轮耗时 `24.76 / 20.81 / 20.71s`；每轮 6 条 success、6 条 terminal/success、每任务 Python 1；三轮峰值活跃租约均 1、峰值 Python 进程均 1；逐秒采样数 `26 / 22 / 22`；每任务记录 create/start 请求耗时 | 每轮 90 秒内全部完成；任一采样时刻至多 1 个活跃租约；执行进程峰值 1；等待可观测并归零 | `tmp/r4-m1-evidence/M1-05-three-rounds-3s-20261207/three-rounds.json`、`run.log` |
| M1-06 | **通过（本轮最终脚本实测）** | 真实栈执行 `db → rabbit → db`，每段各一条任务；Rabbit 段任务启动后执行 DrainCheck 负例，完成后再次 DrainCheck；核对 legacy 队列 | schema `...switchfinal_20261207100036`：db 任务 `2129758075567542273` success、Python 1、ledger 空；rabbit 任务 `2129758228974149634` success、Python 1、账本 `terminal:success`；db 回退任务 `2129758337279496194` success、Python 1、ledger 空。DB 模式没有消费账本，空 `ledger` 是预期，不是缺失。busy DrainCheck exit 1，阻断项 `outbox:unpublished=1`、`intent:pending_or_submitting=1`、`task:running=1`；该采样工作队列 `unacked=0`，阻断来自 Outbox/意图/运行任务，不再复用旧证据的 `unacked=1`。任务完成后 DrainCheck `pass=true`。legacy 队列切换前后均 `messages=1 ready=1 unacked=0 consumers=0` | 残留未收敛时拒绝切换；drain 后切换无丢失、无双派发；旧队列无新消费者；最终脚本可复现 | `tmp/r4-m1-evidence/M1-06-switch-final-20261207/switch-final.json`、`drain-rabbit-busy.json`、`legacy-before.json`、`legacy-after.json`、`run.log` |
| M1-07-A | **通过（历史证据，M1 初版工作树 `9e9f44b`）** | 任务终态已提交后，注入 `BEFORE UPDATE ON sys_dispatch_consumption` 在 `NEW.status='terminal'` 时 `SIGNAL SQLSTATE '45000'`；原投递进入 `retry.120s`；删除触发器后等待重投 | 任务 `2129528600702320641`，run `ff5133a0-1ce2-41e7-ac9e-ed4ae5720a73`，attempt 1；任务 success、Python 仅 1；账本先 `processing`，触发器仍报错；删除触发器后重投，账本变为 `terminal/success/TASK_SUCCESS`，任务/运行/attempt 不变 | 终态写入失败不丢任务；重投后账本收敛；Python 不重复启动 | `tmp/r4-m1-evidence/M1-07-summary.txt`、`M1-07/before.txt`、`M1-07/after.txt`、`M1-07/late-old.txt` |
| M1-07-B | **通过（历史证据，`dc28f01`）** | attempt 1 已 failed 后，把 attempt 1 账本预置为 `processing`（claim 过期 60 秒、旧 token `11111111-2222-4333-8444-555555555555`），retry 启动 attempt 2，再重投 attempt 1 旧 payload | attempt 1 run `18af1777-927b-4b6b-8b3e-2089a5dd233e` failed；attempt 2 run `fea1bd0b-75b2-45c6-937a-09b68314a5a8` success；旧消息重发、routed=true，attempt 2 完成后消费；旧账本 `terminal/failed/TASK_FAILED`，新账本 `terminal/success/TASK_SUCCESS`；任务 success、`currentAttempt=2`、报告 200、Python 2 次（attempt 1/2 各 1），无第三次 | 旧消费按可核验历史结算；新轮次和报告不被改写；旧 token 不影响新状态；Python 不重复启动 | `tmp/r4-m1-evidence/M1-07-fix/attempt1-markers.json`、`preseed.json`、`attempt2-start.json`、`late-after-attempt2.json`、`final.json` |

### 3.3 关键项补充说明

**ACK/Drain 的 Broker 归属。** `R4.Common.ps1` 在读取 `rabbitmq-diagnostics` 监听前，先调用 `Test-R4NodeHostIsLocal` 判断 `rabbitmqctl` 节点宿主机是否本机；远端节点直接抛“Broker 目标不属于本机”。`-AmqpHost` 必须是明确可解析的 IPv4/IPv6 地址，主机名和通配地址直接拒绝。具体监听地址经 `IPAddress.Parse` 规范化后与目标 IP 精确比较，`127.0.0.1` 不再匹配 `127.0.0.2`；IPv4-mapped IPv6 先归一到 IPv4。通配监听只按实际地址族成立：`0.0.0.0` 只覆盖 IPv4，`::` 只覆盖 IPv6，且目标还必须属于本机单播地址或 `127.0.0.1`/`::1`；`*` 等无法唯一判定的监听不放行。受控同机同端口证据见 `wildcard-v4-to-v6.log`、`loopback-wrong-host.log` 与 `same-address.log`。

**Drain 的目标、跳过限制与完整队列集合。** `R4.DrainCheck.ps1` 读取 state 的 `rabbitHost/rabbitPort/rabbitNode`，显式 `-NodeName` 与 state 冲突直接报错；state 缺 host/port 或节点且未显式补齐时拒绝。`-SkipBroker` 只允许 state `mode=db`，Rabbit state 或无 state 但显式传入 Rabbit 目标时都拒绝。Broker 检查先执行同一套端点绑定，再读取工作队列和固定的 `5s/30s/120s` 三条重试队列；传入的后缀集合必须与固定集合完全一致，少于三条或多于三条都拒绝，自定义 `-RetryQueuePrefix` 仍支持。本轮用受控 `0.0.0.0:56149` 对 `[::1]:56149` 的 state 验证 Drain 在读取队列前就拒绝。

**M1-04 同一 Worker 的槽位复用。** 本轮没有重启故障 Worker。故障任务 `2129580616635994113` 在 Python PID `33180` 运行期间断开 MySQL 代理 18 秒，期间任务 `running`、账本 `processing`；恢复后 75.1 秒 success、Python 仅 1。随后在同一 Worker PID `7728` 上提交 `2129580938121007106`，success、Python 1；租约 token 从 `f675e6a0...` 变为空并记录释放时间。

**M1-05 三轮批次。** 三轮均由同一 Worker `11608` 执行，每轮 6 条任务、每任务 Python 1、峰值活跃租约 1、峰值 Python 进程 1；等待时间来自 `sys_dispatch_outbox.created_at` 到 `published_at` 的毫秒差。`apiReadySeconds=14.82` 是 API 健康就绪耗时；`workerReadyAfterApiSeconds=0.19` 是 API 就绪后等待 Worker 健康检查的间隔，不是 Worker 进程启动总耗时，验收表按此口径解释。

**历史证据的 SHA 归属。** M1-02、M1-03 的原始日志时间为 2026-12-06 18:29–18:54，对应 M1 初版工作树，随后提交为 `9e9f44b890a16914646e2af49e7e01f8355b789b`；M1-07-A 属于同一初版工作树。M1-07-B 是上一轮 `dc28f01` 上的实测，二者分列，不再合并为一条“M1-07 通过”。

## 4. 数据库与文件变更

本轮没有 DDL 或数据迁移。脚本层变更：

- `scripts/r4/R4.Common.ps1`：保留 `ConvertTo-R4IpAddress` 的严格 IPv4 文本校验和 `Resolve-R4CanonicalIpText`；新增 `Format-R4SpringRabbitAddress`，IPv4 返回 `host:port`，IPv6 返回 `[host]:port`。
- `scripts/dev/Start-SecurityModelStack.ps1`：在创建任何进程前解析 `-RabbitHost`，拒绝 `0177.0.0.1`、`0.0.0.0`、`::` 等有歧义或通配目标；把 `SPRING_RABBITMQ_ADDRESSES`、`SPRING_RABBITMQ_HOST/PORT`、`SPRING_RABBITMQ_VIRTUAL_HOST` 和对应 JVM 参数固定为同一规范目标，覆盖继承的 `SPRING_RABBITMQ_ADDRESSES`；state 增加 `springRabbitAddresses`。
- `scripts/dev/Test-SecurityModelStackScripts.ps1`：新增 `0177.0.0.1` 拒绝、`127.1`/IPv4-mapped 拒绝、规范 `127.0.0.1` 通过、Spring IPv4/IPv6 地址格式断言，以及启动脚本有歧义输入不启动进程、不写 state 的负例。
- `scripts/r4/R4.DrainCheck.ps1` 本轮未改；它通过同一 `Assert-R4BrokerEndpointBinding` 复用规范地址。
- 本轮未改业务 Java 代码；Worker 的 Spring Boot 连接属性由标准启动入口显式固定，`RABBITMQ_HOST` 的读取路径保留但不再是唯一控制点。

## 5. 测试门禁与残余风险

### 5.1 本地全量测试

| 项目 | 值 |
| --- | --- |
| 命令 | `mvn -B -f migration-backend/pom.xml verify -Pmysql-it` |
| 日志 | 最近全绿 `tmp/r4-m1-rerepair5-verify.log`；本轮复跑 `tmp/r4-m1-rerepair6-verify.log` |
| 结果 | `08f30b7` **BUILD SUCCESS**；`eacdf42` 本地复跑在 `VabSeedMySqlIT` 两条用例上遇到 MySQL `Too many connections`；`2e4b7da` 只改 PowerShell 启动/回归脚本，Java 代码未改，CI backend 成功 |
| 单元测试 | 400，失败 0，错误 0，跳过 0（`08f30b7` 全量日志） |
| 集成测试 | 142，失败 0，错误 0，跳过 0（`08f30b7` 全量日志）；`eacdf42` 复跑 140 通过、2 例为连接数环境失败 |
| 总耗时 | 3:02（`08f30b7`）；`eacdf42` 复跑 2:37 |
| 说明 | 最新脚本门禁回归 `tmp/r4-m1-script-gates-rabbit7-final.log`，exit 0，包含有歧义地址、精确 IP、Spring IPv4/IPv6 地址格式和 Rabbit 门禁回归；本轮未改前端/Java 业务代码，JS 单测和 Playwright 沿用上一轮全绿结果。 |

### 5.2 远端 CI

- 本轮源码 run `47765369790`，head `2e4b7dac4237b11f3e093244a47d12c0d251d270`，结论 **success**；backend、python、frontend、deployment-scripts、init-scripts 五个 Job 全部 success，链接 `https://github.com/1990571096/security_model/actions/runs/47765369790`。
- 上一源码 run `47746072038`，head `2a641a575175757c47b369206b88f5deaaf77264`，结论 **success**；五个 Job 全部 success。
- 上一轮源码 run `47740709176`，head `08f30b74538afa33b665be9a95a5aa760cf1870f`，结论 **success**；上一轮文档 run `47741886609`（head `6315342`）为五个 Job success。
- 上一轮验收文档 `f151ac2` 的 docs run `47746889539`、最终文档 `e970a59` 的 docs run `47747369911` 均为五个 Job success。
- 更早源码 run `47734153091`（head `0335996`）和文档 run `47735131710`（head `811ae2e`）、`47735978676`（head `a3792c9`）均为五个 Job success。

### 5.3 残余风险与未执行项

1. **M1-02/M1-03/M1-07-A 为 `9e9f44b` 历史证据。** 相关代码路径在本轮脚本修改中未变；若评审要求所有矩阵项都在 `2e4b7da` 重跑，应标记为待复验，而不是本轮通过。
2. **M1-07 两条路径分属不同基线。** A 来自初版工作树，B 来自 `dc28f01`；证据清单分别记录，不能用一个 SHA 覆盖两条路径。
3. **精确 IP 负例是受控诊断，不是两个真实 TCP listener 抓包；有歧义地址负例是实际启动脚本。** 精确匹配用假 `rabbitmq-diagnostics.bat` 输出 `0.0.0.0:56149`、`127.0.0.1:56149` 等监听；有歧义地址用真实 `Start-SecurityModelStack.ps1 -RabbitHost 0177.0.0.1` 验证在创建进程前退出。M1 已限定为可验证的单机直连，并要求使用规范的本机 IP；不满足唯一判定的目标拒绝放行。若评审要求两个独立 listener 的实栈抓包，应标记为待补，不以受控诊断替代。
4. **Rabbit B 已停止并删除。** 上一轮 A→B 错配和 B 低超时真栈证据只作为历史记录；上一轮在 A 上临时设置的 `consumer-timeout=60000` 策略已清除，本轮标准 A 恢复 `7200000ms`。
5. **M1-06 的 busy 阻断项与上一轮不同。** 本轮采样工作队列 `unacked=0`，阻断由 `outbox:unpublished=1`、`intent:pending_or_submitting=1`、`task:running=1` 触发；不能再引用旧证据的队列 `unacked=1`。
6. **未执行真实 LDD/GPU。** 本轮使用 Python 协议桩验证派发可靠性；未启动真实训练，未进入 M2 双 API 或 M3 双 Worker。
7. **`rabbitmq-diagnostics` 是部署依赖。** 缺失时门禁拒绝放行；生产部署包需与 `rabbitmqctl` 一同提供。
8. **本地全量复跑受 MySQL 连接数影响。** `eacdf42` 复跑时 `VabSeedMySqlIT` 两条用例收到 `Too many connections`，单元测试和其余集成测试通过；这是本机 MySQL 连接池状态，不是 Java 业务断言失败。`2e4b7da` 只改 PowerShell 启动/回归脚本，Java 代码未变，CI backend 已成功；`08f30b7` 的 400+142 全绿日志仍保留。

## 6. 启停、切换与回退

### 6.1 默认启动

```powershell
.\scripts\dev\Start-SecurityModelStack.ps1 `
  -SchemaName security_model `
  -DbPassword $env:MYSQL_IT_PASSWORD `
  -RabbitHost 127.0.0.1 -RabbitPort 5672 `
  -RabbitUser $env:RABBITMQ_USERNAME -RabbitPassword $env:RABBITMQ_PASSWORD `
  -RabbitVhost / `
  -JwtSecret $env:SECURITY_MODEL_JWT_SECRET
```

不传 `-Mode/-Role` 时默认 `rabbit/all`，即 1 API + 1 Worker。`db` 模式必须显式传 `-Mode db -Role api`。rabbit 模式会在 Worker 启动前执行 ACK 预算预检；节点监听与 AMQP 端点不一致、或队列有效超时不足时拒绝启动 Worker。`-RabbitHost` 必须是规范的 IPv4/IPv6 地址：`0177.0.0.1`、`127.1`、`::ffff:127.0.0.1`、主机名和通配地址都会在创建 API/Worker 前被拒绝。启动脚本把解析后的规范地址写入 `RABBITMQ_HOST`、ACK、state 和 Drain，并把 `SPRING_RABBITMQ_ADDRESSES/HOST/PORT/VIRTUAL_HOST` 及对应 JVM 参数固定为同一目标，覆盖继承的 `SPRING_RABBITMQ_ADDRESSES`，避免 Spring Boot 配置覆盖导致 Worker 连接另一个 Broker。

### 6.2 停旧栈、切换与回退

1. **只冻结新写入，不先停 Relay/Worker。** 在入口层拒绝新的 create/start 请求（反向代理、防火墙或维护开关）；同时关闭 retry 重投和 DLQ replay 入口，不手工重放死信或延迟消息。旧 API 进程、Outbox Relay 和 Worker 继续运行，处理在途任务、重试和延迟队列存量。
2. 观察在途任务、意图、Outbox、消费账本、租约、工作队列、三条重试队列和 DLQ 计数下降；不要在仍有积压时停 Worker，否则会失去消费方。
3. 运行 DrainCheck，必须 `pass=true`；任一类 DB 残留、目标节点/AMQP 端点不一致、工作队列或三个重试队列缺失、队列 `ready+unacked` 非零都会 exit 1：

```powershell
.\scripts\r4\R4.DrainCheck.ps1 `
  -SchemaName security_model `
  -StatePath tmp\deploy-stack\security_model\rabbit\state.json `
  -RootPassword $env:MYSQL_IT_PASSWORD `
  -AllowDeploymentTargets -AsJson
```

4. `pass=true` 后记录任务、意图、Outbox、消费账本、租约和队列快照，确认工作队列、三条重试队列和 DLQ 均无待处理消息，再停止旧进程。`-StateRoot` 必须是包含该栈 `state.json` 的目录，不是整个 `tmp\deploy-stack`：

```powershell
.\scripts\dev\Stop-SecurityModelStack.ps1 `
  -StateRoot tmp\deploy-stack\security_model\rabbit `
  -DbPassword $env:MYSQL_IT_PASSWORD
```

5. 保留旧 vhost/队列，切换配置到新 schema/vhost；启动新拓扑，提交一条任务，核对创建 `pending`、显式 start 成功、报告可读、Python 1 次、队列清空。
6. 回退时按相反顺序停新栈，恢复旧 schema/vhost 配置，重新执行 DrainCheck 后启动旧拓扑；旧队列保持隔离，不接新消费者。

`-StatePath` 中的 `schema` 必须与 `-SchemaName` 一致；普通部署库使用 `security_model` 时需显式 `-AllowDeploymentTargets`，隔离验收库可省略。state 中的 `rabbitHost/rabbitPort/rabbitNode` 与 `ackBudget.brokerNode` 会参与目标校验，显式参数与 state 冲突会直接报错；state 缺少这些字段时门禁拒绝放行，而不是回退到默认 Broker。`rabbitHost` 必须是明确 IP，且与 `rabbitmq-diagnostics` 报出的具体监听精确一致；通配监听只有在其地址族覆盖该本机目标时才成立。切换前必须先冻结新写入并保留旧 Relay/Worker 处理存量，不能在仍有积压时先停消费方。

## 7. 收尾状态

- 本轮标准启动使用 API `30983`、Worker `30984`，PID `36532/27740`；Worker 日志实际连接 `127.0.0.1:5673`、vhost `security_model_r4_m1_20261206`，state `rabbitHost=127.0.0.1`、`springRabbitAddresses=127.0.0.1:5673`、`ackBudgetChecked=true`；DrainCheck 通过后已执行 `Stop-SecurityModelStack.ps1 -Force`，两个端口均无监听。
- 冲突覆盖负例：继承 `SPRING_RABBITMQ_ADDRESSES=127.0.0.1:5674` 时用参数启动 `127.0.0.1:5673`，exit 0，Worker 日志仍连接 `127.0.0.1:5673`；再继承 `SPRING_RABBITMQ_VIRTUAL_HOST=/definitely-wrong-vhost`，Worker 仍连接预期 vhost，Drain `pass=true`、`retryQueueCount=3`。对应 API/Worker 端口 `30981/30982`、`30985/30986`。
- 有歧义启动负例使用 `-RabbitHost 0177.0.0.1`：exit 1、未写 state、`30971/30972` 未监听，输出无 `api starting/worker starting`。
- 本轮测试应用端口 `18450/18451`、`18500`–`18504`、`30850`–`30869`、`30971/30972`、`30981`–`30986` 均已停止监听；MySQL `3306`、RabbitMQ A `5673`、management `15672`、Redis `6379` 仍在运行。
- 已停止并移除 peer Broker B（节点 `r4peer@localhost`，`5674/15673` 无监听，`tmp/r4-rabbitmq-peer` 已删除）；B 上的自定义队列和临时 vhost 已清理。
- 已删除被取代的隔离 schema：`security_model_r4_m1_20261206`、`...batch_20261206222004`、`...batch_20261206222117`、`...switchfinal_20261207090008/090022/090110/090220/090300/090532`。
- 保留隔离资源：`security_model_r4_m1_fix_20261206`、`...sameworker_20261206221525`、`...batch_20261207085322`、`...switch_20261206`、`...switchfinal_20261207093104`、`...switchfinal_20261207100036`、主 vhost 及 DLQ 历史 1 条、legacy 队列 1 条、`tmp/r4-m1-evidence`。
- 新增证据：`tmp/r4-m1-evidence/M1-gates-binding-20261207-p3/gate-summary.json`、`conflict-start.out.log`、`conflict-start/worker.log`、`conflict-vhost.out.log`、`conflict-vhost/worker.log`、`standard-start.out.log`、`standard-start/worker.log`、`standard-drain.json`、`standard-stop.log`；脚本门禁回归 `tmp/r4-m1-script-gates-rabbit7-final.log`；上一轮 p2 证据保留。
- 未删除隔离验收 schema 或证据；未操作真实 LDD/GPU。

**阶段结论：M1 第七轮定向复修项已完成并送审。标准启动在创建 JVM 前固定 Spring Boot 的 `addresses/host/port/virtual-host`，继承的冲突地址或 vhost 已被覆盖；Worker 实际连接、ACK、state、Drain 指向同一 Broker。按评审要求停留在 M1，等待签收，不进入 M2。**
