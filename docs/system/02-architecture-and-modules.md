# 02 总体架构与模块划分

**本篇解决**：论文 4.2 节"系统总体架构"怎么写。重点不是画一张漂亮的框图，而是说清三件事：**为什么分层、每层负责什么、运行时到底有几个进程**。

---

## 1. 架构约束：先看系统被什么限制

任何架构都是约束下的取舍。这个系统有四条硬约束：

| 约束 | 具体内容 | 对架构的影响 |
| --- | --- | --- |
| 算法依赖重 | VaB/LDD 依赖 PyTorch、CUDA、特定版本 NumPy/OpenCV | 算法必须留在 Python 进程，不能塞进 JVM |
| 训练时间长 | 一次 5 epochs 约 5 分钟，真实实验更久 | 请求线程不能同步等待，必须有持久状态与异步执行 |
| 单机单卡 | 只有一块 GPU，VaB 脚本还共享锁文件 | 必须做设备级互斥与进程收尾 |
| 多用户 | 任务、报告、导出都要按用户隔离 | 权限必须落在数据行上，不能只靠前端隐藏 |

这四条约束直接推出了系统的四个核心决定：

1. **Java 管业务，Python 管算法**，两者用文件协议交接。
2. **MySQL 是事实源**，任务状态、快照、租约、消息账本都落库。
3. **执行与请求解耦**，请求只负责领取，执行由线程池或 Worker 完成。
4. **每个资源都有身份**：`taskId`、`runId`、`attempt`、`leaseToken`、`messageId`、`intentId`。

---

## 2. 逻辑架构：四层

```mermaid
flowchart TB
    subgraph 接入层
        C[Controller<br/>HTTP / JWT / 参数绑定]
    end
    subgraph 应用层
        T[Task 任务编排]
        R[Resource 资源管理]
        P[Report/Export 报告导出]
        K[Knowledge/Assistant 知识与助手]
        O[Observability/Audit 观测审计]
    end
    subgraph 领域层
        D1[Task / Lease / Export]
        D2[Dataset / Algorithm / Hyper]
        D3[Knowledge / Assistant]
    end
    subgraph 基础设施层
        M[MyBatis Mapper / MySQL]
        RD[Redis Cache]
        EX[Executor Adapter]
        MQ[Outbox / RabbitMQ]
        SEC[JWT / Security]
    end
    C --> T & R & P & K & O
    T --> D1
    R --> D2
    P --> D1
    K --> D3
    O --> D1
    T --> M
    R --> M
    P --> M
    K --> M
    T --> EX
    T --> MQ
    R --> RD
    K --> RD
    C --> SEC
```

### 2.1 各层职责

| 层 | 包 | 职责 | 不应该做的事 |
| --- | --- | --- | --- |
| 接入层 | `interfaces.web` | 路由、认证主体提取、请求体绑定、HTTP 状态码 | 写业务规则、直接拼 SQL |
| 应用层 | `application.*` | 用例编排、事务边界、状态转换、权限校验、DTO 组装 | 关心 HTTP、关心 Python 细节 |
| 领域层 | `domain.*` | 任务/租约/导出的数据结构与少量领域判断 | 依赖 Spring Web、依赖 Mapper |
| 基础设施层 | `infrastructure.*` | 持久化、缓存、执行器、消息、安全、监控 | 决定业务状态 |

### 2.2 一个诚实的说明

这个项目的"领域层"主要是 MyBatis-Plus 实体与枚举，业务规则集中在应用服务，属于**事务脚本 + 分层架构**，不是严格意义的 DDD（没有聚合根、领域事件、值对象体系）。论文里不要硬写"采用 DDD"，写"采用分层架构，应用服务承载用例编排，领域对象承载状态与约束"更准确。

这样写的好处是：评审问"你的领域模型在哪"时，你能明确回答"领域层负责状态载体与不变量，复杂编排在应用层"，而不是被追问聚合根却答不上来。

---

## 3. 模块划分

系统按业务能力划分为八个模块。每个模块有明确的入口、数据和边界。

