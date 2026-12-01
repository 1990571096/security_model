# 06 可靠性与派发设计

**本篇解决**：论文 4.6 节"系统可靠性设计"怎么写，以及答辩时"你怎么保证不重复执行 / 不两个训练同时跑 / 重启怎么办"这三连问怎么答。

先给结论：**系统不追求"恰好一次执行"，而是追求"重复请求可幂等、重复消息可收敛、进程不确认就不释放设备"。**

---

## 1. 失败模型：先列出会坏什么

可靠性设计不能从"加个锁"开始，要从失败面开始。这个系统的失败可以分成五层：

| 层 | 失败 | 后果 | 对策 |
| --- | --- | --- | --- |
| 用户层 | 重复点击、网络重试 | 创建两条任务 / 启动两次 | 请求幂等键 |
| 请求层 | 两个请求同时到达 | 同一任务被领取两次 | 行锁 + 条件更新 |
| 设备层 | 两个任务同时启动 | 两个训练抢同一块 GPU | 单槽租约 + 围栏 |
| 进程层 | Java 崩溃、Python 卡死、子进程孤儿 | 任务永远 running / GPU 被占 | 进程证据 + 恢复协调器 |
| 消息层 | MQ 重复投递、消费后 ACK 前崩溃 | 重复执行 / 消息丢失 | Outbox + 消费账本 + 至少一次 |

论文里可以把这张表放在可靠性一节的开头，先说明"不是所有失败都能消除，系统目标是让每种失败都有确定的收敛路径"。

---

## 2. 四层防线

```text
第 1 层：请求幂等      同一个 Idempotency-Key 只执行一次
第 2 层：任务互斥      同一 taskId 只能被一个事务领取
第 3 层：设备租约      同一 slot 只能被一个 attempt 持有
第 4 层：派发账本      消息可重放，但执行有身份围栏
```

四层不是重复，而是分别对应不同的失败源：

- 第 1 层挡"用户重复提交"；
- 第 2 层挡"并发请求"；
- 第 3 层挡"两个任务同时占卡"；
- 第 4 层挡"消息重复/丢失/重启"。

---

## 3. 第 1 层：请求幂等

### 3.1 作用域

唯一键：`(owner_user_id, operation, idempotency_key)`

- 按用户隔离：不同用户可以用相同键；
- 按操作隔离：创建/启动/取消的键互不干扰；
- 键长度 1–128，超长直接拒绝。

### 3.2 三种结果

| 情况 | 行为 |
| --- | --- |
| 同键 + 同请求摘要 + 已完成 | 返回缓存的 `response_code/response_body`，不执行业务 |
| 同键 + 不同请求摘要 | `IDEMPOTENCY_KEY_REUSED`，409 |
| 同键 + 正在处理 | `REQUEST_IN_PROGRESS`，409 |
| 同键 + 上次执行失败/回滚 | 记录被删除，允许重试 |
| 无键 | 直接执行，不记录 |

### 3.3 关键代码

```java
Long ownerUserId = currentUserService.requireStableIdentity().userId();
String requestHash = sha256(writeBody(request));

RequestIdempotencyRecord record = store.find(ownerUserId, operation, key);
if (record == null) {
    try {
        store.insertNew(ownerUserId, operation, key, requestHash, resourceId, now);
        claimed = true;                       // 我抢到了这个键
    } catch (DuplicateKeyException duplicate) {
        // 别人先插入了，继续读它的状态
    }
    record = store.find(ownerUserId, operation, key);
}
if (!requestHash.equals(record.getRequestHash())) {
    throw new IdempotencyConflictException("IDEMPOTENCY_KEY_REUSED", ...);
}
if (SUCCEEDED.equals(record.getStatus())) {
    return new IdempotencyResult(record.getResponseCode(), ...);   // 回放
}
```

### 3.4 回滚清理

`markSucceeded` 与业务写在同一事务里。如果业务事务在提交阶段失败，记录会停在 `processing` 24 小时，导致用户无法重试。为此注册了事务同步：

```java
TransactionSynchronizationManager.registerSynchronization(new TransactionSynchronization() {
    @Override public void afterCompletion(int status) {
        if (status == STATUS_ROLLED_BACK) {
            store.delete(recordId);     // 新事务删除，释放键
        }
    }
});
```

**为什么不在 catch 里删？**
因为异常可能在方法返回后、事务提交时才发生（如数据库连接断开）。`afterCompletion` 能看到最终结果。

