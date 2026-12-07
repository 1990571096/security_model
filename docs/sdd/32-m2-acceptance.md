# M2 双 API、跨实例配额、导出与 Relay 接管验收记录

- 阶段：M2（双 API + 单逻辑 Relay + 单 Worker）
- 状态：**M2-01 至 M2-06 已实测通过，待评审签收**
- 验收日期：2026-12-07（Asia/Shanghai）
- M1 签收基线：源码 `2e4b7da`，验收文档 `6951a0b`
- 机器可读清单：[32-m2-acceptance.json](32-m2-acceptance.json)

## 1. 版本与拓扑

| 项目 | 值 |
| --- | --- |
| 分支 | `feature/r3-dispatch-idempotency` |
| M2 送审源码 | `4cb9c74` |
| M1 源码 | `2e4b7dac4237b11f3e093244a47d12c0d251d270` |
| 负载均衡 | `127.0.0.1:31080`，轮询 A/B，主动健康检查 |
| API A | `127.0.0.1:31081`，`instanceId=api-a` |
| API B | `127.0.0.1:31082`，`instanceId=api-b` |
| Worker | `127.0.0.1:31083`，`instanceId=worker-m2`，单 Worker |
| MySQL | 8.0.43，`127.0.0.1:3306` |
| RabbitMQ | 4.1.8，节点 `r4test@localhost`，AMQP `127.0.0.1:5673` |
| schema | `security_model_r4_m2_20261207`（51 张表） |
| vhost | `security_model_r4_m1_20261206` |
| Python | `D:\Anaconda\python.exe`，含 numpy |
| 真实数据 | CIFAR-10 五个训练 batch，位于 `F:\Study\AI\learn_Pytorch\data_set` |

拓扑固定为「负载均衡 + 双 API + 两个 Relay 候选组成的单逻辑 Relay + 单 Worker」。两个 API 都参与 Relay 选举，任一时刻只有一个持有 MySQL 租约并领取 Outbox。双 Worker 留到 M3。

## 2. 实现范围

| 组件 | 变更 |
| --- | --- |
| 幂等 | `IdempotencyRecordStore.insertNew()` 不再在插入前删除过期记录，避免同键并发时 `DELETE` 间隙锁与唯一键互等；`RequestIdempotencyService` 去掉方法级长事务，仅用 `TransactionTemplate` 包裹业务执行与成功落库，等待他人结果时不占 Hikari 连接 |
| 配额 | 新增 `sys_task_quota_capacity`、`sys_task_quota_reservation`；`start/retry` 在同一事务先锁 `global` 再锁 `user:<id>`，用条件更新预留；`ensureCapacity` 改为 `ON DUPLICATE KEY UPDATE`，避免 S→X 锁升级死锁；任务进入 `success/failed/canceled` 时由触发器与对账任务双重释放，且只释放一次 |
| Relay | 新增 `sys_dispatch_relay_lease` 单行租约与单调代次；`TaskOutboxRelay` 领取前必须持租约并在每条消息前续约；失去租约立即停止领取。Outbox 确认继续按 `claim_token` 条件更新 |
| 导出 | `sys_pre_defense_export` 增加 `owner_instance_id`、`claim_token`、`lease_until`、`zip_sha256`；提交与执行都带实例归属；ZIP 先写 `.part` 再原子改名并记录 SHA-256；启动恢复只处理租约过期的记录，不改写其他实例的活跃导出 |
| 部署 | `Start-SecurityModelMultiInstance.ps1` 拉起 LB、A、B、Worker；`Start-SecurityModelStack.ps1` 新增配额与 Python 参数并写入 state；新增 `m2_lb.py` 与 M2 探针脚本 |

## 3. M2 验收矩阵

