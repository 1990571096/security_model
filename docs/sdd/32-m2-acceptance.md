# M2 双 API、跨实例配额、导出与 Relay 接管验收记录

- 阶段：M2（双 API + 单逻辑 Relay + 单 Worker）
- 状态：**M2 已签收（2026-12-08），验收基线 `94d8851`；M3 保持暂停**
- 验收日期：2026-12-08（Asia/Shanghai）
- 签收范围：单机、双 API、单 Worker；不含跨物理机高可用与真实 GPU 多实例
- M1 签收基线：源码 `2e4b7da`，验收文档 `6951a0b`
- 上一轮 M2 源码：`46ddcfa`；第三轮源码 `bc8bfbb`，取消用例同步 `94082f9`，测试隔离 `9dd12e4`，CI 诊断提交 `f290708`；第四轮异常路径修复 `6b04535`；第五轮幂等保护与阶段探针修复 `bd39ca8`；签收基线 `94d8851`
- 机器可读清单：[32-m2-acceptance.json](32-m2-acceptance.json)

## 1. 版本与拓扑

| 项目 | 值 |
| --- | --- |
| 分支 | `feature/r3-dispatch-idempotency` |
| 本轮修复提交 | `bd39ca8`：幂等占位条件删除、业务事务开启阶段标记、commit-ack 丢失分类；含 commit-ack 代理与 start/retry 阶段探针 |
| M1 源码 | `2e4b7dac4237b11f3e093244a47d12c0d251d270` |
| 负载均衡 | `127.0.0.1:31080`，轮询 A/B，主动健康检查 |
| API A | `127.0.0.1:31081`，`instanceId=api-a` |
| API B | `127.0.0.1:31082`，`instanceId=api-b` |
| Worker | `127.0.0.1:31083`，`instanceId=worker-m2`，单 Worker |
| MySQL | 8.0.43，`127.0.0.1:3306` |
| RabbitMQ | 4.1.8，节点 `r4test@localhost`，AMQP `127.0.0.1:5673` |
| schema | `security_model_r4_m2_20261207`（52 张表） |
| vhost | `/` |
| Python | `D:\Anaconda\python.exe`，含 numpy |
| 真实数据 | CIFAR-10 五个训练 batch，位于 `F:\Study\AI\learn_Pytorch\data_set` |

拓扑保持「负载均衡 + 双 API + 两个 Relay 候选组成的单逻辑 Relay + 单 Worker」。两个 API 都参与 Relay 选举，任一时刻只有一个持有 MySQL 租约并领取 Outbox。双 Worker 留到 M3。

**签收结论（2026-12-08）**。复审确认「提交成功但回执丢失」和「业务事务开启时连接池耗尽」两条 P1 均已关闭，未发现新的签收阻断项。M2 正式签收，**验收基线为 `94d8851`**（源码 `bd39ca8`，五个 CI Job 全绿，最终头 `94d8851` 的 CI `47984740270` 亦全绿）。签收范围是单机、双 API、单 Worker，不等于跨物理机高可用或真实 GPU 多实例验收。M3 保持暂停，等待明确批准。

签收后非阻断收尾项，并入后续收尾，不重开 M2：

1. `PreDefenseTaskController` 的通用瞬态故障日志需区分提交阶段异常，避免统一写成 `before-business-transaction`。
2. 单连接池探针在恢复成功后补一次同键请求，直接断言返回缓存响应且调度记录不再增加。

## 2. 第二轮与第三轮评审问题的修复

