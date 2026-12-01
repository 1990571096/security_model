# 04 任务生命周期与状态机

**本篇解决**：论文 4.4 节"任务生命周期设计"怎么写，以及答辩时被问"任务为什么会卡在 running"怎么能答到点上。

一句话概括：**任务状态不是"跑完改一下"，而是一组带前置条件的数据库更新；每个状态都必须有证据支撑。**

---

## 1. 三个身份：taskId、runId、attempt

这是理解全篇的前提。很多"状态错乱"的讨论，本质是把三个身份混成了一个。

| 身份 | 生成时机 | 生命周期 | 作用 |
| --- | --- | --- | --- |
| `taskId` | 创建任务时自增 | 从创建到删除 | 用户操作、权限、报告、导出的主键 |
| `runId` | 每次启动/重试生成 UUID | 一次运行 | 区分同一任务的不同轮次 |
| `attempt` | 每次启动/重试递增 | 一次运行 | 与 `runId` 一起定位 attempt 目录、快照、结果 |

### 1.1 一个具体例子

```text
taskId=42
├── attempt=1, runId=r1  → failed
├── attempt=2, runId=r2  → canceled
└── attempt=3, runId=r3  → success
```

- 用户看到的是"任务 42"，它只有一个状态（当前是 `success`）。
- 数据库只保存 `current_run_id=r3, current_attempt=3`，历史轮次在 `execution_snapshot.attempts[]` 与 `terminalAttempts` 里。
- 文件目录是 `pre_defense-42/attempt-1/`、`attempt-2/`、`attempt-3/`，互不覆盖。
- 旧轮 `r1` 的 Python 进程即使晚写 `result.json`，写库条件 `current_run_id='r1'` 不匹配，影响 0 行。

### 1.2 为什么 `attempt` 不能省

`runId` 已经能区分轮次，为什么还要 `attempt`？

- 目录命名需要可读的序号：`attempt-3` 比 UUID 更适合排障。
- 快照是数组，`attempt` 是数组下标式的稳定标识。
- 恢复时需要"按任务 + 第几次"定位进程证据：`reapIfOrphaned(taskId, attempt)`。

---

## 2. 状态机

### 2.1 全图

```mermaid
stateDiagram-v2
    [*] --> pending: 创建
    pending --> pending: 编辑（仅字段）
    pending --> running: 启动（领取成功）
    pending --> [*]: 删除
    running --> success: 结果 status=success
    running --> failed: 结果 status=failed / 超时 / 异常
    running --> canceled: 用户取消
    failed --> running: 重试（新 runId/attempt）
    success --> [*]: 删除（保留记录可选）
    canceled --> [*]: 删除
```

### 2.2 合法转换表

| 当前状态 | 动作 | 目标状态 | 触发者 | 关键守卫 |
| --- | --- | --- | --- | --- |
| — | 创建 | `pending` | 用户 | 名称唯一、参数校验、资源可用 |
| `pending` | 编辑 | `pending` | 用户 | 行锁 + `status='pending'` |
| `pending` | 启动 | `running` | 用户 | 行锁 + `status='pending'` + 配额 + 租约 + 恢复门 |
| `running` | 成功回写 | `success` | 执行器 | `runId` + `attempt` + `status='running'` |
| `running` | 失败回写 | `failed` | 执行器/恢复 | 同上 |
| `running` | 取消 | `canceled` | 用户 | `runId` + `status='running'` |
| `failed` | 重试 | `running` | 用户 | `resetForRetry` + 新轮次 |
| `pending`/`failed`/`success`/`canceled` | 删除 | 删除 | 用户 | 非 `running` + 所有权 |

**没有合法路径**：

- `pending → success`（没跑就成功）
- `success → running`（成功后重新跑，只能新建任务或重试失败任务）
- `canceled → running`（取消后不能复活，只能新建）
- `running → pending`（回退）