### 3.5 幂等的边界

- 幂等只覆盖创建/启动/重试/取消等写操作，不覆盖查询。
- 幂等键由客户端生成，服务端只校验，不生成。
- 同一个键不能跨操作复用；跨操作会被 `operation` 区分。

---

## 4. 第 2 层：任务互斥

### 4.1 行锁

```sql
SELECT * FROM sys_pre_defense WHERE task_id = #{taskId} FOR UPDATE
```

`FOR UPDATE` 在事务内锁住任务行。同一任务的编辑、删除、启动、重试、取消都会先拿这把锁，从而串行化。

**为什么不用 `synchronized`？**
JVM 锁只在单进程内有效；`rabbit` 模式下 API 与 Worker 是两个 JVM，`synchronized` 管不到对方。数据库行锁是跨进程的。

### 4.2 条件更新

```sql
UPDATE sys_pre_defense
SET status='running', current_run_id=#{runId}, current_attempt=#{attempt}, ...
WHERE task_id=#{taskId} AND status='pending'
```

行锁解决"同时读"，条件更新解决"读到后状态被改"。两者叠加：

- 请求 A 拿到行锁，读到 `pending`；
- 请求 B 等待行锁；
- A 更新为 `running`，提交，释放锁；
- B 拿到锁，读到 `running`，状态检查失败，抛"只有等待中的任务才能启动"。

即使 B 没做状态检查，`claimForExecution` 的 `status='pending'` 也会让更新 0 行。

### 4.3 配额

`TaskExecutionQuotaPolicy` 在领取前检查：

| 配额 | 默认 | 作用 |
| --- | --- | --- |
| 系统运行任务总数 | 4 | 防止单机过载 |
| 单用户运行任务数 | 2 | 防止一个用户占满 |
| 最大执行超时 | 3600 秒 | 防止任务无限跑 |

配额检查是 `synchronized` 方法，但**不是权威**：它只是快速失败，真正防止超卖的是租约和条件更新。论文里不要写"配额保证不超限"，写"配额在领取前做快速拒绝，最终一致性由租约与状态条件保证"。

### 4.4 线程池

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `task-pool.core-size` | 2 | 常驻执行线程 |
| `task-pool.max-size` | 4 | 最大并发 |
| `task-pool.queue-capacity` | 20 | 等待队列 |
| 拒绝策略 | `AbortPolicy` | 队列满直接拒绝，不阻塞请求线程 |

**为什么用 AbortPolicy？**
训练任务不能被静默丢弃。队列满时抛异常，任务回到 `pending` 或失败，用户可以重试；如果用 `CallerRunsPolicy`，请求线程会被训练占住，HTTP 超时。

---

## 5. 第 3 层：GPU 租约与围栏

### 5.1 单行模型

`sys_gpu_lease` 只有一行：

```sql
slot_id = 'default-gpu-0'
lease_token = NULL / UUID
task_id, run_id, attempt
fencing_token = 0,1,2,...
expires_at
blocked_at, blocked_reason
```

### 5.2 获取：一条条件 UPDATE

```sql
UPDATE sys_gpu_lease
SET lease_token = #{token},
    task_id = #{taskId}, run_id = #{runId}, attempt = #{attempt},
    acquired_at = #{now}, heartbeat_at = #{now}, expires_at = #{expiresAt},
    released_at = NULL,
    fencing_token = fencing_token + 1
WHERE slot_id = #{slotId}
  AND lease_token IS NULL
  AND blocked_at IS NULL
```

逐行解释：

- `lease_token IS NULL`：只有空闲才能拿；
- `blocked_at IS NULL`：被隔离的槽位不能拿；
- `fencing_token = fencing_token + 1`：每次成功获取递增，生成新的围栏号；
- 返回 1 表示拿到，0 表示被别人占了。

**为什么不是先 select 再 update？**
两个请求可能同时 select 到 NULL，然后都 update。条件 UPDATE 把"判断 + 写入"合成一个原子操作，数据库保证只有一个成功。

### 5.3 过期不等于空闲

这是本系统最重要的可靠性判断之一：

> 租约过期只能证明"心跳停了"，不能证明"GPU 空闲"。

旧进程可能还活着，只是 Java 没心跳了。所以 `acquire` 失败时会检查：

```java
if (current.getExpiresAt().isBefore(now)) {
    scheduleQuarantine(current, now);     // 隔离，不是直接抢占
    throw new TaskCommandException("GPU_LEASE_EXPIRED: ... 槽位已隔离");
}
```

