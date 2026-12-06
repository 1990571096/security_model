# M1 复修验收记录：RabbitMQ 默认交付与单 Worker 可靠性

- 阶段：M1（复修送审）
- 状态：**复修项已实现并完成本轮实测；阶段待评审**
- 拓扑：1 API + 1 Worker（未进入 M2/M3）
- 验收日期：2026-12-06（Asia/Shanghai）
- 机器可读清单：[31-m1-acceptance.json](31-m1-acceptance.json)

## 1. 阶段与版本

| 项目 | 值 |
| --- | --- |
| 计划基线 | `a52fba09ada0fc644f4e897197f380071f790b06` |
| 分支 | `feature/r3-dispatch-idempotency` |
| 送审源码 SHA | `dc28f012db52f7663c5b26dd21b4e1eef358aa26` |
| 源码提交 | `dc28f01 fix(m1): preserve live duplicate ledgers and harden drain checks` |
| 复修前源码 | `9e9f44b890a16914646e2af49e7e01f8355b789b` |
| 远端复修前 head | `09edea942e98f13040f2412190060311ff053fd6` |
| 验收文档提交 | 本文件与 `31-m1-acceptance.json` 的 docs 提交，位于 `dc28f01` 之后 |
| CI run | [47651581908](https://github.com/1990571096/security_model/actions/runs/47651581908) |
| CI head SHA | `dc28f012db52f7663c5b26dd21b4e1eef358aa26` |
| CI 结论 | **success**；backend、python、frontend、deployment-scripts、init-scripts 五个 Job 全部 success |
| 运行 jar | `migration-backend/target/security-model-backend-0.1.0-SNAPSHOT.jar`，由 `dc28f01` 构建 |

本轮只改消费账本重复投递分支、DrainCheck、ACK 预算脚本和 README 的 DB 回退命令，没有新增表、字段或迁移。M1-02、M1-03、M1-05 的代码路径除重复投递子项外未改，仍引用评审前的真实栈证据；M1-01、M1-04、M1-06、M1-07 与两处 P1 使用本轮实测。

## 2. 配置与环境

| 组件 | 实际值 |
| --- | --- |
| OS / Shell | Windows 11；PowerShell 7.6.4 |
| JDK / Maven | 本机 JDK 20，项目编译目标 17；干净 worktree 使用 Temurin 17.0.21；Maven 3.8.1 |
| MySQL | 8.0.43，`127.0.0.1:3306` |
| RabbitMQ | 4.1.8，Erlang OTP 27，节点 `r4test@localhost`，AMQP `5673`，management `15672` |
| Redis | 8.4.0，`127.0.0.1:6379` |
| Python 桩 | Python 3.13.18，`pika 1.5.1`，`scripts/r4/r4_python_stub.py` |
| 修复 schema | `security_model_r4_m1_fix_20261206` |
| 默认入口 schema | `security_model_m101_default_20261206` |
| 主 vhost | `security_model_r4_m1_20261206` |
| 旧队列隔离 vhost | `security_model_r4_m1_legacy_20261206` |
| 主队列 | `security-model.dispatch.worker` |
| 重试队列 | `security-model.dispatch.retry.5s / 30s / 120s` |
| 死信队列 | `security-model.dispatch.dlq`（演练后保留 1 条历史消息） |
| Broker `consumer_timeout` | `7200000ms` |
| 消费领取 TTL | `300s`；重复投递专项将 claim 缩短为 `20s` |
| 执行超时 | 标准配置 `3600s` |
| ACK 预算 | 执行 3600s + 清理 30s + 落库 30s + ACK 30s = `3690s`，要求 Broker 至少 `3690000ms` |
| 预取 / 并发 | 单 Worker、每消费者预取 1、单执行槽 |

隔离凭据通过 `MYSQL_IT_PASSWORD`、`SECURITY_MODEL_JWT_SECRET` 和部署脚本参数传入，文档不打印凭据文件内容。

### 2.1 关键复现命令

以下命令都在仓库根目录执行，敏感值使用环境变量。

```powershell
# 全量门禁（真实 MySQL、RabbitMQ、Redis）
mvn -B -f migration-backend/pom.xml clean verify -Pmysql-it

# 干净检出默认入口：不传 -Mode、不传 -Role
.\scripts\dev\Start-SecurityModelStack.ps1 `
  -SchemaName security_model_m101_default_20261206 `
  -ApiPort 18300 -WorkerPort 18301 `
  -DbPassword $env:MYSQL_IT_PASSWORD `
  -RabbitPort 5673 -RabbitUser $env:RABBITMQ_USERNAME -RabbitPassword $env:RABBITMQ_PASSWORD `
  -RabbitVhost security_model_r4_m1_20261206 `
  -JwtSecret $env:SECURITY_MODEL_JWT_SECRET `
  -StateRoot tmp\m1-default-state-clean

# 显式 DB 回退：只启动 API
.\scripts\dev\Start-SecurityModelStack.ps1 -Mode db -Role api `
  -SchemaName security_model_m101_default_20261206 `
  -ApiPort 18310 `
  -DbPassword $env:MYSQL_IT_PASSWORD `
  -JwtSecret $env:SECURITY_MODEL_JWT_SECRET `
  -StateRoot tmp\m1-db-api-state

# ACK 预算核验（标准部署实际 Broker / vhost / 队列）
.\scripts\r4\R4.AckBudgetCheck.ps1 `
  -RabbitCtl tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat `
  -NodeName r4test@localhost -Vhost security_model_r4_m1_20261206 `
  -Queue security-model.dispatch.worker -AmqpPort 5673 `
  -ExecutionTimeoutSeconds 3600

# 切换门禁：当前 vhost 的 work/retry 队列与 DB 残留一起检查
.\scripts\r4\R4.DrainCheck.ps1 `
  -SchemaName security_model_r4_m1_fix_20261206 `
  -DbPassword $env:MYSQL_IT_PASSWORD `
  -Vhost security_model_r4_m1_20261206 -NodeName r4test@localhost `
  -RabbitCtl tmp\rabbitmq-4.1.8\rabbitmq_server-4.1.8\sbin\rabbitmqctl.bat
```

重复投递、DB 中断和延迟转发失败使用 `scripts/r4/r4_python_stub.py`、`scripts/r4/r4_mysql_proxy.py` 和 Rabbit 管理 API 注入；命令与时间点记录在对应证据 JSON 中。

## 3. 逐项验收

结论只使用「通过 / 失败 / 未执行 / 阻塞」。`历史证据` 表示评审前已在真实栈执行、本轮未重跑；`本轮实测` 表示复修提交 `dc28f01` 上的实际运行。

### 3.1 两处 P1 复修

| 项目 | 结论 | 注入与实测值 | 断言 | 证据 |
| --- | --- | --- | --- | --- |
| P1-1 重复投递误结算 | **通过（本轮实测）** | 任务 `2129544570607030274`，run `8b1134f4-5db0-4248-ae51-2be7c93da115`，attempt 1；75 秒 Python，claim 20 秒。claim 过期后、任务仍 `running` 时重发同一 payload：重发前账本 `processing`、claim 剩余 `-18s`、token `3efd84cf-fda6-4211-ba86-3569ebe6e60c`；重发后 2 秒仍 `processing`、剩余 `-21s`、token 未变、任务仍 `running`。最终任务 success、账本 `terminal/success`、Python 仅 1 次（PID 368，结束后已退出），Worker 指标 `ack=2 duplicate=1` | 活跃执行期间重复投递只 ACK；不改写账本、不清空 token、不启动第二个 Python | `tmp/r4-m1-evidence/M1-04-fix/duplicate-window.json`、`metrics-and-exit.json`、`final.json`；`DispatchMessageHandler.java`；`DispatchMessageHandlerTest` 18/18 |
| P1-2 切换门禁遗漏 | **通过（本轮实测）** | 先停止 API/Worker，再逐类注入。七类 DB 残留均 `exit=1 / pass=false`：`outbox:unpublished=1`、`outbox:publishing=1`、`consumption:processing=1`、`consumption:retry=1`、`intent:pending_or_submitting=1`、`task:running=1`、`gpu_lease:active=1`。Broker 队列另注入 `ready=1` 与 `unacked=1`，均阻断。恢复后 `pass=true`，历史 `dead=1`、`terminal=21` 保留 | `retry` 账本、未收敛意图、未释放租约、当前 vhost work/retry 队列的 ready/unacked 都参与阻断；历史终态和刻意隔离的旧队列不被误判 | `scripts/r4/R4.DrainCheck.ps1`；`tmp/r4-m1-evidence/M1-06-fix/negative-results.json`、`negative-queue-ready-summary.json`、`negative-queue-unacked-summary.json`、`restored.json` |

### 3.2 M1 验收矩阵

| 验收ID | 结论 | 故障注入 / 动作 | 实测值 | 断言 | 证据位置 |
| --- | --- | --- | --- | --- | --- |
| M1-01 | **通过（本轮实测）** | 从 `dc28f01` 创建干净 worktree，构建后不传 `-Mode/-Role` 启动；创建任务、显式 start、读报告；再显式 `db/api` 启动一条 | 默认 `mode=rabbit role=all`，进程恰为 API `30848/18300` + Worker `9872/18301`，两者健康 UP；任务 `2129551853114195970` 创建后 `pending`，start 200，最终 success、attempt 1、报告 200、Python 1，队列 `consumers=1 ready=0 unacked=0`。DB 回退任务 `2129553094024126466` 创建 `pending`、start 200、success、attempt 1、报告 200、Python 1，`mode=db role=api processCount=1` | 默认单 API + 单 Worker；创建不派发；显式 start 才执行；显式 DB 回退独立成功 | `tmp/r4-m1-evidence/M1-01-fix/pending.json`、`final.json`、`queues-after.json`、`db-api-final.json`、`default-entry-run.log`、`db-api-run.log` |
| M1-02 | **通过（历史证据，本轮未重跑）** | 启动事务内回滚；mandatory 发布不可路由；在 `dead` 与任务收敛之间注入失败 | 回滚后 start HTTP 500，任务仍 `pending`，run/attempt NULL，Outbox/意图/账本 0，Python 未变；不可路由任务 failed，Outbox `dead attempts=1 published_at NULL RABBIT_UNROUTABLE`，意图 abandoned；`DispatchOutboxConvergenceIT 5/5` | 回滚无残留；收敛事务整体回滚；恢复后 dead 可重放；旧 token/旧轮次不能改写新状态 | `tmp/r4-m1-evidence/M1-02-rollback.txt`、`M1-02-unroutable.txt`；`DispatchOutboxConvergenceIT` |
| M1-03 | **通过（历史证据，本轮未重跑；重复投递子项由 P1-1 本轮证据覆盖）** | Broker 重试耗尽前恢复；确认延迟 7 秒至耗尽；已发布消息重复投递；停 Worker 取消息后 replay | 重复投递任务 `2129524003883503617` success，Python 仅增加 1，账本 terminal，`duplicate=1 redelivered=1 ack=2`；死信任务 `2129524328052895745` `dead attempts=3` 后 replay 同 run/attempt success，Python 仅增加 1；短故障任务 `2129524635126259714` 自动发布后 success；确认耗尽任务 `2129530409156087810` success，Outbox dead attempts=3，replay 被拒 `DLQ_REPLAY_REQUIRES_NEW_ATTEMPT`；停 Worker 任务 `2129531437574299649` 重启后 success，4 条消息 ACK，Python 仅增加 1 | 超时记录完整；短故障自动恢复；耗尽可重放；同 run/attempt 至多一次 Python | `tmp/r4-m1-evidence/M1-03-duplicate.txt`、`M1-03-broker-dead.txt`、`M1-03-replay.json`、`M1-03-short-outage.txt`、`M1-03-confirm-exhaust-replay.json`、`M1-03-confirm-replay.json` |
| M1-04 | **通过（本轮实测）** | ① 75 秒 Python + 20 秒 claim，执行中重发同一消息；② 75 秒 Python 执行中切断 Worker 的 MySQL 代理约 17.6 秒；③ 预置 processing 账本后删除 `retry.120s` 并向主 exchange 发布消息；④ 标准 Broker/队列 ACK 预算正负向 | ① 任务 `2129544570607030274` 最终 success，账本 `terminal/success`，Python 1，`ack=2 duplicate=1`；② 任务 `2129546406902689793`，Python PID 28032 于 `20:00:03` 启动，`20:00:16` 断链时队列 `messages=1 ready=0 unacked=1 consumers=0` 且 Python 仍运行，`20:00:33` 恢复，任务 `20:01:19` success、Python 退出已观察、Python 1、`ack=1 redelivered=1 duplicate=1`，消费者由 0 恢复为 1、ready 由 1 变 0；③ 故障中主队列 `messages=1 ready=0 unacked=1 consumers=1`、`retry.120s` 不存在，`delayed_retry_failed` 7→8、`requeue` 6→8，恢复后 `delayed_retry=1`、`ack=7`、`retry.120s ready=1`，主队列清空，未启动 Python；④ actual `7200000ms`、required `3690000ms`、margin `3510000ms`、`pass=true`；执行超时改 7200 秒时 required `7290000ms`、margin `-90000ms`、exit 1 | 原投递在业务终态/账本前不 ACK；故障中不即时重入队；恢复后 120 秒内明确终态且 Python 至多 1；延迟转发失败保留原投递并退避；Broker 健康但预算不足时明确报错 | `tmp/r4-m1-evidence/M1-04-fix/*`、`M1-04-fault/python-start.json`、`fault-state.json`、`recovery.json`、`final.json`、`queue-recovery.json`、`metrics.json`、`M1-04-delay-publish-fail/before.json`、`during.json`、`final.json`、`M1-01-fix/ack-budget-standard*.log` |
| M1-05 | **通过（历史证据，本轮未重跑）** | 单槽集中接收 6 条 3 秒短桩 | 6 条全部 success，总耗时 21 秒；每任务 Python 1 次；峰值活跃租约 1；API start 耗时 71/38/36/34/37/38 ms；Outbox 等待 1063/1186/1343/1503/1665/2835 ms | 90 秒内全部完成；任一时刻至多 1 个执行进程；等待可观测并归零 | `tmp/r4-m1-evidence/M1-05-evidence.txt`、`M1-05-samples.csv` |
| M1-06 | **通过（本轮实测）** | 在修复 schema 上执行 `db → rabbit → db`；先停 API/Worker，再逐类注入七类 DB 残留和两类队列残留；保留 legacy vhost/queue | db 任务 `2129548839448018945` success；rabbit 任务 `2129549033170305025` success、Python 1、消费者 1、ready/unacked 0；db 回退任务 `2129549187772334082` success、Python 1；每次停旧进程前 DrainCheck 通过；最终 `pass=true dead=1 terminal=22 terminalTasks=29 intentActive=0 runningTasks=0 activeLeases=0`，四个队列全 0；legacy 队列 `messages=1 ready=1 unacked=0 consumers=0` | 残留未收敛时拒绝切换；drain 后切换无丢失、无双派发；旧队列无新消费者 | `tmp/r4-m1-evidence/M1-06-fix/switch-*.json`、`legacy-queue.txt`、`negative-results.json`、`restored.json` |
| M1-07 | **通过（本轮实测）** | 同一任务 attempt 1 已 failed 后，把 attempt 1 账本预置为 `processing`（claim 过期 60 秒、旧 token `11111111-2222-4333-8444-555555555555`），retry 启动 attempt 2，再重投 attempt 1 旧 payload | attempt 1 run `18af1777-927b-4b6b-8b3e-2089a5dd233e` failed；attempt 2 run `fea1bd0b-75b2-45c6-937a-09b68314a5a8` success；旧消息 `19:57:58` 重发、routed=true，attempt 2 完成后消费；旧账本 `terminal/failed/TASK_FAILED` at `19:58:49.787`，新账本 `terminal/success/TASK_SUCCESS` at `19:58:49.614`；任务 success、`currentAttempt=2`、`currentRunId=fea1...`、报告 200、Python 2 次（attempt 1/2 各 1），无第三次 | 旧消费按可核验历史结算；新轮次和报告不被改写；旧 token 不影响新状态；Python 不重复启动 | `tmp/r4-m1-evidence/M1-07-fix/attempt1-markers.json`、`preseed.json`、`attempt2-start.json`、`late-after-attempt2.json`、`final.json` |

### 3.3 关键项补充说明

**P1-1 的代码收敛。** `DispatchMessageHandler` 在本 JVM 仍持有同一轮执行时，只记录 `DUPLICATE` 并返回 `ACK`；不再 claim、不再改写账本、不再启动第二个 Python。账本已 terminal 的重复投递也只 ACK。`settleDuplicate` 和 `markDuplicateTerminal` 已删除，避免过期 claim 把活跃执行写成成功。新增两个单元测试覆盖活跃本地执行和终态账本两条重复路径。

**P1-2 的门禁范围。** `R4.DrainCheck.ps1` 现在统计 Outbox 的 `new/failed/publishing`、`publishing`、`dead`，消费账本的 `processing/retry/terminal`，派发意图 `pending/submitting`，`running` 任务，GPU 活跃/隔离租约和终态任务；Broker 侧通过 `rabbitmqctl -p <vhost> list_queues` 读取 work/retry 队列的 `messages_ready + messages_unacknowledged`。未指定 vhost 且未显式 `-SkipBroker` 时直接报错，防止漏检。历史 `dead`、终态账本/任务和隔离旧队列保持允许。

**M1-04 的恢复时间。** DB 代理中断约 17.6 秒；任务总时长约 76 秒；从恢复到任务 success 约 46 秒，处于计划要求的 120 秒内。故障期间原 Worker PID 12688 未重启。故障后另在新栈续跑任务 `2129560966187483137`：pending → start 200 → success、attempt 1、报告 200、Python 1、耗时 2.1 秒；这证明故障残留没有阻断后续派发，但原 Worker 进程内的下一条任务未单独采样，作为残余说明保留。

**M1-04 延迟转发失败。** 使用已有成功任务 payload 和预置 `processing` 账本（claim 300 秒有效），删除 `security-model.dispatch.retry.120s` 后向主 exchange 发布消息。消息进入 Worker 后命中 `CLAIM_IN_PROGRESS`，延迟发布失败返回 `NO_ACK`，主队列保持 `unacked=1`，没有即时 ACK；Broker 恢复队列后，消息进入 `retry.120s`，主队列清空。`during.json` 因采集脚本 byte[] 解析超时后补采，队列和指标数值来自实时管理 API。

**M1-07 的账本时间。** 旧 attempt 账本终态写入时间（`19:58:49.787`）晚于新 attempt 成功时间（`19:58:49.614`），说明旧迟到消息是在新轮次完成后才结算；结算内容来自 attempt 1 的已归档失败历史，没有改写任务当前的 attempt 2 和报告。`attempt1.json` 初次 SQL 查询列名错误导致 `rows=null`，权威轮次记录以 `final.json` 的 `db` 字段和 `attempt1-markers.json` 为准。

## 4. 数据库与文件变更

本轮没有 DDL 或数据迁移。代码层变更：

- `DispatchMessageHandler.java`：删除活跃重复投递的账本结算分支。
- `TaskDispatchConsumptionService.java`：删除 `markDuplicateTerminal`。
- `DispatchConsumptionMapper.java`：删除 `markDuplicateTerminal` SQL。
- `DispatchMessageHandlerTest.java`：删除旧的孤儿账本结算测试，新增活跃本地执行和终态账本重复投递测试。
- `scripts/r4/R4.DrainCheck.ps1`：扩展 DB 与 Broker 门禁。
- `scripts/r4/R4.AckBudgetCheck.ps1`：参数化 Broker/vhost/队列/端口和预算。
- `README.md`：三处 `-Mode db` 补 `-Role api`（行 108、171、217）。

旧客户端兼容性：`db/api` 仍可直接启动；默认入口改为 `rabbit/all`；Rabbit 模式仍使用原交换机和队列名，旧消息可被新 Worker 消费。没有修改任务状态机、Outbox 表结构、消费账本表结构或租约表结构。

## 5. 测试门禁与残余风险

### 5.1 本地全量测试

| 项目 | 值 |
| --- | --- |
| 命令 | `mvn -B -f migration-backend/pom.xml clean verify -Pmysql-it` |
| 日志 | `tmp/r4-m1-fix-full-verify.log` |
| 结果 | **BUILD SUCCESS** |
| 单元测试 | 400，失败 0，错误 0，跳过 0 |
| 集成测试 | 142，失败 0，错误 0，跳过 0 |
| 总耗时 | 3:06 |
| 专项 | `DispatchMessageHandlerTest` 18/18 |

### 5.2 远端 CI

- Run `47651581908`，head `dc28f012db52f7663c5b26dd21b4e1eef358aa26`，结论 success。
- 五个 Job：backend、python、frontend、deployment-scripts、init-scripts 全部 success。
- 远端 CI 的测试日志下载需要仓库管理员权限，本轮通过 run 页面和 Job 结论核对；本地同 SHA 的全量测试日志已保留。

### 5.3 残余风险与未执行项

1. **M1-02/M1-03/M1-05 为历史证据，本轮未重跑。** 相关代码路径除重复投递分支外未修改；M1-03 的重复投递子项已由 P1-1 本轮实测覆盖。若评审要求所有矩阵项都在 `dc28f01` 上重跑，这三项应标记为待复验，而不是本轮通过。
2. **M1-04 同一 Worker 进程内的下一条任务未单列。** 故障期间原 Worker 未重启、恢复后消费者自动恢复；后续任务在新栈完成，未证明原进程槽位在下一条任务上的复用。该子项不阻塞已要求的 75 秒长桩、DB 中断和延迟转发失败证据，但严格按矩阵文字仍有缺口。
3. **默认启动的 `state.json` 文件占用。** 首次干净默认启动在写旧 `tmp/m1-default-state/state.json` 时遇到文件占用，`Start-SecurityModelStack.ps1:211` 报 `The process cannot access the file ...`；停止旧栈并换新 state root 后同一默认命令通过。根因未确认，本轮未改脚本锁逻辑。
4. **`default-start-clean.log` 为空。** 后台输出缓冲导致 0 字节；默认启动证据依赖 `pending.json`、`final.json`、`queues-after.json` 和 `default-entry-run.log`。
5. **M1-04 延迟证据为补采。** `M1-04-delay-publish-fail/during.json` 在采集脚本超时后从实时队列和管理指标补采，数值真实但采样时刻晚于故障注入。
6. **M1-07 的 `attempt1.json` rows 为空。** 初次 SQL 列名错误，未作为权威轮次记录；`final.json` 和 `attempt1-markers.json` 完整。
7. **未执行真实 LDD/GPU。** 本轮只用 Python 协议桩验证派发可靠性，未启动真实训练；未进入 M2 双 API 或 M3 双 Worker。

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

不传 `-Mode/-Role` 时默认 `rabbit/all`，即 1 API + 1 Worker。`db` 模式必须显式传 `-Mode db -Role api`。

### 6.2 停旧栈、切换与回退

1. 暂停 API 写入和 Worker 派发（停止 API/Worker，或停写入口）。
2. 运行 `R4.DrainCheck.ps1`，确认 `pass=true`；任一类残留都会 exit 1。
3. 记录当前任务、意图、Outbox、消费账本、租约和队列快照。
4. 停止旧进程，保留旧 vhost/队列；切换配置到新 schema/vhost。
5. 启动新拓扑，提交一条业务任务，核对创建 `pending`、start 成功、报告可读、Python 1 次、队列清空。
6. 回退时按相反顺序停新栈，恢复旧 schema/vhost 配置，重新执行 DrainCheck 后启动旧拓扑。

本轮 M1-06 实际执行了 `db → rabbit → db`：每段各完成一条任务；切换前 DrainCheck 通过；旧队列 `security-model.dispatch.worker.legacy` 保持 1 条消息、0 消费者。

## 7. 收尾状态

- 应用端口 `18100/18101/18300/18301/18310/18320/18321` 已停止监听；`13306/5674` 代理已停止。
- MySQL `3306`、RabbitMQ `5673`、Redis `6379`、management `15672` 仍在运行，供复验使用。
- 保留隔离资源：`security_model_r4_m1_fix_20261206`、`security_model_m101_default_20261206`、`security_model_r4_m1_legacy_20261206`、主 vhost 及 DLQ 历史 1 条、`tmp/r4-m1-evidence`。
- 未删除本轮隔离 schema、vhost 或证据；未操作真实 LDD/GPU。
- 复修提交已推送，远端 head 为 `dc28f012db52f7663c5b26dd21b4e1eef358aa26`；对应 CI run `47651581908` 已通过。

**阶段结论：M1 复修项已完成并送审；按评审要求暂停，等待复验，不进入 M2。**