| 编号 | 结论 | 注入与动作 | 实测值 | 断言 | 证据 |
| --- | --- | --- | --- | --- | --- |
| M2-01 | **通过** | 20 并发同键同体经 A/B 创建；同键异体；另一用户同键；未认证；成功后重放 | 20×201，同一 taskId `2129840713078722562`，实例覆盖 `api-a/api-b`；同键异体 409 `IDEMPOTENCY_KEY_REUSED` 且无新任务；`m2user` 同键 201，taskId `2129840713502347265`，与 admin 隔离；未认证 401；重放 201 同一 taskId。数据库仅 1 条任务、1 条幂等记录 | 并发同键只产生一个业务结果；不同用户不共享幂等键；失败不留下半成品 | `tmp/m2-01-acceptance2.json`、`scripts/dev/m2_01_acceptance.py` |
| M2-02 | **通过** | 全局上限 4、每用户上限 3；两用户各 10 条不同命令，跨 A/B 并发 start，Worker 停止 | 接受 4 条（admin 3、m2user 1）；15×`TASK_QUOTA_EXCEEDED`，1×`TASK_USER_QUOTA_EXCEEDED`；`global=4 / user:1=3 / user:4=1`，`reserved=4`。取消一条后 `global=3 / user:1=2`，`released=5 / reserved=3`；重复取消返回 400 且容量不再变化；同键重放 start 返回同一 taskId，容量不变 | 跨实例不超配；两类限额错误码稳定；取消与重复结算恰好释放一次；重放不新增额度 | `tmp/m2-02-quota2.json`、`scripts/dev/m2_02_quota.py` |
| M2-03 | **通过** | A 创建并启动任务，响应丢失后向 B 同键重放；强杀 A；经 LB 继续读旧任务与新写入 | A 创建 201，B 重放 201 同一 taskId；杀 A 后 LB 2.85 秒摘除 `api-a`（最终 jar 复跑 3.92 秒）；经 LB 读旧任务 200 且实例为 `api-b`，新建 201 且实例为 `api-b`；数据库无重复任务 | 提交后响应丢失可由另一实例找回；故障后 LB 摘除 A，B 可读可写；无重复业务行 | `tmp/m2-03-failover.json`、`tmp/m2-03-failover2.json`、`scripts/dev/m2_03_failover.py` |
| M2-04 | **通过** | ① Relay 租约过期后幸存者接管，旧代次续约/释放；② Outbox 领取后确认丢失，过期回收再领取；③ 旧 claim token 迟到确认 | `RelayLeadershipIT`：A 取得 gen 1，B 在租约有效时返回 null；租约过期后 B 取得 gen 2；A 以 gen 1 续约返回 false、释放不改写 B；B 可续约。`DispatchOutboxConvergenceIT`：`reclaimExpired` 回收 1 条，B 领取新 token；旧 token `markPublished=false`，行仍为 B 的 `publishing`；B 确认后 `published`。真栈杀 A 后曾观察到 Relay 7→8 代接管；M2-03 复跑 LB 摘除 A、B 接管服务 | 同一时刻只有一个 Relay 持有者；旧代次不能续约/释放；迟到确认不能改写后续领取；消息可多投但业务轮次无双执行 | `migration-backend/target/failsafe-reports/com.securitymodel.application.task.RelayLeadershipIT.txt`（1/1）、`DispatchOutboxConvergenceIT.txt`（6/6）、`DispatchOutboxConvergenceIT.lateConfirmationCannotOverwriteTheNextClaim` |
| M2-05 | **通过** | ① A 提交真实 CIFAR-10 子集导出，B 同时启动；② A/B 交叉读取与下载；③ 未授权下载；④ 构造 running、过期租约、`.part` 的导出，重启 B 触发恢复，再授权重试 | 正常导出 exportId `3`：pending→running(20)→success(100)，约 38 秒；ZIP SHA-256 `996483053f336595adcadba2e289e23fa02d335d136d60f06231bd4f779930ee`，A/B 下载一致；`m2user` 下载 403；B 在 A 活跃导出期间启动，readiness down→UP 过程中 export 始终 running/20、owner 始终 `api-a`，B 就绪后导出成功且 owner/SHA 未变。恢复 fixture exportId `4`：B 重启日志 `scanned=1, recovered=1`，记录变为 `failed/EXPORT_INTERRUPTED`、`lease_until=NULL`，`.part` 下载 400；未配置适配器时重试明确 `EXPORT_FAILED`；配置后重试 success，SHA-256 `6b9f4ccbecd737a9dba6c3c0c2a999b9bfd8459a391359fd57ffd0effff4671d`，A/B 下载一致 | B 启动不误杀 A 的活跃导出；正常产物跨实例一致；未授权不可读；过期记录可收敛、可授权重试、临时产物不可下载 | `tmp/m2-05-a.zip`、`tmp/m2-05-b.zip`、`tmp/m2-05-recovery-a.zip`、`tmp/m2-05-recovery-b.zip`、`tmp/deploy-stack/m2-final/api-b/api.log`、`tmp/m2-05-fixture/` |
| M2-06 | **通过** | 经 LB 连续 40 次读取同一任务终态，并直连 A/B 各读一次；修改部署脚本后又完整重跑一次 | 首轮 40/40 HTTP 200；`api-a=20`、`api-b=20`；40 个响应 SHA-256 全部为 `20b2a928ac76e0386a9c59a7ab4e4d809f70bf4a08674a3b58b8f80005137c5f`；直连 A/B 同一哈希、同一 taskId `2129842891969335300`。最终脚本冒烟轮再次 40/40、A/B 各 20、1 个哈希、直连实例 `api-a/api-b` | 至少各有一次请求实际由 A、B 处理；同任务终态与授权一致；结果可按实例关联 | `tmp/m2-06-reads.json`、`tmp/m2-06-reads-smoke2.json`、`scripts/dev/m2_06_reads.py` |