### 2.3 状态不是"事实"，状态 + 证据才是

论文里可以写一句很重要的话：

> `running` 只表示启动命令已经领取，不保证 Python 进程已经创建。

判断"后台是否真的接手"，要看三样证据：

| 证据 | 位置 | 说明 |
| --- | --- | --- |
| 派发意图 | `sys_task_dispatch_intent` | `pending`=未提交，`submitting`=提交中，`accepted`=执行器已接单 |
| attempt 目录 | `workspace/pre_defense-{taskId}/attempt-{n}/` | 有 `request.json` 说明已进入执行准备 |
| 进程记录 | `process.json`、`python-children.json` | 有 PID 与启动时间，才能证明进程存在 |

这套"状态 + 证据"的设计，是后续恢复协调器能安全决策的基础。

---

## 3. 创建：只固化，不启动

### 3.1 创建做了什么

```java
@Transactional(rollbackFor = Exception.class)
public PreDefenseTask create(PreDefenseTaskCommand command, String expectedFingerprint) {
    TaskExecutionPlan plan = requireApprovedPlan(command, expectedFingerprint);   // 1. 解析资源 + 校验参数
    if (taskMapper.selectCount(...taskName eq...) > 0) {                          // 2. 名称唯一
        throw new TaskCommandException("任务名称已存在");
    }
    PreDefenseTask task = new PreDefenseTask();
    command.setCustomParams(plan.finalParameters().toString());                  // 3. 固化"生效参数"，不是原始覆盖片段
    applyCommand(task, command);                                                 // 4. 填资源 ID 与参数
    task.setStatus("pending");                                                   // 5. 初始状态
    task.setProgress(0);
    var identity = currentUserService.requireStableIdentity();                   // 6. 稳定身份
    task.setCreateBy(identity.username());
    task.setOwnerUserId(identity.userId());                                      // 7. 所有权
    task.setDataOrigin("user");
    taskMapper.insert(task);                                                     // 8. 落库
    operationAuditService.recordTask(... "CREATE" ...);                           // 9. 审计
    return task;
}
```

### 3.2 三个容易忽略的细节

**（1）`custom_params` 存的是"生效参数"，不是用户原始输入。**

例如用户只填了 `{"poisoned_portion":0.2}`，`plan.finalParameters()` 会把算法默认配置、模板配置、用户覆盖合并后的完整 JSON 存进去。这样后续管理员改算法默认值，不会改变这条任务的语义。

**（2）创建不生成 `runId`。**

`current_run_id` 为 NULL。只有启动才领取轮次。这让"创建"成为一个纯粹的数据操作，不需要 GPU、不需要执行器、不需要恢复门。

**（3）创建会审计，但不启动。**

审计记录 `CREATE`，`before_status=null`，`after_status=pending`。这让"谁在什么时候建了这条任务"可追溯。

### 3.3 创建阶段的失败

| 失败 | 错误 | 任务是否留下 |
| --- | --- | --- |
| 资源不存在/未验证 | `DATASET_NOT_AVAILABLE` 等 | 否（事务回滚） |
| 参数越界 | 参数校验异常 | 否 |
| 名称重复 | `任务名称已存在` | 否 |
| 助手确认指纹过期 | `ASSISTANT_CONFIRMATION_STALE` | 否 |

---

## 4. 启动：一个事务里的六个动作

启动是整个系统最关键的写路径。它必须在**一个事务**里完成六件事，任何一步失败都整体回滚。

### 4.1 顺序

```text
1. 行锁 + 所有权          select ... for update
2. 状态检查               status 必须为 pending
3. 调度门 + 角色检查      readiness / rabbit 写入权限
4. 执行器配置检查         Python 脚本与工作区可用
5. 计算 attempt           从快照数组长度 +1
6. 领取租约               sys_gpu_lease 条件更新
7. 构建请求               只使用已批准的 plan，不重新读资源
8. 配额检查               单用户并发/运行数
9. 生成快照               execution_snapshot 追加本轮
10. 条件领取任务          claimForExecution（status='pending'）
11. 写派发意图            sys_task_dispatch_intent
12. （rabbit）写 Outbox   sys_dispatch_outbox
13. 事务提交
14. afterCommit 派发      db 模式提交线程池；rabbit 由 Relay 发布
```

