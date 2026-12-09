# M3-07 跨 API 共享产物验收记录

- 日期：2026-12-09
- 验收矩阵：`30-reliable-multi-instance-development-plan.md`，M3-07
- 隔离 schema：`security_model_r4_m307_20261209`
- 实栈拓扑：同机双 API、双 Worker、双虚拟槽、RabbitMQ
- 桩执行器：`scripts/dev/m3_01_stub.py`
- 机器可读证据：`39-m3-07-acceptance.json`；原始探针结果为 `tmp/m3-07-acceptance.json`
- 判定：**9/9 检查通过**
- 阶段状态：**功能复审通过；本地全量集成门禁通过；待最终候选 SHA 与 CI 门禁后关闭**

## 1. 验收范围

本轮验证任务产物由 Worker 写入共享文件系统后，可由不同 API 实例读取；产物与任务身份绑定；不同用户之间仍执行任务归属鉴权；同一 Worker 的不同 attempt 不会覆盖；API A 停止后 API B 可以继续提供报告、预览和日志。

本轮使用合成桩产物和 CIFAR-10 数据集目录验证，不代表真实 GPU 训练或真实 LDD 算法的多 Worker 结果验收。

## 2. 实测结果

隔离库中创建两条不同用户的任务，分别由 `worker-m3-w1` 和 `worker-m3-w2` 执行。两条任务的报告目录分别位于 `shared-artifacts/task-<taskId>/<runId>/attempt-1`，路径唯一。

| 检查 | 结果 |
| --- | --- |
| 两个 Worker 都实际处理任务 | 通过，W1/W2 各一条 |
| API A 与 API B 报告响应一致 | 通过，SHA-256 `8fd72b65917448dd9f945f48f35e62623b201ad3ef24c3814df05f802493b9e6` |
| API A 与 API B 预览响应一致 | 通过，SHA-256 `497790947d4666760ce38f3c00e852c71fdb66cae849bae8e9ede352719e1581` |
| 停止 API A 后 API B 读取报告、预览和日志 | 通过，HTTP 200 |
| 跨用户读取 | 正确拒绝，HTTP 403 |
| 结果包含 Worker 本地路径 | 未发现 |
| 请求、进程记录和临时文件发布到共享目录 | 未发现 |
| 两轮产物目录发生覆盖 | 未发生 |
| CIFAR-10 数据集 ID 6 验证 | HTTP 200，验证成功 |

原始探针记录两个任务 ID、runId、产物目录、响应哈希、Worker 归属和逐项检查结果，详见 JSON 证据文件。

## 3. 实现与生命周期修复

- `PythonLddTaskExecutor` 将完成的 attempt 产物发布到配置的共享根目录，并将报告中的本地路径改写为共享路径。
- 发布目录按 `taskId/runId/attempt` 隔离；目标目录已存在时拒绝覆盖。发布前通过 attempt 级操作系统文件锁排除并发发布者，再写临时目录并原子移动到最终目录。锁冲突时失败关闭，不生成部分 attempt；发布进程异常退出后操作系统释放锁，后续发布者可复用遗留锁文件继续处理。
- 请求、结果、进度、进程身份、子进程身份、manifest 和临时文件不进入共享产物目录。
- `SECURITY_MODEL_ARTIFACT_SHARED_ROOT` 配置共享目录；M3 启动脚本给 Worker 配置同一共享根目录，同时保留每个 Worker 独立的执行工作区。
- M3 的负载均衡器是独立进程，原总栈停止脚本只停止了 API/Worker。已在 `topology.json` 记录 LB 的 PID、启动时间、可执行文件、脚本和日志路径；停止时逐项核验进程身份并确认监听端口释放。
- 修复了 PowerShell 将 JSON ISO 时间自动转换为本地 `DateTime` 后造成的时区误差。进程身份校验统一把 `DateTime`、`DateTimeOffset` 和 ISO 字符串转换为 UTC。

收尾时从 topology 停止负载均衡器成功，端口 `31080`–`31084` 均无监听。相关隔离数据库、RabbitMQ 和共享目录作为验收证据保留。

如果 Worker 在发布期间被强制终止，共享目录可能留下 `.attempt-<n>.publishing.lock` 文件和 `.publishing-*` 临时目录。操作系统文件锁会随进程退出释放，后续同 attempt 发布可继续使用该锁文件；未完成的暂存目录不会被发布或读取。本轮不自动清理暂存目录，避免误删仍在写入的大型产物。部署所用共享文件系统必须支持跨进程文件锁和同目录原子重命名；跨主机文件系统语义仍未验收。

