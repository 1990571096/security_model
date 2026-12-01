# 08 报告、日志与清洗子集导出

**本篇解决**：论文 4.8 节"结果呈现与数据导出"怎么写。核心观点是：**报告不是另存一份数据，而是对执行结果的受控投影；导出不是"把目录打包"，而是按索引重建可复现的子集。**

---

## 1. 报告：从结果投影，不重复存储

### 1.1 数据来源

报告接口 `GET /api/pre-defense/report/{taskId}` 返回：

| 字段 | 来源 | 说明 |
| --- | --- | --- |
| `taskInfo` | `sys_pre_defense` | 任务身份、状态、时间、参数 |
| `dataset` | `sys_dataset` | 数据集名称、类型、统计 |
| `algorithm` | `sys_algorithm` | 算法名称、阶段、配置 |
| `hyperParameter` | `sys_hyper` | 模板（可为 null） |
| `executionSnapshot` | `execution_snapshot` | 每轮输入、环境、配额、租约 |
| `cleaningResult` | `cleaning_result` | 指标、产物、环境、错误 |
| `cleanDatasetDownload` | `describe(task)` | 可导出比例与可用性 |
| `cleanDatasetExports` | `sys_pre_defense_export` | 历史导出记录 |
| `reportGeneratedAt` | 当前时间 | 报告生成时间 |

### 1.2 为什么报告不单独建表

- 报告内容完全来自任务与结果，单独存会引入"报告与任务不一致"的第二事实源；
- 任务终态后 `cleaning_result` 不再变化，投影是稳定的；
- 报告需要随权限过滤，投影可以在查询时统一做 owner 校验。

**代价**：报告字段变化需要改投影代码，不能靠改数据修复。论文里可以写成"以任务事实为唯一来源，报告为只读投影，避免结果双写"。

### 1.3 报告里最关键的三块

**（1）指标**

```json
"metrics": {
  "clean_purity_percent_by_isolation_ratio": { "10": 100.0, "20": 100.0 },
  "selected_sample_count_by_isolation_ratio": { "10": 5000, "20": 10000 },
  "metric_note": "clean_purity uses VaB's known poisoned-sample labels..."
}
```

- 按保留比例分组，不是一个聚合值；
- `metric_note` 说明口径，防止被误读为生产准确率。

**（2）产物**

```json
"artifacts": {
  "path": ".../attempt-1/artifacts",
  "selection_kind": "retained_clean_subset",
  "logs": [".../execution.log"],
  "model_files": [".../0.1.pth"],
  "selection_files": [".../selected_indices_10.npy"]
}
```

- `selection_kind` 决定能否导出；
- 只有 `retained_clean_subset` 才被认为是"保留的干净子集索引"；
- 日志、模型、图片分开列，前端按类型展示。

**（3）环境**

```json
"runtime": {
  "python": "3.9.x",
  "torch": "2.1.1+cu118",
  "cuda_available": true,
  "gpu": "NVIDIA ..."
}
```

环境快照是"可复现"的证据之一。没有它，报告只能说明"跑完了"，不能说明"在什么环境跑完"。

### 1.4 报告与助手

`ReportSummaryTool` 读取报告后生成摘要，必须：

- 只读当前用户可读的任务；
- 不把完整路径、命令行返回给模型；
- 指标缺失时明确说"报告中没有该指标"，不能补猜。

---

## 2. 日志：增量读取协议

### 2.1 为什么不用 WebSocket

训练日志是低频、可容忍延迟的。轮询 + 增量偏移更简单：

- 不需要维护长连接；
- 页面刷新后可以从偏移继续；
- 断线不会丢日志（下一次从上次 offset 读）。

### 2.2 读取规则

| 规则 | 值 |
| --- | --- |
| 单文件单次最大读取 | 256 KB |
| 允许的文件 | `.log`、`.txt` |
| 起始偏移 | 请求传入；缺省 0 |
| 文件变小 | `reset=true`，从 0 重读 |
| 未读完 | `truncated=true`，下次继续 |

### 2.3 运行中与终态的不同来源

| 状态 | 日志来源 |
| --- | --- |
| `running` | `workspace/pre_defense-{taskId}/attempt-{n}/stdout.log`、`stderr.log` |
| 终态 | `cleaning_result.artifacts.logs` 列出的文件 |

**为什么运行中不读 `artifacts.logs`？**
因为结果还没写，`cleaning_result` 为空；运行中的日志在 attempt 目录里。

### 2.4 路径校验