### 4.2 逐行读 `launchTask`

```java
private void launchTask(PreDefenseTask task, TaskExecutionPlan approvedPlan) {
    if (!readinessGate.isReady()) {                       // ① 恢复未完成，拒绝新执行
        throw new TaskCommandException("SCHEDULING_NOT_READY: ...");
    }
    if (rabbitMode && !writesOutbox()) {                  // ② Worker 角色不能提交派发事务
        throw new TaskCommandException("DISPATCH_ROLE_FORBIDDEN: ...");
    }
    boolean rabbitApi = dispatchRuntimePolicy.writesOutbox();
    requireLocalExecutionConfigured();                    // ③ db 模式检查 Python 脚本是否配置
    int attempt = nextAttempt(task.getExecutionSnapshot()); // ④ 从快照数组长度推下一次序号
    String runId = UUID.randomUUID().toString();          // ⑤ 新轮次身份
    GpuLease lease = rabbitApi ? null
            : gpuLeaseService.acquire(taskId, runId, attempt); // ⑥ db 模式先占卡
    try {
        request = buildExecutionRequest(task, runId, attempt, lease, approvedPlan); // ⑦ 只用已批准的计划
        ObjectNode quota = quotaPolicy.validateAndBuildSnapshot(task);              // ⑧ 配额快照
        String snapshot = appendExecutionSnapshot(task, request, startTime, quota, lease); // ⑨ 追加快照
        int claimed = taskMapper.claimForExecution(taskId, runId, attempt, startTime, snapshot); // ⑩ 条件领取
        if (claimed != 1) throw new TaskCommandException("任务状态已变化，请刷新后重试");
        TaskDispatchIntent intent = dispatchIntentService.createPending(request, runtimeHash, startTime); // ⑪ 意图
        if (rabbitApi) taskOutboxService.createPending(request, intent, startTime, ownerUserId);          // ⑫ Outbox
    } catch (RuntimeException exception) {
        if (lease != null) gpuLeaseService.forgetLocal(lease.getLeaseToken()); // ⑬ 清理内存心跳
        throw exception;                                   // ⑭ 事务回滚，租约行也回滚
    }
    if (rabbitApi) return;                                 // ⑮ rabbit：不启动 Python
    afterCommitTaskDispatcher.dispatch(() -> dispatchCoordinator.dispatchAfterCommit(request), null); // ⑯ 提交后派发
}
```

**为什么租约在领取任务之前？**

因为领取任务后马上要派发，派发前必须确保卡是自己的。如果先领取任务再抢租约，抢不到就要回滚任务状态，逻辑更复杂。当前顺序下，租约获取失败会直接抛异常，任务仍是 `pending`，用户可以稍后重试。

**为什么 `claimForExecution` 和租约在同一个事务？**

如果租约提交了、任务领取失败，事务回滚会一起撤销租约行；如果任务领取成功、租约失败，事务同样回滚。两者要么都成功，要么都不成功。

**为什么 `afterCommit` 而不是直接 `dispatch`？**

避免"事务回滚但 Python 已启动"的幽灵任务。代价是提交与派发之间的空窗，由 `sys_task_dispatch_intent` 的 `pending` 状态兜底。

### 4.3 启动失败的分类

