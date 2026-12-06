# M1 复审复修验收记录：RabbitMQ 默认交付与单 Worker 可靠性

- 阶段：M1（复审复修送审）
- 状态：**部署门禁与缺失证据已复修；阶段待评审**
- 拓扑：1 API + 1 Worker（未进入 M2/M3）
- 验收日期：2026-12-06（Asia/Shanghai）
- 机器可读清单：[31-m1-acceptance.json](31-m1-acceptance.json)

## 1. 阶段与版本

| 项目 | 值 |
| --- | --- |
| 计划基线 | `a52fba09ada0fc644f4e897197f380071f790b06` |
| 分支 | `feature/r3-dispatch-idempotency` |
| 送审源码 SHA | `e8229285f88ff3e47d408896406b9d54a5df8816` |
| 源码提交 | `e822928 fix(m1): bind deploy gates to effective queue and target` |
| 上一轮源码 | `dc28f012db52f7663c5b26dd21b4e1eef358aa26` |
| 验收文档 | 本文件与 `31-m1-acceptance.json` 的 docs 提交，位于 `e822928` 之后 |
| 远端 CI | run `47661946627`，head `652c335916f91931e6d2de5d511d22c1d15c1493`，五个 Job 全部 success |
| 运行 jar | `migration-backend/target/security-model-backend-0.1.0-SNAPSHOT.jar`，Java 代码与 `dc28f01` 一致；本轮只改部署/验收脚本 |

本轮只修改 `scripts/r4/R4.Common.ps1`、`scripts/r4/R4.AckBudgetCheck.ps1`、`scripts/r4/R4.DrainCheck.ps1` 和 `scripts/dev/Start-SecurityModelStack.ps1`，没有新增表、字段、迁移或 Java 业务逻辑。M1-02、M1-03 继续引用可定位的真实栈历史证据，并补注实际执行基线 `9e9f44b`；M1-04、M1-05 使用本轮真实栈重新实测。

## 2. 配置与环境

| 组件 | 实际值 |
| --- | --- |
| OS / Shell | Windows 11；PowerShell 7.6.4 |
| JDK / Maven | 本机 JDK 20，项目编译目标 17；Maven 3.8.1 |
| MySQL | 8.0.43，`127.0.0.1:3306` |
| RabbitMQ | 4.1.8，Erlang OTP 27，节点 `r4test@localhost`，AMQP `5673`，management `15672` |
| Redis | 8.4.0，`127.0.0.1:6379` |
| Python 桩 | Python 3.13.18，`pika 1.5.1`，`scripts/r4/r4_python_stub.py` |
| 修复 schema | `security_model_r4_m1_fix_20261206` |
| 同 Worker 故障 schema | `security_model_r4_m1_sameworker_20261206221525` |
| 三轮批次 schema | `security_model_r4_m1_batch_20261206222117` |
| 默认入口 schema | `security_model_m101_default_20261206` |
| 主 vhost | `security_model_r4_m1_20261206` |
| 主队列 | `security-model.dispatch.worker` |
| 重试队列 | `security-model.dispatch.retry.5s / 30s / 120s` |
| 死信队列 | `security-model.dispatch.dlq`（历史 1 条保留） |
| Broker `consumer_timeout` | 节点 `7200000ms`；本轮负例通过队列策略临时设为 `60000ms`，随后清理 |
| 消费领取 TTL | 标准 `300s`；重复投递专项使用 `20s` |
| 执行超时 | 标准 `3600s`；ACK 预算要求队列有效超时至少 `3690000ms` |
| 预取 / 并发 | 单 Worker、每消费者预取 1、单执行槽 |

隔离凭据只通过 `MYSQL_IT_PASSWORD`、`SECURITY_MODEL_JWT_SECRET` 和脚本参数传入，文档不打印凭据文件内容。

### 2.1 关键复现命令

以下命令都在仓库根目录执行，敏感值使用环境变量。