```java
Path realRoot = root.toRealPath();
Path realPath = path.toRealPath();
if (!realPath.startsWith(realRoot)) return false;
```

- `toRealPath()` 解析符号链接；
- `startsWith` 确保日志在产物目录内；
- 不在范围内直接跳过，不返回错误细节（避免路径探测）。

### 2.5 前端行为

- 首次打开日志：offset=0，追加内容；
- 后续轮询：带上一次返回的 `offsets`；
- `reset=true`：清空当前面板再追加；
- `truncated=true`：显示"还有更多"，下一次继续。

---

## 3. 清洗子集导出

### 3.1 导出的是什么

LDD 训练会产出 `selected_indices_{ratio}.npy`，表示在该保留比例下被判定为"干净"的样本索引。导出做的是：

1. 读取索引文件；
2. 从 CIFAR-10 原始训练批次中取出对应图片；
3. 打包为 ZIP（图片 + 索引 + 标签 + 元数据）。

**不是**把 `artifacts/` 目录直接压缩，也**不是**把训练时内存中的触发器修改样本导出。

### 3.2 三个状态要分开

`availability()` 返回三个独立布尔值，这是容易写错的地方：

| 字段 | 含义 | 什么时候为 true |
| --- | --- | --- |
| `eligible` | 该比例是否有可用索引 | 结果中有 `selected_indices_{ratio}.npy` |
| `canSubmit` | 现在能否提交导出 | 没有记录、失败、成功但 ZIP 失效 |
| `downloadReady` | 现在能否下载 | 已有成功记录且 ZIP 文件可读 |

**为什么不能合成一个"可用"？**
"索引存在"不等于"已经导出"，"导出记录成功"不等于"文件还在"。三者混在一起会导致：

- 用户看到"可下载"，点开 404；
- 用户重复提交时无法判断该复用还是重跑（当前实现用 `(task_id,isolation_ratio)` 唯一键 + 状态检查收敛为同一条记录）；
- 失败后无法重试。

### 3.3 导出状态机

```mermaid
stateDiagram-v2
    [*] --> pending: submit
    pending --> running: claimForExecution
    running --> success: ZIP 校验非空 + move + markSuccess
    running --> failed: 超时/进程失败/文件无效
    failed --> pending: resetForRetry
    success --> pending: ZIP 失效后重新提交
```

### 3.4 为什么只支持 CIFAR-10

- 索引是 CIFAR-10 训练集的行号；
- GTSRB 是 HDF5，索引语义与图像重建方式不同；
- Tiny ImageNet 不在执行链路。

代码在 `describe()` 和 Python `export_clean_subset()` 两处都做了限制，避免"前端能点、后端失败"。

### 3.5 ZIP 内容

```text
task-42-ldd-clean-subset-10percent.zip
├── metadata.json          # 格式版本、数据集、来源 split、样本数、重建说明
├── selected_indices.npy   # 原始索引数组
├── selected_indices.csv   # position, dataset_index
├── labels.csv             # position, dataset_index, label, image_file
└── images/
    ├── 00000123_label_3.png
    └── ...
```

`metadata.json` 里有一句关键说明：

> This archive reconstructs the raw clean CIFAR-10 training subset selected by LDD retained indices. It does not serialize the in-memory trigger-modified training samples used by the VaB experiment.

**论文里必须保留这个边界**：导出的是"原始干净子集"，不是"带触发器修改的训练样本"。两者不是一回事。

### 3.6 原子写

```java
Path zipPart = outputDir.resolve(prefix + ".zip.part");
...
Files.move(zipPart, zip, StandardCopyOption.REPLACE_EXISTING);
```

- Python 先写 `.part`；
- Java 校验存在且非空后 `Files.move(..., REPLACE_EXISTING)` 覆盖目标文件（同目录移动；代码未显式传 `ATOMIC_MOVE`）；
- 中途失败不会留下"看起来完整"的 ZIP 目标文件，最多留下 `.part`。

### 3.7 超时与进程树

导出也走 Python 子进程，也有超时：

```java
if (!process.waitFor(timeoutSeconds, TimeUnit.SECONDS)) {
    boolean gone = processGuard.ensureGone(process, outputDir, 3000, true);
    if (!gone) throw new IllegalStateException("导出超时，且子进程未能确认退出");
    throw new IllegalStateException("导出清洗数据集超时");
}
```

原因和训练一致：Python 可能还有子进程在写 ZIP，必须确认整棵树退出。

### 3.8 文件失效

`availableZip()` 校验：

