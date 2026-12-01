# 05 执行器协议与 VaB 集成

**本篇解决**：论文 4.5 节"跨语言执行器设计"怎么写。这是整个系统最有辨识度的部分：**Java 不调用 Python 函数，而是通过一个受控目录里的 JSON 文件和一个真实进程完成交接。**

---

## 1. 为什么用文件协议，而不是 HTTP / RPC

| 方案 | 优点 | 为什么不选 |
| --- | --- | --- |
| Java 直接调 Python（Jython/JPype） | 调用简单 | PyTorch/CUDA 版本强绑定，JVM 内嵌不可行 |
| Python 起 HTTP 服务 | 接口清晰 | 需要常驻端口、鉴权、超时、并发控制；单机场景过重 |
| gRPC/Thrift | 强类型、跨语言 | 引入 IDL 与代码生成；训练失败时错误传播复杂 |
| **文件 + 进程** | 无端口、可离线检查、天然留证、进程退出即结束 | 需要自己定义目录、原子写、进程树管理 |

文件协议的核心优势是**可审计**：一次执行结束后，`request.json`、`progress.json`、`result.json`、`stdout.log`、`stderr.log`、`process.json`、`manifest.json` 都在同一个目录里。论文可以据此画"一次 attempt 的产物清单"。

---

## 2. Java 侧契约

### 2.1 执行器接口

```java
public interface DefenseTaskExecutor {
    default boolean isConfigured() { return true; }
    void runPreDefense(DefenseTaskRequest request);
    default String executeAndWait(DefenseTaskRequest request) {
        runPreDefense(request);
        return "unknown";
    }
    boolean cancelPreDefense(Long taskId, String runId);
}
```

三个方法的语义：

| 方法 | 谁调用 | 语义 |
| --- | --- | --- |
| `isConfigured()` | db 模式启动前 | Python 脚本、解释器、工作区是否可用 |
| `runPreDefense()` | 旧的异步路径/测试 | 提交执行，不保证完成 |
| `executeAndWait()` | Worker / 新路径 | **阻塞到进程退出并尝试写终态**，返回值是审计结果，不是 ACK 依据 |
| `cancelPreDefense()` | 取消请求 | 记录取消意图 + 强杀进程树 |

**为什么保留 `runPreDefense`？**
兼容早期异步实现与测试替身。生产路径统一走 `executeAndWait`，因为"异步返回 void"不能被当作完成信号。

### 2.2 请求对象 `DefenseTaskRequest`

| 字段 | 序列化 | 含义 |
| --- | --- | --- |
| `taskId` | 是 | 任务身份 |
| `attempt` | 是 | 尝试序号 |
| `runId` | 是 | 轮次身份 |
| `acceptedAt` | **否**（`@JsonIgnore`） | Java 内部接收时间，Python 不需要 |
| `taskName` | 是 | 任务名 |
| `stage` | 是 | 固定 `pre_defense` |
| `description` | 是 | 描述 |
| `createdBy` | 是 | 创建者用户名（展示用） |
| `customParams` | 是 | **已合并的生效参数 JSON 字符串** |
| `dataset` | 是 | 资源引用 |
| `algorithm` | 是 | 资源引用 |
| `hyperParameter` | 是 | 资源引用，可为 null |
| `gpuLeaseToken` | **否**（`@JsonIgnore`） | 租约令牌，不下发给 Python |
| `gpuSlotId` | 是 | 槽位 ID（审计/展示） |
| `gpuFencingToken` | 是 | 围栏令牌（审计/展示） |

`DefenseResourceRef` 的字段：`id`、`name`、`type`、`category`、`path`、`configJson`、`schemaJson`。

**关键安全点**：`gpuLeaseToken` 不序列化给 Python。Python 不能释放租约，租约只能由 Java 释放。这防止算法进程误释放设备锁。

### 2.3 请求 JSON 示例