| 问题 | 修复 | 验证 |
| --- | --- | --- |
| P1：`-PrepareDatabase` 可能清空存量库，且初始化目标可能与应用不同 | `R4.PrepareDatabase.ps1` 改为 `InitializeSecurityModelDatabase.ps1` 的薄包装，原样传递 `DbHost/DbPort/DbUser`，复用 `sys_dev_init_marker` 空库保护；`InitializeSecurityModelDatabase.ps1` 新增 `-DbUser`；`Start-SecurityModelMultiInstance.ps1` 的 `-PrepareDatabase` 透传同一组连接参数 | 守卫测试同时调用开发入口与 R4 包装器，带哨兵数据的非空库均被拒绝，2 张表和 2 条哨兵保持不变；错误端口 33999 不会落到 3306 的哨兵库。全新 schema 初始化得到 52 张表和 `sys_dev_init_marker=1`。临时 TCP 转发 3307→3306，用 `-DbPort 3307` 初始化成功，证明端口参数确实生效 |
| P1：导出租约过期后旧执行仍可能覆盖重试产物 | claim 时使用 `export-<id>-<claimToken前8位>` 独立目录；执行期间按租约 1/3 间隔条件续租，失租立即杀整棵子进程树；进程结束再做一次条件续租；ZIP/metadata 用 `ATOMIC_MOVE` 发布；`markSuccess` 返回非 1 时不发布；恢复扫描改为周期执行，并对任何未来租约一律跳过 | E2E：租约 15 秒、恢复扫描 3 秒。A 执行中强杀后，B 在 11.433 秒内将导出收敛为 `failed/EXPORT_INTERRUPTED` 并允许重试；重试新 ZIP SHA-256 `65763fbc51de44cb704cc6d03d2ca89cd4b79518afdab9089d74dbd18d3f1089`，B 下载字节和哈希一致；旧执行迟到结束只留下 `.part`，没有 `.zip`，旧 token 无法发布 |
| P2：M2 启动中途失败留下部分进程 | `Start-SecurityModelMultiInstance.ps1` 把 A/B/Worker/LB 启动和 topology 写入包在 `try/catch`；失败时先杀 LB，再停已写 state 的进程，把现场归档为 `<StateRoot>.failed.<时间戳>`，重建空 StateRoot 后抛错；`Stop-SecurityModelMultiInstance.ps1` 增加 `-Force` 透传 | `Test-M2StartFailureRollback.ps1` 两个场景均通过：占住 API B 端口 31282，启动退出码 1、回滚 ok、失败现场归档；用同一 StateRoot 重试直接进入 jar 校验，不再报“已有运行记录”。占住 LB 端口 31280，A/B/Worker 全部启动后 LB 未就绪，超时后整体回滚。脚本整体退出码 0 |
| P1：M2-02 在 20 路 start 风暴下锁等待表现为 timeout/500（第三轮） | 配额预留移到 claim、intent、outbox 之后，只在事务尾部持有 `global` 行锁；锁等待最多重试 3 次（20/50 ms），单条配额语句 1 秒超时；锁等待返回 `TASK_QUOTA_BUSY`/HTTP 429；Hikari 上限 24、获取连接超时 3 秒 | 20 条不同任务跨 A/B 并发 start：4 接受、16 拒绝（14×`TASK_QUOTA_EXCEEDED`、2×`TASK_USER_QUOTA_EXCEEDED`），最大耗时 514.1 ms，无 timeout、无 500；`global=4 / user:1=2 / user:4=2`，reservation 与容量一致。人为持锁 8 秒的负例返回 429 `TASK_QUOTA_BUSY`，耗时 3.311 秒，任务仍 pending、四类业务表无残留、容量为 0 |
| P1：真实 InnoDB 死锁可能被 savepoint 回滚异常覆盖成 500（第四轮） | 删除 `TaskQuotaLedger` 的嵌套事务/savepoint；先锁 `global`，再 `ensureCapacity`/锁用户行，再插入 reservation，最后递增计数，保证锁等待发生在任何计数写入之前。死锁原样抛出，由 `TransientDatabaseFailure` 在事务边界外分类；`RequestIdempotencyService` 在事务创建失败、死锁或提交失败时尽力清理幂等占位，清理失败只记日志、不覆盖原始异常 | 真实 InnoDB 死锁探针：持锁会话锁 `global` 后更新同一任务行，请求事务持任务行并等待 `global`，`WE ROLL BACK TRANSACTION (1)` 选中请求为牺牲者。HTTP 503 `TASK_QUOTA_BUSY`，2.475 秒；任务保持 `pending`、无 run/attempt；intent/outbox/reservation/GPU lease 均为 0，容量全 0，幂等 0 行。同键重放 200，run `fdffe6e4-6613-4b2f-bd37-d89dab4ca11e`、attempt 1，intent/outbox/reservation 各 1，幂等 1 条 `succeeded` |
| P1：事务开启阶段连接池耗尽可能绕过 503（第四轮） | `TransientDatabaseFailure` 识别 `CannotCreateTransactionException`、`CannotGetJdbcConnectionException`、`SQLTransientConnectionException` 与 SQLSTATE class 08；`PreDefenseTaskController` 在事务边界外把死锁/连接不可用映射为 503 `TASK_QUOTA_BUSY`，其他数据库错误继续抛出；`JwtAuthenticationFilter` 的账户状态查询遇到同一类连接失败时返回 503，而不是误报 401 | API 以 Hikari `maximum-pool-size=1`、`connection-timeout=1500ms` 启动，占住唯一连接后并发 start/retry。start：503 `TASK_QUOTA_BUSY` 1.529 秒；retry：503 `TASK_QUOTA_BUSY` 1.530 秒；其余请求 429 `TASK_QUOTA_BUSY`，无 200/500/timeout。任务状态、run、attempt 均不变，intent/outbox/reservation/GPU lease 均不新增。锁释放后同键重放 200：start 新增 1 套调度行、retry 新增 1 套调度行，幂等记录 start 1 条 `succeeded` |

