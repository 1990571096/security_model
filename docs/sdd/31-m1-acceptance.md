# M1 验收记录：RabbitMQ 默认交付与单 Worker 可靠性

日期：2026-12-06（Asia/Shanghai）
阶段：M1
基线：`feature/r3-dispatch-idempotency` @ `a52fba09ada0fc644f4e897197f380071f790b06`
送审源码：`9e9f44b890a16914646e2af49e7e01f8355b789b`（代码/测试/脚本提交）；文档 HEAD：本文件所在 docs 提交（`git log -1 -- docs/sdd/31-m1-acceptance.md`）
远端 CI：[Migration Quality run 47643918908](https://github.com/1990571096/security_model/actions/runs/47643918908)，head `626e46078587594cf346a8ae70a0202ba37c33eb`，结论 success（2026-12-06 19:27:36–19:30:04 CST）

## 1. 结论

M1-01 至 M1-07 的隔离环境实测均达到计划通过条件；默认入口已切为 `rabbit/api`，标准脚本默认 `rabbit/all`（单 API + 单 Worker），显式 `db/api` 保留。阶段仍**停在送审点**，不进入 M2（双 API）或 M3（双 Worker）。

需要评审确认的残余边界：
- M1-01 的报告读取在收尾补测（任务 `2129523584088199169`，HTTP 200，`taskInfo.status=success`）；此前证据文件生成时未单列该请求。
- M1-04 未保存 Python PID 退出瞬间的 `Get-Process` 快照；以任务 success、账本 terminal、租约释放、下一条任务成功和 Worker PID 不变间接证明进程退出。
- 第一次在未 clean 的 `target` 上打开 `REDIS_IT=true` 重跑时，导出/产物相关 E2E 出现 5 个失败；同一组类单独运行 42/42，通过 `mvn clean verify` 后 401 单测 + 142 IT 全绿、0 跳过。判定为旧 `target` 测试产物残留，不是源码缺陷；最终门禁以 clean build 为准。
- 远端 CI 已执行并通过；本地 `clean verify` 与远端 CI 的 head 分别记录在文首和第 5.3 节，不把两者混为一次运行。

## 2. 环境与拓扑

| 项 | 实测值 |
|---|---|
| OS | Windows 11 家庭中文版，amd64 |
| JDK | 本机 Maven/JVM `20`（Oracle JDK 20）；项目编译目标 17；历史执行快照记录为 Temurin 17.0.21 |
| Maven | 3.8.1 |
| MySQL | 8.0.43，`127.0.0.1:3306`，`max_connections=1000` |
| RabbitMQ | 4.1.8，Erlang/OTP 27（erts 15.2.7.13），节点 `r4test@localhost`；AMQP `5673`，management `15672` |
| Redis | 8.4.0 Windows，`127.0.0.1:6379`（仅 Redis IT 使用） |
| Python | 3.13.18，协议桩 `scripts/r4/r4_python_stub.py` |
| 原 schema / vhost | `security_model_r4_m1_20261206` |
| 切换副本 schema | `security_model_r4_m1_switch_20261206` |
| 旧队列隔离 vhost | `security_model_r4_m1_legacy_20261206`，queue `security-model.dispatch.worker.legacy` |
| 拓扑 | 1 API + 1 Worker；API `18100`，Worker `18101`；单槽 `default-gpu-0`，prefetch=1 |

Rabbit 拓扑：exchange `security-model.dispatch`，queue `security-model.dispatch.worker`，routing key `task.dispatch`，DLX `security-model.dispatch.dlx`，DLQ `security-model.dispatch.dlq`，延迟队列 `security-model.dispatch.retry.5s/30s/120s`。

## 3. 代码与配置改动

1. **不可路由原子收敛**
   - 新增 `DispatchOutboxConvergenceService`：同一 `@Transactional` 内按 `outbox_id + status='publishing' + claim_token` 写 dead，再按 `task_id + run_id + attempt + status='running'` 写任务 failed，再按同身份 abandon 意图；claim token 过期返回 `(false,false,false)`，旧 attempt 更新 0 行时保留新状态。
   - `TaskOutboxRelay` 将 `RABBIT_UNROUTABLE` 路由到该服务；普通发布失败耗尽仍只 `markDead`，保留同 attempt 重放；新增确认/不可路由/NACK/收敛失败指标与结构化 taskId/runId/attempt 日志。
   - 新增 `TaskFailureResults`，统一失败 JSON；`FaultInjector` 作为测试缝，生产无实现。
2. **消费确认与退避**
   - `DispatchMessageListener` 连续 `NO_ACK` 指数退避（`requeue-delay-ms` 起，2^n，上限 `max-requeue-delay-ms` 默认 10000ms），ACK/REJECT 重置；新增 `REDELIVERED/ACK/REJECT` 指标。
   - `DispatchMessageHandler` 的 duplicate 分支改为 `settleDuplicate`，仅在原 claim 过期/为空时把 processing 账本结为 terminal success；DB 失败返回 NO_ACK 保留原投递。
   - `DispatchConsumptionMapper` 新增 `markDuplicateTerminal`；`DispatchOperationsService.summary()` 增加 `timeBudget`。
3. **派发观测**
   - `DispatchOutboxMapper.oldestReadyAt(now)`；summary 增加 `oldestReadyAt/oldestReadyWaitSeconds`，保留 `oldestUnpublishedAt/oldestWaitSeconds`、请求结果码、重投、执行等待、GPU 槽位。
   - `TaskRuntimeMetrics.security_model_dispatch_start_wait` 记录接收至 Python 启动等待；指标标签保持低基数，任务身份只进结构化日志。
4. **默认入口**
   - `application.yml`：`mode=${SECURITY_MODEL_DISPATCH_MODE:rabbit}`、`role=${...:api}`；`worker.broker-consumer-timeout-seconds:7200`、`worker.max-requeue-delay-ms:10000`。
   - `DispatchRuntimePolicy` Spring 构造默认 `rabbit/api`；无参构造保留 R3 `db/api` 测试基线。
   - `Start-SecurityModelStack.ps1` 默认 `Mode=rabbit`、`Role=all`；脚本测试断言该默认；`src/test/resources/application.properties` 固定测试基线 `db/api`、Rabbit health 关闭。
   - 创建任务仍为 `pending`；只有显式 `start` 才生成 run/attempt/Outbox/意图并进入派发。

## 4. 逐项验收

| 验收ID | 实测结论 | 故障注入/动作 | 实测值 | 断言 | 证据位置 |
|---|---|---|---|---|---|
| M1-01 | 通过 | 默认脚本启动；创建但不启动；显式 start；读取报告 | API `role=api`、Worker `role=worker`；`workerConsumerStarted=true`、`workerOwned=true`、queue consumers=1；任务 `2129523584088199169` 创建 `pending`、run=NULL、Python 23；start 后 success、run `b5a378c0-cd49-425f-8e69-11fe3572b4ca`、attempt=1；Outbox（id=2）published 且同 run/attempt；intent submitted；consumption terminal；GPU `released_at` 非空；Python 24（仅 +1）；report HTTP 200、`taskInfo.status=success` | 1 API/1 Worker；pending 不启动 Python；start 原子生成同一轮；Python 1 次；报告可读；租约释放 | `tmp/r4-m1-evidence/M1-01-*.json/txt`、`M1-01-report.json` |
| M1-02 | 通过 | 启动事务内触发器阻断 Outbox insert；删除 worker 队列制造 mandatory 不可路由；FaultInjector 在 dead 与任务收敛间抛错 | 回滚：start 返回 500 `INTERNAL_ERROR`；任务仍 `pending`、run/attempt NULL；outbox/intent/consumption 均 0；Python 24。不可路由：任务 `2129523764501991426` start 后 failed；Outbox `8df48060-dde8-4b3e-9b6c-b81ae43b9391` dead、attempts=1、`published_at IS NULL`、`RABBIT_UNROUTABLE`；intent abandoned。中间失败：`DispatchOutboxConvergenceIT` 5/5（真实 MySQL）覆盖整体回滚、旧 claim token、旧 attempt 保留新状态 | 回滚无新增运行/意图/Outbox；不可路由 dead 且未写 published；任务/意图最终 failed/abandoned；旧 token/轮次不改新状态 | `M1-02-rollback.txt`、`M1-02-unroutable.txt`、`DispatchOutboxConvergenceIT` |
| M1-03 | 通过 | ①停 Worker 取消息后重复投递；②Broker stop_app 耗尽后 replay；③Broker 停 2 秒后恢复；④确认延迟 7 秒 × 3 次耗尽；⑤Worker 停止时确认耗尽 + replay | ①`2129524003883503617` success，Python 25→26，consumption 1 行 terminal，Worker 指标 duplicate=1/redelivered=1/ack=2。②`2129524328052895745` Outbox `ee02...` dead/attempts=3/published NULL；replay 新 `8b77...` 同 run/attempt；任务 success，Python 26→27。③`2129524635126259714` 故障中 start，恢复后 attempt 2 自动发布，success，Python 27→28。④`2129530409156087810` 任务 success、Outbox dead/attempts=3、Python 45；replay 因任务非 running 拒绝 `DLQ_REPLAY_REQUIRES_NEW_ATTEMPT`。⑤`2129531437574299649` Worker 停止时 Outbox dead/attempts=3、intent pending、ledger 0、队列 3 条同 messageId；replay 新 `d03b...`；启动 Worker 后 4 条消息全部 ACK，任务 success，Python 45→46，consumption 2 行 terminal，指标 ack=4/redelivered=3/duplicate=2 | 耗尽后可重放；仅 running+pending 有效死信可重放；同 run/attempt 只启动 1 次 Python；重复/迟到消息不重复执行 | `M1-03-duplicate.txt`、`M1-03-broker-dead.txt`、`M1-03-replay.json`、`M1-03-short-outage.txt`、`M1-03-confirm-exhaust*.txt/json`、`M1-03-confirm-replay*.txt/json` |
| M1-04 | 通过（附边界） | Worker 执行 30 秒桩时切断其 DB 代理 13306，并删除 `retry.120s` 阻断延迟转发；恢复代理与队列 | 故障前 unacked=1/consumers=1、Python 1；6 秒时仍 unacked=1、consumers=1；18 秒时 ready=1、unacked=0、consumers=0（停止消费者，不即时热重入）；恢复后 2 秒任务 `2129526466409705473` success，run/attempt 不变，ledger terminal/success，Outbox published，GPU slot idle；Python 仍 1；下一条 `2129527697010110465` success、Python 1；Worker PID 8628 前后不变。Broker `consumer_timeout` 读回 7200000ms；预算 execution 3600s、claim 20s、ackSettle 3600s、`pass=true` | 原投递未提前 ACK；持续故障不即时重入；恢复 120 秒内明确终态；Python 至多 1；无需重启 Worker；槽位释放并完成下一条；长桩无 ACK timeout | `m1-04/before|during|recovery|final-consistency.txt`、`M1-04-ack-budget.json`、`M1-04-summary.txt` |
| M1-05 | 通过 | 单槽集中创建并启动 6 条 3 秒桩 | 6 条 `2129525064786567170`、`2129525065428295681`、`2129525065688342529`、`2129525065969360897`、`2129525066153910273`、`2129525066418151426`；21 秒全部 success；每条 attempt=1、Python 1 次（31→36）；`activeLeases` 峰值 1；采样 running 6→0、finished 0→6；API start 71/38/36/34/37/38ms；Outbox 发布等待 1063/1186/1343/1503/1665/2835ms | 90 秒内全部成功；每轮 Python 1 次；任意时刻 1 个占槽；等待上升并归零；记录 API 与 Outbox 等待 | `M1-05-evidence.txt`、`M1-05-samples.csv` |
| M1-06 | 通过 | 存量副本 `db/api` → `rabbit/all` → `db/api`；保留隔离旧队列 | 副本 24 任务/18 Outbox/19 intent；db 任务 `2129528191199862786` running 时 DrainCheck 拒绝（running=1），任务 success 后 drain 通过；rabbit 任务 `2129528490866081794` success、attempt=1、Outbox 1 published、intent submitted、consumption terminal、Python 1；db 回退任务 `2129529533242830850` success、Python 1；三任务均无丢失/双派发；旧队列 `messages=1 consumers=0` 保持；最终 unpublished=0 processing=0 running=0 | 繁忙时拒绝切换；drain 后切换成功；每边完成一条任务；无丢失/双派发；旧队列 0 新消费者 | `M1-06-summary.txt`、`M1-06.txt`、`M1-06-legacy.txt` |
| M1-07 | 通过 | 任务终态提交后，触发器阻断 consumption terminal 写入；独立验证旧消息迟于下一轮启动到达 | 任务 `2129528600702320641` 先 success，ledger 仍 processing；日志 `M1-07 injected terminal write failure`；消息进 retry.120s 并 ACK 原投递；删触发器后 120 秒消息返回，18:51:21 ledger terminal/success、任务/run/attempt 不变、Python 1。迟到消息：停 Worker 启动新任务 `2129529222512082946`，重发旧 payload 后启动 Worker；旧/新任务均 success、各 Python 1、各 1 条 terminal success | 终态与报告一致；重投按轮次历史结算；不重算结果；旧消息不覆盖新轮次 | `M1-07/before.txt`、`after.txt`、`late-old.txt`、`M1-07-summary.txt` |

## 5. 测试门禁

### 5.1 最终门禁（按 CI 配置：MySQL + RabbitMQ + Redis 全开，clean build）

命令：

```powershell
$env:MYSQL_IT_HOST='127.0.0.1'; $env:MYSQL_IT_PORT='3306'
$env:MYSQL_IT_USERNAME='root'; $env:MYSQL_IT_PASSWORD='<tmp/r4-m1-secrets.json>'
$env:RABBIT_IT='true'; $env:RABBIT_IT_PORT='5673'
$env:RABBIT_IT_USER='r4_m1_20261206'
$env:RABBIT_IT_PASSWORD='<tmp/r4-m1-secrets.json>'
$env:RABBIT_IT_VHOST='security_model_r4_m1_20261206'
$env:REDIS_IT='true'
mvn -B -f migration-backend/pom.xml clean verify -Pmysql-it
```

结果（2026-12-06 19:20:38，`tmp/r4-m1-full-verify-m1-redis-cleanbuild.log`）：**BUILD SUCCESS**；单元测试 **401**，失败 0，错误 0，跳过 0；集成测试 **142**，失败 0，错误 0，跳过 **0**；总耗时 3:06。`KnowledgeRetrievalMySqlIT`、`KnowledgeVectorStoreRedisIT`、`ResourceCatalogCacheRedisIT` 均实际执行。

关键类：`DispatchOutboxConvergenceIT` 5/5、`RabbitDispatchBrokerIT` 2/2、`RabbitConfirmDelayIT` 1/1、`MySqlTaskPersistenceIT` 28/28。

### 5.2 中间失败与复测对应

- 未 clean 的 `target` 上打开 `REDIS_IT=true` 重跑：142 IT 中 5 失败（`AssistantConfirmationEndToEndIT` 3 个导出确认 409；`OwnershipEndToEndCrossReadIT` 1 个导出/产物 410；`OwnershipEndToEndIT` 1 个导出下载 410），日志 `tmp/r4-m1-full-verify-m1-redis-clean.log`。
- 同一组三个类单独运行 `-Dit.test=...`：**42/42 通过**，`tmp/r4-m1-targeted-export-redis.log`。
- `mvn clean verify` 复测：401 单测 + 142 IT 全绿、0 跳过，确认失败来自旧 `target` 测试产物残留，不是本轮源码路径；最终以 clean build 为准。
- 早先未开 Redis 的标准门禁（`tmp/r4-m1-full-verify-m1-final.log`）为 401 单测 + 142 IT、7 个 Redis-only 跳过，作为补充证据保留。

### 5.3 远端 CI

- run：`47643918908`，workflow `Migration Quality`，head `626e46078587594cf346a8ae70a0202ba37c33eb`，结论 **success**。
- 时间：2026-12-06 19:27:36–19:30:04（Asia/Shanghai）。
- 环境：GitHub Actions `ubuntu-latest` / `windows-latest`；backend 使用 Temurin Java 17、MySQL 8.4、RabbitMQ 4.1、Redis 8.0，执行 `mvn -B -f migration-backend/pom.xml verify -Pmysql-it`。
- 五个 job 全部 success：`backend`、`deployment-scripts`、`frontend`、`python`、`init-scripts`。

## 6. 复现命令

```powershell
# 1) 隔离库/凭据/种子（本轮已存在）
Get-Content tmp\r4-m1-secrets.json

# 2) 默认 rabbit/all
pwsh -File scripts\r4\R4.StartStack.ps1 -SchemaName security_model_r4_m1_switch_20261206 `
  -SecretsPath tmp\r4-m1-secrets.json -ApiPort 18100 -WorkerPort 18101 `
  -RabbitPort 5673 -Mode rabbit -Role all

# 3) 健康与派发观测
Invoke-RestMethod http://127.0.0.1:18100/actuator/health/readiness
Invoke-RestMethod http://127.0.0.1:18100/api/observability/dispatch -Headers @{Authorization="Bearer $(Get-Content tmp/r4-m1-admin.jwt -Raw).Trim()"}

# 4) 停止
pwsh -File scripts\r4\R4.StopStack.ps1 -Role all

# 5) db 回退
pwsh -File scripts\r4\R4.StartStack.ps1 -SchemaName security_model_r4_m1_switch_20261206 `
  -SecretsPath tmp\r4-m1-secrets.json -ApiPort 18100 -WorkerPort 18101 `
  -Mode db -Role api

# 6) drain 检查
pwsh -File scripts\r4\R4.DrainCheck.ps1 -SchemaName security_model_r4_m1_switch_20261206 `
  -RootPassword '<tmp/r4-m1-secrets.json.mysqlRootPassword>'
```

## 7. 启停、切换与回退

1. 切换前先禁止新写或确认业务空闲；对旧拓扑执行 `R4.DrainCheck.ps1`。存在 `running` 任务、`processing` 账本或未收敛 Outbox 时必须拒绝。
2. `db → rabbit`：drain 通过 → 停止 db API → 启动 `rabbit/all`（API + Worker），确认 Worker 健康、`workerConsumerStarted=true`、queue consumers=1，再放开写入口。
3. `rabbit → db`：drain 通过 → 停止 Worker/API → 启动 `db/api`；保留显式 `SECURITY_MODEL_DISPATCH_MODE=db`、`ROLE=api`。
4. 切 Rabbit 时使用独立 vhost/队列版本；旧队列保留但不启动新消费者（本轮 sentinel `messages=1 consumers=0`）。
5. 回退配置不等于回退数据：Outbox、意图、账本、租约是审计事实，保留只读；需要重跑时走显式 retry 新 attempt，不复用旧 attempt。

## 8. 临时资源与清理

- 当前已停止 API/Worker、确认代理 5674、DB 代理 13306；原 schema 与副本 schema 的 stack 均停止。
- 保留：MySQL/RabbitMQ/Redis 服务本身、原 schema `security_model_r4_m1_20261206`、副本 `security_model_r4_m1_switch_20261206`、legacy vhost/queue sentinel、`tmp/r4-m1-evidence/`、dump、凭据与 JWT。
- 未删除原因：送审复核需要原始证据；均为本轮隔离资源，未触碰生产库。评审结束后可按 `tmp/r4-m1-secrets.json` 中的名称清理副本 schema、legacy vhost、dump 和代理脚本。
- M1-02/M1-07 注入触发器已 DROP；M1-04 DB 代理已停止；M1-03 确认代理已停止。

## 9. 未执行/不计入

- 未启动真实 LDD/GPU；M1 仅用 Python 协议桩验证派发/消费语义。
- 未进入 M2 双 API、M3 双 Worker；未做跨主机/生产多机、Kubernetes、HA。
- 远端 CI 已运行并通过（run `47643918908`，head `626e460...`）；本地证据仍以 `tmp/r4-m1-evidence/` 与本地 clean build 日志为准。
- 早期 M1-04 无效预演任务 `2129525643898314754` 因代理上游 5 秒超时被中断，清理后不计入结论。
- M1-05 临时把用户/系统运行配额从默认 2/4 放宽到 10/10，仅为在同一次批次完成 6 条；默认配置未改。