```json
{
  "taskId": 42,
  "attempt": 1,
  "runId": "37204a64-2b3d-4c72-8cb1-5b7bc2617dd9",
  "taskName": "LDD CIFAR-10 SIG 5 epochs",
  "stage": "pre_defense",
  "description": "formal acceptance",
  "createdBy": "jin",
  "customParams": "{\"dataset\":\"cifar10\",\"trigger_type\":\"SIG\",\"trigger_label\":0,\"poisoned_mode\":\"all2one\",\"poisoned_portion\":0.1,\"batch_size\":128,\"num_epochs\":5,\"lr_poison\":0.001,\"r\":0.75,\"alpha1\":0.1,\"alpha2\":0.5,\"seed\":123}",
  "dataset": {
    "id": 7,
    "name": "VaB CIFAR-10 Runtime Root",
    "type": "image",
    "path": "F:/VaB-main/dataset",
    "configJson": null,
    "schemaJson": null
  },
  "algorithm": {
    "id": 9,
    "name": "LDD (VaB)",
    "type": "data_cleaning",
    "category": "deep_learning",
    "path": "vab://pre-defense/ldd",
    "configJson": "{\"dataset\":\"cifar10\",...}",
    "schemaJson": "{...}"
  },
  "hyperParameter": null,
  "gpuSlotId": "default-gpu-0",
  "gpuFencingToken": 12
}
```

---

## 3. 目录布局

每次 attempt 一个目录，位于 `security-model.executor.python.workspace`：

```text
{workspace}/
└── pre_defense-42/
    └── attempt-1/
        ├── request.json            # Java 写入，Python 读取
        ├── progress.json           # Python 临时文件 + os.replace 原子写，Java 轮询
        ├── result.json             # Python 结束时直接写，Java 校验
        ├── stdout.log              # 子进程标准输出
        ├── stderr.log              # 子进程标准错误
        ├── process.json            # Java 进程记录（pid/command/started_at）
        ├── python-children.json    # Python 训练子进程 pid 列表
        ├── manifest.json           # 结束后生成的 SHA-256 清单
        └── artifacts/              # VaB 输出（日志、模型、图片、索引）
            ├── execution.log
            ├── selected_indices_10.npy
            ├── 0.1.pth
            └── ...
```

### 3.1 为什么目录按 `taskId/attempt` 分层

- `taskId` 隔离不同任务；
- `attempt` 隔离同一任务的不同轮次；
- 旧轮目录不会被新轮覆盖，便于对比与取证；
- `AttemptProcessRegistry.locate` 可以按 `(taskId, attempt)` 精确找到 `process.json`。

### 3.2 路径包含校验

`AttemptProcessRegistry.requireInsideWorkspace` 做两件事：

```java
Path normalized = file.toAbsolutePath().normalize();
if (!normalized.startsWith(workspace)) {
    throw new IOException("attempt 目录不在受控 workspace 内");
}
```

- `normalize()` 消除 `..`；
- `startsWith(workspace)` 确保不会写到工作区外；
- `workspace` 为空时直接拒绝，绝不回退到当前目录（避免写到仓库根目录）。

---

## 4. 进程生命周期

### 4.1 顺序图

```mermaid
sequenceDiagram
    participant J as Java Executor
    participant R as ProcessRegistry
    participant P as Python Adapter
    participant C as Training Child
    J->>J: 创建 attempt 目录
    J->>J: 写 request.json
    J->>R: prepare() 写 process.json {state:"starting"}
    Note over J,R: 写不了就拒绝启动，绝不产生不可追踪进程
    J->>P: ProcessBuilder.start()
    J->>R: record() 写 pid/command/started_at
    P->>C: subprocess.Popen(generated_LDD.py)
    P->>P: 写 python-children.json [pid]
    C-->>P: 训练输出/指标
    P->>P: 写 progress.json（每 epoch）
    C-->>P: 退出
    P->>P: 写 result.json
    P->>P: mark_children_exited → pids: []
    J->>J: 读取/校验 result.json
    J->>J: finishWithResultForAttempt
    J->>R: ensureGone → 释放租约 / 隔离
```

### 4.2 三个"写不了就不跑"的检查点

| 检查点 | 失败后果 | 代码 |
| --- | --- | --- |
| `process.json` 预标记写不了 | 拒绝启动，任务失败 `PROCESS_RECORD_FAILED` | `processRegistry.prepare` |
| 启动后 `record()` 写不了 | 立即杀掉子进程，再报失败 | `processRegistry.record` catch |
| `python-children.json` 写不了 | Python 杀掉训练子进程，报 `无法记录训练子进程` | `algorithm_entry.py` |

这三道检查的共同逻辑是：**无法证明进程可被追踪，就不允许它在共享 GPU 上运行。**

### 4.3 进程记录内容

`process.json`：

```json
{
  "schema_version": 2,
  "state": "running",
  "pid": 12345,
  "command": "python.exe",
  "started_at": "2026-11-18T09:03:47.123Z",
  "recorded_at": "2026-11-18T09:03:47.456Z"
}
```

`schema_version=2` 是关键：旧版本没有记录 `started_at`，恢复时无法做 PID 身份校验，只能按 `UNKNOWN` 处理，不杀进程、隔离槽位。