**未改业务判断的诊断日志。** `PythonLddTaskExecutor` 新增执行器配置与 `isConfigured` 失败原因日志，便于区分 workspace、脚本和可执行文件三类配置错误；`Start-SecurityModelStack.ps1` 新增 `-PythonScript` 并写入 JVM 参数，测试可用计数 stub 替换真实适配器。

## 3. M2 验收矩阵

| 编号 | 结论 | 注入与动作 | 实测值 | 断言 | 证据 |
| --- | --- | --- | --- | --- | --- |
| M2-01 | **通过** | 20 并发同键同体经 A/B 创建；同键异体；另一用户同键；未认证；成功后重放；另补 start、retry 各 20 并发同键 | 创建 20×201，同一 taskId `2129840713078722562`，实例覆盖 `api-a/api-b`；同键异体 409；`m2user` 同键 201 且任务隔离；未认证 401；重放 201 同一 taskId。补充轮：新任务 `2129869424490471425` 的 20 并发 start 全部 200，既有失败任务 `2129849735643189249` 的 20 并发 retry 全部 200；每轮当前 run 仅 1 条 intent、1 条 outbox、1 条 reservation；越权 start 返回 403 `ACCESS_DENIED` | 并发同键只产生一个业务结果；不同用户不共享幂等键；重放不新增执行轮次 | `tmp/m2-01-acceptance2.json`、`tmp/m2-01-02-extra.json`、`scripts/dev/m2_01_acceptance.py`、`scripts/dev/m2_m1_extra_probe.py` |
| M2-02 | **通过** | 全局上限 4、每用户上限 2；两用户各 10 条不同命令，跨 A/B 并发 start；另补重启后容量、20 并发取消、人为持锁 8 秒 busy 负例、真实 InnoDB 死锁、事务开启阶段连接池耗尽 | 本轮 20 并发：创建 20×201；start 接受 4 条、拒绝 16 条（9×`TASK_QUOTA_EXCEEDED`、7×`TASK_USER_QUOTA_EXCEEDED`），无 timeout、无 500，最大耗时 506.7 ms；容量 `global=4 / user:1=2 / user:4=2`，reserved 与 global 均为 4；16 条拒绝任务 status 全为 `pending`，intent/outbox/reservation/GPU lease 均为 0。死锁探针 503 `TASK_QUOTA_BUSY`，2.475 秒，任务 pending、无残留、重放仅 1 套调度行；池耗尽探针 start/retry 各 503 `TASK_QUOTA_BUSY`，约 1.53 秒，任务/run/attempt 不变、无残留，重放各新增 1 套调度行。取消后容量与 reserved 均归 0。本轮新增两项真实故障回归：commit-ack 代理让 MySQL 实际提交但 JDBC 收不到 OK，目标返回 503 `TASK_QUOTA_BUSY`（1.502 秒），任务为 `running`、幂等记录仍为 `succeeded`（responseCode=200），跨 API 同键重放 200 且 run/attempt 不变、调度行不增加；单连接池按 `task.start`/`task.retry` 分别锁定业务事务开启失败，start 503（3.832 秒）、retry 503（3.859 秒），任务/run/attempt 不变、幂等占位归 0，重放各新增 1 套调度行。生产连接池 24 下 20 路压力：4 接受、16 拒绝（12×`TASK_QUOTA_EXCEEDED`、4×`TASK_USER_QUOTA_EXCEEDED`），最大 393.6 ms，无 503/500/timeout | 跨实例不超配；高并发返回稳定配额/繁忙码且不超时；死锁和连接池耗尽返回 503 而不是 500；失败请求无业务残留；同键重放不重复调度；取消与重复结算恰好释放一次；重启不丢额度 | `tmp/m2-02-quota-stress.json`、`tmp/m2-02-quota-busy.json`、`tmp/m2-02-deadlock.json`、`tmp/m2-02-pool-exhaustion.json`、`tmp/m2-02-commit-ack.json`、`scripts/dev/m2_02_quota_stress.py`、`scripts/dev/m2_02_quota_busy.py`、`scripts/dev/m2_02_deadlock.py`、`scripts/dev/m2_02_pool_exhaustion.py`、`scripts/dev/m2_02_commit_ack.py`、`scripts/dev/m2_02_commit_ack_proxy.py`、`tmp/m2-01-02-cancel.json` |
| M2-03 | **通过** | 用 raw socket 发送完整请求后立即关闭，不读响应；1.5 秒后经 B 同键重放 create 和 start | create A 丢失 1.505 秒，B 重放 201，taskId `2129870167565959170`；start A 丢失 1.507 秒，B 重放 200。库中同名任务仅 1 行，run `0f283f57-c568-4061-bba3-396efc978f25`，attempt 1；`task.create`、`task.start` 幂等记录各 1 条；该 run 的 intent/outbox/reservation 各 1 条；容量 `global=1`，取消后归 0 | 数据库已提交但客户端未收到响应时，另一实例重放能找回原结果，不重复任务/配额/Outbox | `tmp/m2-03-response-loss.json`、`scripts/dev/m2_03_response_loss.py` |
| M2-04 | **通过** | Relay 持有者领取 Outbox 后强杀；租约过期后另一实例接管并重新发布；Worker 收到重复投递 | 计数 stub 任务 `2129873756875182082`，run `d8f71cbd-728c-4566-8e37-353f3ea36940`，首次执行成功，Python 记录 1 次。把 outbox 26 置为 `publishing`、`claim_until=+65s` 后强杀持有 Relay 的 API A（pid 39416）；B 取得新租约 `generation=26`，71.17 秒后重新发布，outbox 变为 `published`、`publish_attempts=2`；Worker 对重复消息按终态消费账本 ACK，Python 执行记录仍为 1，consumption ledger 仍只有 1 条 `terminal` | 同一运行轮次只执行一次；Relay 接管后 Outbox 能在 90 秒内收敛；重复投递不改写业务结果 | `tmp/m2-04-duplicate-final.json`、`tmp/m2-04-duplicate-setup.json`、`tmp/m2-04-duplicate-convergence.json`、`tmp/m2-task-executions.log` |
| M2-05 | **通过** | ① A 提交真实 CIFAR-10 子集导出；② B 在线时强杀正在执行的 A，由 B 回收并授权重试；③ 旧执行迟到完成；④ A/B 下载比对 | 正常导出 exportId `3`，SHA-256 `996483053f336595adcadba2e289e23fa02d335d136d60f06231bd4f779930ee`，A/B 一致；`m2user` 下载 403。恢复轮 exportId `6`：A 于 17:19:37.814 被强杀，B 于 17:19:49.112 完成过期回收（11.433 秒），状态 `failed/EXPORT_INTERRUPTED`；经 B 重试成功，SHA-256 `65763fbc51de44cb704cc6d03d2ca89cd4b79518afdab9089d74dbd18d3f1089`，150393998 字节，B 下载一致；旧执行 17:20:24 结束，旧目录只有 `.part` 和日志，无 `.zip` | B 启动不误杀 A 的活跃导出；过期执行可被存活实例回收；旧执行迟到不能发布或覆盖新产物；A/B 下载字节一致 | `tmp/m2-05-lease-recovery.json`、`tmp/m2-05-lease-recovery.zip`、`tmp/m2-05-a.zip`、`tmp/m2-05-b.zip` |
| M2-06 | **通过** | 恢复双 API 后经 LB 连续 40 次读取同一任务终态，并直连 A/B 各读一次 | 40/40 HTTP 200；`api-a=20`、`api-b=20`；40 个响应 SHA-256 全部为 `fe6db978f86bbb079bd6cf2bdf0917c9dbc12131bb3a71de0fa76f917d806b8d`；直连 A/B 同一哈希、同一 taskId `2129873756875182082`、同一 run `d8f71cbd-728c-4566-8e37-353f3ea36940`、attempt 1 | 至少各有一次请求实际由 A、B 处理；同任务终态与授权一致；结果可按实例关联 | `tmp/m2-06-reads-current.json`、`scripts/dev/m2_06_reads.py` |