- 路径非空；
- `toRealPath()` 在产物根目录内；
- 文件名以 `.zip` 结尾；
- 是普通文件、可读、大小 > 0。

任一条不满足，`downloadReady=false`，但 `canSubmit=true`，用户可以重新生成。

**为什么允许重建？**
原始数据与索引可能还在，只是 ZIP 被清理。重建比"永久 404"更友好。

### 3.9 权限

- `submit`：`requireOwnedForUpdate(taskId)`，只有 owner 能提交；
- `findReadable(exportId)`：先查导出记录，再校验父任务可读；
- 下载：同样走 `findReadable`；
- 内部执行器用 `findRequired`，不带安全上下文，不能被控制器暴露。

---

## 4. 报告页面的信息架构

建议论文配一张页面草图，按四块组织：

| 区域 | 内容 | 数据来源 |
| --- | --- | --- |
| 顶部 | 任务名、状态、进度、耗时、操作按钮 | `taskInfo` |
| 左栏 | 数据集、算法、参数、快照摘要 | `dataset`/`algorithm`/`hyper`/`executionSnapshot` |
| 主区 | 指标表、产物列表、环境信息 | `cleaningResult` |
| 底部 | 日志面板、导出记录 | `logs`/`cleanDatasetExports` |

**交互原则**：

- 状态为 `running` 时，报告区显示"结果生成中"，不显示空表；
- 失败时，优先显示 `error_code` 与 `failure_reason`，而不是整页红色；
- 导出按钮根据 `eligible/canSubmit/downloadReady` 三态显示不同文案。

---

## 5. 源码与文档锚点

| 内容 | 位置 |
| --- | --- |
| 报告投影 | `application/report/PreDefenseReportQueryService.java` |
| 日志增量 | `application/report/PreDefenseLogQueryService.java` |
| 导出服务 | `application/export/CleanSubsetExportService.java` |
| 导出执行 | `application/export/CleanSubsetExportExecutor.java` |
| ZIP 构建 | `algorithm-runtime/vab/algorithm_entry.py` 的 `export_clean_subset` |
| 导出表 | `sql/security_model_clean_subset_export.sql` |
| 接口 | `interfaces/web/PreDefenseReportController.java` |
| 前端页面 | `migration-frontend/src/views/TaskCenterView.vue`（报告与日志标签页） |

---

## 6. 论文可写（可直接改写的段落）

**段一：报告投影**

> 系统不单独维护报告实体，而是以任务表与结果 JSON 为唯一事实源，在查询时投影为报告视图。报告包含任务信息、资源信息、执行快照、清洗结果、环境快照与导出状态。该设计避免了"任务已更新、报告仍旧"的双写不一致，也使报告天然继承任务的权限边界。

**段二：增量日志**

> 执行日志按尝试目录组织，查询接口接受客户端上次读取的字节偏移，单次最多返回 256 KB。文件被截断或重写时，接口返回重置标记并从零读取；未读完时返回截断标记，客户端据此继续轮询。该协议以较小的实现复杂度换取了刷新可续读、断线不丢日志的能力。

**段三：导出语义**

> 清洗子集导出并非简单打包产物目录，而是依据 LDD 保留索引从原始 CIFAR-10 训练批次重建样本。导出包包含元数据、原始索引、索引 CSV、标签 CSV 与逐样本 PNG 图像。元数据明确记录该包重建的是原始干净子集，而非训练过程中带触发器修改的内存样本，从而避免对导出内容的误读。

---

## 7. 自测

1. **报告为什么不单独建表？**
   报告是任务与结果的投影，单独存会产生第二事实源；终态后结果不变，投影稳定；权限也可在查询时统一过滤。

2. **`eligible`、`canSubmit`、`downloadReady` 的区别？**
   `eligible` 表示索引存在；`canSubmit` 表示现在可以发起/重试导出；`downloadReady` 表示已有成功记录且 ZIP 仍可读。三者混用会导致假可下载或重复提交。

3. **运行中日志和终态日志来源为什么不同？**
   运行中结果还没写，只能读 attempt 目录的 `stdout/stderr`；终态后读结果里登记的日志文件。

4. **导出 ZIP 里为什么有 `metadata.json` 的重建说明？**
   为了避免把"原始干净子集"误读为"带触发器修改的训练样本"。这是论文和答辩中必须说清的语义边界。

5. **ZIP 文件被删了，用户还能下载吗？**
   不能立即下载，但 `canSubmit=true`，可以重新生成。系统把"记录成功"和"文件可读"分开判断。