| 模块 | 主要类 | 输入 | 输出 | 依赖 |
| --- | --- | --- | --- | --- |
| M1 认证与接入 | `AuthController`、`JwtAuthenticationFilter`、`SecurityConfig` | 用户名/密码/验证码 | JWT、`AuthenticatedUser` | `sys_user` |
| M2 资源管理 | `ResourceCommandService`、`DatasetValidationService` | 数据集/算法/模板表单 | 资源行、验证统计 | MySQL、文件系统 |
| M3 任务编排 | `PreDefenseTaskCommandService`、`TaskDispatchCoordinator` | 创建/启动/取消/重试命令 | 任务状态、派发意图 | M2、M4、M5 |
| M4 执行适配 | `PythonLddTaskExecutor`、`AttemptProcessRegistry`、`algorithm_entry.py` | `DefenseTaskRequest` | `result.json`、进程证据 | Python、VaB |
| M5 可靠性账本 | `RequestIdempotencyService`、`TaskOutboxRelay`、`DispatchMessageHandler`、`GpuLeaseService` | 请求键、消息、租约请求 | 幂等记录、Outbox、消费账本、租约 | MySQL、RabbitMQ |
| M6 报告与导出 | `TaskProgressQueryService`、`CleanSubsetExportService` | 任务/轮次 | 进度、报告、ZIP | M3、文件系统 |
| M7 知识与助手 | `KnowledgeIndexService`、`KnowledgeRetrievalService`、`AssistantChatService` | 文档、问题 | 切片、引用、回答、预览 | Redis、MySQL、外部模型 |
| M8 观测与审计 | `ObservabilitySummaryService`、`OperationAuditService` | 运行事件 | 监控计数、审计记录 | MySQL |

### 3.1 模块依赖规则

```text
interfaces → application → domain
                ↓
          infrastructure
```

- 接入层只能调应用层，不能直接调 Mapper。
- 应用层可以调多个 Mapper，但事务边界在应用层。
- 基础设施层实现技术细节，不反向依赖接入层。
- 模块之间通过应用服务或领域对象交互，不共享可变全局状态。

---

## 4. 运行时视图：到底有几个进程

这是论文里最值得画的一张图，因为它能解释"为什么状态会不一致"。

### 4.1 db 模式（默认）

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant A as API JVM :8100
    participant DB as MySQL
    participant P as Python 进程
    participant F as attempt 目录
    B->>A: POST /api/pre-defense/start/{id}
    A->>DB: 条件领取 + 写意图 + 写租约
    A-->>B: 200 running
    A->>A: afterCommit 提交到执行线程池
    A->>F: 写 request.json / process.json
    A->>P: 启动子进程
    P->>F: 写 progress.json
    P->>F: 写 result.json
    A->>F: 读取并校验 result.json
    A->>DB: 条件更新结果 + 释放租约
    B->>A: 轮询进度/报告
```

**进程数**：1 个 JVM + 1 个 Python 进程（+ VaB 训练子进程）。执行线程池在 API JVM 内，所以 API 重启会带走正在跑的任务——这正是恢复协调器存在的原因。

### 4.2 rabbit 模式（可选）

```mermaid
sequenceDiagram
    participant A as API JVM :8100
    participant DB as MySQL
    participant R as Relay
    participant Q as RabbitMQ
    participant W as Worker JVM :8101
    participant P as Python 进程
    A->>DB: 同事务写任务 + 意图 + Outbox
    A-->>A: 返回 running
    R->>DB: 抢占 Outbox 行
    R->>Q: 发布消息（confirm）
    Q->>W: 投递（手动 ACK）
    W->>DB: 消费账本 claim
    W->>P: 启动子进程
    P-->>W: result.json
    W->>DB: 条件更新 + ACK
```

**进程数**：API JVM + Worker JVM + RabbitMQ + Python。API 不再执行任务，只写账本；Worker 可以独立重启。

### 4.3 两种模式的本质区别

| 维度 | `db` | `rabbit` |
| --- | --- | --- |
| 派发载体 | 进程内线程池 | Outbox 表 + RabbitMQ |
| 执行者 | API JVM | 独立 Worker JVM |
| API 重启影响 | 正在跑的任务中断，需恢复 | Worker 可独立重启，API 不受影响 |
| 重复投递 | 无 MQ，靠条件更新 | 至少一次 + 消费账本 + 身份幂等 |
| 部署复杂度 | 低 | 需要 Broker 与第二个进程 |
| 适用场景 | 单机演示、开发 | 单机双进程演练、后续扩展基础 |

> 论文写法：不要把 `rabbit` 写成"高可用方案"。它验证的是"持久化派发契约 + 至少一次投递 + 幂等收敛"这套机制，不是多机容灾。

---

## 5. 部署视图

```mermaid
flowchart LR
    subgraph 单机
        FE[Vue 静态资源<br/>Nginx/静态服务器 :18220]
        API[Spring Boot API :8100]
        WK[Spring Boot Worker :8101]
        PY[Python 3.x + PyTorch]
        DB[(MySQL 8 :3306)]
        RD[(Redis 8 :6379)]
        MQ[(RabbitMQ 4.1 :5672)]
        FS[(executor workspace)]
    end
    U[浏览器] --> FE
    FE -->|/api 代理| API
    API --> DB
    API --> RD
    API --> FS
    API -->|rabbit 模式| MQ
    WK --> MQ
    WK --> DB
    WK --> FS
    API -->|db 模式| PY
    WK -->|rabbit 模式| PY
    PY --> FS