### 4.4 为什么要记录 `started_at`

PID 会被操作系统复用。如果只看 PID：

- 旧进程已退出，PID 被一个无关进程复用；
- 恢复逻辑误以为旧进程还活着，强杀无关进程。

记录 `started_at` 后，恢复时先比较 `ProcessHandle.info().startInstant()`：

```java
if (!recordedStart.equals(actualStart)) {
    // pid 被复用，我们的子进程已经没了，不要杀
    return anyAlive(recordedChildren) ? UNKNOWN : EXITED;
}
```

---

## 5. `progress.json` 协议

Python 写，Java 轮询读取后更新数据库。

```json
{
  "run_id": "37204a64-...",
  "attempt": 1,
  "phase": "training",
  "phase_label": "LDD 双网络训练",
  "epoch": 2,
  "total_epochs": 5,
  "progress": 50,
  "message": "正在执行第 2/5 轮训练",
  "heartbeat_at": "2026-11-18T09:05:12+00:00"
}
```

### 5.1 字段语义

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `run_id` / `attempt` | 是 | Java 校验是否属于当前轮，不匹配直接忽略 |
| `phase` | 是 | `preparing`、`training`、`finalizing`、`completed`、`failed` |
| `phase_label` | 否 | 页面展示文案 |
| `epoch` / `total_epochs` | 训练阶段 | 轮次进度 |
| `progress` | 是 | 0–100；Java 读入后限制 0–99 |
| `message` | 是 | 人类可读消息 |
| `heartbeat_at` | 是 | 心跳，用于判断进程是否卡住 |

### 5.2 原子写

Python 不是直接覆盖 `progress.json`，而是：

```python
temporary = path.with_name(".{}-{}.tmp".format(path.name, os.getpid()))
temporary.write_text(json.dumps(payload), encoding="utf-8")
os.replace(str(temporary), str(path))
```

`os.replace` 在同一文件系统内是原子操作，Java 不会读到半截 JSON。

### 5.3 Java 的容错

```java
if (runId != null && !runId.equals(request.getRunId())) return; // 旧轮进度，忽略
int progress = Math.max(0, Math.min(99, snapshot.get("progress").asInt()));
updateProgress(request, progress);
```

- JSON 解析失败：记 debug 日志，不失败任务；
- 字段缺失：忽略本次；
- 进度越界：夹到 0–99；
- 旧轮进度：直接丢弃。

---

## 6. `result.json` 协议

### 6.1 成功示例

```json
{
  "executor": "python-vab-adapter",
  "stage": "pre_defense",
  "status": "success",
  "message": "VaB LDD completed",
  "started_at": "2026-11-18T09:03:47+00:00",
  "finished_at": "2026-11-18T09:09:12+00:00",
  "run_id": "37204a64-...",
  "attempt": 1,
  "algorithm": "vab://pre-defense/ldd",
  "effective_config": { "dataset": "cifar10", "trigger_type": "SIG", "poisoned_portion": 0.1 },
  "metrics": {
    "clean_purity_percent_by_isolation_ratio": { "10": 100.0, "20": 100.0 },
    "selected_sample_count_by_isolation_ratio": { "10": 5000, "20": 10000 },
    "metric_note": "clean_purity uses VaB's known poisoned-sample labels..."
  },
  "artifacts": {
    "type": "vab-task-output",
    "available": true,
    "path": ".../attempt-1/artifacts",
    "generated_script": ".../generated_LDD.py",
    "selection_kind": "retained_clean_subset",
    "logs": [".../execution.log"],
    "images": ["..."],
    "model_files": [".../0.1.pth"],
    "selection_files": [".../selected_indices_10.npy"]
  },
  "runtime": {
    "python": "3.9.x",
    "torch": "2.1.1+cu118",
    "cuda_available": true,
    "gpu": "NVIDIA ...",
    "numpy": "...",
    "scipy": "...",
    "sklearn": "...",
    "pillow": "...",
    "opencv": "...",
    "h5py": "..."
  }
}
```

### 6.2 失败示例

```json
{
  "executor": "python-vab-adapter",
  "stage": "pre_defense",
  "status": "failed",
  "message": "VaB task failed",
  "started_at": "...",
  "finished_at": "...",
  "run_id": "...",
  "attempt": 1,
  "error_code": "GPU_OOM",
  "failure_reason": "CUDA out of memory",
  "artifacts": {},
  "runtime": { ... }
}
```