| 错误码 | 触发条件 | 任务状态 | 处理 |
| --- | --- | --- | --- |
| `SCHEDULING_NOT_READY` | 启动恢复未完成 | `pending` | 等恢复完成后重试 |
| `EXECUTOR_NOT_CONFIGURED` | Python 脚本未配置 | `pending` | 修配置后重试 |
| `GPU_BUSY`（租约服务） | 槽位被占或隔离 | `pending` | 等当前任务结束 |
| `TASK_QUOTA_EXCEEDED` | 单用户并发/运行数超限 | `pending` | 等自己的任务结束 |
| `任务状态已变化` | 条件更新 0 行 | 原状态 | 刷新后重试 |
| `DISPATCH_OUTBOX_UNAVAILABLE` | rabbit 模式缺持久层 | `pending` | 修配置 |

---

## 5. 执行中的进度

### 5.1 进度写入条件

```sql
UPDATE sys_pre_defense
SET progress = #{progress}, update_time = NOW()
WHERE task_id = #{taskId}
  AND current_run_id = #{runId}
  AND status = 'running'
```

三个条件缺一不可：

- `task_id`：定位任务；
- `current_run_id`：确保是当前轮，旧轮不能改进度；
- `status='running'`：终态后不能再改进度。

### 5.2 进度来源

| 来源 | 写入者 | 典型百分比 |
| --- | --- | --- |
| 执行器启动 | Java `updateProgress(10)` | 10 |
| Python `progress.json` | Java 轮询读取后写 | 15–85（训练阶段） |
| 结果解析中 | Java `updateProgress(90)` | 90 |
| 终态 | `finishWithResultForAttempt` | 100 或 0 |

### 5.3 一个诚实的边界

数据库层没有强制"进度只能递增"，`updateRunningProgress` 是直接赋值。执行器和 Python 适配器按阶段递增写入，`updateProgressFromSnapshot` 把值限制在 0–99，但没有做"小于当前值则忽略"的判断。

论文里不要写"进度严格单调"。正确写法是"进度按阶段推进，写入时校验轮次与状态，避免旧轮覆盖；进度值本身是展示性指标，不作为状态判断依据"。

---

## 6. 完成：结果校验与条件回写

### 6.1 `validateResult` 校验什么

```java
requireText(result, "executor");      // 执行器标识
requireText(result, "stage");         // 必须是 pre_defense
requireText(result, "message");
requireText(result, "started_at");
requireText(result, "finished_at");
if (!"pre_defense".equals(stage)) throw RESULT_PROTOCOL_ERROR;
if (!request.runId.equals(result.run_id)
        || request.attempt != result.attempt) throw RESULT_PROTOCOL_ERROR; // 身份必须匹配
if (status != success && status != failed) throw RESULT_PROTOCOL_ERROR;
if (!artifacts.isObject()) throw RESULT_PROTOCOL_ERROR;
if (status == failed && (error_code 空 || failure_reason 空)) throw RESULT_PROTOCOL_ERROR;
```

这一步是"跨语言信任边界"：Python 写的文件不可信，必须校验身份、阶段、状态和必填字段。校验失败按 `failed` 收敛，不会把非法结果写进报告。

### 6.2 回写 SQL

```sql
UPDATE sys_pre_defense
SET cleaning_result = #{result}, status = #{status}, progress = #{progress},
    end_time = #{endTime}, update_time = NOW()
WHERE task_id = #{taskId}
  AND current_run_id = #{runId}
  AND current_attempt = #{attempt}
  AND status = 'running'
```

四个条件一起构成"轮次围栏"：

- 旧轮的 `runId` 不匹配 → 0 行；
- 旧轮的 `attempt` 不匹配 → 0 行；
- 任务已被取消 → `status='running'` 不匹配 → 0 行；
- 任务已成功 → 同样 0 行。

**影响 0 行不是错误**，它表示"结果来晚了，当前状态已经不属于你"。执行器不应该重试写库，也不应该把任务改成失败。

### 6.3 成功与失败的语义