```

关键点：

- 前端只与 API 通信，生产环境由静态服务器托管 `dist`，`/api` 反向代理到 8100。
- Python 不是常驻服务，每次 attempt 启动一个进程。
- `executor workspace` 是 Java 与 Python 的共同文件系统边界，两个环境变量必须指向同一目录。
- MySQL 是唯一事实源；Redis 和 RabbitMQ 都可以停，核心任务仍可创建（Rabbit 模式下派发会停，但状态不丢）。

---

## 6. 技术选型理由

论文里写选型，不要只列"用了 Spring Boot"，要写"为什么不是别的"。

| 选择 | 理由 | 替代方案与不选原因 |
| --- | --- | --- |
| Spring Boot 3 | 成熟的事务、安全、调度、监控生态；团队熟悉 | 手写 Servlet 成本高；Go 生态与现有 Java 资产不匹配 |
| MyBatis-Plus | SQL 可控，条件更新、行锁、分页都好写 | JPA 对复杂条件更新与锁语义不够直接 |
| MySQL | 事务与唯一索引能承载状态机、幂等、账本 | 只用 Redis 会丢持久性；只用文件无法多用户查询 |
| Redis | 资源目录缓存、可选向量检索 | 作为事实源不可靠，故只做加速 |
| RabbitMQ | 成熟的手动 ACK、死信、确认机制 | 内存队列无法跨进程；Kafka 对单机任务过重 |
| Vue 3 + Element Plus | 快速构建表单、表格、对话框；适合实验平台 | React 亦可，但团队与现有组件积累在 Vue |
| Python 子进程 | 保留 VaB 原始依赖，不侵入算法 | 把 PyTorch 嵌入 JVM 不现实；独立服务化超出单机范围 |
| 文件协议 | 跨语言、可离线检查、易留证 | HTTP 互调增加端口与超时复杂度；RPC 绑定语言 |

### 6.1 为什么不用消息队列做默认

默认 `db` 模式的原因不是"MQ 不好"，而是：

- 单机场景下，多一个 Broker 就多一个故障域和部署步骤。
- 事务提交后直接提交线程池，链路短、易调试。
- Outbox/Rabbit 作为可选能力，用于验证"至少一次 + 幂等"的契约，而不是为了追求架构时髦。

论文里可以写成"按部署复杂度分级：默认进程内派发满足单机闭环，可选消息派发为后续多进程扩展提供契约基础"。

---

## 7. 源码精读：一次启动的调用栈

以 `POST /api/pre-defense/start/{taskId}` 为例，从 HTTP 到 Python 的完整路径如下。读代码时按这个顺序找，不会迷路。

```text
PreDefenseTaskController.start(taskId, idempotencyKey)
  └─ PreDefenseTaskCommandService.start(...)
       ├─ TaskAccessGuard.requireOwnedForUpdate(taskId)      // 行锁 + 所有权
       ├─ RequestIdempotencyService.begin(...)               // 请求级幂等
       ├─ 校验状态 pending/failed
       ├─ ExecutionFingerprintService.capture(...)           // 生成本轮快照
       ├─ taskMapper.claimForExecution(...)                  // 条件更新领取
       ├─ GpuLeaseService.acquire(...)                       // 单槽租约
       ├─ TaskDispatchIntentService.create(...)              // 派发意图
       ├─ TaskOutboxService.ensurePending(...)               // rabbit 模式账本
       └─ AfterCommitTaskDispatcher.dispatch(...)            // 提交后派发
            └─ TaskDispatchCoordinator.dispatch(intent, task)
                 └─ PythonLddTaskExecutor.executeAndWait(request)