## 4. 关键补充说明

**M2-01 的两个真实故障。** 首次 20 并发同键出现大量 500/409，堆栈落在 `RequestIdempotencyMapper.insert/deleteExpired`：同事务先 `deleteExpired` 再 `insert`，并发时 `DELETE` 的间隙锁与 `INSERT` 唯一键互等，MySQL 报死锁。另一个原因是 `RequestIdempotencyService.execute()` 整体事务化，等待方占着 Hikari 连接轮询 `REQUIRES_NEW` 结果，20 并发耗尽连接池。修复后 20 并发 0.63 秒完成，库中仅 1 条任务与 1 条幂等记录。

**M2-02 的两个真实故障。** 首次 4/3 配额实测出现 15 个 `TASK_COMMAND_INVALID` 和 1 个 500：配额异常使用单参构造，`getCode()` 为 null；`ensureCapacity` 使用 `INSERT IGNORE`，并发事务先拿 `global` 的 S 锁再升级 X 锁，InnoDB 报死锁。`SHOW ENGINE INNODB STATUS` 已确认。改为双参异常保留稳定错误码，并把 `ensureCapacity` 改为 `INSERT ... ON DUPLICATE KEY UPDATE` 直接取 X 锁。

**M2-04 为什么用数据库租约。** 两个 API 是相同候选，不能用进程内标志判断主备。租约行是唯一序列化点：`tryAcquireOrRenew` 锁行后判断到期，接管时 `generation+1`；续约和释放都带 `holder_id + generation` 条件。旧持有者即使恢复，也无法续约或释放新持有者的租约；Outbox 的 `claim_token` 再保证旧确认不能改写下一次领取。真实杀进程只验证服务接管；旧代次与迟到确认的边界由真实 MySQL 集成测试固定，避免依赖毫秒级窗口抓取。