## 4. 补充证据与边界

**M2-01/02 补充并发。** 20 并发 start/retry 使用同一幂等键，20/20 返回 200，数据库按当前 `run_id + attempt` 查询只有一套快照、intent、Outbox 和配额预留；历史 attempt 的旧行已 abandoned/released，不计入当前轮。越权 start 在写入前返回 403，库中无副作用。两个任务各 20 并发 cancel，每个任务只有一次成功，容量只释放一次。重启 A/B 后容量与重启前一致。

**M2-02 的提交结果未知与阶段探针。** `RequestIdempotencyMapper.deleteProcessingById` 只删除 `record_id = ? AND status = 'processing'`，提交结果未知时不触碰已 `succeeded` 的记录；`RequestIdempotencyService.complete` 用 `AtomicBoolean callbackEntered` 区分“事务开启失败”和“提交阶段失败”，前者包装为 `BusinessTransactionStartException` 并返回 503。新增本机 MySQL 代理 `m2_02_commit_ack_proxy.py`：识别目标连接上的 `sys_task_dispatch_intent` 后，转发 `COMMIT` 但丢弃其后的服务端响应并关闭连接，真实制造“MySQL 已提交、JDBC 未收到提交确认”。探针结果：A 返回 503 `TASK_QUOTA_BUSY`（1502.0 ms），任务 `running`、run `447c8db8-3862-452e-bc39-eada296c675f`、attempt 1，幂等记录 1 条 `succeeded`（200）；B 同键重放 200，run/attempt 不变，intent/outbox/reservation 仍各 1，未新增调度。池耗尽探针改为按 endpoint 查询 `task.start`/`task.retry`：目标在延迟窗口后尝试开启业务事务，因唯一连接被 holder 占住而失败，日志出现 `stage=business-transaction-start` 和 `Could not open JDBC Connection for transaction`/Hikari `Connection is not available`；start 503（3832.3 ms）、retry 503（3858.9 ms），失败后幂等占位 0、任务与调度行不变，释放锁后同键重放 200 且各新增 1 套调度行。20 路压力在生产连接池（maximum 24）下恢复为 4 接受、16 拒绝，最大 393.6 ms，无 503/500/timeout。上述两项均已通过本地回归；M2 仍待本轮 CI 与复审后再签收，M3 保持暂停。