```

### 7.1 逐行理解三个关键点

**（1）为什么先 `requireOwnedForUpdate` 再校验状态？**

```java
PreDefenseTask task = accessGuard.requireOwnedForUpdate(taskId);
```

这一行做了两件事：`select ... for update` 锁住任务行，防止两个启动请求同时读到 `pending`；同时校验 `owner_user_id`，防止用户启动别人的任务。锁在事务提交时释放，所以后续的 `claimForExecution` 在同一个事务里是安全的。

**（2）`claimForExecution` 不是普通 update**

```sql
UPDATE sys_pre_defense
SET status='running', current_run_id=#{runId}, current_attempt=#{attempt}, ...
WHERE task_id=#{taskId}
  AND status IN ('pending','failed')
  AND (current_run_id IS NULL OR current_run_id <> #{runId})
```

`WHERE` 里的状态和轮次是"乐观锁"：只有任务仍处于可启动状态、且不是本轮已经领取过，才会更新成功。返回 0 行就说明被别的请求抢先了，直接抛冲突，不会重复启动。

**（3）`afterCommit` 的意义**

```java
TransactionSynchronizationManager.registerSynchronization(
    new TransactionSynchronization() {
        @Override public void afterCommit() { dispatch(...); }
    });
```

如果直接在事务里启动 Python，而事务随后回滚，就会出现"数据库没有记录、GPU 已经在跑"的幽灵任务。`afterCommit` 保证只有事务真正提交后才派发；代价是提交与派发之间有一个空窗，这个空窗由 `sys_task_dispatch_intent` 兜底，恢复协调器会在启动时补派发。

---

## 8. 论文可写（可直接改写的段落）

**段一：架构总述**

> 系统采用分层架构，自上而下划分为接入层、应用层、领域层与基础设施层。接入层负责 HTTP 路由、JWT 认证与请求绑定；应用层以用例为单位组织事务，承载任务编排、资源管理、报告导出等业务规则；领域层承载任务、租约、导出等状态对象；基础设施层提供 MySQL 持久化、Redis 缓存、执行器适配与消息派发。层间依赖单向向下，避免业务规则下沉到控制器或 SQL。

**段二：为什么 Java 与 Python 分离**

> 后门防御算法依赖 PyTorch、CUDA 及特定版本的科学计算库，直接嵌入 JVM 不具可行性；而任务状态、权限与资源调度又需要强事务与统一入口。系统因此采用"Java 管业务、Python 管算法"的职责划分：Java 侧定义执行器接口与请求/结果契约，Python 侧以独立进程运行算法，两者通过本轮工作目录中的 JSON 文件交接。该划分使算法环境可以独立升级，同时保证数据库只由 Java 侧写入。

**段三：运行时与部署**

> 系统默认采用单机进程内派发：API 进程在事务提交后将有界任务提交至执行线程池，由执行器启动 Python 子进程。为验证持久化派发契约，系统另提供可选的 RabbitMQ 模式：API 在同一事务中写入 Outbox 记录，Relay 发布消息，独立 Worker 消费并执行，形成 API 与 Worker 的双进程部署。两种模式共享同一套任务状态、快照与结果契约，区别仅在派发载体与执行者。

---

## 9. 自测

1. **系统到底有几个 JVM？**
   默认 `db` 模式 1 个（API）；`rabbit` 模式 2 个（API + Worker）。Python 不是 JVM，每次 attempt 一个进程。

2. **为什么 Redis 不是事实源？**
   Redis 只做资源目录缓存和可选向量检索。任务状态、租约、Outbox、幂等记录都在 MySQL；Redis 故障时读请求回源，不会丢任务。

3. **`afterCommit` 派发解决了什么问题，又引入了什么问题？**
   解决"事务回滚但进程已启动"的幽灵任务；引入"提交成功但派发前重启"的空窗。后者由派发意图和恢复协调器兜底。

4. **为什么领域层很薄，还能叫分层架构？**
   分层看的是依赖方向与职责边界，不是领域对象是否复杂。本系统的业务规则集中在应用服务，领域层承载状态与不变量，仍然是合法的分层实现。

5. **如果要把系统扩展到多机，最先改哪里？**
   派发层：把 `db` 线程池换成消息队列 + 多 Worker；执行器 workspace 换成共享存储；GPU 租约从单行升级为按节点分槽。任务状态机与结果契约可以不变。