### 6.3 Java 校验规则

| 规则 | 失败错误码 |
| --- | --- |
| `executor`/`stage`/`message`/`started_at`/`finished_at` 必填 | `RESULT_PROTOCOL_ERROR` |
| `stage` 必须为 `pre_defense` | `RESULT_PROTOCOL_ERROR` |
| `run_id` / `attempt` 必须与请求一致 | `RESULT_PROTOCOL_ERROR` |
| `status` 只能是 `success`/`failed` | `RESULT_PROTOCOL_ERROR` |
| `artifacts` 必须是对象 | `RESULT_PROTOCOL_ERROR` |
| `failed` 必须有 `error_code` 与 `failure_reason` | `RESULT_PROTOCOL_ERROR` |
| JSON 不合法 | `RESULT_INVALID_JSON` |

---

## 7. 退出码与失败分类

### 7.1 退出码

适配器 `run()` 最后一行：

```python
return 0 if result["status"] == "success" else 1
```

Java 的判断：

```java
if (process.exitValue() != 0 && !isFailedResult(result)) {
    // 没有结构化失败结果，才按进程崩溃处理
    throw new IllegalStateException(classifyProcessFailure(stderr) + ...);
}
```

**关键设计**：退出码非 0 但 `result.json` 是合法 `failed`，按业务失败处理，不按进程崩溃处理。这样 GPU OOM 这类可解释失败能保留错误码。

### 7.2 失败分类

| 来源 | 错误码 | 判定 |
| --- | --- | --- |
| 进程 stderr 含 `CUDA out of memory` / `OutOfMemoryError` / cuBLAS 分配失败 | `GPU_OOM` | 关键字匹配 |
| 含 `no CUDA-capable device` / `CUDA driver version` / `torch not compiled with CUDA` | `CUDA_UNAVAILABLE` | 关键字匹配 |
| 含 `GPU_LOCK_BUSY` 或 `.security-model-vab.lock` | `GPU_LOCK_BUSY` | VaB 适配器文件锁冲突 |
| 其他进程崩溃 | `PYTHON_PROCESS_EXITED` | stderr 默认分类 |
| 适配器内部异常 | `VAB_INTEGRATION_ERROR` 或自定义 | `IntegrationError.error_code` |
| 超时 | `TASK_TIMEOUT` | Java 侧超时 |
| 结果缺失 | `RESULT_MISSING` | 文件不存在 |
| 协议错误 | `RESULT_PROTOCOL_ERROR` | 校验失败 |

---

## 8. 超时与取消

### 8.1 超时

`executeAndWait` 用 `PythonProcessWaiter` 等待，超时后：

1. 抛 `IllegalStateException("TASK_TIMEOUT: ...")`；
2. 进入 `fail(...)`，写 `status=failed, progress=0`；
3. 进入 `finally`，`processGuard.ensureGone(..., kill=true)` 杀掉整棵进程树；
4. 确认退出后释放租约；否则隔离槽位。

### 8.2 取消

```java
public boolean cancelPreDefense(Long taskId, String runId) {
    canceledRuns.add(runId);                 // 先记录意图：即使进程还没启动，后续也不会执行
    Process process = activeProcesses.get(runId);
    if (process == null) return false;       // 进程未启动，交给 executeAndWait 的入口检查
    process.descendants().forEach(ProcessHandle::destroyForcibly);
    process.destroyForcibly();
    return true;
}
```

`canceledRuns` 是内存集合，为什么够用？

- 同一 JVM 内，取消请求与执行线程共享这个集合；
- 跨 JVM（rabbit 模式），Worker 通过数据库 `status='canceled'` 轮询发现，不依赖内存集合；
- 服务重启后，内存集合丢失，但任务状态已经是 `canceled`，不会重新执行。

### 8.3 为什么取消也要走进程树

只杀父进程，训练子进程可能变成孤儿继续占 GPU。所以：

- Java 杀 `process.descendants()` + 父进程；
- Python 侧 `finally` 里也 `process.kill()` + `wait()`；
- 最后 `mark_children_exited` 写空数组，作为"已退出"的正证据。

---

## 9. VaB 适配器：把实验脚本收敛成单任务

这是"算法集成"的核心，也是论文里最能体现工程量的部分。

### 9.1 原始脚本的问题

VaB 的 LDD 脚本是**实验网格**：循环多个数据集、多种触发器、多个中毒比例，一次性跑完所有组合。平台一次任务只应该跑一个组合。直接调用原脚本会：

