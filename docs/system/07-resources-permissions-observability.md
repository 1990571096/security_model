# 07 资源、权限与可观测性

**本篇解决**：论文 4.7 节"资源管理与权限设计"怎么写。资源部分讲"怎么证明一个数据集真的能用"，权限部分讲"为什么不能只看前端隐藏按钮"，可观测部分讲"出问题时看哪些数"。

---

## 1. 资源模型

系统有三类可登记资源，它们共同构成一次任务的输入：

| 资源 | 表 | 关键属性 | 谁维护 |
| --- | --- | --- | --- |
| 数据集 | `sys_dataset` | 类型、路径、样本数、类别数、验证状态 | 用户/管理员 |
| 算法 | `sys_algorithm` | 防御阶段、实现路径、默认配置、参数 schema | 管理员 |
| 超参数模板 | `sys_hyper` | 关联算法、参数配置、适用数据集 | 管理员 |

### 1.1 为什么资源要"登记"而不是"填路径"

如果任务创建时直接填一个文件路径：

- 没有统一的格式校验，错误要到训练时才暴露；
- 没有样本数/类别数，报告无法解释数据规模；
- 没有权限边界，用户可以填任意路径读取系统文件；
- 没有版本，资源变更后无法追溯。

登记把"路径"变成"有身份、有验证、有权限的对象"，任务只引用 ID。

### 1.2 资源生命周期

```text
登记（pending）
  → 验证（parsing → success / failed）
    → 可选用（success + enabled）
      → 任务引用
        → 资源被修改/禁用（已有任务仍用快照，不受影响）
```

**关键点**：任务启动后使用 `execution_snapshot` 里的资源副本，不再实时读资源表。资源后续变更不会改变已启动任务的语义。

---

## 2. 数据集验证

### 2.1 为什么验证是必须的

`sys_dataset.parse_status` 有四个值：`pending`、`parsing`、`success`、`failed`。只有 `success` 的数据集才会出现在可选列表。验证不是"点一下走形式"，而是实际读取文件结构：

- CIFAR：校验官方 MD5；
- GTSRB：校验 HDF5 签名 + 固定统计；
- Tiny ImageNet：校验目录结构。

### 2.2 三种数据集的验证规则

| 数据集 | 识别方式 | 校验内容 | 统计结果 |
| --- | --- | --- | --- |
| CIFAR-10 | 目录名 `cifar-10-batches-py` | 7 个官方文件的 MD5 | 50,000 训练 / 10,000 测试 / 10 类 / 3072 特征 |
| CIFAR-100 | 目录名 `cifar-100-python` | 3 个官方文件的 MD5 | 50,000 / 10,000 / 100 类 / 3072 |
| GTSRB | 文件 `gtsrb_dataset.h5` 或目录 `gtsrb/` | HDF5 魔数签名 | 39,209 / 12,630 / 43 类 / 3072 |
| Tiny ImageNet | 目录名 `tiny-imagenet-200` | `wnids.txt`、`train`、`val` 是否存在可读 | 100,000 / 10,000 / 200 类 / 12288 |

### 2.3 为什么 CIFAR 要校验 MD5

CIFAR 官方批次有固定校验和。只检查"文件存在"不够：

- 下载中断会产生截断文件；
- 不同版本/重新打包的文件可能字段顺序不同；
- 训练时才发现格式错误，代价是占卡后失败。

MD5 校验在验证阶段就拒绝损坏文件，错误信息明确。

### 2.4 为什么 GTSRB 只校验签名

GTSRB 以单个 HDF5 文件分发，VaB 的上游 loader 按相对路径查找，不使用通用 `--data_path`。系统能确认"这是一个 HDF5 文件"，但不在 Java 侧解析 HDF5 内部结构（避免引入 HDF5 依赖）。样本数是按官方数据集固定值写入，不是实测。

**论文里要写清楚**：GTSRB 的统计是"官方数据集已知规模"，不是"逐样本解析结果"；这与 CIFAR 的 MD5 实测不同。

### 2.5 为什么 Tiny ImageNet 只登记不执行

Tiny ImageNet 的目录结构可识别，但当前 VaB LDD 适配器不消费该数据集。系统允许登记和验证，是为了：

- 资源目录完整；
- 未来扩展有入口；
- 用户能看到"格式正确但运行时暂不支持"的明确状态。

参数预览会返回 `DATASET_RUNTIME_UNSUPPORTED`，而不是让任务创建成功后在 Python 侧失败。