```powershell
# 全量门禁（真实 MySQL、RabbitMQ、Redis）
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

# ACK 预算核验：标准部署实际 Broker / vhost / 队列
.\scripts\r4\R4.AckBudgetCheck.ps1 `
  -RabbitCtl tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -NodeName r4test@localhost -Vhost security_model_r4_m1_20261206 `
  -Queue security-model.dispatch.worker -AmqpHost 127.0.0.1 -AmqpPort 5673 `
  -ExecutionTimeoutSeconds 3600

# 切换门禁：复用实际部署 state；密码参数是 -RootPassword（或 MYSQL_IT_PASSWORD）
.\scripts\r4\R4.DrainCheck.ps1 `
  -SchemaName security_model_r4_m1_fix_20261206 `
  -RootPassword $env:MYSQL_IT_PASSWORD `
  -StatePath tmp\deploy-stack\security_model_r4_m1_fix_20261206\rabbit-gate-positive\state-stopped-20261206-221349442.json `
  -AllowDeploymentTargets -AsJson
```

`R4.AckBudgetCheck.ps1` 同时读取节点 `consumer_timeout`、队列策略 `consumer-timeout` 和队列参数 `x-consumer-timeout`，取较低有效值；标准启动在 API 声明队列后、Worker 启动前执行该核验。`R4.DrainCheck.ps1` 从 `state.json` 复用 schema、DB host/port、vhost、工作队列和重试前缀，也支持显式自定义队列。

## 3. 逐项验收

结论只使用「通过 / 失败 / 未执行 / 阻塞」。`历史证据` 表示评审前已在真实栈执行、本轮未重跑；`本轮实测` 表示 `e822928` 工作树上的实际运行。

### 3.1 两处部署门禁

| 项目 | 结论 | 注入与实测值 | 断言 | 证据 |
| --- | --- | --- | --- | --- |
| P1-ACK 预算误判 | **通过（本轮实测）** | 标准队列无策略时：节点 `7200000ms`、有效 `7200000ms`、来源 `node-default`、要求 `3690000ms`、余量 `3510000ms`、`pass=true`。给同一队列临时设置 `consumer-timeout=60000` 策略后：有效 `60000ms`、来源 `policy`、余量 `-3630000ms`、`pass=false`、exit 1；标准启动脚本在 API 健康后执行预检，预检失败返回 exit 1、停止 API、没有写出 state.json，Worker 未启动。策略随后 `clear_policy`，`list_policies` 为空 | 读取实际队列级有效超时，而非只看节点默认；预算不足时标准部署拒绝启动 Worker；负例不只是把执行预算参数调高 | `scripts/r4/R4.AckBudgetCheck.ps1`、`scripts/r4/R4.Common.ps1`、`scripts/dev/Start-SecurityModelStack.ps1`；`tmp/r4-m1-evidence/M1-gates-fix-20261206/ack-budget-positive.json`、`ack-budget-negative.json`、`standard-start-low-timeout.log`、`standard-start-low-timeout.exit.txt` |
| P1-DrainCheck 漏检 | **通过（本轮实测）** | 标准 state 复用：DB `127.0.0.1:3306`、vhost、工作队列、重试前缀均来自 state；`brokerChecked=true`、找到 3 个重试队列、`pass=true`。自定义工作队列 `security-model.dispatch.worker.custom` + 自定义重试队列 `security-model.dispatch.retry.custom.5s`，向工作队列发布 1 条后 `pass=false`，阻断项 `queue:security-model.dispatch.worker.custom ready=1 unacked=0`。工作队列改为不存在的名字时直接报“缺少预期工作队列”；state 的队列名与显式 `-Queue` 不一致时直接报“不一致”；DB host/port 也由 state 或显式参数绑定 | 支持自定义队列/前缀；预期队列缺失或目标不一致明确报错；不再在没有匹配队列时标记 `brokerChecked=true` 后放行；历史终态和隔离旧队列仍保留 | `scripts/r4/R4.DrainCheck.ps1`；`tmp/r4-m1-evidence/M1-gates-fix-20261206/drain-state-positive.json`、`drain-custom-backlog.json`、`drain-missing-queue.raw.txt`、`drain-target-mismatch.raw.txt` |

### 3.2 M1 验收矩阵

| 验收ID | 结论 | 故障注入 / 动作 | 实测值 | 断言 | 证据位置 |
| --- | --- | --- | --- | --- | --- |
| M1-01 | **通过（默认入口本轮复验；任务路径沿用已关闭证据）** | 不传 `-Mode/-Role` 启动标准脚本；核对 state 中模式、角色和两个进程；任务创建/start 路径沿用上一轮干净检出的已通过证据 | 默认 `mode=rabbit role=all`，API PID `13900`/端口 `30849`，Worker PID `29944`/端口 `18302`，两者健康；state `ackBudgetChecked=true`、有效超时 `7200000ms`。上一轮任务 `2129551853114195970` 创建 `pending`、显式 start 后 success、attempt 1、报告 200、Python 1；DB 回退任务 `2129553094024126466` success、`mode=db role=api` | 默认单 API + 单 Worker；创建仍为 pending，只有显式 start 才进入派发；显式 DB 回退保留 | `tmp/r4-m1-evidence/M1-gates-fix-20261206/standard-start-default.json`、`standard-start-default.state.json`；`tmp/r4-m1-evidence/M1-01-fix/*` |
| M1-02 | **通过（历史证据，基线 `9e9f44b`）** | 启动事务内回滚；mandatory 发布不可路由；在 `dead` 与任务收敛之间注入失败 | 回滚后 start HTTP 500，任务仍 `pending`，run/attempt NULL，Outbox/意图/账本 0，Python 未变；不可路由任务 failed，Outbox `dead attempts=1 published_at NULL RABBIT_UNROUTABLE`，意图 abandoned；`DispatchOutboxConvergenceIT 5/5` | 回滚无残留；收敛事务整体回滚；恢复后 dead 可重放；旧 token/旧轮次不能改写新状态 | `tmp/r4-m1-evidence/M1-02-rollback.txt`、`M1-02-unroutable.txt`；`DispatchOutboxConvergenceIT` |
| M1-03 | **通过（历史证据，基线 `9e9f44b`；重复投递子项由 P1-1 证据覆盖）** | Broker 重试耗尽前恢复；确认延迟 7 秒至耗尽；已发布消息重复投递；停 Worker 取消息后 replay | 重复投递任务 `2129524003883503617` success，Python 仅增加 1，账本 terminal，`duplicate=1 redelivered=1 ack=2`；死信任务 `2129524328052895745` `dead attempts=3` 后 replay 同 run/attempt success，Python 仅增加 1；短故障任务 `2129524635126259714` 自动发布后 success；确认耗尽任务 `2129530409156087810` success，Outbox dead attempts=3，replay 被拒 `DLQ_REPLAY_REQUIRES_NEW_ATTEMPT`；停 Worker 任务 `2129531437574299649` 重启后 success，4 条消息 ACK，Python 仅增加 1 | 超时记录完整；短故障自动恢复；耗尽可重放；同 run/attempt 至多一次 Python | `tmp/r4-m1-evidence/M1-03-duplicate.txt`、`M1-03-broker-dead.txt`、`M1-03-replay.json`、`M1-03-short-outage.txt`、`M1-03-confirm-exhaust-replay.json`、`M1-03-confirm-replay.json` |
| M1-04 | **通过（本轮实测；含同一 Worker 下一条任务）** | ① 75 秒 Python 执行中断开 Worker 的 MySQL 代理 18 秒，恢复后等待终态；② 原 Worker 不重启，直接提交下一条任务；③ 另保留重复投递、延迟转发失败和 ACK 预算证据 | 故障任务 `2129580616635994113`，run `f3919b5c-a5ce-447e-849e-3ad8d0dddefe`，attempt 1，Python PID `33180`；断链时任务 `running`、账本 `processing`；故障任务 75.1 秒 success、账本 terminal/success、Python 仅 1；Worker PID `7728` 前后未变；下一条任务 `2129580938121007106` 在同一 Worker `7728` 上 success、Python 1，租约 `f675e6a0...` 已释放（释放时间 `22:18:32.897`）；API PID `22200` | 原投递不提前 ACK；恢复后 120 秒内明确终态；Python 至多 1；槽位释放后同一 Worker 完成下一条任务；重复投递和延迟转发保留既有证据 | `tmp/r4-m1-evidence/M1-04-same-worker-20261206/same-worker.json`、`run.log`、`workspace/.../result.json`；`tmp/r4-m1-evidence/M1-04-fix/*`；`M1-04-delay-publish-fail/*` |
| M1-05 | **通过（本轮实测，三轮）** | 单 Worker、单槽，每轮并发提交 6 条 2 秒短桩，连续 3 轮 | 第 1 轮 15.95 秒、第 2 轮 14.92 秒、第 3 轮 15.23 秒；每轮 6 条 success、账本 terminal/success 6；每任务 Python 1；三轮峰值活跃租约均为 1；Outbox 等待范围 728–2698ms；Worker PID `27964` 全程未变 | 每轮 90 秒内全部完成；任一时刻至多 1 个执行进程；等待可观测并归零 | `tmp/r4-m1-evidence/M1-05-three-rounds-20261206-2/three-rounds.json`、`run.log` |
| M1-06 | **通过（切换流程历史；门禁本轮复验）** | 历史真实栈执行 `db → rabbit → db`，每段各一条任务；本轮用标准 state 和自定义队列负例复验新 DrainCheck | 历史：db 任务 `2129548839448018945` success；rabbit 任务 `2129549033170305025` success、Python 1、消费者 1、ready/unacked 0；db 回退任务 `2129549187772334082` success、Python 1；最终 `pass=true dead=1 terminal=22 terminalTasks=29 intentActive=0 runningTasks=0 activeLeases=0`，四个队列全 0；legacy 队列 `messages=1 ready=1 unacked=0 consumers=0`。本轮：state 正例 `pass=true`、3 个重试队列；自定义 backlog 被阻断；缺失队列和目标不一致被拒绝 | 残留未收敛时拒绝切换；drain 后切换无丢失、无双派发；旧队列无新消费者；新门禁支持实际部署目标 | `tmp/r4-m1-evidence/M1-06-fix/switch-*.json`、`legacy-queue.txt`；`tmp/r4-m1-evidence/M1-gates-fix-20261206/drain-*.json` |
| M1-07 | **通过（上一轮实测，`dc28f01`）** | 同一任务 attempt 1 已 failed 后，把 attempt 1 账本预置为 `processing`（claim 过期 60 秒、旧 token `11111111-2222-4333-8444-555555555555`），retry 启动 attempt 2，再重投 attempt 1 旧 payload | attempt 1 run `18af1777-927b-4b6b-8b3e-2089a5dd233e` failed；attempt 2 run `fea1bd0b-75b2-45c6-937a-09b68314a5a8` success；旧消息重发、routed=true，attempt 2 完成后消费；旧账本 `terminal/failed/TASK_FAILED`，新账本 `terminal/success/TASK_SUCCESS`；任务 success、`currentAttempt=2`、报告 200、Python 2 次（attempt 1/2 各 1），无第三次 | 旧消费按可核验历史结算；新轮次和报告不被改写；旧 token 不影响新状态；Python 不重复启动 | `tmp/r4-m1-evidence/M1-07-fix/attempt1-markers.json`、`preseed.json`、`attempt2-start.json`、`late-after-attempt2.json`、`final.json` |

### 3.3 关键项补充说明

**ACK 预算的队列级有效值。** RabbitMQ 的节点级 `consumer_timeout` 可被队列策略 `consumer-timeout` 或队列参数 `x-consumer-timeout` 覆盖，较低值生效。旧脚本只读节点值，无法发现队列策略把超时压低。本轮 `R4.Common.ps1` 读取 `list_queues` 的 `arguments`、`policy`、`effective_policy_definition`，计算有效值和来源；`R4.AckBudgetCheck.ps1` 输出 `effectiveConsumerTimeoutMs`、`timeoutSource`、`queueArgumentConsumerTimeoutMs`、`policyConsumerTimeoutMs`，并用真实 TCP 连接确认 AMQP 可达。标准启动在 API 声明拓扑后执行它，失败会停止已启动的 API 并拒绝启动 Worker。

**DrainCheck 的目标绑定。** 旧脚本只匹配默认队列前缀，且在没有匹配队列时也会 `brokerChecked=true`。本轮 `R4.DrainCheck.ps1` 支持 `-Queue`、`-RetryQueuePrefix`、`-DbHost`、`-DbPort`、`-DbUser` 和 `-StatePath`；state 中的目标与显式参数不一致会直接报错；工作队列或重试队列缺失会抛错；只有实际读取到目标队列后才标记 `brokerChecked=true`。DB 查询通过显式 host/port 连接，标准 schema 由 `-AllowDeploymentTargets` 守卫。

**M1-04 同一 Worker 的槽位复用。** 本轮没有重启故障 Worker。故障任务 `2129580616635994113` 在 Python PID `33180` 运行期间断开 MySQL 代理 18 秒，期间任务 `running`、账本 `processing`；恢复后 75.1 秒 success、Python 仅 1。随后在同一 Worker PID `7728` 上提交 `2129580938121007106`，success、Python 1；租约 token 从 `f675e6a0...` 变为空并记录释放时间。上一轮“下一条任务在新栈执行”的残余说明已由本证据替代。

**M1-05 三轮批次。** 三轮均由同一 Worker `27964` 执行，每轮 6 条任务、每任务 Python 1、峰值活跃租约 1；等待时间来自 `sys_dispatch_outbox.created_at` 到 `published_at` 的毫秒差。该证据替代上一轮仅一轮的历史记录。

**历史证据的 SHA 归属。** M1-02、M1-03 的原始日志时间为 2026-12-06 18:29–18:54，对应 M1 初版工作树；该工作树随后提交为 `9e9f44b890a16914646e2af49e7e01f8355b789b`，因此清单记录该 SHA，而不是复修提交 `dc28f01`。M1-07 是上一轮 `dc28f01` 上的实测。

## 4. 数据库与文件变更

本轮没有 DDL 或数据迁移。脚本层变更：

- `scripts/r4/R4.Common.ps1`：新增标准 schema/vhost 守卫、DB host/port、Rabbit ctl/node 解析、队列 JSON、有效 consumer-timeout 和 TCP 探测。
- `scripts/r4/R4.AckBudgetCheck.ps1`：读取节点、队列策略和队列参数，输出有效超时和来源；失败时明确报“Broker 健康且队列存在，但 ACK 预算不足”。
- `scripts/r4/R4.DrainCheck.ps1`：支持自定义工作队列/重试前缀、显式 DB host/port/user、state 复用、目标不一致和预期队列缺失报错。
- `scripts/dev/Start-SecurityModelStack.ps1`：rabbit 模式的 `all`/`worker` 角色在 Worker 启动前执行 ACK 预算预检；state 记录 rabbit host/port/vhost/node、工作队列、重试前缀、执行超时和预检结果。
- `README.md` 的三处 DB 回退命令已含 `-Role api`；本轮未改业务 Java 代码。

## 5. 测试门禁与残余风险

### 5.1 本地全量测试

| 项目 | 值 |
| --- | --- |
| 命令 | `mvn -B -f migration-backend/pom.xml verify -Pmysql-it` |
| 日志 | `tmp/r4-m1-rerepair-verify.log` |
| 结果 | **BUILD SUCCESS** |
| 单元测试 | 400，失败 0，错误 0，跳过 0 |
| 集成测试 | 142，失败 0，错误 0，跳过 0 |
| 总耗时 | 3:13 |
| 说明 | 首次执行使用仅有隔离 vhost 权限的 Rabbit 用户，4 个 Rabbit IT 因 `/` vhost 权限被拒；改用标准 CI 等价的 `guest` 用户后全量通过。该失败是本地凭据选择问题，不是产品代码失败。 |

### 5.2 远端 CI

- 本轮 run `47661946627`，head `652c335916f91931e6d2de5d511d22c1d15c1493`，结论 success；backend、python、frontend、deployment-scripts、init-scripts 五个 Job 全部 success。源码提交 `e822928` 是该 head 的祖先。
- 上一轮已确认 `dc28f01` 与 `a1274f5` 两个 run 的五个 Job 全部 success；本轮新 run 已通过。

### 5.3 残余风险与未执行项

1. **M1-02/M1-03 为 `9e9f44b` 历史证据。** 相关代码路径在本轮脚本修改中未变；若评审要求所有矩阵项都在 `e822928` 重跑，应标记为待复验，而不是本轮通过。
2. **M1-06 切换流程为历史实测。** 本轮只复验了新 DrainCheck 的 state 正例和自定义/缺失/目标不一致负例，没有再次提交三条业务任务完成 `db → rabbit → db`。
3. **未执行真实 LDD/GPU。** 本轮使用 Python 协议桩验证派发可靠性；未启动真实训练，未进入 M2 双 API 或 M3 双 Worker。
4. **M1-01 任务路径沿用上一轮。** 本轮复验的是默认 `rabbit/all` 启动和 state，不重复创建任务；任务 pending/start 证据来自已关闭的 M1-01 记录。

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

不传 `-Mode/-Role` 时默认 `rabbit/all`，即 1 API + 1 Worker。`db` 模式必须显式传 `-Mode db -Role api`。rabbit 模式会在 Worker 启动前执行 ACK 预算预检；队列有效超时不足时拒绝启动 Worker。

### 6.2 停旧栈、切换与回退

1. 暂停 API 写入和 Worker 派发（停止 API/Worker，或停写入口）。
2. 运行 `R4.DrainCheck.ps1 -StatePath <当前 state>`，确认 `pass=true`；任一类 DB 残留、目标队列缺失或目标不一致都会 exit 1。
3. 记录当前任务、意图、Outbox、消费账本、租约和队列快照。
4. 停止旧进程，保留旧 vhost/队列；切换配置到新 schema/vhost。
5. 启动新拓扑，提交一条业务任务，核对创建 `pending`、start 成功、报告可读、Python 1 次、队列清空。
6. 回退时按相反顺序停新栈，恢复旧 schema/vhost 配置，重新执行 DrainCheck 后启动旧拓扑。

## 7. 收尾状态

- 本轮测试应用端口 `18430/18431/18440/18441/30848/30849/18300/18302` 已停止监听；MySQL `3306`、RabbitMQ `5673`、Redis `6379`、management `15672` 仍在运行。
- 临时 Rabbit 队列策略 `r4_gate_negative` 已清理；自定义队列 `security-model.dispatch.worker.custom` / `security-model.dispatch.retry.custom.5s` 已删除。
- 保留隔离资源：`security_model_r4_m1_fix_20261206`、`security_model_r4_m1_sameworker_20261206221525`、`security_model_r4_m1_batch_20261206222117`、`security_model_m101_default_20261206`、主 vhost 及 DLQ 历史 1 条、`tmp/r4-m1-evidence`。
- 未删除隔离 schema、vhost 或证据；未操作真实 LDD/GPU。

**阶段结论：M1 复审复修项已完成并送审；按评审要求暂停，等待复验，不进入 M2。**