**M2-05 的恢复边界。** `ExportRecoveryRunner` 只把「租约为空或已过期」的未完成导出收敛为失败，活跃租约属于其他实例时直接跳过。恢复与重试都走原授权路径；`.zip.part` 不是可下载的 `success` 文件，下载接口在状态检查阶段即拒绝。ZIP 成功发布后记录 SHA-256，下载前重新计算并比对，防止共享卷上的半写文件被当作完整产物。

**修复的恢复期缺陷。** `failOrphanedOwned` 与 `failBeforeExecutionOwned` 的 SQL 使用 `#{now}` 判断租约，但方法签名缺少该参数，B 启动恢复时抛 `BindingException: Parameter 'now' not found`，readiness 失败。现已补齐两个 mapper 参数与 Runner 调用，并在真实 MySQL 上验证恢复成功。

## 5. 测试与门禁

| 项目 | 结果 |
| --- | --- |
| 单元测试 | 400/400 通过 |
| 集成测试 | 144/144 通过（原 142 + 新增 Relay/迟到确认 2） |
| 全量命令 | `mvn -B -f migration-backend/pom.xml verify -Pmysql-it`，真实 MySQL、RabbitMQ、Redis，退出码 0 |
| 部署脚本回归 | `Test-SecurityModelStackScripts.ps1` 通过，退出码 0；新增 M2 端口冲突与已有 state 拒绝用例 |
| 最终栈冒烟 | 用最终脚本重新拉起 A/B/Worker/LB，两个后端均 `up`；M2-06 复跑 40/40 通过；默认停止逐实例输出 `task drain confirmed running=0`，退出码 0 |
| CI | run [47781928891](https://github.com/1990571096/security_model/actions/runs/47781928891)，head `18b811f`（包含源码 `4cb9c74`）；python、deployment-scripts、backend、init-scripts、frontend 五个 Job 全绿 |
| 全量日志 | `tmp/m2-full-verify3.log` |
| 新增集成用例 | `RelayLeadershipIT`（1/1）、`DispatchOutboxConvergenceIT.lateConfirmationCannotOverwriteTheNextClaim`（含在 6/6 内） |

全量测试前必须停止本机 M2 栈，否则多个 Spring 测试上下文会与本机 API/Worker 共同耗尽 MySQL `max_connections=151`。测试侧 Hikari 已限制为每上下文 4 个连接。

## 6. 存量迁移

1. 备份目标 schema。
2. 执行 `sql/security_model_m2_multi_instance.sql`；`InitializeSecurityModelDatabase.ps1` 与 `R4.PrepareDatabase.ps1` 已把该脚本加入初始化流程，可重复执行。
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

- M2-01：`tmp/m2-01-acceptance2.json`
- M2-02：`tmp/m2-02-quota2.json`
- M2-03：`tmp/m2-03-failover.json`、`tmp/m2-03-failover2.json`
- M2-04：`migration-backend/target/failsafe-reports/com.securitymodel.application.task.RelayLeadershipIT.txt`、`...DispatchOutboxConvergenceIT.txt`
- M2-05：`tmp/m2-05-a.zip`、`tmp/m2-05-b.zip`、`tmp/m2-05-recovery-a.zip`、`tmp/m2-05-recovery-b.zip`、`tmp/deploy-stack/m2-final/api-b/api.log`
- M2-06：`tmp/m2-06-reads.json`、`tmp/m2-06-reads-smoke2.json`
- 最终栈冒烟：`tmp/deploy-stack/m2-final-smoke/topology.json`、`tmp/deploy-stack/m2-final-smoke/*/state-stopped-*.json`
- 全量测试：`tmp/m2-full-verify3.log`
- 复现脚本：`scripts/dev/m2_01_acceptance.py`、`m2_02_quota.py`、`m2_03_failover.py`、`m2_06_reads.py`、`m2_idempotency_probe.py`
- 部署：`scripts/dev/Start-SecurityModelMultiInstance.ps1`、`Stop-SecurityModelMultiInstance.ps1`、`m2_lb.py`