### 2.6 数据集路径边界

- 数据集路径必须是绝对路径，且在允许的运行时根目录内；
- CIFAR 目录名必须匹配，防止把 `dataset` 根目录误判为某个具体数据集；
- GTSRB 的 `dataset` 根目录不被识别为 GTSRB，因为它可能同时包含多个数据集；
- 路径校验与 `ExecutionFingerprintService` 的 `realPath` 结合，避免符号链接绕过。

---

## 3. 算法与参数

### 3.1 算法可执行性

任务创建/启动时检查：

| 条件 | 说明 |
| --- | --- |
| `enabled=1` | 算法启用 |
| `defense_stage='pre'` | 当前只执行训练前 |
| `implementation_path='vab://pre-defense/ldd'` | 在允许列表内 |

不满足时返回明确错误，不会"创建一个永远跑不起来的任务"。

### 3.2 参数三层合并

```text
算法 default_config
  → 超参数模板 parameter_config
    → 用户 custom_params
      = 最终生效参数（finalParameters）
```

创建时把 `finalParameters` 写入 `custom_params`，并放进快照。这样：

- 管理员改算法默认值，不影响已创建任务；
- 模板被禁用，已创建任务仍可按快照执行；
- 报告能还原"这一轮到底用了什么参数"。

### 3.3 参数校验

`LddConfigurationPolicy` 负责：

- 必填项：`dataset`、`trigger_type`、`poisoned_portion`；
- 类型：int/float/boolean/select；
- 范围：min/max；
- 枚举：options；
- 未知键：拒绝，不静默忽略。

**为什么要拒绝未知键？**
用户以为设置了 `momentum`，实际算法不认，训练结果与预期不符。拒绝比忽略更安全。

---

## 4. 多用户所有权

### 4.1 授权唯一依据

```text
owner_user_id → sys_user.user_id
```

不是 `create_by`。原因：

- `create_by` 是字符串，可重名、可伪造；
- `owner_user_id` 是外键，可索引、可校验；
- 历史数据回填时，`create_by` 只作为线索，最终要人工确认。

### 4.2 三种数据来源

| `data_origin` | 含义 | 可读 | 可写 |
| --- | --- | --- | --- |
| `user` | 平台创建 | owner | owner |
| `legacy` | 历史真实任务 | owner（回填后） | owner |
| `demo` | 演示数据，从未被平台执行 | 仅管理员（跨用户开关） | 任何人不可写 |

**为什么 demo 不可写？**
demo 行的 `owner_user_id` 是迁移时为了可追溯填的，不代表真实归属。如果允许写，用户可能启动一条从未被平台执行过的假任务，产生不可信结果。

### 4.3 `TaskAccessGuard` 逐行

```java
public PreDefenseTask requireOwnedForUpdate(Long taskId) {
    PreDefenseTask task = taskMapper.selectByIdForUpdate(taskId);  // 行锁
    if (task == null) throw new TaskCommandException("任务不存在");
    requireOwner(task);                                            // 所有权
    return task;
}

public void requireOwner(PreDefenseTask task) {
    if (DEMO_ORIGIN.equals(task.getDataOrigin())) throw denied();  // demo 永不可写
    AuthenticatedUser identity = currentUserService.identity();
    if (!identity.hasStableIdentity()) throw denied();             // 必须有稳定 userId
    if (task.getOwnerUserId() == null) throw denied();             // 无主不可写
    if (!task.getOwnerUserId().equals(identity.userId())) throw denied(); // 只能写自己的
}

public boolean canRead(PreDefenseTask task) {
    if (identity.admin() && adminCrossUserRead) return true;       // 管理员跨用户读（开关）
    if (demo || !identity.hasStableIdentity()) return false;       // demo 普通用户不可读
    return identity.userId().equals(task.getOwnerUserId());        // 只能读自己的
}
```

### 4.4 为什么错误信息是"无权访问该任务"

```java
private AccessDeniedException denied() {
    return new AccessDeniedException("无权访问该任务");
}
```

如果返回"任务不存在"或"这是别人的任务"，攻击者可以通过错误差异探测任务是否存在。统一错误信息避免信息泄露。

### 4.5 查询层也要过滤

权限不能只靠 `TaskAccessGuard` 的单条校验。列表查询必须在 SQL 层加 owner 条件：

```sql
WHERE owner_user_id = #{currentUserId}
```

否则会出现"详情打不开，但列表能看到标题"的漏洞。当前实现通过 `TaskQueryService` 统一拼接 owner 条件；管理员跨用户读时走单独分支。