隔离后：

- 新任务拿不到租约；
- `GpuLeaseBlockedProbe` 每 60 秒重探进程；
- 只有 `reapIfOrphaned` 返回 `EXITED`/`REAPED`/`NOT_STARTED`，才 `releaseByRun` 解除隔离。

**论文写法**：这不是"租约到期自动回收"，而是"到期触发隔离，进程证据确认后才回收"。前者会导致两个训练重叠，后者以短暂不可用换取设备安全。

### 5.4 心跳与丢失

`GpuLeaseHeartbeat` 每 60 秒续期：

```sql
UPDATE sys_gpu_lease
SET heartbeat_at=#{now}, expires_at=#{expiresAt}
WHERE slot_id=#{slotId} AND lease_token=#{token}
  AND released_at IS NULL AND expires_at >= #{now}
```

续期失败（0 行）说明租约已不属于自己，处理是：

1. 先取消本地 Python（进程终止不能依赖数据库写成功）；
2. 再尝试把任务写成 `failed`，错误码 `GPU_LEASE_LOST`；
3. 如果数据库也写不了，保留进程证据，交给恢复。

**为什么先杀进程再写库？**
如果先写库失败，进程还在跑，GPU 继续被占；先杀进程至少保证设备安全。

### 5.5 围栏令牌

`fencing_token` 的作用是让"旧持有者"的写操作失效：

- 任务 A 拿到 `fencing=5`；
- A 的租约过期后，隔离探针确认 A 的进程已退出并释放租约，任务 B 才能拿到 `fencing=6`；
- A 的心跳 SQL 带 `lease_token=A`，释放 SQL 带 `runId=A`；两者都匹配不到 B 的行，更新 0 行；
- A 无法续期，也无法释放 B 的租约。

**注意**：当前实现的围栏主要用于租约行自身的续期/释放，不是所有业务写都带 `fencing_token`。论文里要准确表述："围栏令牌用于租约生命周期，防止旧持有者续期或释放新持有者的租约；任务结果的隔离由 `runId/attempt` 条件保证。"

### 5.6 令牌不下发

`DefenseTaskRequest.gpuLeaseToken` 标了 `@JsonIgnore`，Python 拿不到令牌，也就不能释放租约。租约只能由 Java 在执行器 `finally` 中释放。

---

## 6. 第 4 层：db 模式派发

### 6.1 链路

```text
launchTask 事务提交
  → afterCommit
    → dispatchAfterCommit
      → markSubmitting（pending → submitting）
        → markAccepted（内存标记）
          → executor.runPreDefense(request)（提交线程池）
            → executeAndWait
              → finishWithResultForAttempt
      → markSubmitted（submitting → submitted）
```

### 6.2 为什么要 `markSubmitting`

只有把 `pending → submitting` 抢到的线程，才有资格调用执行器。这防止：

- 恢复协调器同时补派发；
- 用户重试与 afterCommit 同时执行；
- 两个线程各启动一个 Python。

`markSubmitting` 是条件更新：

```sql
UPDATE sys_task_dispatch_intent
SET status='submitting', updated_at=...
WHERE task_id=? AND run_id=? AND attempt=? AND status='pending'
```

返回 0 行就放弃，不启动执行器。

### 6.3 执行器接受后写 `submitted`

`markSubmitted` 在 `executor.runPreDefense` 返回后调用。注意：`runPreDefense` 是 `@Async`，返回只代表"提交到线程池"，不代表"Python 已启动"。所以 `submitted` 的语义是"执行器已接受请求"，不是"执行完成"。

如果 `markSubmitted` 失败：

```java
catch (RuntimeException exception) {
    // 不把记账失败变成任务失败；恢复会处理仍为 submitting 的意图
    log.warn("执行器已接受任务但提交状态回写失败...");
}
```

### 6.4 提交失败

如果 `runPreDefense` 抛异常（线程池满、拒绝策略触发）：

- 清除 `accepted` 标记；
- 释放租约；
- 任务写 `failed`，错误码 `TASK_DISPATCH_FAILED` 或 `GPU_*`。

因为拒绝发生在执行器接受之前，没有进程启动，释放租约是安全的。

---

## 7. rabbit 模式：Outbox + Relay + Worker

### 7.1 为什么需要 Outbox

如果"写数据库"和"发消息"是两个独立操作：