- 跑出大量无关结果；
- 无法给单次任务一个明确的指标；
- 输出目录不可控；
- 无法在每轮训练时上报进度。

### 9.2 适配器的五个动作

| 动作 | 实现 | 目的 |
| --- | --- | --- |
| 配置合并 | 算法默认 → 模板 → 用户参数 | 得到本轮生效配置 |
| 参数校验 | 必填项、允许键集合 | 拒绝不支持的参数，避免静默忽略 |
| AST 改写 | `SingleTaskTransformer` | 把网格循环改成单元素列表，注入进度上报 |
| 预检 | 路径、PyTorch、CUDA | 启动前失败，避免占卡后才发现环境问题 |
| 执行与解析 | 子进程 + 日志解析 | 产出标准 `result.json` |

### 9.3 配置合并优先级

```python
config = load_json_object(algorithm.get("configJson"), ...)   # 1. 算法默认
config.update(load_json_object(hyper.get("configJson"), ...)) # 2. 模板覆盖
config.update(load_json_object(request.get("customParams"), ...)) # 3. 用户/平台最终参数
```

最终 `customParams` 是平台在创建时合并好的完整参数，所以第 3 层实际上覆盖前两层。适配器仍保留三层合并，是为了兼容手工请求与未来直接调用。

必填项：

```python
missing = [key for key in ("dataset", "trigger_type", "poisoned_portion") if key not in config]
```

未知键：

```python
unsupported = sorted(set(config) - set(spec["config_keys"]))
if unsupported: raise IntegrationError("unsupported ... config keys")
```

**为什么拒绝未知键？** 防止用户以为设置了某个参数，实际被算法静默忽略，导致实验结果不可解释。

### 9.4 AST 改写做了什么

`SingleTaskTransformer` 是一个 `ast.NodeTransformer`，在语法树上做五类替换：

| 原脚本结构 | 改写后 | 目的 |
| --- | --- | --- |
| `for data_name in [...]:` | `for data_name in [PLATFORM_CONFIG["dataset"]]:` | 只跑一个数据集 |
| `for poison_rate in [...]:` | `for poison_rate in [PLATFORM_CONFIG["poisoned_portion"]]:` | 只跑一个中毒比例 |
| `for attack_mode in [...]:` | `for attack_mode in [PLATFORM_CONFIG["trigger_type"]]:` | 只跑一种触发器 |
| `args = parser.parse_args()` | 后面追加 `args.xxx = PLATFORM_CONFIG["xxx"]` | 平台参数覆盖命令行默认值 |
| `plt.show()` | `pass` | 无头环境不弹窗 |
| 选中索引赋值 | 追加 `np.save(.../selected_indices_{ratio}.npy, ...)` | 保留可导出的干净子集索引 |
| `for epoch in range(...)` | 循环体首行插入 `platform_report_epoch(epoch, args.num_epochs)` | 每轮上报进度 |

改写后：

```python
ast.fix_missing_locations(source_tree)
generated = ast.unparse(source_tree)
compile(generated, str(source_path), "exec")   # 编译校验，防止生成非法脚本
generated_path.write_text(generated + "\n")
```

**为什么用 AST 而不是字符串替换？**
字符串替换容易被缩进、注释、同名变量干扰；AST 能保证语义位置正确，且生成前可以 `compile` 校验。

### 9.5 运行时锁

VaB 原脚本共享本地 GPU 和输出目录，适配器在 `VAB_ROOT/.security-model-vab.lock` 上做进程级互斥：

- `os.open(..., O_CREAT | O_EXCL)` 原子创建；
- 锁文件记录 `pid`、`host`、`task_id`、`run_id`、`token`、`acquired_at`；
- 持有者进程死亡才允许回收；
- 回收时用 `os.replace` 原子搬走，再校验 token，防止误删别人的新锁；
- 默认 6 小时过期（`SECURITY_MODEL_VAB_LOCK_STALE_SECONDS`）。

**锁和 GPU 租约的区别**：

| 机制 | 层次 | 作用 |
| --- | --- | --- |
| `sys_gpu_lease` | 平台/数据库 | 防止两个任务同时被调度 |
| `.security-model-vab.lock` | 适配器/文件系统 | 防止 VaB 脚本共享 GPU/输出目录时互相踩踏 |

两层锁不是重复：平台租约可能因进程异常退出而提前释放，适配器锁提供第二道保险；但适配器锁不能替代平台租约，因为它只在 Python 进程内可见。

### 9.6 输出与指标

输出根目录：