| 结果 | 状态 | 进度 | 报告 |
| --- | --- | --- | --- |
| `status=success` | `success` | 100 | 指标、产物、环境 |
| `status=failed` | `failed` | 0 | 错误码、失败原因 |
| 超时 | `failed` | 0 | `TASK_TIMEOUT` |
| 结果缺失 | `failed` | 0 | `RESULT_MISSING` |
| 协议错误 | `failed` | 0 | `RESULT_PROTOCOL_ERROR` |
| 取消 | `canceled` | 保持 | 取消结果 JSON |

---

## 7. 取消：先收敛，再杀进程

### 7.1 顺序

```text
1. 行锁 + 所有权
2. 状态必须 running，且有 current_run_id
3. cancelForRun 条件更新 → canceled
4. abandon 派发意图（TASK_CANCELED）
5. db 模式异步通知执行器终止进程树
6. rabbit 模式由 Worker 的独立 DB 监控发现 canceled 后终止
7. 执行器 finally：确认进程树退出 → 释放租约
```

### 7.2 为什么不能先杀进程

如果先杀进程、再改状态，会出现：

- 进程死了，但状态还是 `running`，用户看到"运行中"却永远不动；
- 杀进程失败，状态已经 `canceled`，但 GPU 还被占着。

先改状态的好处是：**状态是唯一事实**，所有后续动作都以它为准。即使杀进程失败，恢复协调器也能根据 `canceled` 状态和进程证据做收尾。

### 7.3 租约什么时候释放

不是取消请求返回时，而是**执行器确认进程树退出后**。如果进程树没退出：

- `gpuLeaseService.markBlocked(...)` 把槽位置为隔离；
- 新任务无法获取租约；
- 管理员需要人工确认进程后再解除隔离。

这是"宁可用不了，也不能两个训练同时跑"的取舍。

---

## 8. 重试：新轮次，不重置历史

### 8.1 两步

```java
if (!"failed".equals(task.getStatus())) throw ...;       // 只有失败能重试
if (taskMapper.resetForRetry(taskId) != 1) throw ...;    // failed → pending，清空当前轮字段
launchTask(task, plan);                                   // 重新领取：新 runId + attempt+1
```

`resetForRetry` 清空的是"当前轮"字段：

```sql
UPDATE sys_pre_defense
SET status='pending', progress=0, start_time=NULL, end_time=NULL,
    output_dataset_id=NULL, cleaning_result=NULL,
    current_run_id=NULL, current_attempt=NULL
WHERE task_id=? AND status='failed'
```

它**不清空** `execution_snapshot.attempts`。所以 `nextAttempt` 能从数组长度推出下一次是 `attempt+1`，历史轮次仍然保留。

### 8.2 重试不是"恢复"

| 维度 | 重试 | 恢复 |
| --- | --- | --- |
| 触发 | 用户主动 | 服务重启/扫描 |
| 前提 | 任务 `failed` | 任务 `running` 且状态不确定 |
| 结果 | 新 `runId/attempt` | 收敛到 `failed` 或补派发 |
| 旧进程 | 已结束（否则不能重试） | 可能还活着，需要进程证据 |

论文里要区分这两个概念，不能写成"系统支持失败自动重试"。当前实现是**用户手动重试**，自动恢复只做状态收敛与补派发。

---

## 9. 旧轮晚到：三个 0 行案例

这是答辩最容易被问的场景。用 `42/r1/1` 和 `42/r2/2` 推演：

| 场景 | SQL 条件 | 结果 |
| --- | --- | --- |
| r1 成功后，r2 结果晚到 | `current_run_id='r1'` vs 实际 `r2` | 0 行，拒绝 |
| r1 结果晚到，任务已 `canceled` | `status='running'` vs 实际 `canceled` | 0 行，拒绝 |
| r1 结果晚到，r2 已 `success` | `status='running'` vs 实际 `success` | 0 行，拒绝 |
| r1 结果晚到，r2 正在跑 | `current_run_id='r1'` vs `r2` | 0 行，拒绝 |