- 先写库、后发消息：发消息失败，任务永远 `running`；
- 先发消息、后写库：消息到了，数据库没记录，Worker 找不到任务。

Outbox 把"要发什么"写进与业务同一个事务，Relay 再异步发布。这样"业务成功"和"消息待发"要么都成功，要么都失败。

### 7.2 写入

```java
taskOutboxService.createPending(request, intent, startTime, ownerUserId);
```

与任务领取、意图写入同一事务。事务回滚，Outbox 行也回滚。

### 7.3 Relay 发布

```java
List<DispatchOutbox> claimed = outboxService.claimBatch(now, relayOwner, batchSize, claimSeconds);
for (DispatchOutbox outbox : claimed) {
    if (!outboxService.renewClaim(outbox, now, claimSeconds)) continue;
    transport.publish(event, outbox.getPayloadJson());   // 事务外发布
    outboxService.markPublished(outbox, now);             // 条件写回
}
```

Claim SQL：

```sql
UPDATE sys_dispatch_outbox
SET status='publishing', publish_attempts=publish_attempts+1,
    claim_owner=?, claim_token=?, claim_until=?
WHERE outbox_id=? AND status IN ('new','failed') AND next_at <= NOW()
```

**为什么先 claim 再发布？**
多个 Relay 实例可能同时跑；claim 保证只有一个能发布同一行。发布在事务外，避免长事务占用数据库连接。

**发布成功但 `markPublished` 失败怎么办？**
行停在 `publishing`，`claim_until` 到期后被 `reclaimExpired` 置为 `failed`，下一轮重发。这会重复投递，但消费账本会按 `message_id` 去重。

### 7.4 退避与死信

| 失败次数 | 下次重试 |
| --- | --- |
| 1 | 5 秒后 |
| 2 | 30 秒后 |
| 3 | 120 秒后 |
| ≥ `max-publish-attempts`（默认 3） | `dead` |

`dead` 不等于自动失败：如果消息不可路由（`RABBIT_UNROUTABLE`），会同时收敛任务为 `failed`；如果是确认超时等不确定情况，保留人工重放入口 `replayDead`。

**重放用新 `messageId`**：旧消费账本可能已有终态记录，复用旧 ID 会被当成重复消息直接 ACK。

### 7.5 消费与 ACK

`DispatchMessageHandler` 的 ACK 规则：

| 情况 | 动作 |
| --- | --- |
| 非法事件 | `REJECT`（不重回队列） |
| 本 JVM 已持有同一 attempt | `ACK`（重复投递，不启动第二个） |
| 消费账本已终态 | `ACK`（duplicate） |
| 账本 `processing` 未过期 | 延迟重投 + ACK 当前消息 |
| 任务身份不匹配/已终态 | `terminal` + `ACK` |
| 意图已过 `pending` 且无本地执行 | 收敛失败 + `ACK` |
| GPU 忙 | `NO_ACK`/重试 |
| 数据库故障 | 延迟重试队列，不原地 requeue |
| 执行结果不确定 | `ACK` + `uncertain` 账本，交给恢复 |

**核心原则**：ACK 只在"有终态证据"或"已确认转交重试"后发生。不确定时宁可记 `uncertain`，也不让消息无限重投导致重复执行。

### 7.6 消费账本

```sql
UNIQUE KEY uk_dispatch_consumption_message (message_id)
```

Worker 先 `claim`：

- 插入 `processing` 行，带 `claim_until/claim_token`；
- 插入冲突说明已有记录：
  - `terminal` → duplicate，ACK；
  - `processing` 未过期 → 延迟重投；
  - `processing` 已过期 → 接管。

终态写入必须带 `claim_token`，防止旧 Worker 覆盖新 Worker 的结论。

---

## 8. 恢复协调器

### 8.1 启动顺序

```text
1. 扫描 status='running' 的任务
2. 对每个任务：
   a. rabbit 模式且消费账本未终态 → 跳过（Worker 仍拥有）
   b. 找本轮 intent
   c. intent=pending → db 补派发 / rabbit 确保 Outbox
   d. intent=submitting/submitted/accepted → 收敛
   e. 无 intent（遗留任务）→ 按进程证据收敛
3. 检查本地 accepted 计数
4. 检查隔离槽位
5. 全部干净才打开调度门（safeToConsume=true）
```

### 8.2 三种分类