- 默认 `result.json` 同级的 `artifacts/`；
- 配置 `SECURITY_MODEL_VAB_RESULT_ROOT` 时，按 `时间-算法-任务名` 建独立目录。

指标解析：

```python
# 从 *.txt 日志中匹配：
# Current isolation_ratio : 10 ... Clean_purity : 100.00%
purity[ratio] = float(value)

# 从 selected_indices_*.npy 统计样本数
selected_counts[ratio] = int(np.load(path).size)
```

**指标口径要写清楚**：`clean_purity` 基于 VaB 已知的中毒样本标签，只适用于受控实验，不能当作无标签生产数据的准确率。

### 9.7 环境快照

`collect_runtime_snapshot()` 记录 Python、PyTorch、NumPy、SciPy、sklearn、Pillow、OpenCV、h5py、CUDA、GPU 名称等版本。它和 Java 侧 `runtime` 快照一起，构成"这一轮到底在什么环境跑"的证据。

---

## 10. 安全边界

| 边界 | 措施 | 防什么 |
| --- | --- | --- |
| 工作目录 | `startsWith(workspace)` | 路径穿越写文件 |
| 请求来源 | 只读 Java 写的 `request.json` | Python 被伪造请求 |
| 结果信任 | 校验 `run_id`/`attempt`/`stage`/`status` | 旧轮结果、伪造结果 |
| 租约令牌 | `@JsonIgnore`，不下发 | 算法进程误释放 GPU |
| 命令执行 | `ProcessBuilder` 列表参数，不拼 shell | 命令注入 |
| 输出大小 | 日志截断、manifest 记录 | 磁盘被单次任务打满 |
| 并发 | 平台租约 + 适配器锁 | 两个训练同时占卡 |

---

## 11. 论文可写（可直接改写的段落）

**段一：协议设计**

> Java 与 Python 之间不采用 HTTP 或 RPC，而是以本轮工作目录为边界，通过 `request.json`、`progress.json` 与 `result.json` 三个文件交接。Java 在启动前写入完整请求并记录进程预标记，Python 读取请求后执行算法、以临时文件 + `os.replace` 原子更新进度、在结束时写结果，Java 在进程退出后校验结果身份并条件回写数据库。该设计使训练进程无需暴露端口，执行结束后仍保留完整输入、输出与日志，便于审计与复现。

**段二：进程可追踪性**

> 为防止共享 GPU 上的幽灵进程，系统在执行前写入 `process.json` 预标记，启动后补充 PID、命令行与启动时间；Python 适配器在创建训练子进程后写入 `python-children.json`。恢复时只有 PID 与启动时间同时匹配，才允许终止进程树；记录缺失或身份不可验证时，系统不杀进程，而是将 GPU 槽位置为隔离。该策略以可用性换取设备安全，避免误杀无关进程或让两个训练同时占用显存。

**段三：算法适配**

> VaB 原始脚本以实验网格形式遍历多个数据集、触发器与中毒比例，无法直接对应平台的一次任务。适配器在语法树层面将网格循环收敛为单元素列表，注入逐轮进度上报与选中索引保存逻辑，并在执行前校验参数键集合与 CUDA 环境。改写后的脚本先经 `compile` 校验再落盘执行，既保持原算法语义，又使一次任务只产生一组可归属的实验结果。

---

## 12. 自测

1. **为什么 `request.json` 里没有 `gpuLeaseToken`？**
   租约只能由 Java 释放。把令牌下发给 Python 会让算法进程有能力释放设备锁，破坏"进程退出后才能释放"的不变量。

2. **Python 返回退出码 1，但 `result.json` 是合法 failed，Java 会怎么处理？**
   按业务失败处理，保留 `error_code` 与 `failure_reason`，不按进程崩溃覆盖。

3. **`process.json` 缺失时，恢复为什么不能直接判定"进程没启动"？**
   文件可能被删除、也可能是旧版本没写。缺失不能证明"没启动"，只能按 `UNKNOWN` 处理：不杀进程、隔离槽位。

4. **AST 改写和字符串替换的本质区别？**
   AST 在语法结构上定位节点，不受缩进、注释、同名变量影响；字符串替换是文本级操作，容易改错位置，且无法在生成前做编译校验。

5. **平台已经有 GPU 租约，为什么适配器还要一把文件锁？**
   租约是调度层互斥，可能因进程异常退出提前释放；文件锁是执行层互斥，覆盖 VaB 共享 GPU/输出目录的场景。两层锁的共同目标是"同一时刻只有一个训练在写同一块 GPU"。