**M2-04 的 Relay 收敛。** 强杀发生在 Outbox 已被领取之后，B 必须等 `claim_until` 到期才能回收。65 秒领取窗口加 15 秒 Relay 租约，实测 71.17 秒重新发布，处于 90 秒收敛目标内。重复消息由终态消费账本识别，Broker 投递被 ACK，没有再次启动 Python。

**M2-05 的恢复与迟到完成。** 旧执行的 Python 子进程在 A 被强杀后仍存活，但它的 claim token 已不是当前 token；续租返回 0 后执行器停止发布，最终只留下隔离目录中的 `.part`。新执行使用独立目录和独立 ZIP，旧执行无法覆盖。恢复扫描是周期任务，不依赖 B 重启，因此 A 被强杀时 B 已在线也能收敛。

**启动失败回滚。** 失败现场保留在 `<StateRoot>.failed.<时间戳>`，便于核对残留进程和日志；同一 StateRoot 重新启动会从空目录开始，不会把失败现场当成运行记录。

## 5. 测试与门禁

| 项目 | 结果 |
| --- | --- |
| 单元测试 | 411/411 通过（新增 `TransientDatabaseFailureTest` 的 commit-ack 丢失用例） |
| 集成测试 | 147/147 通过，0 跳过（启用真实 MySQL、RabbitMQ、Redis；本轮新增 succeeded 保护用例） |
| 全量命令 | `mvn -B -f migration-backend/pom.xml verify -Pmysql-it`，真实 MySQL、RabbitMQ、Redis，退出码 0，日志 `tmp/m2-full-verify13.log` |
| 部署脚本回归 | `Test-SecurityModelStackScripts.ps1` 通过；`Test-M2StartFailureRollback.ps1` 两场景通过，退出码 0 |
| 初始化保护 | `Test-InitializeSecurityModelDatabaseGuard.ps1` 退出码 0：非空库被两个入口拒绝，哨兵不变，错误端口不落库 |
| 导出租约 E2E | `tmp/m2-05-lease-recovery.json`，恢复 11.433 秒，旧执行无 `.zip` |
| M2-06 | `tmp/m2-06-reads-current.json`，40/40，A/B 各 20，1 个哈希 |
| CI | run [47984020933](https://github.com/1990571096/security_model/actions/runs/47984020933)，head `ba7cfa3`（含源码 `bd39ca8`：幂等占位条件删除、业务事务开启阶段标记、commit-ack 丢失分类）；python、deployment-scripts、backend、init-scripts、frontend 五个 Job 全绿 |

新增的 20 并发配额用例在本地连续执行 5 次均通过（`tmp/m2-02-it-repeat-1.log` 至 `-5.log`）。CI 首跑 `47962013128` 与文档轮 `47965040456` 都暴露出同一个取消用例竞态：取消请求可能在 Python 子进程写入 `python-children.json` 之前到达，进程树守卫按保守策略隔离 GPU 槽位，导致 `awaitLeaseReleased` 超时。`94082f9` 让该用例先等待有效的 children 记录再取消；修复后单用例连续 5 次通过（`tmp/m2-cancel-it-fixed-1.log` 至 `-5.log`）。

最终文档提交 `f30eaa4` 的 CI `47969293858` 仍在同一用例快速失败（0.023 秒），说明除子进程记录竞态外，还有测试间的配额容量污染：前序用例留下的 reservation 或非零 `reserved_count` 会让后续 `start` 直接以 `TASK_QUOTA_EXCEEDED` 拒绝。`9dd12e4` 在该 IT 的 `cleanTask` 和 `cleanupCrashWindow` 中按 task 清理 `sys_task_quota_reservation`，并把 `sys_task_quota_capacity.reserved_count` 归零。之后完整 `R3ProductionExecutorChainIT` 类连续运行 3 次均为 5/5 通过（`tmp/m2-r3-class-1.log` 至 `-3.log`），全量 403 单测 + 146 集成测试零失败、零跳过（`tmp/m2-full-verify9.log`）。`f290708` 保留失败测试注解步骤，后续若再出现 backend 失败可直接定位具体测试。

全量测试前必须停止本机 M2 栈，否则多个 Spring 测试上下文会与本机 API/Worker 共同耗尽 MySQL `max_connections=151`。测试侧 Hikari 已限制为每上下文 4 个连接。

## 6. 存量迁移

1. 备份目标 schema。
2. 执行 `sql/security_model_m2_multi_instance.sql`；`InitializeSecurityModelDatabase.ps1` 会应用该脚本，`R4.PrepareDatabase.ps1` 只作为包装器调用开发初始化器，不再自己执行破坏性 SQL。
3. 脚本会补导出归属四列与租约索引，创建配额两表、Relay 租约表，按现有 `running` 任务回填预留并重算 `global`/`user:*` 容量，最后创建终态释放触发器 `trg_pre_defense_quota_release`。
4. 启动前核对：`sys_task_quota_capacity` 的 `global` 等于 `sys_task_quota_reservation` 中 `reserved` 数；`sys_dispatch_relay_lease` 只有 `lease_id=1` 一行。
5. 先启动 A，确认 readiness；再启动 B 与 Worker；最后开放 LB。历史 DB 模式栈不需要这些表，但保留它们不影响 M1 代码运行。

## 7. 回退到 M1

1. 停止向 LB 写入，等待 A/B 的 Relay 将 Outbox 清空，Worker 完成任务；用 DrainCheck 确认无未收敛任务。
2. 停止 B 与 Worker，再停止 A，最后停止 LB；保留 schema 与队列，不删除数据。
3. 部署 M1 基线 `2e4b7da` 的 jar，以单 API + 单 Worker 启动，端口沿用 `31081/31083`。
4. M1 代码不读取配额表与 Relay 租约；M2 新增表和触发器保留时，触发器因没有 `reserved` 行而不产生副作用。若必须完全回退 schema，先删除触发器，再删除 `sys_task_quota_reservation`、`sys_task_quota_capacity`、`sys_dispatch_relay_lease`；导出新增列可保留。
5. 用一条 M1 任务验证创建、启动、报告与 Python 一次；确认旧客户端行为不变。

## 8. 范围外

生产部署、跨物理机、真实 LDD/GPU 训练、双 Worker、Broker/MySQL/LB 自身高可用不在 M2 范围。M2 的 LB 与两个 API 都在同一台机器上，验证的是应用层多实例语义，不是基础设施容灾。

## 9. 证据索引

- M2-01：`tmp/m2-01-acceptance2.json`、`tmp/m2-01-02-extra.json`
- M2-02：`tmp/m2-02-quota-stress.json`、`tmp/m2-02-quota-busy.json`、`tmp/m2-02-deadlock.json`、`tmp/m2-02-pool-exhaustion.json`、`tmp/m2-02-commit-ack.json`、`tmp/m2-02-quota2.json`、`tmp/m2-01-02-cancel.json`
- 测试隔离：`tmp/m2-full-verify13.log`、`tmp/m2-r3-class-1.log` 至 `-3.log`、`tmp/m2-02-it-repeat-1.log` 至 `-5.log`
- M2-03：`tmp/m2-03-response-loss.json`
- M2-04：`tmp/m2-04-duplicate-final.json`、`tmp/m2-04-duplicate-setup.json`、`tmp/m2-04-duplicate-convergence.json`
- M2-05：`tmp/m2-05-lease-recovery.json`、`tmp/m2-05-lease-recovery.zip`、`tmp/m2-05-a.zip`、`tmp/m2-05-b.zip`
- M2-06：`tmp/m2-06-reads-current.json`
- 启动回滚：`tmp/m2-start-failure-rollback.json`
- 初始化保护：`scripts/dev/Test-InitializeSecurityModelDatabaseGuard.ps1` 输出、`tmp/m2-init-port3307.log`
- 复现脚本：`scripts/dev/m2_01_acceptance.py`、`m2_02_quota_stress.py`、`m2_02_quota_busy.py`、`m2_02_deadlock.py`、`m2_02_pool_exhaustion.py`、`m2_02_quota.py`、`m2_m1_extra_probe.py`、`m2_03_response_loss.py`、`m2_06_reads.py`、`Test-M2StartFailureRollback.ps1`
- 部署：`scripts/dev/Start-SecurityModelMultiInstance.ps1`、`Stop-SecurityModelMultiInstance.ps1`、`m2_lb.py`


