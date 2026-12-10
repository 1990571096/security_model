# M4 验收证据（2026-12-10，脱敏归档）

候选基线：`c6c09392fc0bd38e36b58efd0cba9194cdabd6b2`（`c6c0939`，分支 `feature/m3-dual-worker`）
候选 CI：`48266731276`（五个 Job 全绿，本轮未重跑）
归档范围：M4 单机多实例工程验收中可复核的结论性证据；源码与脚本不在本目录内。

## 证据索引

| 文件 | 对应验收点 | 说明 |
| --- | --- | --- |
| `republish-strict.json` | M4-02 同 attempt 补派 | 前置检查、带 `task_id/run_id/attempt` 约束的 UPDATE 与 `row_count()=1`、重投时间线、六项断言 |
| `snapshots/strict-before-republish.json` | M4-02 | 补派前快照：任务 `running`、attempt 1、Outbox `published`、账本 0 行 |
| `snapshots/strict-after-republish.json` | M4-02 | 补派后快照：任务 `success`、attempt 1 不变、账本 1 条 `terminal/success` |
| `strict-cleanup.json` | M4-02 收尾 | 无监听端口、无残留 Java、隔离 schema 保留 6 条任务 |
| `worker-events.jsonl` | M4-02 | 该 runId 仅一条 start / 一条 end（pid 12232，attempt 1） |
| `executor/process.json`、`executor/result.json` | M4-02 | 执行器单次进程记录与结果（`m3-01-stub`，attempt 1） |
| `drain-before-rollback.json` | M4-02 配置回退 | `R4.DrainCheck` 结果，`pass=true`，队列与 Outbox 全部排空 |
| `db-start-params.json` | M4-02 配置回退 | `db/api` 启动参数（凭据已脱敏） |
| `db-rollback-verify.json` | M4-02 配置回退 | `mode=db`、`workerConsumerStarted=false`、历史任务可读、新任务 `pending->success` |
| `artifact-restore-summary.json` | M4-02A 产物恢复 | 源/备份/恢复三份清单对比，8 文件 / 324 B、逐文件 SHA-256 一致 |
| `artifact-manifest-source.json`、`artifact-manifest-restored.json` | M4-02A | 两跳恢复的源与恢复目录清单 |
| `api-read-before-remap.json`、`api-read-after-remap.json` | M4-02A 接口读取 | 改写产物根前后对比：报告/预览 `200`，跨用户 `403` |
| `walkthrough-timing.json` | M4-04 工程走查 | 十分钟路线 6 步计时，合计 28.43 s |
| `outbox-anomaly.json` | M4-04 Outbox 异常 | 两次 `RABBIT_PUBLISH_FAILED` 退避后第 3 次确认成功，单次执行 |
| `topology.json` | M4-04 | 走查拓扑：LB `31480`、API `31481/31482`、Worker `31483/31484` |
| `manifest.json` | 归档索引 | 每个文件的相对路径、字节数、SHA-256、来源 `tmp` 路径与原始摘要 |

## 脱敏规则

- 仓库绝对路径 → `<repo>/`；数据集绝对路径 → `<dataset-root>`；本机 Python 路径 → `<python-exe>`；其他用户主目录 → `<user-home>`。
- `JwtSecret`、`DbPassword`、`user`、`dbUser` 等凭据值 → `<redacted>`。
- 保留时间戳、`taskId`、`runId`、`attempt`、`messageId`、SQL 文本、断言与计数。
- 归档文件统一以 UTF-8 + LF 写出，行尾差异在 `manifest.json` 的 `lineEndingsNormalized` 标注。

## 未归档的大文件

以下内容仍只保留在 `tmp/m4-final-20261210/`（未删除、未修改，本轮不提交）：

- `restore-artifacts/m3-schema-backup.sql`（788,833 B 逻辑备份，仅用于恢复演练）。
- `secrets.json`、`jwt-secret.txt`（演练凭据）。
- 各实例 `api.log`、`worker.log`、`*.err.log`、`load-balancer.jsonl`（进程日志体量大且含本机路径）。
- `state-*.json` 启停状态、`shared-artifacts/` 与 `executor/` 的产物二进制副本。
- `scripts/*`（演练探针脚本，含 `03-inflight-dispositions.py` 的 `strict-republish` / `strict-cleanup`）。

## 复核方式

`manifest.json` 同时记录归档文件与 `tmp` 原始文件的字节数与 SHA-256；需要逐字节核对原始证据时，按 `sourceTmpPath` 到 `tmp/m4-final-20261210/` 取文件，`sourceSha256` 应与之一致。增量结论以 `../40-m4-acceptance.md` 与 `../40-m4-acceptance.json` 为准。