**为什么 0 行不报错？**
因为这是预期的并发结果，不是系统故障。执行器只记录日志，不改变任务状态。

---

## 10. 状态与证据对照表

| 你看到的状态 | 可能的事实 | 下一步查什么 |
| --- | --- | --- |
| `pending` | 没启动过，或启动失败回滚 | 启动错误响应、配额、租约 |
| `running` + 意图 `pending` | 已领取，未派发 | 恢复门、线程池、afterCommit |
| `running` + 意图 `submitting` | 已提交，执行器可能没接单 | `process.json`、Worker 日志 |
| `running` + 意图 `accepted` | 执行器已接单 | 进程是否存活、进度心跳 |
| `running` + 租约 `blocked` | 进程树未确认退出 | 人工确认 PID 后解除隔离 |
| `failed` + `TASK_TIMEOUT` | 超过执行超时 | 日志尾部、GPU 状态 |
| `failed` + `DISPATCH_UNCERTAIN` | 恢复时无法确认是否执行 | 进程证据、旧 JVM 日志 |
| `canceled` + 租约仍占用 | 进程未退出或未释放 | `blocked_reason`、进程树 |

---

## 11. 论文可写（可直接改写的段落）

**段一：三身份模型**

> 系统将一次实验抽象为任务、运行与尝试三层身份。任务标识 `taskId` 贯穿用户操作与权限；运行标识 `runId` 在每次启动时生成，用于区分同一任务的不同执行轮次；尝试序号 `attempt` 与 `runId` 共同定位本轮工作目录、执行快照与结果文件。三层身份使旧轮结果无法覆盖新轮状态，也使恢复过程能够精确定位到具体尝试。

**段二：条件更新状态机**

> 任务状态的每次推进都通过带前置条件的 UPDATE 语句完成，条件同时包含任务标识、当前轮次、尝试序号与前置状态。数据库行锁保证单条更新的原子性，影响行数为零即表示状态已被其他请求改变。该设计将并发控制下沉到存储层，避免了应用层分布式锁的复杂性，并使"旧轮结果晚到"这一常见并发问题转化为一次可预期的零行更新。

**段三：状态与证据分离**

> 系统区分"任务状态"与"执行证据"。`running` 仅表示启动命令已成功领取，不保证算法进程已经创建；判断后台是否真正接手，需要结合派发意图、本轮工作目录与进程记录三组证据。该分离使系统在服务重启、消息重复投递或进程异常退出时，能够基于持久化证据而非单一状态字段做出恢复决策。

---

## 12. 自测

1. **为什么 `claimForExecution` 的 WHERE 只有 `status='pending'`，没有 `current_run_id` 条件？**
   因为 `pending` 状态下 `current_run_id` 必为 NULL（创建不写、重试会清空）。加上 `current_run_id IS NULL` 更严谨，但当前实现的 `status='pending'` 已经足够；真正防止重复领取的是行锁 + 事务。

2. **`resetForRetry` 为什么先执行，再 `launchTask`？**
   因为 `launchTask` 里的 `claimForExecution` 要求 `status='pending'`。重试必须先把 `failed` 改成 `pending`，否则条件更新 0 行。两步在同一个事务里，失败一起回滚。

3. **取消后旧进程写回结果，会发生什么？**
   `finishWithResultForAttempt` 的 `status='running'` 条件不匹配，影响 0 行；结果被丢弃，任务保持 `canceled`。

4. **任务 `success` 后还能重试吗？**
   不能。`retry` 只接受 `failed`。要重新跑只能新建任务；这是有意的，避免"成功结果被覆盖"。

5. **如果启动事务提交了，但 `afterCommit` 派发时 JVM 崩了，任务会怎样？**
   任务停在 `running`，意图为 `pending`。下次启动时恢复协调器扫描到 `running` + `pending`，在 `db` 模式下重新获取租约并补派发；在 `rabbit` 模式下确保 Outbox 存在，由 Relay 发布。