## 4. 本地回归门禁

- `mvn -B -f migration-backend/pom.xml -Dtest=PythonLddTaskExecutorProcessTest test`：最终工作区代码 4/4 通过，包含文件锁冲突拒绝和遗留锁文件恢复回归。
- `mvn -B -f migration-backend/pom.xml test`：最终工作区 **426 单测通过**，0 失败、0 错误、0 跳过（2026-12-09 复跑）。
- `pwsh -NoProfile -File scripts/dev/Test-SecurityModelStackScripts.ps1`：通过，包含 JSON UTC 时间解析回归。
- `python -m unittest discover -s algorithm-runtime/vab/tests -v`：**12 项通过**；Python 编译检查通过。
- `npm run build`（`migration-frontend`）：生产构建通过；Vite 仍报告 Element Plus 聚合 chunk 大于 500 kB，此为已有体积提示，不阻断构建。
- `git diff --check`：通过。
- 全量单元及集成门禁：`mvn -B -f migration-backend/pom.xml verify -Pmysql-it` 的单测 **426 项全通过**；Failsafe 报告为 150 项、138 执行通过、12 项因未启用 Redis/RabbitMQ opt-in 而跳过。随后设置 `RABBIT_IT=true`、`REDIS_IT=true` 并连接本机 RabbitMQ `127.0.0.1:5673`、Redis `127.0.0.1:6379`，执行 `mvn -B -f migration-backend/pom.xml failsafe:integration-test failsafe:verify -Pmysql-it`，**150 项全部实际执行通过，0 失败、0 错误、0 跳过**。两次运行合并覆盖全部 150 个集成用例；opt-in 补跑不替代单独的完整 `verify` 生命周期。
- 当前改动未提交，尚无对应 CI run。
- 复审结论：同机共享文件系统下的跨 API 报告、预览、日志、权限和产物隔离功能通过；M3-07 阶段关闭仍以最终候选 SHA 的 CI 和集成门禁为准。

## 5. 复现入口

1. 使用 `scripts/r4/R4.PrepareDatabase.ps1` 创建隔离 schema。
2. 按 `scripts/dev/Start-SecurityModelM3.ps1` 启动双 API、双 Worker 拓扑，并设置 `SECURITY_MODEL_ARTIFACT_SHARED_ROOT`。
3. 设置 `M3_STATE_ROOT`、`M3_DB`、API 地址、验收账号令牌及输出路径后运行：

   ```powershell
   python scripts/dev/m3_07_acceptance.py
   ```

4. 使用 topology 对应的 StateRoot 停止整个栈：

   ```powershell
   pwsh -File scripts/dev/Stop-SecurityModelStack.ps1 `
     -StateRoot tmp/deploy-stack/security_model_r4_m307_20261209/m3-07-dualslot
   ```

5. 核对 LB、API、Worker 端口均已释放，并保留探针 JSON 与服务日志。

实际环境变量和认证值不写入验收文档；不得把本地 secrets 文件提交到仓库。

## 6. 边界与待复审事项

- 本轮证明的是同机共享文件系统下的跨 API 读取。共享根目录在多主机部署时必须挂载到所有 API/Worker，并设置一致的访问权限、容量监控和备份策略。
- attempt 级发布锁防止遵守同一文件协议的 Worker 并发覆盖；共享存储需支持同目录创建锁文件和目录重命名。多主机文件系统的原子性与故障恢复语义尚未验证。
- 本轮使用短桩产物，不等同于真实 CIFAR-10 GPU 训练的清洗数据集、报告与下载验收。
- CIFAR-10 数据集验证证明数据集解析入口可用，不构成模型效果或论文指标验收。
- M3-06 已通过复审并以 `b91c2c0` 为验收基线。M3-07 功能复审通过，但最终候选 SHA 与 CI 门禁待补；因此 M3 整体尚未签收。
- M4 已完成本地代码门禁预检，正式验收尚未完成。干净检出端到端、隔离备份恢复、候选 SHA 全量 CI/关键回归和演示路线仍待执行，详见 `30-reliable-multi-instance-development-plan.md`。
- 当前工作区源码与验收文档尚未形成最终提交 SHA 和 CI 记录，完成门禁后再回填。