### 4.6 管理员跨用户读

配置项：`security-model.ownership.admin-cross-user-read`，默认 `false`。

- 关闭：管理员也只能读自己的任务；
- 打开：管理员可读所有用户任务，但仍不能写别人的任务。

**为什么默认关闭？**
最小权限原则。跨用户读是运维需要，不是默认能力；打开时要能审计。

---

## 5. 审计

### 5.1 审计表

`security_operation_audit`：

| 字段 | 含义 |
| --- | --- |
| `resource_type` / `resource_id` | 资源类型与 ID |
| `action` | `CREATE`、`UPDATE`、`DELETE`、`START`、`RETRY`、`CANCEL` 等 |
| `operator` | 操作人 |
| `before_status` / `after_status` | 状态变化 |
| `request_snapshot` | 请求参数快照（JSON） |
| `result_message` | 结果说明 |
| `created_time` | 时间 |

### 5.2 记录时机

| 动作 | 记录点 | 说明 |
| --- | --- | --- |
| 创建 | `insert` 之后 | 记录生成的 taskId |
| 编辑 | 条件更新成功之后 | 记录 before/after 状态 |
| 删除 | 删除成功之后 | `after_status=deleted` |
| 启动 | `launchTask` 成功之后 | `pending → running` |
| 重试 | `launchTask` 成功之后 | `failed → running` |
| 取消 | 条件更新成功之后 | `running → canceled` |
| 助手写操作 | 确认消费后 | 记录工具与目标 |

**为什么审计在事务内？**
业务成功但审计失败，会导致"操作发生了但没有记录"。审计与业务同事务，保证要么都成功，要么都回滚。

### 5.3 审计不是日志

| 维度 | 审计 | 日志 |
| --- | --- | --- |
| 目的 | 追责与合规 | 排障 |
| 内容 | 谁对什么做了什么 | 异常、耗时、上下文 |
| 保留 | 长期 | 按文件大小/天数 |
| 查询 | SQL 可按资源检索 | 文本搜索 |

论文里不要把两者混为一谈。

---

## 6. 可观测性

系统有两个管理端视图，职责不同。

### 6.1 运行总览（任务/执行器/GPU/缓存）

`ObservabilitySummaryService.summary()` 返回：

| 字段 | 含义 |
| --- | --- |
| `taskCounts` | 各状态任务数（排除 demo） |
| `staleRunningTasks` | `running` 且超过 600 秒未更新的任务数 |
| `executor` | 活跃线程、队列长度、池大小、完成数、是否接收任务 |
| `gpuSlot` | `idle`/`leased`/`blocked` + 隔离时间 |
| `cache` | 命中/未命中/降级/跳过 stale fill 计数 |
| `collectedAt` | 采集时间 |

**为什么排除 demo？**
演示数据不是真实执行，计入统计会污染"系统当前负载"的判断。

### 6.2 派发总览（Outbox/消费/租约/恢复门）

`DispatchOperationsService.summary()` 返回：

| 字段 | 含义 |
| --- | --- |
| `mode` / `role` | `db`/`rabbit`，`api`/`worker`/`all` |
| `outboxNew` / `outboxPublishing` / `outboxFailed` / `outboxPublished` / `outboxDead` | 各状态计数 |
| `outboxBacklog` / `oldestWaitSeconds` | 积压与最老等待 |
| `expiredConsumptionClaims` | 过期消费租约数 |
| `consumptionProcessing` / `consumptionRetry` / `consumptionTerminal` | 消费账本状态 |
| `workerLocalAccepted` | 本 JVM 持有但未清理的执行数 |
| `dispatchReady` | 调度门是否打开 |
| `workerConsumerStarted` / `workerRecovering` / `workerOwned` | Worker 生命周期 |
| `gpuSlot` | 含 taskId/runId/attempt/blockedReason/fencingToken |

### 6.3 指标口径

| 指标 | 口径 | 不能用来证明什么 |
| --- | --- | --- |
| `runningTasks` | `status='running'` 的行数 | 不能证明进程活着 |
| `staleRunningTasks` | `update_time` 超过 600 秒 | 不能证明任务卡死（可能只是没写进度） |
| `outboxBacklog` | `new/failed` 且 `next_at <= now` | 不能证明消息丢失 |
| `oldestWaitSeconds` | 最老未发布记录的等待时长 | 不能证明 Broker 故障 |
| `workerLocalAccepted` | 本 JVM 内存集合大小 | 不能跨 JVM |
| `gpuSlot.state=blocked` | 有 `blocked_at` | 不能证明进程一定活着（可能已退出但未探） |