| 意图状态 | 含义 | 恢复动作 |
| --- | --- | --- |
| `pending` | 持久化证明"执行器从未被调用" | db：重新获取租约并补派发；rabbit：确保 Outbox |
| `submitting` | 可能已提交，也可能没提交 | 查本地 accepted；无则探进程，按证据收敛 |
| `submitted`/`accepted` | 执行器已接单 | 不重放；探进程，收敛到 failed 或保留 |

**为什么 `pending` 可以重放？**
因为 `pending` 是在调用执行器之前写的；只要它还是 `pending`，就证明 `markSubmitting` 没成功，执行器没被调用。这是"持久化意图"相对于"内存标志"的价值。

### 8.3 进程证据

```java
AttemptProcessRegistry.ReapOutcome outcome = processRegistry.reapIfOrphaned(taskId, attempt);
```

| 结果 | 含义 | 是否释放租约 |
| --- | --- | --- |
| `NOT_STARTED` | 有版本化记录证明从未启动 | 是 |
| `EXITED` | PID + 启动时间匹配，进程已退出 | 是 |
| `REAPED` | 进程还活着，已强杀并确认退出 | 是 |
| `KILL_FAILED` | 杀失败 | 否，隔离 |
| `UNKNOWN` | 记录缺失/不可读/身份不匹配 | 否，隔离 |

**为什么 `UNKNOWN` 不释放？**
因为无法证明进程不在。释放租约可能让新任务与幽灵进程同时占卡。

### 8.4 调度门

`SchedulingReadinessGate` 是一个布尔门：

- 启动时默认关闭；
- 恢复全部成功才打开；
- 恢复有错误、有本地 accepted、有隔离槽位，保持关闭；
- 关闭时启动请求返回 `SCHEDULING_NOT_READY`。

这防止"服务刚起来就接新任务，旧任务还没收尾"。

### 8.5 有界扫描

除了启动恢复，`scanPending` 每 10 秒扫描：

- `pending` 超过 30 秒的意图：进入补派发扫描，超过 300 秒才标记过期；
- `submitting` 超过 30 秒的意图：探进程，收敛。

扫描有 batch size（默认 20），避免一次扫全表。

**过期策略**：`pending` 超过 300 秒（`pending-expire-seconds`）直接失败并释放租约，错误码 `DISPATCH_EXPIRED`。这防止"意图永远挂着"。

---

## 9. 故障矩阵

这张表建议直接放进论文附录。

| # | 故障 | 发生时刻 | 留下的证据 | 系统行为 | 用户看到 |
| --- | --- | --- | --- | --- | --- |
| 1 | 重复点击创建 | 请求层 | 同键记录 | 第二次回放第一次响应 | 只有一条任务 |
| 2 | 同键不同体 | 请求层 | `request_hash` 不同 | 409 | 明确冲突 |
| 3 | 并发启动 | 领取事务 | 行锁 + 条件更新 | 一个成功，一个 0 行 | 一个 running，一个提示刷新 |
| 4 | 租约被占 | 启动 | `lease_token` 非空 | `GPU_BUSY`，任务仍 pending | 稍后重试 |
| 5 | 租约过期但进程活着 | 新启动 | `expires_at < now` | 隔离槽位，不抢占 | 提示 GPU 被隔离 |
| 6 | 事务回滚但已领租约 | 启动 | 事务回滚 | 租约行一起回滚，内存标记清理 | 任务仍 pending |
| 7 | 提交后、派发前重启 | afterCommit 空窗 | `running` + intent `pending` | 恢复补派发 | 最终 running/success |
| 8 | 派发中 JVM 崩溃 | submitting | intent `submitting` + 进程证据 | 探进程：已退出→failed；未知→隔离 | failed，可重试 |
| 9 | Python 超时 | 执行 | `process.json` | 杀进程树 → failed `TASK_TIMEOUT` | failed |
| 10 | 取消时进程未退出 | 取消 | `blocked_reason` | 隔离槽位，不释放 | canceled，但新任务暂不可启动 |
| 11 | 消息重复投递 | rabbit | 消费账本 terminal | duplicate ACK | 不影响任务 |
| 12 | 消费后 ACK 前 Worker 崩溃 | rabbit | 账本 `processing` + claim 过期 | 重投后接管或按终态收敛 | 最终终态 |
| 13 | Outbox 发布成功但写回失败 | rabbit | `publishing` + claim 过期 | 重发，消费端去重 | 不影响 |
| 14 | 旧轮结果晚到 | 完成 | `current_run_id` 不匹配 | 0 行，丢弃 | 当前轮不受影响 |
| 15 | Redis 宕机 | 读路径 | 缓存 miss | 回源 MySQL | 稍慢但可用 |

---

## 10. 为什么不是"恰好一次"

论文里必须诚实：

> 消息队列提供的是至少一次投递，不是恰好一次。系统通过"消费账本 + 业务身份围栏"把重复投递收敛为一次有效执行：重复消息在账本层被识别为 duplicate，即使进入执行层，`runId/attempt` 条件更新也会让第二次结果写入 0 行。

"恰好一次"需要分布式事务或幂等业务 + 去重表，成本高且仍有边界。本系统的选择是：

- 允许重复投递；
- 不允许重复产生业务效果；
- 不允许两个进程同时占卡。

---

## 11. 源码与文档锚点

| 内容 | 位置 |
| --- | --- |
| 请求幂等 | `RequestIdempotencyService.java`、`IdempotencyRecordStore.java` |
| 任务条件更新 | `PreDefenseTaskMapper.java` |
| 租约 | `GpuLeaseService.java`、`GpuLeaseMapper.java` |
| 心跳 | `GpuLeaseHeartbeat.java` |
| 隔离探测 | `GpuLeaseBlockedProbe.java` |
| db 派发 | `TaskDispatchCoordinator.java`、`AfterCommitTaskDispatcher.java` |
| Outbox | `TaskOutboxService.java`、`TaskOutboxRelay.java`、`DispatchOutboxMapper.java` |
| 消费 | `DispatchMessageHandler.java`、`TaskDispatchConsumptionService.java` |
| 恢复 | `DispatchRecoveryCoordinator.java`、`AttemptProcessRegistry.java` |
| 设计文档 | `docs/sdd/21-r4-outbox-rabbitmq-design.md` |

---

## 12. 论文可写（可直接改写的段落）

**段一：可靠性总述**

> 系统将执行可靠性拆分为请求、任务、设备、消息四个层次。请求层以幂等键与请求摘要保证重复提交不产生重复业务；任务层以行锁与条件更新保证同一任务只被一个事务领取；设备层以单槽租约与围栏令牌保证同一 GPU 同时只被一个尝试持有；消息层以事务性发件箱、消费账本与手动确认保证至少一次投递下的幂等收敛。四层机制分别对应不同失败源，而非简单重复。

**段二：租约的取舍**

> GPU 租约采用"过期即隔离、证据确认后回收"的策略。租约到期只能证明心跳停止，不能证明训练进程已经退出；若到期后直接允许新任务抢占，可能出现两个训练进程同时占用显存的不可复现结果。系统因此将到期租约转为隔离状态，由后台探测进程身份，仅在确认进程树退出后解除隔离。该策略以短暂不可用换取设备安全。

**段三：恢复**

> 服务启动时，恢复协调器首先扫描仍处于运行态的任务，并按派发意图分类：处于待派发状态的意图被视为执行器从未被调用的持久化证据，可安全补派发；处于提交中或已提交状态的意图则结合本地接受标记与进程记录进行收敛。只有当所有运行任务均被分类、无本地执行残留且无隔离槽位时，调度门才重新打开，防止恢复未完成时接纳新任务。

---

## 13. 自测

1. **幂等键为什么按用户隔离？**
   不同客户端可能生成相同键；按用户隔离避免互相顶掉。同一用户的不同操作也应按 `operation` 隔离。

2. **租约过期后为什么不能直接让新任务获取？**
   过期只证明心跳停了，不证明进程退出。直接抢占可能两个训练同时占卡。正确做法是隔离 + 探进程 + 确认后释放。

3. **`pending` 意图为什么可以重放，`submitting` 不行？**
   `pending` 是在调用执行器之前写的，证明执行器从未被调用；`submitting` 可能已经调用，重放可能启动第二个进程。

4. **Outbox 发布成功但写回失败，会重复执行吗？**
   会重复投递，但不会重复执行。消费账本按 `message_id` 去重；即使进入执行，`runId/attempt` 条件更新也会让第二次写库 0 行。

5. **如果 RabbitMQ 挂了，任务会怎样？**
   任务已经以 `running` + Outbox `new` 落库；Relay 发布失败会退避重试，超过上限标 `dead`。任务不会丢，但需要 Broker 恢复或人工重放。论文里应写"消息链路故障时任务状态保留，派发延迟，不丢事实"。