**论文写法**：指标是"线索"，不是"结论"；每个指标要配合证据（进程记录、账本、日志）才能定性。

### 6.4 健康检查

`/actuator/health` 与 `/api/v1/system/version` 是匿名可访问的。

- 健康检查用于负载均衡/启停脚本判断进程是否起来；
- 版本号用于确认部署的是哪个构建；
- 业务健康不在 health 里做（避免把数据库慢查询当成进程死亡）。

---

## 7. 统计口径

系统有两类统计：

| 视图 | 数据源 | 用途 |
| --- | --- | --- |
| 工作台/任务中心 | `sys_pre_defense` 实时查询 | 我的任务、状态分布 |
| 数据统计页 | 任务 + 报告 + 导出 | 实验复盘、资源使用 |

**口径纪律**：

- 没有采集源的指标不填估算值（例如 GPU 利用率、样本保留率）；
- 任务成功率按"终态任务"计算，不含 `running`；
- 平均耗时只统计 `success`，失败任务的耗时不代表训练时长；
- demo 数据不计入统计。

---

## 8. 源码与文档锚点

| 内容 | 位置 |
| --- | --- |
| CIFAR 校验 | `domain/dataset/VabCifarDataset.java` |
| GTSRB 校验 | `domain/dataset/VabGtsrbDataset.java` |
| Tiny 校验 | `domain/dataset/VabTinyImageNetDataset.java` |
| 参数策略 | `application/task/LddConfigurationPolicy.java` |
| 权限 | `application/task/TaskAccessGuard.java` |
| 审计 | `application/audit/OperationAuditService.java`、`sql/security_model_operation_audit.sql` |
| 运行总览 | `application/observability/ObservabilitySummaryService.java` |
| 派发总览 | `application/task/DispatchOperationsService.java` |
| 归属迁移 | `sql/security_model_ownership.sql` |

---

## 9. 论文可写（可直接改写的段落）

**段一：资源验证**

> 系统将数据集、算法与超参数模板抽象为可登记资源。数据集在进入可选列表前必须完成格式验证：CIFAR 系列按官方 MD5 校验批次文件，GTSRB 校验 HDF5 签名并按官方规模写入统计，Tiny ImageNet 校验目录结构但不进入当前执行链路。验证结果写入样本数、特征数与类别数，未通过验证的资源不会被任务引用。该设计将数据错误从训练阶段前移到登记阶段，避免占用 GPU 后才发现输入不可用。

**段二：所有权**

> 系统以 `owner_user_id` 作为实验数据的唯一授权依据，而非可变的创建者字符串。写操作要求当前用户与任务所有者一致；读操作默认仅允许所有者，管理员跨用户读由独立开关控制。演示数据被标记为不可写，即使迁移时为可追溯填充了所有者字段，也不能转化为执行权限。权限校验同时作用于单条详情与列表查询，避免"详情拒绝、列表泄露"的边界漏洞。

**段三：可观测性**

> 系统提供运行总览与派发总览两个管理视图。前者聚合任务状态、执行器线程池、GPU 槽位与缓存命中；后者聚合发件箱状态、消费账本、过期租约、调度门与 Worker 生命周期。所有视图仅返回聚合计数与槽位状态，不返回任务载荷、命令行或路径。指标被定位为排障线索而非结论，需结合进程记录与账本证据定性。

---

## 10. 自测

1. **为什么数据集验证要校验 MD5，而不是只看文件存在？**
   文件存在可能是截断、损坏或错误版本；MD5 能确认内容与官方批次一致，避免训练阶段才失败。

2. **为什么 GTSRB 的样本数是固定值，不是解析结果？**
   Java 侧只校验 HDF5 签名，不解析内部结构；统计按官方数据集已知规模写入。论文里要说明这是"官方规模"而非"实测"。

3. **`create_by` 为什么不能作为授权依据？**
   它是字符串，可重名、可伪造、历史数据可能不准确；`owner_user_id` 是外键，稳定且可索引。

4. **管理员跨用户读默认关闭，打开后能写别人的任务吗？**
   不能。跨用户读只影响读；写仍然要求 owner，`requireOwner` 不看管理员标志。

5. **`runningTasks` 能证明有训练在跑吗？**
   不能。它只统计状态行；是否真有进程要看 `process.json`、`python-children.json` 和租约心跳。
