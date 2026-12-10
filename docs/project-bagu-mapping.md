# 八股 ↔ 项目实现对照手册

> 这份文档只做一件事：把背过的八股，落到这个项目真实写过的一行代码、一条 SQL、一个配置上。
> 面试时不要先背定义。先讲项目场景，再补定义，最后讲边界。

## 0. 先记住五句话

1. **事务只写库，派发等提交。** `@Transactional` 里只做数据库写入，Python、线程池、MQ 都放到 `afterCommit`。
2. **抢任务靠条件更新，防重靠幂等键，防迟到靠 `runId`。** 三件事不要混成一件。
3. **Redis 只加速目录，MySQL 才是事实。** 缓存挂了业务能跑，任务状态从不放 Redis。
4. **MQ 只传事件，Outbox 保一致，消费账本防重复。** 不承诺 exactly-once。
5. **进程退出才算释放，确认不了就隔离。** 数据库终态和 GPU 释放是两套证据。

## 1. 一次启动的八股地图

```text
浏览器 POST /api/pre-defense/start/{taskId}
  │
  ├─ Controller        HTTP 方法、路径参数、Idempotency-Key、201/200/409
  ├─ Service 事务       @Transactional、行锁 FOR UPDATE、条件更新、快照、租约
  ├─ 幂等表            唯一键 (owner, operation, key)、请求哈希、响应重放
  ├─ Outbox            本地事务写任务 + 待发消息，解决双写不一致
  ├─ afterCommit       事务同步器：提交成功后才派发
  ├─ 线程池/@Async     core/max/queue/拒绝策略、MDC、中断
  ├─ ProcessBuilder    操作系统进程、进程树、stdout/stderr 重定向
  ├─ Python 文件协议   Jackson 序列化、UTF-8、request.json/result.json
  ├─ 结果回写           current_run_id + status='running' 条件更新，挡住迟到结果
  ├─ Redis             资源目录缓存、TTL、generation + Lua 防旧值回填
  └─ RabbitMQ（可选）  confirm、mandatory return、手动 ACK、TTL+DLX 重试、消费账本
```

把这张图背下来，任何一道八股都能挂到某个节点上。

## 2. 项目事实边界（先划清，面试不翻车）

| 维度 | 当前事实 | 证据 |
| --- | --- | --- |
| 后端 | Java 17、Spring Boot 3.5.0、MyBatis-Plus 3.5.12 | `migration-backend/pom.xml` |
| 前端 | Vue 3.5、Vite 6、Element Plus、Pinia、axios | `migration-frontend/package.json` |
| 数据库 | 单机 MySQL，InnoDB；没有分库分表、没有读写分离 | `sql/eladmin.sql`、`application.yml` |
| 缓存 | Redis 只缓存资源目录和可选知识向量；任务状态、权限、租约从不进缓存 | `ResourceCatalogCache`、`KnowledgeVectorStore` |
| 消息队列 | 默认 `dispatch.mode=db`、`role=api`；`rabbit` 是可选真实 Broker 模式 | `application.yml`、`DispatchRuntimePolicy` |
| 真实执行链路 | 只有训练前 LDD 会真正启动 Python；训练中、训练后算法目前只展示 | `PreDefenseTaskCommandService.resolveCommand` |
| 可执行数据集 | CIFAR-10、CIFAR-100、GTSRB；Tiny ImageNet 可登记、不可创建 LDD 任务 | `VabCifarDataset`、`VabGtsrbDataset`、`VabTinyImageNetDataset` |
| 认证 | JWT（HS256）+ BCrypt；无 Session；每次请求回查 `sys_user` | `JwtTokenService`、`JwtAuthenticationFilter`、`AuthController` |
| 前端跨域 | 开发期用 Vite 代理 `/api`、`/auth`，浏览器看到同源；后端没有额外 CORS 配置 | `vite.config.js` |
| 未做 | JVM 调参、GC 调优、K8s、注册中心、ES、分库分表、Seata | 仓库无对应配置或依赖 |

**面试第一条纪律**：没有证据的规模、QPS、并发数，不要说。这个项目的价值在“边界处理得清楚”，不在“堆了很多中间件”。

## 3. 怎么用这份文档

1. 先看第 4 节速查表，遮住右边两列，只看八股关键词，自测能不能立刻想到项目落点。
2. 再按知识域读第 5–15 节。每条的“项目落点”都要打开代码确认一次，不能只背文字。
3. 最后用第 16 节的“反八股”和第 17 节的“没有锚点的题”收口，避免面试时把没做的说成做了。
4. 每天挑 3 条，按“定义 → 项目场景 → 代码/SQL → 取舍 → 边界”录 45 秒，回听。

标记说明：

- **强锚点**：项目有真实实现，能指到类、方法、SQL。
- **弱锚点**：只有间接对应，回答时以通用知识为主，别硬说项目做了。
- **无锚点**：项目确实没做，第 17 节单独列，面试时诚实收口。

### 3.1 代码锚点索引

包根：`migration-backend/src/main/java/com/securitymodel/`；前端根：`migration-frontend/src/`。

| 主题 | 文件 |
| --- | --- |
| 线程池 / `@Async` / 调度池 | `infrastructure/executor/TaskExecutorConfig.java` |
| Python 执行与结果回写 | `infrastructure/executor/PythonLddTaskExecutor.java` |
| 等待进程、杀进程树 | `infrastructure/executor/PythonProcessWaiter.java`、`ExecutorProcessGuard.java` |
| 启动/重试/取消事务 | `application/task/PreDefenseTaskCommandService.java` |
| 行锁、条件更新、迟到结果 | `infrastructure/persistence/mapper/PreDefenseTaskMapper.java` |
| 幂等键 | `application/task/RequestIdempotencyService.java`、`IdempotencyRecordStore.java` |
| 提交后派发 | `application/task/AfterCommitTaskDispatcher.java` |
| Redis 缓存与 Lua | `infrastructure/cache/ResourceCatalogCache.java` |
| Outbox / Relay | `application/task/TaskOutboxService.java`、`TaskOutboxRelay.java` |
| Rabbit 拓扑 / 发布确认 | `application/task/RabbitDispatchConfiguration.java`、`RabbitDispatchTransport.java` |
| 消费幂等 | `application/task/DispatchMessageHandler.java`、`TaskDispatchConsumptionService.java`、`DispatchMessageListener.java` |
| JWT / Security | `infrastructure/security/JwtAuthenticationFilter.java`、`SecurityConfig.java`、`JwtTokenService.java` |
| 任务归属校验 | `application/task/TaskAccessGuard.java` |
| 全局异常 | `interfaces/web/ApiExceptionHandler.java` |
| 日志增量读取 | `application/report/PreDefenseLogQueryService.java` |
| 前端 token / 401 | `api/http.js` |
| 前端路由守卫 | `router/index.js` |

### 3.2 把八股讲成项目经历的 45 秒模板

不要背“定义 + 优点 + 缺点”，按五段讲：

| 段 | 说什么 | 例子（线程池） |
| --- | --- | --- |
| 背景 | 哪条链路、什么约束 | 启动任务要跑几十秒的 Python，不能阻塞 HTTP 请求 |
| 方案 | 用了哪个八股机制 | `@Async("taskAsync")` + 有界线程池，core=2、max=4、queue=20、AbortPolicy |
| 锚点 | 类/方法/SQL | `TaskExecutorConfig.taskAsync`、`PythonLddTaskExecutor.runPreDefense` |
| 失败分支 | 满了/崩了/超时怎么办 | 第 25 个任务拒绝，`dispatchAfterCommit` 捕获后释放租约、任务收敛失败 |
| 取舍 | 为什么不用另一个 | 不用无界队列，避免堆积 OOM；取消池独立，避免取消信号被训练任务饿死 |

套到其他题：

- **事务**：背景是“双击启动”；方案是 `FOR UPDATE` + `WHERE status='pending'`；锚点是 `claimForExecution`；失败分支是第二个请求影响 0 行；取舍是“不用 synchronized，因为跨进程无效”。
- **缓存**：背景是资源目录读多写少；方案是 Cache-Aside + generation + Lua；锚点是 `ResourceCatalogCache`；失败分支是慢读者回填被 Lua 拒绝；取舍是“不用 @Cacheable，因为表达不了代次比较”。
- **MQ**：背景是 API/Worker 解耦；方案是 Outbox + confirm + 手动 ACK + 消费账本；锚点是 `TaskOutboxRelay`、`DispatchMessageHandler`；失败分支是发布后标记前崩溃会重发，消费端按 messageId 去重；取舍是“不承诺 exactly-once”。

## 4. 速查表：先背这一张

### 4.1 Java 基础

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 1 | HashMap 线程不安全 / ConcurrentHashMap | `PythonLddTaskExecutor.activeProcesses` | 多线程按 runId 存 Process，必须用并发 Map |
| 2 | 泛型擦除 | `ResourceCatalogCache.getList(Class<T>)` | 运行时拿不到 T，用 Jackson `JavaType` 显式构造 |
| 3 | checked / unchecked 异常 | `TaskCommandException extends RuntimeException` | 业务拒绝用运行时异常，统一转 400 |
| 4 | Java 17 record | `PreDefenseTaskCommandService.Resolution` | 一次性不可变载体，少写 getter/equals |
| 5 | 文本块 | `PreDefenseTaskMapper` 的 `@Select` | 三引号写 SQL，可读性高 |
| 6 | Optional | `ResourceCatalogCache.get()` | 未命中返回 `Optional.empty()`，不返回 null |

### 4.2 并发与线程

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 7 | 线程池 7 参数 | `TaskExecutorConfig.taskAsync` | core=2、max=4、queue=20、60s、AbortPolicy |
| 8 | 线程池执行顺序 | 同上 | 核心 → 队列 → 最大 → 拒绝，不是一上来就扩到 max |
| 9 | 拒绝策略 | `taskAsync` vs `cancelAsync` | 训练用 AbortPolicy；取消用调用线程执行，信号不能丢 |
| 10 | `@Async` 代理 | `PythonLddTaskExecutor.runPreDefense` | 必须从别的 Bean 调，自己调自己不走代理 |
| 11 | ThreadLocal / MDC | `RequestCorrelationFilter` | 请求链路放 requestId，finally 必须 remove |
| 12 | 线程中断 | `PythonProcessWaiter` | 捕获 `InterruptedException` 后恢复中断标志 |
| 13 | CAS / AtomicLong | `TaskRuntimeMetrics` | 指标计数用 AtomicLong，避免锁 |
| 14 | volatile | `GpuLeaseBlockedProbe.lastProbeAt` | 只保证可见性，不保证复合操作原子 |
| 15 | synchronized 的边界 | `TaskOutboxRelay.relayOnce` | 只防本 JVM 重入；跨进程靠 DB 条件更新 |
| 16 | 线程 vs 进程 | `@Async` 线程 + `ProcessBuilder` | Java 线程等待，Python 独立进程执行 |

### 4.3 JVM

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 17 | 运行时内存区域 | 堆里的 Task/Bean、线程栈里的局部变量 | 对象在堆，栈私有，元空间放类元数据 |
| 18 | GC | 无 JVM 参数配置 | JDK 17 默认 G1；项目没做过 GC 调优，别编参数 |
| 19 | 类加载 / 双亲委派 | Spring Boot 启动、MyBatis Mapper 代理 | 项目没有自定义 ClassLoader，只讲通用流程 |
| 20 | 内存泄漏 | `MDC.remove`、`activeProcesses.remove` | ThreadLocal、Process、文件句柄是重点 |
| 21 | 排查命令 | `jstack`、`jcmd`、`jstat` | 线程卡住看栈，堆看 histogram，GC 看 jstat |

### 4.4 Spring / Spring Boot

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 22 | IoC / DI | 全项目构造器注入 | 依赖 final、可测、循环依赖早暴露 |
| 23 | Bean 作用域 | `@Service` 默认单例 | 无状态 Service 才能单例，状态放方法局部变量 |
| 24 | 条件装配 | `@ConditionalOnProperty` | 只有 rabbit 模式才创建 MQ Bean |
| 25 | AOP / 代理 | `@Transactional`、`@Async` | 外部调用才进代理，自调用失效 |
| 26 | 事务失效 | `create(command)` 调 `create(command, null)` | 外层已有事务，内层加入；不是新事务 |
| 27 | 传播行为 | `IdempotencyRecordStore` | claim 用 `REQUIRES_NEW`；成功记录用 `MANDATORY` |
| 28 | 事务同步 | `AfterCommitTaskDispatcher` | `afterCommit` 才派发；`afterCompletion` 做回滚清理 |
| 29 | 全局异常 | `ApiExceptionHandler` | `@RestControllerAdvice` 统一映射状态码 |
| 30 | 参数校验 | `AuthController.LoginRequest` | `@Valid` + `@NotBlank`，校验失败转 400 |
| 31 | Filter / Interceptor / AOP | `JwtAuthenticationFilter` | Filter 最外层，AOP 在 Bean 方法层 |
| 32 | Spring Security 过滤链 | `SecurityConfig` | STATELESS、关 CSRF、`addFilterBefore` |
| 33 | 定时任务 | `TaskOutboxRelay.scheduledRelay` | `fixedDelay`；调度池 4，避免互相阻塞 |
| 34 | 启动扩展点 | `TaskRecoveryRunner` | `ApplicationReadyEvent` 后先恢复，再开消费者 |

### 4.5 MySQL

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 35 | B+ 树 / 聚簇索引 | `sys_pre_defense` 主键 `task_id` | 主键叶子存整行，二级索引叶子存主键 |
| 36 | 最左前缀 | `idx_owner_status(owner_user_id, status)` | 查 owner+status 能用；只查 status 用不上 |
| 37 | 回表 / 覆盖索引 | `SELECT *` | 二级索引查非索引列要回表；只查索引列可覆盖 |
| 38 | ACID | 任务 + 快照 + 意图同事务 | 要么一起成功，要么一起回滚 |
| 39 | 隔离级别 | InnoDB 默认 RR | 快照读 MVCC，当前读加锁 |
| 40 | MVCC | 普通 `SELECT` | undo log + read view，读事务开始时的可见版本 |
| 41 | 行锁 / 当前读 | `selectByIdForUpdate` | `FOR UPDATE` 锁行，事务结束释放 |
| 42 | 条件更新 / CAS | `claimForExecution` | `WHERE status='pending'`，影响行数 1 才算抢到 |
| 43 | 死锁 | `delete` 按 `task_id` 排序 | 固定加锁顺序，避免交叉等待 |
| 44 | JSON 字段 | `custom_params`、`cleaning_result` | MySQL 校验 JSON；不能直接当普通列索引 |
| 45 | 连接池 | 未显式配置，Hikari 默认 | 默认最大 10；连接是稀缺资源 |
| 46 | 慢查询 | `default-statement-timeout: 5` | 5 秒超时，防止慢 SQL 拖住请求 |
| 47 | 分页 | `PaginationInnerInterceptor` | 物理分页，不是把全表查回内存 |
| 48 | redo / undo / binlog | InnoDB | redo 保证持久性，undo 回滚/MVCC，binlog 复制/审计 |
| 49 | 外键 | `fk_pre_defense_dataset` 等 | RESTRICT 防删被引用资源，代价是写锁 |
| 50 | 分库分表 | 单库单表 | 当前规模不需要，别编 ShardingSphere |

### 4.6 Redis

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 51 | 缓存旁路 | `ResourceCatalogCache.loadThrough` | 先读缓存，未命中查库回填 |
| 52 | TTL | 数据 5 分钟、代次 1 天 | 缓存不是事实源，过期可重建 |
| 53 | 缓存一致性 | `afterCommit` + generation | 更新库后删缓存，慢读者不能回填旧值 |
| 54 | Lua 原子性 | `PUT_IF_GENERATION` | 比较代次和 SET 在一个脚本里，原子执行 |
| 55 | 穿透 / 击穿 / 雪崩 | 只有目录缓存 | 未做空值缓存、互斥重建、随机 TTL，别硬说做了 |
| 56 | 降级 | catch + 回源 MySQL | Redis 挂了只降性能，不影响正确性 |
| 57 | 单线程模型 | Lua、`INCR` | 命令串行执行，Lua 不会被其他命令插队 |
| 58 | 数据结构 | String、`INCR`、vector set | 目录 JSON 用 String，代次用 INCR，知识用 VADD/VSIM |
| 59 | 持久化 | 未配置 | Redis 是缓存，丢了能从 MySQL 重建 |
| 60 | 分布式锁 | 不用 Redis | GPU 用 MySQL 租约 + fencing token |

### 4.7 RabbitMQ

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 61 | 为什么用 MQ | `DispatchRuntimePolicy` | API 和 Worker 解耦，故障可见；单机也能跑真 Broker |
| 62 | Outbox | `TaskOutboxService` | 任务和待发消息同事务，避免“库成功、消息丢” |
| 63 | 生产者 confirm | `RabbitDispatchTransport` | `confirmSelect` + `waitForConfirms` |
| 64 | mandatory / return | 同上 | 不可路由要感知，不能任务永远 running |
| 65 | 持久化 | `RabbitDispatchConfiguration` | exchange/queue durable，消息 `deliveryMode=2` |
| 66 | 手动 ACK | `DispatchMessageListener` | 处理完再 ACK；`prefetch=1` |
| 67 | 重复消费 | `sys_dispatch_consumption` | `message_id` 唯一；terminal 直接 ACK |
| 68 | 延迟队列 | TTL + DLX | 5s/30s/120s，等待不占消费者线程 |
| 69 | 死信队列 | DLQ | 只做索引，不是任务事实源 |
| 70 | 消息丢失 | 四段防线 | confirm、durable、manual ack、Outbox |
| 71 | exactly-once | 明确不承诺 | at-least-once + 业务幂等 |
| 72 | 顺序 | 单消费者、prefetch=1 | 降低乱序，但重投递不保证严格顺序 |
| 73 | 积压 | outbox backlog | 看 oldest unpublished 和状态计数，不拍脑袋 |

### 4.8 HTTP / 网络 / 安全

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 74 | HTTP 状态码 | `ApiExceptionHandler` | 201/204/400/401/403/404/409/410/500 各有语义 |
| 75 | 幂等语义 | `RequestIdempotencyService` | HTTP 方法幂等 ≠ 业务幂等，POST 要幂等键 |
| 76 | JWT | `JwtTokenService` | HS256、8 小时、无状态、每次回查账号 |
| 77 | BCrypt | `AuthController` | 加盐慢哈希，存哈希不存明文 |
| 78 | CSRF / XSS | JWT 放 Authorization | 无 Cookie 降低 CSRF，但 localStorage 有 XSS 风险 |
| 79 | CORS / 同源 | `vite.config.js` 代理 | 开发期代理成同源，生产同源部署 |
| 80 | TCP / 文件协议 | `PythonLddTaskExecutor` | Java↔Python 不走 TCP，走本地文件 + 进程 |
| 81 | 轮询 vs SSE/WebSocket | `PreDefenseLogQueryService` | 日志按字节 offset 轮询，可恢复、无连接状态 |

### 4.9 操作系统

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 82 | 进程 vs 线程 | Java 线程 + Python 进程 | 线程共享堆，进程隔离地址空间 |
| 83 | ProcessBuilder / 命令注入 | `PythonLddTaskExecutor.invoke` | 参数用 List，不走 shell，避免拼接注入 |
| 84 | 管道 / 重定向 | `redirectOutput`、`redirectError` | 不读管道会写满缓冲区阻塞子进程，所以重定向到文件 |
| 85 | 进程树 / 僵尸进程 | `ExecutorProcessGuard` | `descendants()` + `destroyForcibly` + `waitFor` |
| 86 | kill -9 | `GpuLeaseService` 注释 | 不可捕获，所以需要 DB 租约和恢复扫描 |
| 87 | 文件描述符 / 路径 | `Files.writeString`、`Path.normalize` | 文件要关闭，路径要归一化和边界校验 |
| 88 | Linux 排查 | `jps`、`jstack`、`ss`、`ps` | 线程看栈，端口看 ss，进程树看 pstree |

### 4.10 设计模式与架构

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 89 | 策略模式 | `DefenseTaskExecutor`、`DispatchTransport` | 行为可替换，Service 不关心具体实现 |
| 90 | 建造者模式 | `DefenseTaskRequest.builder()` | 参数多时链式构建，可读性好 |
| 91 | 工厂模式 | `VabCifarDataset.fromDirectory` | 根据输入判断类型并创建对象 |
| 92 | 注册表 / 白名单 | `AssistantToolRegistry` | 启动时注册，运行时按名字查，未知直接拒绝 |
| 93 | 代理模式 | Spring AOP、MyBatis Mapper | JDK 动态代理要接口，CGLIB 继承类 |
| 94 | 责任链 | `SecurityFilterChain` | 请求按顺序过过滤器，任一环可短路 |
| 95 | 适配器 / 分层 | `PythonLddTaskExecutor` | 把 Java 请求适配成 Python CLI，依赖指向内层 |

### 4.11 Vue 3 前端

| # | 八股关键词 | 项目落点 | 一句话记忆 |
| --- | --- | --- | --- |
| 96 | 响应式 | `StatisticsView.vue` 的 `ref`/`computed` | ref 要 `.value`，computed 有缓存 |
| 97 | 生命周期 | `onMounted` 拉数据 | 挂载后请求，卸载前清理定时器 |
| 98 | 路由守卫 | `router.beforeEach` | 没 token 一律去登录页 |
| 99 | 路由懒加载 | `() => import(...)` | 按路由拆包，首屏更小 |
| 100 | axios 拦截器 | `api/http.js` | 请求注入 Bearer，响应 401 清 token 跳登录 |
| 101 | v-if / v-show / key | 各 View 的列表与弹窗 | v-if 销毁重建，v-show 只切 display，key 要稳定 |
| 102 | 前端权限 ≠ 安全 | `TaskAccessGuard` | 隐藏按钮只是体验，后端必须再校验 |

## 5. Java 基础

### 5.1 HashMap 与 ConcurrentHashMap

**八股原题**：HashMap 为什么线程不安全？ConcurrentHashMap 在 JDK 8 怎么优化？

**背诵版**：HashMap 并发 put 可能丢数据，扩容时也可能出现结构问题；JDK 8 的 ConcurrentHashMap 放弃分段锁，改用 CAS + synchronized 锁单个桶头，扩容支持多线程协助迁移，读操作大多无锁。它不允许 null 键值，`size()` 是估算值，复合操作要用 `putIfAbsent`、`compute` 保证原子。

**项目落点**：`PythonLddTaskExecutor` 用 `ConcurrentMap<String, Process> activeProcesses` 按 `runId` 保存运行中的 Python 进程；取消时按 `runId` 取出进程树并终止。`GpuLeaseService` 用 `ConcurrentHashMap.newKeySet()` 保存本 JVM 真正持有的租约 token，心跳只续自己持有的租约。

**面试话术**：“我这里不是拿 ConcurrentHashMap 当缓存，而是当进程注册表。一个 JVM 里多个任务线程会同时 put/remove，取消线程还会按 runId 读，所以必须是并发容器；key 是 runId，天然唯一。”

**追问**：

- 为什么不用 `Collections.synchronizedMap`？全局锁，取消扫描和任务线程会互相阻塞。
- 为什么不用 Redis 存进程表？`Process` 是本机操作系统句柄，跨 JVM 没有意义；跨 JVM 的协调用 MySQL 租约。
- ConcurrentHashMap 为什么不允许 null？并发下无法区分“没有这个 key”和“value 是 null”，会产生二义性。

### 5.2 泛型擦除与 Jackson `JavaType`

**八股原题**：Java 泛型擦除是什么？为什么不能 `new T()`、不能 `T.class`？

**背诵版**：泛型只存在于编译期，编译后擦成上界（通常是 Object），运行时拿不到真实类型参数；所以不能 `new T()`、不能 `T.class`、不能安全创建泛型数组。需要运行时类型时，显式传 `Class<T>`、`TypeReference` 或 `JavaType`。

**项目落点**：`ResourceCatalogCache.getList(String key, Class<T> itemType)` 接收元素类型，内部用 `objectMapper.getTypeFactory().constructCollectionType(List.class, itemType)` 构造 `JavaType`，再反序列化。如果只写 `List<T>`，Jackson 运行时不知道 T 是什么，会把元素反序列化成 `LinkedHashMap`。

**面试话术**：“缓存里存的是 JSON 字符串，读出来要还原成 `List<Dataset>`。泛型擦除后运行时没有 T，所以我让调用方把 `Dataset.class` 传进来，用 Jackson 的 JavaType 保住元素类型。”

**追问**：`new TypeReference<List<Dataset>>() {}` 为什么能拿到类型？匿名子类把泛型参数写进了 Class 签名，Jackson 通过反射读签名。代价是每次新建匿名类，项目里用 `JavaType` 缓存更直接。

### 5.3 checked / unchecked 异常

**八股原题**：checked 和 unchecked 异常有什么区别？Spring 事务为什么默认只回滚 RuntimeException？

**背诵版**：checked 异常在编译期强制处理，代表可恢复的外部条件；unchecked 异常（RuntimeException/Error）不强制，代表编程错误或业务拒绝。Spring 默认只对 RuntimeException/Error 回滚，因为 checked 异常常被当成“已处理”的返回值；要回滚 checked，必须写 `rollbackFor = Exception.class`。

**项目落点**：`TaskCommandException extends RuntimeException`，带可选 `code`；`ApiExceptionHandler` 用 `@ExceptionHandler(TaskCommandException.class)` 统一转 400。`PreDefenseTaskCommandService` 的所有写方法都标 `@Transactional(rollbackFor = Exception.class)`。

**面试话术**：“业务校验失败我用运行时异常，因为它不是调用方必须 catch 的外部故障，而且能保证事务回滚；真正的系统异常交给全局异常处理器转 500，不把堆栈暴露给前端。”

**追问**：为什么不在 Service 里 catch 后返回 null？会把失败伪装成成功，事务也不会回滚；失败要显式抛出，让上层决定 HTTP 状态。

### 5.4 Java 17：record、文本块、var、switch 表达式

**八股原题**：record 和普通类有什么区别？文本块解决什么问题？

**背诵版**：record 是不可变数据载体，字段 `private final`，自动生成全参构造、访问器、`equals/hashCode/toString`，不能被继承；适合 DTO、返回值、事件。文本块用 `"""` 写多行字符串，自动处理缩进和转义，适合 SQL/JSON。`var` 只是局部变量类型推断，编译期仍有强类型。switch 表达式可以用箭头、直接返回值、穷举密封类型。

**项目落点**：

- `PreDefenseTaskCommandService.Resolution` 是 record，承载解析后的数据集、算法、超参、最终参数和运行路径。
- `PreDefenseTaskMapper` 的 `@Select`、`@Update` 用文本块写 SQL。
- `DispatchMessageHandler` 用 `switch (result) { case TERMINAL -> ... }`。
- `var identity = currentUserService.requireStableIdentity()` 等局部变量用 `var`。

**面试话术**：“record 我用来做方法内部的一次性结果载体，比如解析完数据集、算法、超参后的 Resolution，不需要 setter，也不会被误改；SQL 用文本块，比字符串拼接可读。”

**追问**：record 能做 JPA 实体吗？不适合，JPA 需要无参构造和可变状态；项目用 Lombok `@Data` 的普通类做 MyBatis-Plus 实体。

### 5.5 Optional 与 null

**八股原题**：Optional 解决什么问题？为什么不应该到处用？

**背诵版**：Optional 把“可能没有值”显式化，强迫调用方处理空值，减少 NPE；适合返回值，不适合字段、参数和集合元素。`get()` 前要 `isPresent()`，更好用 `orElse`、`orElseGet`、`map`。

**项目落点**：`ResourceCatalogCache.get/getList` 返回 `Optional<T>`；`loadThrough` 未命中时返回 `Optional.ofNullable(loaded)`，让上层区分“缓存没有”和“值为 null”。

**面试话术**：“缓存读取我返回 Optional，而不是 null，因为 null 既可能表示未命中，也可能表示反序列化失败；上层用 `orElseGet` 回源，语义更清楚。”

**追问**：Optional 能序列化吗？不适合当 DTO 字段，Jackson 默认会把它当普通对象；项目只在内部方法用。

## 6. 并发与线程

### 6.1 线程池 7 参数与执行顺序（逐行）

**八股原题**：线程池的核心参数有哪些？提交任务后的执行流程是什么？

**背诵版**：`ThreadPoolExecutor` 的核心参数是 `corePoolSize`、`maximumPoolSize`、`keepAliveTime`、`unit`、`workQueue`、`threadFactory`、`handler`。提交任务先看核心线程是否满，未满建核心线程；满了进队列；队列满再扩到最大线程；再满执行拒绝策略。

**项目落点**：`TaskExecutorConfig.taskAsync`。

```java
@Bean("taskAsync")
public ThreadPoolTaskExecutor taskAsync(
        @Value("${security-model.executor.task-pool.core-size:2}") int coreSize,
        @Value("${security-model.executor.task-pool.max-size:4}") int maxSize,
        @Value("${security-model.executor.task-pool.queue-capacity:20}") int queueCapacity,
        @Value("${security-model.executor.task-pool.keep-alive-seconds:60}") int keepAliveSeconds) {
    ThreadPoolTaskExecutor executor = new ThreadPoolTaskExecutor();
    executor.setCorePoolSize(coreSize);              // 核心线程：常驻，除非开启 allowCoreThreadTimeOut
    executor.setMaxPoolSize(maxSize);                // 最大线程：队列满了才扩
    executor.setQueueCapacity(queueCapacity);        // 有界队列：20 个等待位
    executor.setKeepAliveSeconds(keepAliveSeconds);  // 非核心线程空闲 60 秒回收
    executor.setThreadNamePrefix("security-model-task-"); // 线程名，jstack 时能认出来
    executor.setRejectedExecutionHandler(new ThreadPoolExecutor.AbortPolicy()); // 满了抛异常
    executor.setWaitForTasksToCompleteOnShutdown(true); // 优雅停机：不再接新任务，等已有任务
    executor.setAwaitTerminationSeconds(30);
    executor.initialize();                           // 真正创建底层的 ThreadPoolExecutor
    return executor;
}
```

逐行解释：

1. `@Bean("taskAsync")`：Bean 名字叫 `taskAsync`，`@Async("taskAsync")` 就是按这个名字找线程池。
2. `coreSize=2`：即使空闲，也保留 2 个线程。核心线程默认不回收。
3. `maxSize=4`：线程总数上限。注意，不是一提交就开 4 个。
4. `queueCapacity=20`：`ThreadPoolTaskExecutor` 在 `queueCapacity > 0` 时会创建有界 `LinkedBlockingQueue`，最多排 20 个。
5. `keepAliveSeconds=60`：超过核心数的线程，空闲 60 秒后销毁。
6. `threadNamePrefix`：线程名统一前缀，出问题时 `jstack` 能一眼找到任务线程。
7. `AbortPolicy`：队列和线程都满了，直接抛 `RejectedExecutionException`，Spring 包装成 `TaskRejectedException`。
8. `waitForTasksToCompleteOnShutdown(true)` + `awaitTerminationSeconds(30)`：停机时先不接新任务，给已有任务 30 秒收尾。
9. `initialize()`：`ThreadPoolTaskExecutor` 只是 Spring 的包装器，调用它才真正创建底层线程池。

执行顺序：

```text
提交任务
  │
  ├─ 运行线程数 < core(2) ──→ 新建核心线程，立即执行
  │
  ├─ 否则进队列(20) ──→ 队列未满，排队等待
  │
  ├─ 队列满，运行线程数 < max(4) ──→ 新建非核心线程
  │
  └─ 队列满且线程数 = max(4) ──→ AbortPolicy 抛异常
```

关键结论：`core=2, max=4, queue=20` 时，前 2 个任务直接跑，接下来 20 个排队，第 23、24 个才扩到 4 个线程，第 25 个才拒绝。**max 不是“并发上限”，而是“队列满后的补救上限”**。

**面试话术**：“我把训练执行池设成 core=2、max=4、queue=20，是因为这台机器还要跑 API、MySQL 和 Python，不能把 CPU 打满；队列有界是为了让拒绝可见，而不是无限堆积把内存撑爆。第 25 个任务会被拒绝，`dispatchAfterCommit` 捕获后释放租约并把任务收敛为失败，不会留下半启动状态。”

**追问**：为什么不用 `Executors.newFixedThreadPool`？它用无界 `LinkedBlockingQueue`，任务堆积时不会拒绝，容易 OOM，也不符合阿里规约。

### 6.2 拒绝策略：为什么取消线程池和训练线程池不一样

**八股原题**：Java 线程池有哪几种拒绝策略？

**背诵版**：`AbortPolicy` 抛异常；`CallerRunsPolicy` 让提交任务的线程自己跑；`DiscardPolicy` 静默丢弃；`DiscardOldestPolicy` 丢掉队列最老的任务再提交。

**项目落点**：

- `taskAsync` 用 `AbortPolicy`：训练任务不能被静默丢弃，满了要明确失败。
- `cancelAsync` 的拒绝处理器是 `(task, pool) -> task.run()`，效果等价于 `CallerRunsPolicy`：队列满了就在发起取消的请求线程里执行取消，保证取消信号不丢。

**面试话术**：“训练池满了可以失败，因为用户可以重试；取消信号不能丢，丢了任务会一直 running、GPU 一直占着。所以取消池用调用线程执行，宁可让取消请求慢一点，也不能丢。”

**追问**：为什么两个池不共用一个？训练任务是长任务，取消是短任务；共用时训练把队列占满，取消排不进去，故障会被放大。

### 6.3 `@Async` 代理、事务传播与 MDC

**八股原题**：`@Async` 为什么有时不生效？异步线程能拿到请求线程的事务吗？

**背诵版**：`@Async` 和 `@Transactional` 一样基于 Spring AOP 代理，只有外部通过代理调用才生效；同类自调用、private 方法、final 方法都会绕过代理。事务绑定在当前线程，异步线程是另一个线程，不会继承请求线程的事务。ThreadLocal（包括 MDC）也不会自动传过去，需要手动设置。

**项目落点**：

- `TaskExecutorConfig` 标了 `@EnableAsync`。
- `PythonLddTaskExecutor.runPreDefense` 标了 `@Async("taskAsync")`。
- 它由 `TaskDispatchCoordinator.dispatchAfterCommit` 调用，属于“另一个 Bean 调当前 Bean”，代理生效，方法立刻返回，真正的 `executeAndWait` 在 `taskAsync` 线程里跑。
- `executeAndWait` 在开头手动 `MDC.put("taskId"/"runId"/"attempt")`，在 `finally` 里 `MDC.remove`。

**面试话术**：“启动事务提交后，`dispatchAfterCommit` 调 `executor.runPreDefense`。因为是从另一个 Bean 调，`@Async` 代理生效，请求线程立刻返回，Python 在任务线程里跑。事务不会传到任务线程，所以派发必须放在提交之后；否则任务线程可能看不到还没提交的任务行。MDC 也不会自动过去，我在执行器里手动 put/remove。”

**追问**：

- 如果 `runPreDefense` 被同类方法直接调？代理被绕过，变成同步执行，请求线程会一直等到 Python 结束。
- `@Async` 方法返回 `void`，异常会怎样？不会抛给调用方，必须自己 catch 并写终态；项目在 `executeAndWait` 里全捕获。
- 为什么不在事务里直接 `executor.runPreDefense`？事务还没提交，任务线程查不到任务行；回滚了也停不掉已经启动的进程。

### 6.4 ThreadLocal 与 MDC 泄漏

**八股原题**：ThreadLocal 为什么会内存泄漏？为什么用完要 `remove()`？

**背诵版**：ThreadLocalMap 的 key 是弱引用，value 是强引用；线程池的线程长期存活，如果不再 `remove`，value 会一直挂在线程上，造成泄漏，也会污染下一个任务。所以必须 `try/finally` 里 `remove()`。

**项目落点**：`RequestCorrelationFilter` 把 `requestId` 放进 MDC，`finally` 里 `MDC.remove("requestId")`；`PythonLddTaskExecutor` 把 `taskId/runId/attempt` 放进 MDC，`finally` 里逐个 remove。

**面试话术**：“线程池的线程是复用的，如果 MDC 不清理，下一个任务的日志会带上一个任务的 taskId，排查时会被误导；长期不清理还会让 ThreadLocalMap 的 value 一直挂着。所以两个入口都用 finally remove。”

**追问**：`InheritableThreadLocal` 能解决异步传递吗？只能在线程创建时继承一次；线程池的线程早就创建好了，后续任务不会重新继承，所以还是要手动设置。

### 6.5 中断与 `InterruptedException`

**八股原题**：`Thread.interrupt()` 到底做了什么？为什么 catch 到 `InterruptedException` 后有时要重新设置中断标志？

**背诵版**：`interrupt()` 只是把线程的中断标志置为 true；如果线程阻塞在 `sleep`、`wait`、`join`、`waitFor` 等可中断方法上，会抛 `InterruptedException` 并清除标志。捕获后如果不打算处理，应该 `Thread.currentThread().interrupt()` 恢复标志，让上层知道中断发生过。

**项目落点**：`PythonProcessWaiter.waitFor` 用 `process.waitFor(200ms)` 轮询；`ExecutorProcessGuard.ensureGone` 捕获 `InterruptedException` 后 `Thread.currentThread().interrupt()` 并退出等待。`PythonLddTaskExecutor` 捕获 `InterruptedException` 后恢复中断标志，再决定是否把任务标记失败。

**面试话术**：“等待 Python 退出时我不能无限阻塞，所以每 200 毫秒检查一次进程是否存活、是否取消、是否超时。线程被中断时，我先恢复中断标志，再走清理路径，避免上层丢失中断信号。”

**追问**：为什么不用 `Thread.stop()`？它会强制释放锁，可能让对象处于不一致状态，已经废弃；正确做法是协作式中断 + 进程销毁。

### 6.6 CAS、AtomicLong、volatile、synchronized 的边界

**八股原题**：volatile 能保证原子性吗？synchronized 和 CAS 有什么区别？

**背诵版**：volatile 只保证可见性和有序性，不保证复合操作原子性；`i++` 仍然要加锁或用 `AtomicInteger`。synchronized 是悲观锁，可能阻塞；CAS 是乐观锁，靠“比较并交换”重试，适合竞争不激烈的计数。CAS 有 ABA 问题，可以用版本号或 `AtomicStampedReference`。

**项目落点**：

- `TaskRuntimeMetrics` 用 `AtomicLong` 统计任务数、线程池数量、GPU 槽位数量，`incrementAndGet` 避免锁。
- `GpuLeaseBlockedProbe.lastProbeAt` 是 `volatile`，只用于让探测线程看到最新时间，不承担复合操作。
- `TaskOutboxRelay.relayOnce` 用 `synchronized` 防止本 JVM 内手动触发和定时触发同时跑。
- `GpuLeaseService` 的注释明确说：`synchronized` 或文件锁扛不住 `kill -9`，也协调不了两个进程，所以 GPU 归属必须用 MySQL 行 + fencing token。

**面试话术**：“单机防重复调度可以用 synchronized，但它只管一个 JVM；进程崩了锁就没了，多 JVM 也看不见。GPU 这种物理资源，我用 MySQL 单行租约加 fencing token：每次获取递增 token，续约和释放都带 token 条件，旧持有者不能覆盖新持有者。”

**追问**：CAS 自旋会不会把 CPU 打满？竞争激烈时会；所以计数用 `LongAdder` 更好，但项目指标量很小，`AtomicLong` 足够。

### 6.7 线程与进程：为什么 Java 只负责等，Python 单独跑

**八股原题**：线程和进程的区别？什么时候用多进程？

**背诵版**：线程共享进程的堆、方法区、文件描述符，切换开销小，但一个线程崩溃可能拖垮整个进程；进程有独立地址空间，隔离性好，崩溃不影响父进程，但创建和通信开销大。Python 有 GIL，CPU 密集任务用多进程才能真并行。

**项目落点**：`@Async("taskAsync")` 只是 Java 线程，负责等待和回写；真正的训练由 `ProcessBuilder` 启动的 Python 进程执行，适配器还可能再启动训练子进程。Java 通过 `request.json`、`progress.json`、`result.json` 和退出码与 Python 交互。

**面试话术**：“我没有用 JNI 把 PyTorch 塞进 JVM，而是让 Java 起一个 Python 进程。好处是环境隔离、崩溃隔离、进程身份可跟踪；代价是要自己管文件协议、超时、进程树和孤儿进程。对这个项目来说，隔离比调用开销更重要。”

**追问**：为什么不用 HTTP 让 Python 回调？会引入端口分配、鉴权、网络重试和生命周期耦合；文件协议可按 attempt 留档，Java 等进程退出后读结果更确定。

## 7. JVM（弱锚点，回答要诚实）

> 这一节先说明：项目没有配置 `-Xmx`、没有 GC 日志、没有自定义类加载器。JVM 题以通用知识为主，能挂到项目的地方不多，**不要编“做过 JVM 调优”**。

### 7.1 运行时内存区域怎么落到项目

**八股原题**：JVM 运行时内存分哪几块？哪些线程共享？

**背诵版**：线程共享堆和方法区（JDK 8 后是元空间），线程私有程序计数器、虚拟机栈、本地方法栈。堆放对象实例，栈放栈帧（局部变量表、操作数栈、动态链接、返回地址），元空间放类元数据、常量池、方法字节码。

**项目落点**：

- 堆：Spring Bean、`PreDefenseTask` 对象、`ResourceCatalogCache` 里的 JSON 字符串、`ConcurrentHashMap` 的节点。
- 虚拟机栈：每个 `taskAsync` 线程自己的局部变量，比如 `ExecutionContext`、`Process` 引用。
- 元空间：Spring、MyBatis、Jackson 加载的类；MyBatis Mapper 接口的代理类也在运行时生成。
- 真正跑训练的 PyTorch 内存在 Python 进程里，不属于 JVM 堆；Java 只持有 `Process` 句柄。

**面试话术**：“这个项目里 JVM 堆主要放 Spring Bean 和任务元数据，真正吃内存的是 Python 训练进程，不在 JVM 里。所以我不会把‘模型很大’说成 JVM 堆问题，排查时要先分清 JVM 和子进程。”

**追问**：为什么 `Process` 对象在堆里，但杀进程要用操作系统 API？`Process` 只是 Java 的句柄，实际进程由 OS 管理，`destroyForcibly` 最终调用 OS 的终止接口。

### 7.2 GC：项目没调，怎么答

**八股原题**：G1 和 CMS 有什么区别？什么时候触发 Full GC？

**背诵版**：G1 把堆分成大小相等的 Region，按回收收益优先回收，可以预测停顿时间；CMS 是并发标记清除，碎片多，JDK 9 后废弃，JDK 14 移除。Full GC 常见触发点：老年代空间不足、元空间不足、显式 `System.gc()`、晋升失败、并发模式失败。

**项目落点（弱）**：`pom.xml` 指定 Java 17，没有 `-XX` 参数；JDK 17 默认 G1。项目没有 GC 日志、没有堆 dump 配置。文档里的运行监控看的是任务、线程池、GPU、MySQL 账本，不是 JVM GC。

**面试话术**：“这个项目没有做 GC 调优。JDK 17 默认 G1，任务对象生命周期短，主要压力在 Python 进程和数据库，不在 JVM 堆。如果真出现频繁 Full GC，我会先看 `jstat -gcutil` 和堆 histogram，确认是大对象、缓存还是泄漏，再决定调堆或改代码，不会一上来背参数。”

**追问**：为什么不能背 `-Xmn`、`-XX:SurvivorRatio`？不同 JDK、不同收集器参数语义不同，且这个项目没有实践证据；背了容易被追问穿。

### 7.3 类加载与双亲委派

**八股原题**：双亲委派是什么？为什么需要？

**背诵版**：类加载请求先交给父加载器，父加载器加载不了才自己加载。好处是避免核心类被篡改、避免重复加载。破坏双亲委派的典型场景：SPI、Tomcat 的 WebAppClassLoader、OSGi、热部署。

**项目落点（弱）**：Spring Boot 启动用 `LaunchedURLClassLoader` 加载 fat jar 里的类；MyBatis Mapper 是 JDK 动态代理；Spring AOP 可能用 CGLIB 生成子类。项目没有自定义 ClassLoader、没有热部署。

**面试话术**：“项目没有自定义类加载器，我只讲通用流程：Bootstrap → Platform → App，Spring Boot 的 LaunchedURLClassLoader 负责嵌套 jar。MyBatis Mapper 是动态代理，不是类加载器隔离。”

**追问**：为什么 JDBC 驱动要用 `Class.forName`？SPI 机制下父加载器加载接口，子加载器加载实现，需要线程上下文类加载器；这是双亲委派的典型打破场景。

### 7.4 内存泄漏：项目里真正要防的三处

**八股原题**：Java 内存泄漏的常见原因？怎么排查？

**背诵版**：长生命周期集合持有短生命周期对象、ThreadLocal 不 remove、监听器/回调未注销、连接/流未关闭、缓存无上限、类加载器泄漏。排查用 `jmap -histo`、`jmap -dump` + MAT、`jstack` 看线程、`jstat` 看 GC。

**项目落点**：

- `MDC`/ThreadLocal：`RequestCorrelationFilter`、`PythonLddTaskExecutor` 都在 `finally` remove。
- `activeProcesses`：任务结束 `activeProcesses.remove(runId)`；取消后也要清。
- `localTokens/localLeases/pendingReleases`：释放、`forgetLocal`、重试成功后移除。
- 文件/进程句柄：`ProcessBuilder` 重定向到文件，`Process` 等待退出；导出/执行器有 artifact 清理策略。

**面试话术**：“这个项目最现实的泄漏不是业务对象，而是线程池线程上的 ThreadLocal 和没清掉的进程句柄。线程池线程活得很久，MDC 不 remove 会污染下一个任务；`activeProcesses` 不清，取消逻辑会拿到已经结束的进程。”

**追问**：`jmap -dump` 会影响线上吗？会 STW，生产要谨慎；先 `jmap -histo:live` 看类占比，必要时再 dump。

### 7.5 排查命令

**八股原题**：CPU 100% 怎么排查？线程卡死怎么排查？

**背诵版**：CPU 高先用 `top` 找进程，再 `top -Hp <pid>` 找线程，把线程号转十六进制，去 `jstack` 里找 `nid`；线程卡死看 `jstack` 的 `BLOCKED`/`WAITING`；内存看 `jstat`、`jmap`；GC 看 `jstat -gcutil`。

**项目落点**：这是排查手册，不是代码功能。项目文档的“运行监控”看线程池、GPU、Outbox；Java 进程排查仍用 JDK 工具。Windows 下用 `jps`、`jstack`、任务管理器；Linux 下用 `ps -ef`、`top -Hp`、`ss -lntp`。

**面试话术**：“我会先分清是 JVM 线程卡住还是 Python 进程卡住。JVM 卡住看 jstack 的线程状态和锁；Python 卡住看 `ps -ef` 的进程树和 `stdout.log/stderr.log`；端口问题看 `ss -lntp`。这个项目把 Python 日志按 attempt 落文件，就是为了事后能查。”

## 8. Spring / Spring Boot

### 8.1 IoC、DI 与构造器注入

**八股原题**：什么是 IoC 和 DI？为什么推荐构造器注入？

**背诵版**：IoC 是把对象的创建和依赖管理交给容器；DI 是容器把依赖注入进来。构造器注入把依赖声明为 `final`，对象创建即完整，依赖缺失启动就失败，便于单元测试，也能更早暴露循环依赖。

**项目落点**：`PreDefenseTaskCommandService`、`ResourceCatalogCache`、`TaskOutboxRelay` 等全部用构造器注入，字段 `final`。`TaskOutboxRelay` 的 `@Value` 参数也从构造器进。

**面试话术**：“这个项目所有 Service 都是构造器注入，依赖是 final。好处是单测可以直接 new，不用起 Spring；依赖缺失在启动时就报错，不会等到运行时 NPE。”

**追问**：字段注入有什么问题？不能 final、单测要反射、容易隐藏循环依赖、容器耦合更重。

### 8.2 Bean 作用域与无状态

**八股原题**：Spring Bean 默认作用域是什么？单例 Bean 线程安全吗？

**背诵版**：默认 singleton，容器里一个实例。单例 Bean 本身不保证线程安全；如果它有可变成员变量，多线程会竞争。无状态 Service 可以单例，状态应该放方法局部变量、请求作用域或数据库。

**项目落点**：`@Service`、`@Component` 默认单例。`PythonLddTaskExecutor` 有 `activeProcesses`、`canceledRuns` 这类共享状态，但用的是并发容器；`PreDefenseTaskCommandService` 本身没有可变成员，所有状态都在方法参数和数据库。

**面试话术**：“单例不等于线程安全。我的 Service 尽量无状态；执行器确实有共享的进程表，所以我用 ConcurrentHashMap，并且所有清理都在 finally。”

**追问**：`@Scope("prototype")` 什么时候用？有状态、短生命周期对象；但项目里没必要，任务状态在数据库，不在 Bean 里。

### 8.3 条件装配：为什么默认不连 RabbitMQ

**八股原题**：Spring Boot 自动配置的原理？`@ConditionalOnProperty` 有什么用？

**背诵版**：Spring Boot 通过 `@EnableAutoConfiguration`、`spring.factories`/`AutoConfiguration.imports` 加载自动配置类，再按 `@ConditionalOnClass`、`@ConditionalOnMissingBean`、`@ConditionalOnProperty` 等条件决定是否生效。`@ConditionalOnProperty` 按配置值决定 Bean 是否创建。

**项目落点**：`TaskOutboxRelay`、`RabbitDispatchConfiguration`、`DispatchMessageHandler`、`RabbitDispatchTransport` 都标了 `@ConditionalOnProperty(name = "security-model.dispatch.mode", havingValue = "rabbit")`；`RabbitDispatchConfiguration` 的监听容器还用 `@ConditionalOnExpression` 判断 `role=worker/all`。默认 `mode=db` 时，这些 Bean 根本不创建，也不会尝试连 Broker。

**面试话术**：“默认模式是 db，如果 Rabbit 的 Bean 无条件创建，应用启动就会去连 5672，没装 Rabbit 就起不来。用条件装配把整组 MQ Bean 隔离开，db 模式零依赖，rabbit 模式才装配。”

**追问**：`@ConditionalOnMissingBean` 有什么用？让用户自定义 Bean 覆盖自动配置的默认实现；项目里没有自定义覆盖场景。

### 8.4 AOP、事务代理与“自调用失效”

**八股原题**：`@Transactional` 的原理？什么情况下会失效？

**背诵版**：Spring 为 Bean 创建代理，代理在方法前后开启/提交/回滚事务。失效场景：同类自调用、private/final 方法、异常被 catch 掉、抛 checked 异常但没配 `rollbackFor`、切到另一个线程、Bean 不是 Spring 管理。

**项目落点**：`PreDefenseTaskCommandService.create(PreDefenseTaskCommand)` 内部调用 `create(command, null)`，两个方法都标了 `@Transactional`。这是典型的自调用：内层调用不走代理，但外层已经开了事务，所以内层加入同一个事务，不会新开一个。`start/retry/cancel` 都是外部 Controller 经代理调用。

**面试话术**：“`create(command)` 调 `create(command, null)` 是自调用，内层的 `@Transactional` 不会再经过代理；但外层方法已经开了事务，所以内层只是加入。如果外层没开事务，内层这个注解就不会生效。我知道这个坑，所以没有依赖内层注解去开新事务。”

**追问**：怎么让自调用生效？注入自己、`AopContext.currentProxy()`、拆到另一个 Bean；项目选择拆方法但由外层统一开事务，最简单。

### 8.5 传播行为：`REQUIRES_NEW` 和 `MANDATORY` 的真实用途

**八股原题**：Spring 事务有哪些传播行为？

**背诵版**：`REQUIRED` 默认，有事务加入，没有新建；`REQUIRES_NEW` 挂起当前事务，新建独立事务；`NESTED` 嵌套事务（保存点）；`SUPPORTS` 有就加入，没有就非事务；`NOT_SUPPORTED` 挂起事务；`MANDATORY` 必须在事务中，否则抛异常；`NEVER` 不能有事务。

**项目落点**：`IdempotencyRecordStore` 是传播行为的最佳样本：

- `insertNew` 用 `REQUIRES_NEW`：幂等 claim 必须先独立提交，并发的重复请求才能看到 `processing` 行。如果加入外层业务事务，别的请求看不到未提交行，唯一键会互相等待。
- `find` 用 `REQUIRES_NEW`：读已提交的幂等记录，不受当前事务快照影响。
- `markSucceeded` 用 `MANDATORY`：成功记录必须和业务写入在同一个事务里，一起提交或一起回滚。
- `delete` 用 `REQUIRES_NEW`：回滚清理要独立提交，否则回滚会把清理也回滚掉。

`GpuLeaseService` 的隔离用 `TransactionTemplate` 设 `PROPAGATION_REQUIRES_NEW`：外层启动事务马上要回滚，隔离决定必须活下来。

**面试话术**：“幂等 claim 用 REQUIRES_NEW，是为了让并发请求先看到 processing；成功记录用 MANDATORY，是为了和业务写入同生共死；回滚清理用 REQUIRES_NEW，是为了在外层回滚后仍然能删掉 claim。传播行为不是背概念，是控制‘哪些写入应该一起死’。”

**追问**：`REQUIRES_NEW` 会锁表吗？会占两个连接，外层事务挂起但连接不释放；高并发下要控制粒度。

### 8.6 事务同步器：`afterCommit` 与 `afterCompletion`

**八股原题**：Spring 事务提交后怎么执行回调？

**背诵版**：`TransactionSynchronizationManager.registerSynchronization` 注册 `TransactionSynchronization`，`afterCommit` 在提交成功后执行，`afterCompletion(status)` 在完成后执行（可判断回滚），`beforeCommit` 在提交前执行。它和事务绑定在同一线程。

**项目落点**：

- `AfterCommitTaskDispatcher.dispatch`：有活动事务就注册 `afterCommit`，没有就立即执行；保证 Python/线程池派发只在提交成功后发生。
- `ResourceCatalogCache.evict`：`afterCommit` 里递增 generation 并删缓存；避免事务还没提交就把缓存删了，读者又回填旧值。
- `RequestIdempotencyService.registerRollbackCleanup`：`afterCompletion` 判断 `STATUS_ROLLED_BACK`，删掉幂等 claim。
- `GpuLeaseService.scheduleQuarantine`：`afterCompletion` 后隔离 GPU 槽位，避免外层回滚把隔离也回滚。

**面试话术**：“`afterCommit` 解决‘提交后再做外部副作用’，`afterCompletion` 解决‘回滚后也要清理’。派发用前者，幂等 claim 清理和 GPU 隔离用后者。”

**追问**：`afterCommit` 里抛异常会回滚吗？不会，事务已经提交；只能记录日志/补偿。

### 8.7 全局异常与参数校验

**八股原题**：Spring MVC 怎么统一处理异常？

**背诵版**：`@RestControllerAdvice` + `@ExceptionHandler` 拦截 Controller 抛出的异常，返回统一 JSON；可以按异常类型映射不同 HTTP 状态。参数校验用 `@Valid` + JSR-303 注解，校验失败抛 `MethodArgumentNotValidException`。

**项目落点**：`ApiExceptionHandler` 把 `TaskCommandException`/`IllegalArgumentException`/校验异常映射 400，`ResourceNotFoundException` 404，`IdempotencyConflictException`/`ResourceConflictException` 409，`ExportFileUnavailableException` 410，`AccessDeniedException`/`AdminRequiredException` 403，兜底 `Exception` 500。`AuthController.LoginRequest` 用 `@NotBlank`。

**面试话术**：“业务异常带稳定 code，HTTP 状态只表达大类；前端既能用状态码做统一处理，也能用 code 做精确提示。500 只记日志，不把堆栈返回给前端。”

**追问**：为什么不用 200 + `{code: 500}`？会破坏 HTTP 语义，代理、监控、客户端重试都不好处理；项目只在业务错误体里保留 code。

### 8.8 Filter、Interceptor、AOP 的区别

**八股原题**：Filter、Interceptor、AOP 有什么区别？执行顺序是什么？

**背诵版**：Filter 属于 Servlet 容器，在 DispatcherServlet 之前，能拿到原始请求/响应；Interceptor 属于 Spring MVC，在 HandlerMapping 之后、Controller 之前；AOP 在 Bean 方法调用层，能拿到方法参数、注解、返回值。顺序大致是 Filter → Interceptor → Controller → AOP → Service。

**项目落点**：`RequestCorrelationFilter` 是 `OncePerRequestFilter`，`@Order(HIGHEST_PRECEDENCE)`，给每个请求加 `X-Request-Id` 和 MDC；`JwtAuthenticationFilter` 也是 Filter，被 `addFilterBefore` 插到 Spring Security 链里。项目没有自定义 HandlerInterceptor；事务/异步是 AOP。`SecurityConfig` 的 `SecurityFilterChain` 是责任链。

**面试话术**：“请求 id 要在最外层生成，后面所有日志才能带上，所以用 Filter；JWT 要在 Security 授权前解析身份，也用 Filter；事务和异步是 Bean 方法级，用 AOP。三层的生命周期不同，不能混。”

**追问**：Filter 里能注入 Spring Bean 吗？可以，Filter 本身交给 Spring 管理；但要注意过滤器执行时 Bean 的初始化顺序。

### 8.9 Spring Security 过滤链与 JWT

**八股原题**：Spring Security 的过滤链怎么工作？JWT 认证流程是什么？

**背诵版**：请求先过 `SecurityFilterChain` 里的过滤器，`AuthenticationFilter` 解析凭证，`AuthenticationManager` 认证，结果放进 `SecurityContextHolder`；授权阶段用 `AuthorizationManager` 检查权限。JWT 是无状态认证：服务端验签、解析 claims，不保存 Session。

**项目落点**：`SecurityConfig` 关 CSRF、设 `STATELESS`、放行 `/auth/login` 和健康检查、`/actuator/**` 要 ADMIN、其余要认证；401/403 分别由 `authenticationEntryPoint`/`accessDeniedHandler` 返回。`JwtAuthenticationFilter` 从 `Authorization: Bearer` 取 token，验签后**每次都回查 `sys_user`**，确认账号未删除、未禁用，再把 `AuthenticatedUser` 和 `ROLE_USER/ROLE_ADMIN` 放进 `SecurityContextHolder`。

**面试话术**：“JWT 只证明‘谁登录过’，不证明‘账号现在还有效’。token 默认 8 小时，如果管理员中途禁用账号，光信 token 会继续放行，所以我每次请求用 userId 回查一次 `sys_user`。代价是每请求一次主键读，收益是禁用/撤权立即生效。”

**追问**：为什么关 CSRF？CSRF 依赖浏览器自动带 Cookie；项目用 Authorization 头，不会自动带，所以关闭；但 localStorage 存 token 有 XSS 风险，这是另一个取舍。

### 8.10 定时任务与启动扩展点

**八股原题**：`@Scheduled` 的 fixedRate 和 fixedDelay 有什么区别？Spring Boot 启动后怎么做初始化？

**背诵版**：`fixedRate` 按固定频率触发，不管上一次是否跑完；`fixedDelay` 等上一次结束后再等固定时间；`cron` 按表达式。初始化可以用 `CommandLineRunner`、`ApplicationRunner`、`ApplicationReadyEvent` 或 `@PostConstruct`；需要依赖外部资源就绪时，优先 `ApplicationReadyEvent`。

**项目落点**：`TaskExecutorConfig` 配了 `ThreadPoolTaskScheduler`，池大小 4，线程名前缀 `security-model-scheduler-`；`TaskOutboxRelay.scheduledRelay` 每 3 秒 `fixedDelay` 扫 Outbox；`TaskRecoveryRunner` 监听 `ApplicationReadyEvent`，先拿 Worker 归属租约、做启动恢复，再启动消费者。

**面试话术**：“恢复不能在 `@PostConstruct` 做，那时数据库、Redis、Rabbit 可能还没就绪；放到 `ApplicationReadyEvent`，容器完全启动后再恢复。恢复没完成时 `SchedulingReadinessGate` 会拒绝新任务，避免一边恢复一边接单。”

**追问**：调度池为什么不用默认的单线程？Relay、取消扫描、恢复、GPU 心跳如果共用一个线程，一个慢任务会拖住其他所有定时任务。

## 9. MySQL

### 9.1 B+ 树、聚簇索引、二级索引

**八股原题**：为什么 MySQL 用 B+ 树不用 B 树/红黑树？聚簇索引和二级索引有什么区别？

**背诵版**：B+ 树非叶子只存索引，扇出大、树矮，磁盘 IO 少；叶子有链表，适合范围查询。InnoDB 主键是聚簇索引，叶子存整行；二级索引叶子存主键值，查非索引列要回表。覆盖索引只查索引列，不用回表。

**项目落点**：`sys_pre_defense` 主键 `task_id` 是聚簇索引；`idx_status`、`idx_dataset_id`、`idx_algorithm_id`、`idx_create_time`、`idx_owner_status(owner_user_id, status)` 是二级索引。任务列表按 owner + status 查，`idx_owner_status` 正好覆盖过滤条件；如果 `SELECT *`，还要回表取整行。

**面试话术**：“任务列表是‘当前用户 + 状态’过滤，所以我建了 `(owner_user_id, status)` 联合索引。如果只查 status，用不上这个索引的最左列；如果只查 owner，能用第一列。列表要展示整行，所以避免不了回表，但过滤阶段能先把范围缩小。”

**追问**：为什么不在 `status` 上建单独索引？`status` 只有 5 个值，区分度低，优化器可能全表扫；联合索引把 owner 放前面，区分度更高。

### 9.2 最左前缀与索引失效

**八股原题**：联合索引的最左前缀原则是什么？哪些情况索引失效？

**背诵版**：联合索引 `(a,b,c)` 能支持 `a`、`a,b`、`a,b,c` 的等值/范围组合；跳过 a 直接查 b 用不上。索引失效常见于：对索引列做函数/运算、隐式类型转换、前导模糊 `%x`、`OR` 两边没有都走索引、优化器认为全表更快。

**项目落点**：`idx_owner_status(owner_user_id, status)`；查询条件是 `owner_user_id = ? AND status = ?`，两列都等值，能完整使用。`idx_status` 单独存在，但区分度低。`task_name` 没有索引，创建时用 `selectCount` 判重，数据量大时会慢；当前数据量小，可接受。

**面试话术**：“联合索引我把 owner 放第一列，因为所有列表查询都先按 owner 过滤；status 放第二列做状态筛选。只查 status 的统计查询不会走这个索引，走 `idx_status` 或全表，具体看优化器。”

**追问**：`WHERE owner_user_id = ? ORDER BY create_time` 能走 `(owner_user_id, status)` 吗？过滤能走第一列，排序不能；需要 `(owner_user_id, create_time)` 才能避免 filesort。

### 9.3 事务、隔离级别与 MVCC

**八股原题**：事务的 ACID 是什么？MySQL 默认隔离级别？MVCC 怎么实现？

**背诵版**：ACID 是原子性、一致性、隔离性、持久性。InnoDB 默认 REPEATABLE READ。MVCC 靠每行的隐藏 `trx_id`、`roll_pointer` 和 undo log，加上 read view 判断版本可见性；普通 SELECT 是快照读，不加锁；`SELECT ... FOR UPDATE`、UPDATE、DELETE 是当前读，读最新版本并加锁。

**项目落点**：`PreDefenseTaskCommandService.start` 在同一个事务里写任务行、执行快照、GPU 租约、派发意图；要么全部提交，要么全部回滚。读详情用普通 SELECT，走快照读；启动/取消/重试用 `selectByIdForUpdate`，走当前读。

**面试话术**：“启动事务里我先 `FOR UPDATE` 锁任务行，再检查状态、写快照和意图。这里必须是当前读，不能靠快照读，否则两个请求都可能看到 pending。普通详情查询不需要锁，走 MVCC 快照读，不能让它阻塞写。”

**追问**：RR 能完全解决幻读吗？快照读靠 MVCC 看不到新插入；当前读靠 next-key lock 锁范围。但范围条件、唯一索引等值、索引选择都会影响锁范围，不能一句“解决了”概括。

### 9.4 行锁与条件更新（逐行）

**八股原题**：`SELECT ... FOR UPDATE` 锁什么？乐观锁和悲观锁怎么选？

**背诵版**：`FOR UPDATE` 是当前读，锁住符合条件的行，事务提交/回滚释放；主键等值命中通常是记录锁，范围或非唯一条件可能是 next-key lock（记录 + 间隙）。悲观锁先锁再改，冲突多时更稳；乐观锁用版本号/条件更新，冲突少时吞吐更高。

**项目落点一：锁任务行**

```sql
SELECT *
FROM sys_pre_defense
WHERE task_id = #{taskId}
FOR UPDATE
```

逐行解释：

1. `SELECT *`：要拿整行做状态判断和后续写入，所以查全列。
2. `WHERE task_id = #{taskId}`：主键等值，InnoDB 定位到唯一一行；唯一索引等值命中时退化为记录锁，不锁间隙。
3. `FOR UPDATE`：当前读，读最新已提交版本，并加排他锁；另一个事务再 `FOR UPDATE` 会等待。
4. 锁的生命周期：事务提交或回滚才释放，不是方法结束就释放。

**项目落点二：条件更新**

```sql
UPDATE sys_pre_defense
SET status = 'running',
    progress = 1,
    start_time = #{startTime},
    execution_snapshot = #{executionSnapshot},
    current_run_id = #{runId},
    current_attempt = #{attempt},
    update_time = NOW()
WHERE task_id = #{taskId}
  AND status = 'pending'
```

逐行解释：

1. `SET status='running'`：领取任务，进入运行态。
2. `progress=1`、`start_time`：给前端一个“已开始”的可见信号。
3. `execution_snapshot`：把本次请求、资源指纹、配额、租约冻结下来，后续排查按 attempt 追溯。
4. `current_run_id`、`current_attempt`：给这一轮一个唯一身份；迟到结果靠它挡住。
5. `WHERE task_id=?`：定位任务。
6. `AND status='pending'`：把前置条件放进 UPDATE，只有仍处于 pending 才能领取；影响行数 1 表示抢到，0 表示状态已变。
7. 这条 SQL 和前面的 `FOR UPDATE` 是双保险：行锁负责串行化，条件更新负责“即使锁没拦住，也不能让已经 running 的任务被再次领取”。

**为什么不用 `synchronized`**：只能锁一个 JVM；重启/多进程失效。**为什么不用版本号**：`status` 本身就是业务版本，`current_run_id` 是运行身份，再加 version 列是冗余。**为什么不用 Redis 锁**：锁过期、GC 停顿、时钟漂移都可能导致两个持有者；数据库行是唯一事实源。

**面试话术**：“抢任务我用两层：先 `FOR UPDATE` 把同一任务行的并发请求串行化，再用 `WHERE status='pending'` 的条件更新做最终裁决。第一个请求影响 1 行，第二个影响 0 行，直接抛‘状态已变化’。这样即使有人绕过锁，条件也不会让 running 被重复领取。”

### 9.4.1 启动任务时，事务里到底做了什么

这是整个项目最值得逐行走的一段。入口是 `PreDefenseTaskCommandService.start`，核心在 `launchTask`。`start` 标了 `@Transactional(rollbackFor = Exception.class)`，`launchTask` 是同类私有方法，运行在同一个事务里；这里不需要内层注解，因为外层已经开了事务。

| 步骤 | 代码动作 | 八股点 | 失败会怎样 |
| --- | --- | --- | --- |
| 1 | `readinessGate.isReady()` | 启动恢复 / 就绪门闩 | 直接拒绝，任务保持原状 |
| 2 | rabbit 模式检查 `writesOutbox()` | 角色约束 | 非 API 角色不能提交派发事务 |
| 3 | `requireLocalExecutionConfigured()` | 快速失败 | 脚本没配，在写库前就拒绝，任务不变 |
| 4 | `nextAttempt(...)` + `UUID` 生成 `runId` | 幂等身份 | 每次尝试唯一，旧结果靠它挡 |
| 5 | db 模式 `gpuLeaseService.acquire(...)` | 数据库租约 + fencing | 抢不到槽位，抛 `GPU_*`，事务回滚 |
| 6 | `buildExecutionRequest(...)` | DTO / 快照 | 参数不合法，回滚 |
| 7 | `appendExecutionSnapshot(...)` | JSON 审计快照 | 回滚，不留下半份快照 |
| 8 | `taskMapper.claimForExecution(...)` | 条件更新 / 行锁 | 影响 0 行 → 抛“状态已变化”，回滚 |
| 9 | `dispatchIntentService.createPending(...)` | 持久化派发意图 | 回滚，避免任务 running 但没有意图 |
| 10 | rabbit 模式 `taskOutboxService.createPending(...)` | Outbox / 本地事务 | 回滚，任务和消息都不存在 |
| 11 | 捕获异常 `forgetLocal(leaseToken)` | JVM 内存与 DB 分离 | DB 回滚租约行，内存心跳也要忘掉 |
| 12 | `afterCommitTaskDispatcher.dispatch(...)` | 事务同步 | 提交后才派发，避免任务线程看不到行 |

关键顺序解释：

- **先检查配置，再写库**：`requireLocalExecutionConfigured` 在 `nextAttempt/lease/snapshot/intent` 之前，脚本缺失时任务原样不动，不会出现“running 但没执行器”。
- **db 模式在事务里抢 GPU 租约**：租约行和任务行同事务，失败一起回滚；但 JVM 内存里的心跳注册表不在事务里，所以 catch 里必须 `forgetLocal`，否则会继续续一个已回滚的租约。
- **rabbit 模式不在 API 抢 GPU**：API 只写 Outbox，Worker 消费时才抢；否则消息在队列里等，GPU 被 API 白占。
- **意图和 Outbox 都在事务里**：任务 running、意图 pending、消息待发三者同生共死；Relay/恢复扫描才能按事实补派发。
- **派发在 afterCommit**：`dispatchAfterCommit` 注册到事务同步器，提交成功后才调 `executor.runPreDefense`；回滚时不会启动 Python。
- **执行池拒绝不是“没发生”**：`TaskDispatchCoordinator` 捕获拒绝异常后清 accepted、`releaseByRun` 释放租约、`failAndAbandon` 收敛任务；否则会留下 running + 占着 GPU 的僵尸任务。

**面试话术**：“这段顺序不是随便排的：配置检查放最前，保证失败不改状态；租约、快照、意图、Outbox 放同一事务，保证事实一致；派发放 afterCommit，保证任务线程能查到已提交的行；执行池拒绝时反向释放租约并收敛任务，保证不会留下占着 GPU 的 running。”

### 9.5 死锁与加锁顺序

**八股原题**：死锁怎么产生？怎么避免？

**背诵版**：两个事务互相持有对方需要的锁，循环等待。避免：固定加锁顺序、缩短事务、减少锁范围、用低隔离级别、加锁前一次定位。InnoDB 有死锁检测，会回滚其中一个事务。

**项目落点**：`PreDefenseTaskCommandService.delete` 先把 `taskIds` 去重、排序，再 `selectBatchForUpdate`，SQL 里也 `ORDER BY task_id`。注释写明：两个并发的多行删除如果顺序不同，会交叉等待。

**面试话术**：“批量删除我按 task_id 排序再加锁，所有事务的加锁顺序一致，就不会出现 A 等 B、B 等 A。死锁不能完全消灭，但可以把概率降到很低；真发生就让 InnoDB 回滚一个，业务层提示重试。”

**追问**：`ORDER BY` 能保证加锁顺序吗？`SELECT ... ORDER BY ... FOR UPDATE` 在索引有序扫描时按顺序加锁；如果优化器改走全表扫，顺序可能不保证，所以还要配合固定排序和短事务。

### 9.6 JSON 字段

**八股原题**：MySQL 的 JSON 类型怎么存？能直接建索引吗？

**背诵版**：JSON 列以二进制格式存储，写入时校验合法性；可以用 `JSON_EXTRACT`、`->`、`->>` 查询。不能直接对整个 JSON 建普通索引；要对某个路径建索引，用生成列（generated column）+ 索引，或 MySQL 8 的多值索引。

**项目落点**：`custom_params`、`cleaning_result`、`execution_snapshot` 都是 JSON 列。项目不在 SQL 里按 JSON 路径查询，而是整段读出来用 Jackson 解析；所以没有生成列索引。`custom_params` 的形状随算法变化，用 JSON 避免频繁加列；`execution_snapshot` 是审计快照，按 attempt 追加。

**面试话术**：“参数和快照的字段不固定，用 JSON 可以避免每加一个算法就改表；代价是数据库不能做字段级约束，校验放在 Java 的 `LddConfigurationPolicy`。如果以后要按某个参数筛选，我再加生成列和索引。”

**追问**：JSON 和 TEXT 有什么区别？JSON 会校验格式、有二进制优化和函数支持；TEXT 只是字符串，格式错误也能存。

### 9.7 连接池、慢查询、分页

**八股原题**：数据库连接池的作用？慢查询怎么优化？深分页为什么慢？

**背诵版**：连接池复用物理连接，避免频繁建连/断连，控制并发连接数保护数据库。慢查询先用 `EXPLAIN` 看 type、key、rows、Extra，再考虑索引、SQL 改写、分页、归档。深分页 `LIMIT 100000,20` 要扫描前 100020 行再丢弃，越翻越慢；可以用游标/延迟关联/覆盖索引。

**项目落点**：`application.yml` 没有显式 Hikari 配置，Spring Boot 默认最大连接数 10；MyBatis 配了 `default-statement-timeout: 5` 秒，防止一条慢 SQL 把请求线程拖死；`PaginationConfig` 注册 `PaginationInnerInterceptor(DbType.MYSQL)`，分页由插件生成 `LIMIT`。

**面试话术**：“这个项目是单机小规模，连接池用默认 10 就够；我给 MyBatis 设了 5 秒语句超时，慢 SQL 会直接失败而不是一直占连接。分页用 MyBatis-Plus 的物理分页，不做内存分页。”

**追问**：连接池越大越好吗？不是，连接会占数据库内存和线程，过大反而增加上下文切换；按 CPU/IO 和压测结果定。

### 9.8 redo、undo、binlog 与 Outbox 的关系

**八股原题**：redo log、undo log、binlog 有什么区别？

**背诵版**：redo log 是 InnoDB 的物理日志，WAL，保证崩溃恢复和持久性；undo log 是逻辑日志，保证回滚和 MVCC；binlog 是 Server 层的逻辑日志，记录变更，用于复制和审计。两阶段提交保证 redo 和 binlog 一致。

**项目落点**：Outbox 依赖 InnoDB 本地事务的原子性：任务行和 `sys_dispatch_outbox` 行在同一个事务里提交，redo 保证崩溃后两者要么都在、要么都不在；不会出现“任务提交了、消息没写”。这也是项目不用分布式事务的原因：单库本地事务 + Outbox 最终一致。

**面试话术**：“Outbox 的前提是任务和消息在同一个数据库事务里，redo 保证提交的原子性；如果放到两个库，就必须上分布式事务或两阶段提交，复杂度完全不一样。”

**追问**：binlog 能做 CDC 吗？可以，Canal/Debezium 订阅 binlog 投递；项目没有用，直接查 Outbox 表更简单。

### 9.9 外键与分库分表

**八股原题**：为什么不建议用外键？什么时候分库分表？

**背诵版**：外键能在数据库层保证引用完整性，但会增加写锁、影响插入性能、分库分表后跨库无法约束，所以互联网项目常把完整性放到应用层。分库分表用于单表数据量/连接数/写入量超过单机上限；代价是跨分片查询、分布式事务、全局 ID、扩容。

**项目落点**：`sys_pre_defense` 对 `dataset_id`、`algorithm_id`、`hyper_id`、`output_dataset_id` 都有外键，`ON DELETE RESTRICT`，防止删除仍被任务引用的资源；这是单库小规模下的正确选择。项目没有分库分表，所有查询都是单库。

**面试话术**：“这个项目是单机、数据量小，外键能帮我挡住误删数据集/算法，所以保留；如果以后分库，外键和跨库 JOIN 都要去掉，完整性改到应用层。”

**追问**：外键列要不要建索引？要，否则删除父行时可能全表扫子表；项目的外键列都有索引。

## 10. Redis

### 10.1 缓存旁路与 TTL

**八股原题**：Cache-Aside 是什么？缓存什么时候更新？

**背诵版**：读请求先查缓存，命中返回；未命中查数据库，再把结果写回缓存。写请求先更新数据库，再删除缓存（而不是更新缓存），让下一次读回填。缓存要有 TTL，作为一致性的最后兜底。

**项目落点**：`ResourceCatalogCache.loadThrough` 是读穿透：先读 generation，再读缓存；命中且 generation 未变就返回；未命中就调 loader 查 MySQL，再用 Lua 条件回填。TTL 是 5 分钟，generation key 的 TTL 是 1 天。缓存对象只有数据集列表、算法列表、超参列表这三类目录数据。

**面试话术**：“我只缓存读多写少的资源目录，不缓存任务状态、权限、租约。任务状态变化频繁且要求强一致，放缓存只会给自己找麻烦；目录数据 5 分钟 TTL，最坏情况旧 5 分钟，启动任务时还会再查一次权威行。”

**追问**：为什么是删除缓存不是更新缓存？并发写时更新缓存可能被旧值覆盖；删除让下一次读回填，配合 generation 更稳。

### 10.2 缓存一致性：afterCommit + generation + Lua（逐行）

**八股原题**：先更新数据库再删缓存，为什么还有不一致？怎么解决？

**背诵版**：经典竞态是：读请求缓存未命中，读到旧值；写请求更新数据库并删除缓存；读请求再把旧值写回缓存。解决办法：延迟双删、消息队列补偿、版本号/generation 条件回填、binlog 订阅。核心是让“旧读”不能覆盖“新删”。

**项目落点**：`ResourceCatalogCache.evict` 在事务提交后做两件事：`bumpGeneration(key)`（`INCR` 代次）和 `DEL key`。回填时先读 generation，查完数据库后用 Lua 比较 generation，只有没变才 `SET`。

```lua
local current = redis.call('GET', KEYS[1])          -- KEYS[1] = 代次 key
if current == false then current = '0' end          -- 不存在按 0 处理
if current == ARGV[2] then                          -- ARGV[2] = 回填前观察到的代次
  redis.call('SET', KEYS[2], ARGV[1], 'PX', ARGV[3])-- KEYS[2] = 数据 key；ARGV[1]=JSON；ARGV[3]=TTL 毫秒
  return 1
else
  return 0
end
```

逐行解释：

1. `GET KEYS[1]`：读当前代次。代次 key 是 `数据key + ":generation"`。
2. `current == false`：key 不存在时 Redis 返回 false，这里归一成 `'0'`。
3. `current == ARGV[2]`：比较“当前代次”和“读者回填前看到的代次”。相等说明这段时间没有失效发生。
4. `SET KEYS[2] ARGV[1] PX ARGV[3]`：写数据并设毫秒级 TTL，避免旧值永久存在。
5. `return 1/0`：1 表示回填成功，0 表示代次已变、拒绝回填。
6. 整个脚本在 Redis 里原子执行，不会被其他命令插队；不需要 `WATCH/MULTI`，也少一次网络往返。

竞态推演：

```text
读者 A：读 generation = 5
读者 A：读缓存 miss
读者 A：查 MySQL，拿到旧值
写者 B：更新 MySQL，提交
写者 B：afterCommit → INCR generation = 6 → DEL cache
读者 A：带 generation=5 回填
Lua：当前 6 != 5 → 拒绝 SET，旧值不会写回
```

反过来，如果读者 A 在 B 删除之前就 SET 了，B 的 `DEL` 会把它删掉；两种顺序都覆盖。

**面试话术**：“普通‘先删缓存’挡不住慢读者回填。我给每个 key 加一个 generation，失效时先递增再删；回填用 Lua 比较代次，只有代次没变才写。这样旧读要么被删除，要么被代次拒绝。”

**追问**：为什么不用 `SETNX`？`SETNX` 只能防“key 不存在”，防不了“key 已被新值占用但读者拿的是旧值”；generation 比较的是版本，不是存在性。

### 10.3 穿透、击穿、雪崩：项目做了什么、没做什么

**八股原题**：缓存穿透、击穿、雪崩分别是什么？怎么解决？

**背诵版**：穿透是查不存在的数据，缓存永远不命中，请求打到数据库；解决：空值缓存、布隆过滤器、参数校验。击穿是热点 key 过期瞬间大量请求打到数据库；解决：互斥重建、逻辑过期、热点不过期。雪崩是大量 key 同时过期或 Redis 宕机；解决：随机 TTL、多级缓存、熔断降级、Redis 高可用。

**项目落点（诚实版）**：

- 做了：TTL、Redis 异常回源 MySQL、指标记 degraded、启动任务时再查权威行。
- 没做：空值缓存、布隆过滤器、互斥重建、随机 TTL 抖动、Redis 集群/哨兵。
- 风险可控的原因：只缓存 3 类目录 key，loader 是一条简单的 MySQL 列表查询；即使全部失效，回源压力也可控。

**面试话术**：“这个项目没有把穿透、击穿、雪崩的全套方案都上，因为缓存的是 3 类低频变化的目录数据，回源成本低。我做了 TTL 和故障降级，保证 Redis 挂了业务能跑；如果以后目录查询变重，我会先加空值缓存和互斥重建，再加随机 TTL。”

**追问**：为什么不做布隆过滤器？数据集 ID 是数据库自增的，非法 ID 在校验层就会被拒；布隆过滤器会引入额外的数据同步和误判，当前收益不高。

### 10.4 降级、单线程与数据结构

**八股原题**：Redis 为什么快？单线程模型是什么意思？

**背诵版**：Redis 基于内存、IO 多路复用、单线程执行命令，避免锁和上下文切换；单线程指“命令执行”串行，网络 IO 可以是多线程。慢命令会阻塞所有请求，所以不要在生产跑 `KEYS *`、大 Lua、大集合全量操作。

**项目落点**：`ResourceCatalogCache` 的每个 Redis 操作都包了 `try/catch RuntimeException`，失败只记 debug 和 degraded 指标，然后回源 MySQL；`StringRedisTemplate` 用 String 序列化，JSON 由 Jackson 手动读写；generation 用 `INCR`；知识检索用 Redis 8 vector set 的 `VADD/VSIM`，失败回退词法排序。

**面试话术**：“缓存的所有异常我都吞掉并降级，因为缓存不是事实源；Redis 挂了最多是慢，不能把资源列表打成 500。Lua 只做一次 GET 比较和一次 SET，很短，不会阻塞 Redis。”

**追问**：为什么用 `StringRedisTemplate` 不用 `RedisTemplate`？String 序列化可读、跨语言、调试方便；JDK 序列化有版本和安全隐患。

### 10.5 持久化与分布式锁

**八股原题**：Redis 持久化有哪几种？Redis 分布式锁怎么实现？

**背诵版**：RDB 是快照，恢复快但可能丢最后一次；AOF 是追加日志，按 `everysec`/`always` 刷盘，丢得少但文件大；生产常混合使用。分布式锁用 `SET key value NX PX ttl` 抢锁，Lua 比较 value 再删，防止误删别人的锁；Redisson 用 watchdog 续期。

**项目落点**：Redis 没有配置 RDB/AOF，因为它只是缓存，丢了从 MySQL 重建。分布式锁没有用 Redis：GPU 单槽用 `sys_gpu_lease` 行 + `fencing_token`，每次获取递增 token，续约/释放都带 token 条件；进程崩溃后租约过期，恢复流程按任务身份和进程证据处理，确认不了就隔离槽位。

**面试话术**：“Redis 锁最大的问题是过期和停顿导致的‘两个持有者’，而 GPU 是不能同时跑两个训练的。所以我用数据库行做租约，加 fencing token 防旧持有者复活；Redis 只做缓存，不承担正确性。”

**追问**：那 Redis 锁是不是没用？不是，适合允许偶尔失效的短临界区；GPU 这种物理资源不适合。

### 10.6 知识向量：Redis 只做相似度索引

**八股原题**：向量检索是什么？Redis 能做向量库吗？

**背诵版**：向量检索把文本/图片编码成向量，用余弦相似度或内积找最近邻；常见索引有 HNSW、IVF。Redis 8 提供 vector set，支持 `VADD`/`VSIM`，适合小规模、低延迟场景；大规模还是专用向量库。

**项目落点**：`KnowledgeVectorStore` 用 `VADD` 写入 chunk 向量，`SETATTR` 带 `visibility/owner/documentId`；`VSIM` 带 `FILTER`，先按可见性过滤再返回候选；最终引用仍要经 MySQL/Java 的 ACL 校验。Redis 不可用或命令失败时，回退 `KnowledgeRanker` 的词法检索。

**面试话术**：“Redis 在这里只是相似度索引，不是权限系统。候选先按 visibility/owner 过滤，最终能不能引用还要后端校验；Redis 挂了就回退词法检索，不影响主链路。”

**追问**：为什么不用 ES？当前知识库规模小，Redis 已经在项目里，少一个组件；规模大了再换专用向量库。

## 11. RabbitMQ 与 Outbox

### 11.1 为什么单机还要 MQ：先把问题说清楚

**八股原题**：为什么要用消息队列？MQ 解决了什么问题？

**背诵版**：MQ 常见作用：解耦、异步、削峰、广播。代价是系统复杂度上升：消息丢失、重复、顺序、积压、一致性问题都要自己处理。

**项目落点**：仓库默认 `dispatch.mode=rabbit`，同一事务写 Outbox，Relay 发布到本机真实 Broker，Worker 消费并执行；`db` 是显式回退，事务提交后由 API 进程的 `taskAsync` 线程池直接执行。两条链路共用任务/意图/快照/Python 协议，项目不是为了削峰，而是为了验证生产级的派发边界：API 和 Worker 分离、消息持久化、发布确认、消费重投。

**面试话术**：“这个项目单机也能跑，默认 rabbit 模式用本机真实 Broker；也可以显式切 db 回退，不依赖 MQ。做 rabbit 是为了把‘派发’这件事的故障边界跑通：发布确认、路由失败、重复投递、消费 ACK 丢失。它不是拿内存队列假装 MQ，Broker 是真的。”

**追问**：单机 MQ 有什么意义？验证代码在真实 Broker 下的行为；以后拆进程/多机时，协议已经 proven。

### 11.2 Outbox：解决“数据库成功、消息丢了”

**八股原题**：本地消息表 / Outbox 是什么？解决什么问题？

**背诵版**：业务写库和发消息是两个系统，直接双写会出现“库成功、消息失败”或“消息先发、事务回滚”。Outbox 把待发消息和业务变更放在同一个本地事务里写一张表，再由独立的 Relay 扫描、发布、标记；消费端幂等，整体达到最终一致。

**项目落点**：`TaskOutboxService.createPending` 在启动事务里写 `sys_dispatch_outbox`；`TaskOutboxRelay` 定时扫描 `new/failed` 行，claim 成 `publishing`，事务外发布，再按 `claim_token` 条件写 `published`。任务行、快照、意图、Outbox 同事务提交。

**面试话术**：“Outbox 的关键不是 MQ，是本地事务：任务和消息在同一张库、同一个事务里，redo 保证要么都提交、要么都不提交。Relay 只负责把已经提交的意图送出去，送失败就重试，不会影响任务事实。”

**追问**：Outbox 表会不会越来越大？会，需要归档/清理；项目当前按状态和 `next_at` 查询，数据量小，后续可以按 `published_at` 归档。

### 11.3 可靠性分段防线

**八股原题**：MQ 怎么保证消息不丢？

**背诵版**：分四段看：生产者确认（confirm/事务）、Broker 持久化（exchange/queue durable、消息 persistent）、消费者手动 ACK、业务端幂等/对账。任何一段都可能丢，所以要做端到端对账/补偿。

**项目落点**：

| 环节 | 机制 | 代码 |
| --- | --- | --- |
| 业务库 → Outbox | 同一个 MySQL 事务 | `TaskOutboxService.createPending` |
| Relay → Broker | `confirmSelect` + `waitForConfirms` + `mandatory` | `RabbitDispatchTransport.send` |
| Broker 存储 | durable exchange/queue + `deliveryMode(2)` | `RabbitDispatchConfiguration`、`RabbitDispatchTransport` |
| Broker → Worker | 手动 ACK + `prefetch=1` | `DispatchMessageListener`、`application.yml` |
| Worker 业务 | 消费账本 + 任务身份条件 | `TaskDispatchConsumptionService`、`DispatchMessageHandler` |

**面试话术**：“我不说‘MQ 保证不丢’，而是说每一段做了什么：生产端 confirm、Broker durable、消费端手动 ACK、业务端消费账本。任何一段失败，都能从 MySQL 的 Outbox 或消费账本找到证据。”

**追问**：confirm 成功就一定不丢吗？confirm 只说明 Broker 接收了；还要看队列是否持久化、消息是否持久化、磁盘是否刷盘。项目把 `deliveryMode=2`、durable 队列都配了。

### 11.4 Relay 逐行：为什么发布放在事务外

**八股原题**：为什么不能在数据库事务里做 RPC/发消息？

**背诵版**：网络调用耗时不可控，长事务会一直持有行锁/连接，拖垮数据库；而且外部调用成功、事务回滚时无法撤回。正确做法是“短事务写状态，事务外做副作用，再做条件确认”。

**项目落点**：`TaskOutboxRelay.relayOnce`（节选，省略指标计时和异常分类细节）。

```java
public synchronized int relayOnce() {
    if (!runtimePolicy.runsRelay()) return 0;                 // 只有 API/relay 角色才跑
    LocalDateTime now = LocalDateTime.now();
    metrics.count(EXPIRED_CLAIMS, outboxService.reclaimExpired(now)); // 回收过期 publishing
    List<DispatchOutbox> claimed = outboxService.claimBatch(    // 短事务：抢一批
            now, relayOwner, batchSize, claimSeconds);
    int published = 0;
    for (DispatchOutbox outbox : claimed) {
        if (!outboxService.renewClaim(outbox, LocalDateTime.now(), claimSeconds)) {
            metrics.count(STALE_CLAIM);
            continue;                                          // 租约已被别人拿走，跳过
        }
        DispatchEvent event = null;
        try {
            event = outboxService.readEvent(outbox.getPayloadJson()); // 校验 schema/字段
            transport.publish(event, outbox.getPayloadJson());        // 事务外发布，可能超时
        } catch (RuntimeException exception) {
            recordFailure(outbox, event, exception);                  // 退避/死亡
            continue;
        }
        if (outboxService.markPublished(outbox, LocalDateTime.now())) { // 带 claimToken 条件
            published++;
        } else {
            metrics.count(STALE_CLAIM);                               // 旧确认不能覆盖新 claim
        }
    }
    return published;
}
```

逐行解释：

1. `runsRelay()`：只有 API/relay 角色才扫 Outbox，Worker 不抢发布。
2. `reclaimExpired`：把 claim 过期的 `publishing` 行回收成可重试，处理 Relay 崩溃。
3. `claimBatch`：短事务里把候选行改成 `publishing`，写 `claim_owner/claim_token/claim_until`；抢不到的行留给别人。
4. `renewClaim`：发布前续租，防止发布过程中 claim 过期被别人抢走。
5. `readEvent`：校验 `schemaVersion`、`messageId`、`taskId`、`runId`、`attempt`、`eventType`，不合法直接失败。
6. `transport.publish`：**在事务外**做网络 IO；即使超时，也不能让数据库事务一直开着。
7. `markPublished`：带 `claim_token` 条件更新；如果 token 已变，说明这行已被新 owner 接管，旧确认不能覆盖。
8. `recordFailure`：不可路由或超过最大次数 → `dead` 并收敛任务；否则按 5s/30s/120s 退避重试。

**面试话术**：“Relay 的写法是‘短事务抢行、事务外发布、条件写回’。发布可能超时，所以不能让事务包着网络；抢行用 claim token，旧 Relay 醒来也不能把新 owner 的 `publishing` 改成 `published`。”

**追问**：Relay 发布成功、写 `published` 前崩了？行还是 `publishing`，claim 过期后被回收，重新发布同一个 `messageId`；消费端账本会把它当重复消息。

### 11.5 消费者幂等：为什么不会启动两个 Python

**八股原题**：MQ 怎么保证不重复消费？Exactly-once 能做到吗？

**背诵版**：Broker 只能保证 at-least-once；重复不可避免。Exactly-once 需要生产、存储、消费端到端事务，代价极高。工程做法是“至少一次 + 消费端幂等”：唯一键、状态机、去重表、条件更新。

**项目落点**：`sys_dispatch_consumption` 对 `message_id` 建唯一键；`TaskDispatchConsumptionService.claim` 先尝试插入 `processing`，唯一键冲突时读已有行：

- `terminal` → `DUPLICATE`，直接 ACK，不再执行。
- 未过期 `processing` → `IN_PROGRESS`，延迟重投，不抢。
- 已过期 `processing` → 条件抢占，抢到才执行。

执行前 `DispatchMessageHandler` 还会检查：任务 `runId/attempt` 是否匹配、状态是否 `running`、意图是否 `pending`、本地是否已有 accepted 进程。任何一项不满足，走 stale/uncertain 收敛，不启动第二条执行路径。

**面试话术**：“我不承诺 exactly-once。Broker 重投时，消费账本先看 messageId：terminal 直接 ACK；processing 未过期就延迟重投；过期才条件抢占。真正启动前还要检查任务身份和本地 accepted 标记，避免同一 attempt 起两个 Python。”

**重复场景表**：

| 场景 | 结果 | 依据 |
| --- | --- | --- |
| Worker 写完终态、ACK 丢了 | Broker 重投，账本 terminal → duplicate → ACK | `sys_dispatch_consumption` |
| Worker 刚插 processing 就崩 | claim 过期，重投可抢占 | `claim_until` |
| Worker 还在跑，重复投递到同一 JVM | `isLocallyAccepted` 为 true，重复消息直接 ACK | `AttemptProcessRegistry` |
| 消息重复但任务已进入下一轮 | `runId/attempt` 不匹配，stale 收敛 | `AttemptTerminalState` |
| 发布确认成功、Relay 未标记 | Outbox 重新发布同一 messageId，消费端去重 | `uk_dispatch_outbox_message` |

**追问**：消费账本自己会不会重复？`message_id` 唯一键 + `claim_token` 条件更新，重复插入由数据库兜底。

### 11.6 延迟队列：TTL + DLX，不用 `nack requeue` 热循环

**八股原题**：RabbitMQ 怎么实现延迟消息？死信队列是什么？

**背诵版**：RabbitMQ 没有原生任意延迟，常用 TTL + DLX：消息发到带 TTL 的队列，过期后死信到目标交换机；或者用延迟插件。死信队列接收被拒绝、过期、超过长度限制的消息，用于隔离和排查。

**项目落点**：`RabbitDispatchConfiguration` 建了 `retry.5s/30s/120s` 三个 durable 队列，设 `ttl` 和 `deadLetterExchange` 指回主 exchange、`deadLetterRoutingKey` 指回主队列；`RabbitDispatchTransport.publishRetryAfter` 发到默认 exchange、routingKey 就是队列名。主队列和 DLQ 都 durable，主队列绑定 DLX。

**面试话术**：“重试我不做 `basicNack(requeue=true)` 立刻回队，那会热循环打满 CPU 和日志。我把消息发到 5s/30s/120s 的 TTL 队列，过期后由 DLX 送回主队列；等待期间不占消费者线程。”

**追问**：TTL 队列里消息过期顺序？RabbitMQ 只保证队头过期，队列是 FIFO；不同延迟用不同队列，避免队头阻塞。

### 11.7 死信、重试耗尽与积压

**八股原题**：消息重试次数怎么控制？死信队列满了怎么办？

**背诵版**：用 `x-retry-count` 或消费账本记录次数，超过上限就停止重试，落死信/失败表，并让业务状态收敛。死信队列要监控和告警，定期清理/重放；它只是索引，不是事实源。

**项目落点**：`DispatchMessageHandler.retry` 在 `retryCount >= maxRetries` 时，先把任务失败、意图 abandon、消费账本 terminal，再 `outboxService.markDeadByMessageId`，最后尝试 `publishDead`；DLQ 发布失败只告警，因为任务已经收敛。`DispatchOperationsService` 暴露 outbox backlog、oldest unpublished 等指标。

**面试话术**：“重试耗尽时我先收敛业务事实，再发 DLQ；即使 DLQ 发失败，任务也不会永远 running。DLQ 只是排查索引，真正的状态在 MySQL。”

**追问**：积压怎么处理？先看是生产太快还是消费太慢；扩容消费者会破坏顺序/重复，需要按 taskId 分区；项目单消费者，优先查 Python/GPU 瓶颈。

### 11.8 db 与 rabbit 的本质区别

**八股原题**：本地线程池和 MQ 派发有什么区别？

**背诵版**：本地线程池在同一个 JVM，提交快、部署简单，但进程崩溃会丢在途任务，无法跨机；MQ 把派发持久化，支持跨进程/跨机、确认/重投，但引入 Broker 运维和重复消费。

**项目落点**：`DispatchRuntimePolicy`：

- `db`：提交后 `AfterCommitTaskDispatcher` → `TaskDispatchCoordinator.dispatchAfterCommit` → `taskAsync` 线程池 → `PythonLddTaskExecutor`。
- `rabbit`：同事务写 Outbox → Relay 发 Broker → Worker 消费 → 手动 ACK；API 不启动 Python，Worker 自己拿 GPU 租约。

两者共用任务表、意图、快照、Python 协议和 MySQL 事实源；`db` 不是假队列，`rabbit` 也不是把任务状态搬到 MQ。

**面试话术**：“db 和 rabbit 不是‘有没有 MQ’的区别，是‘派发边界’的区别。db 的边界是 JVM 线程池，rabbit 的边界是 Broker + Worker。两者都以 MySQL 为事实源，所以切换模式不用改业务状态机。”

**追问**：rabbit 模式下 API 挂了会怎样？Outbox 已提交，Relay 恢复后继续发；Worker 恢复后按消费账本和任务身份决定是否执行。

## 12. HTTP、网络与安全

### 12.1 HTTP 状态码：项目里每个码都有出处

**八股原题**：常用 HTTP 状态码有哪些？401 和 403 有什么区别？

**背诵版**：2xx 成功，3xx 重定向，4xx 客户端错误，5xx 服务端错误。401 是未认证（不知道你是谁），403 是已认证但无权限（知道你是谁，但不许）。409 冲突，410 资源曾经存在但已不可用，422 语义错误。

**项目落点**：

| 状态码 | 场景 | 代码 |
| --- | --- | --- |
| 201 | 创建任务成功 | `PreDefenseTaskController.create` 返回 `IdempotencyResult(201, ...)` |
| 200 | 启动/重试成功 | `start/retry` 返回 200 |
| 204 | 删除、登出成功 | `delete`、`AuthController.logout` |
| 400 | 业务校验失败、参数非法 | `TaskCommandException`、`IllegalArgumentException`、校验异常 |
| 401 | 未带/无效 token | `SecurityConfig.authenticationEntryPoint` |
| 403 | 非 owner、非管理员 | `TaskAccessGuard`、`AdminRequiredException` |
| 404 | 资源不存在 | `ResourceNotFoundException` |
| 409 | 幂等键冲突、资源冲突 | `IdempotencyConflictException`、`ResourceConflictException` |
| 410 | 导出 ZIP 不可用、助手确认过期 | `ExportFileUnavailableException`、`AssistantException(GONE)` |
| 500 | 未处理异常 | `ApiExceptionHandler.handle` |

**面试话术**：“创建返回 201，是因为资源真的建好了；启动是动作，返回 200；删除/登出没有响应体，返回 204；幂等键复用返回 409；ZIP 记录还在但文件没了，返回 410，让前端知道‘不是没权限，是产物失效了’。”

**追问**：为什么不用 400 统一所有业务错误？前端和监控无法区分冲突、未找到、文件失效；HTTP 状态是第一层语义，body 里的 code 是第二层。

### 12.2 幂等：HTTP 方法幂等 ≠ 业务幂等

**八股原题**：哪些 HTTP 方法是幂等的？POST 怎么实现幂等？

**背诵版**：GET/HEAD/PUT/DELETE 幂等，POST 不幂等。业务幂等常用幂等键：客户端生成唯一 key，服务端记录 key + 请求哈希 + 响应；同 key 同请求重放响应，同 key 不同请求拒绝。

**项目落点**：`PreDefenseTaskController` 从 `Idempotency-Key` 头取 key，交给 `RequestIdempotencyService.execute`；表 `sys_request_idempotency` 唯一键是 `(owner_user_id, operation, idempotency_key)`，记录 `request_hash`、`status`、`response_code/body`、24 小时过期。

`execute` 流程：

1. key 为空 → 直接执行业务，不做幂等。
2. key 长度 1–128，否则 400。
3. 按 owner + operation + key 查记录；没有就 `REQUIRES_NEW` 插入 `processing`，唯一键冲突就重新查。
4. 请求哈希不一致 → 409 `IDEMPOTENCY_KEY_REUSED`。
5. `succeeded` → 直接重放保存的响应。
6. `failed` → 409 `REQUEST_REQUIRES_RECONCILIATION`，要求人工核对。
7. `processing` 且本次抢到 → 执行业务；没抢到 → 409 `REQUEST_IN_PROGRESS`。
8. 业务成功 → `markSucceeded` 与业务同事务；业务异常 → 删除 claim（新事务），允许重试。

**三种保护不要混**：

| 问题 | 机制 | 代码 |
| --- | --- | --- |
| 同一个请求重发 | 幂等键 + 请求哈希 + 响应重放 | `RequestIdempotencyService` |
| 不同请求抢同一个任务 | 行锁 + `WHERE status='pending'` | `selectByIdForUpdate`、`claimForExecution` |
| 旧一轮结果晚到 | `current_run_id` + `status='running'` 条件 | `updateResultForRun`、`finishForRun` |

**面试话术**：“幂等键解决‘同一个请求重复提交’，行锁解决‘不同请求抢同一个任务’，runId 条件解决‘旧结果晚到’。三个问题长得很像，但保护对象不同，不能只用一个方案。”

**追问**：为什么幂等记录要 24 小时过期？防止表无限增长；过期后同一个 key 会被当成新请求，所以客户端要在业务有效期内复用 key。

### 12.3 JWT 与 BCrypt

**八股原题**：JWT 的结构是什么？JWT 能撤销吗？密码为什么要加盐哈希？

**背诵版**：JWT 是 `header.payload.signature` 三段 Base64URL；header 声明算法，payload 放 claims，signature 用密钥对前两段签名。JWT 本身无状态，签发后到期前都有效，撤销需要黑名单/短过期/版本号。密码用 BCrypt/Argon2 加盐慢哈希，不能明文或普通 MD5。

**项目落点**：`JwtTokenService` 用 `Keys.hmacShaKeyFor(secret)`（HS256，secret 至少 32 字节），claims 放 `sub=username`、`userId`、`adm`，默认 8 小时过期。`JwtAuthenticationFilter` 验签后回查 `sys_user`，确认账号未删除、`enabled=true`，再把 `ROLE_USER/ROLE_ADMIN` 放进 `SecurityContextHolder`。`AuthController` 用 `BCryptPasswordEncoder.matches` 校验密码。

**面试话术**：“JWT 只证明签名和过期时间，不证明账号现在仍有效。token 8 小时，如果管理员中途禁用账号，光信 token 会继续放行，所以我每次请求用 userId 回查一次 `sys_user`。这是无状态和可撤销之间的取舍。”

**追问**：为什么不用 Session？API 无状态、跨端简单；代价是撤销和每请求查库。BCrypt 为什么慢？故意增加计算成本，抵御离线暴力破解；cost 越高越安全也越耗 CPU。

### 12.4 CSRF、XSS 与 CORS

**八股原题**：CSRF 和 XSS 有什么区别？CORS 怎么工作？

**背诵版**：CSRF 是借用户已登录的 Cookie 发请求；XSS 是把恶意脚本注入页面，偷 Cookie/token。CORS 是浏览器的跨源资源共享机制，服务端用 `Access-Control-Allow-*` 响应头决定是否放行；简单请求直接发，非简单请求先 OPTIONS 预检。同源是协议 + 域名 + 端口都相同。

**项目落点**：`SecurityConfig` 关闭 CSRF，因为认证用 `Authorization: Bearer`，不依赖浏览器自动带的 Cookie；token 存在 `localStorage`，axios 请求拦截器手动加头。开发期 Vite 把 `/api`、`/auth` 代理到 `http://localhost:8100`，浏览器看到的是同源，所以后端不需要 CORS 配置；生产由静态服务器同源托管。

**面试话术**：“关 CSRF 不是因为 CSRF 不重要，而是这个项目不用 Cookie 认证，跨站请求不会自动带 Authorization 头。真正的风险变成 XSS：脚本一旦能读 localStorage，就能偷 token。所以前端要转义、后端要不信任前端输入；项目没有上 CSP，这是可以改进的点。”

**追问**：如果前后端分开部署怎么办？后端配 `CorsConfiguration`，明确 allowedOrigins/methods/headers，不要用 `*` 配 credentials；或者继续用网关同源代理。

### 12.5 为什么 Java 和 Python 不走 TCP/HTTP

**八股原题**：TCP 三次握手/四次挥手是什么？为什么不用 HTTP 回调？

**背诵版**：TCP 三次握手同步序列号、确认双方收发能力；四次挥手因为 TCP 全双工，两个方向要分别关闭。HTTP 是应用层协议，基于 TCP，适合请求-响应；长任务回调还要考虑端口、鉴权、重试、幂等。

**项目落点（反八股）**：Java 和 Python 在同一台机器，`ProcessBuilder` 启动进程，通过 `request.json`、`progress.json`、`result.json` 和退出码交互，不走 socket。这样没有端口分配、没有网络鉴权、没有重试；Java 等进程退出后读结果，确定性更高。

**面试话术**：“这个项目 Java 和 Python 不走 TCP，走本地文件和进程。不是我不会写 HTTP 回调，而是回调会引入端口、鉴权、网络重试和生命周期耦合；文件协议可以按 attempt 留档，进程退出就是明确的完成信号。浏览器到 Java 那段仍然是 HTTP/TCP，由 Tomcat 处理。”

**追问**：文件协议有什么缺点？只能同机、需要清理、不能流式传输大结果；项目的结果是 JSON 和小文件，可接受。

### 12.6 日志为什么用轮询，不用 WebSocket/SSE

**八股原题**：轮询、SSE、WebSocket 有什么区别？

**背诵版**：轮询是客户端定时请求，简单、无状态、可恢复，但实时性差、请求多；SSE 是服务端单向推送，基于 HTTP，自动重连；WebSocket 是全双工，实时性最好，但要维护连接、心跳、重连、扩容。

**项目落点**：`PreDefenseLogQueryService.getLogs` 接收 `offsets`，用 `RandomAccessFile` 从上次字节偏移继续读，最多 256KB，返回新 offset；前端下次带新 offset 再请求。日志是追加文件，按偏移读不会重复。

**面试话术**：“日志是追加文件，用 offset 轮询最合适：无状态、可恢复、刷新页面也能从上次位置继续；WebSocket 要维护连接和重连，收益不大。实时性要求高再上 SSE。”

**追问**：文件被截断/轮转怎么办？前端发现 offset 大于文件大小就 reset 从 0 读；项目返回的 `reset` 标志就是干这个的。

## 13. 操作系统与进程

### 13.1 进程与线程：为什么 Python 要单独起进程

**八股原题**：进程和线程的区别？上下文切换的代价是什么？

**背诵版**：进程有独立地址空间、页表、文件描述符，隔离性好；线程共享进程资源，切换只保存寄存器/栈，开销小。进程切换要换页表、刷 TLB，代价更大；线程崩溃可能拖垮进程，进程崩溃一般不影响父进程。

**项目落点**：Java 用 `taskAsync` 线程等待，Python 用 `ProcessBuilder` 独立进程；Python 内部还可能 `subprocess.Popen` 起训练子进程。Java 线程共享 JVM 堆，Python 进程有自己的解释器和 PyTorch 内存。

**面试话术**：“训练是 CPU/GPU 密集且依赖特定 Python 环境，放进 JVM 线程里没有意义，还会被 JVM 的 GC 和崩溃影响。单独进程可以隔离环境、隔离崩溃、按 PID 杀；代价是文件协议和进程树管理。”

**追问**：为什么不用 Docker？当前单机部署，Docker 会增加镜像、网络、GPU 透传复杂度；进程隔离已经够用。

### 13.2 ProcessBuilder 与命令注入

**八股原题**：`Runtime.exec` 和 `ProcessBuilder` 有什么区别？怎么防止命令注入？

**背诵版**：`ProcessBuilder` 支持工作目录、环境变量、重定向、参数列表，推荐使用；`Runtime.exec(String)` 会按空格拆命令，容易注入。防注入的核心是不要把用户输入拼进 shell 命令；用参数列表、白名单、绝对路径。

**项目落点**：`PythonLddTaskExecutor.invoke` 用 `List.of(pythonExecutable, pythonScript, "--stage", ..., "--request", path, ...)`，没有 `sh -c`，每个参数独立传递；`builder.directory(workspace)` 设工作目录；请求内容写 JSON 文件，不拼进命令行。

```java
Files.writeString(context.requestFile,
        objectMapper.writeValueAsString(request), StandardCharsets.UTF_8); // 请求落文件，UTF-8
List<String> command = List.of(
        pythonExecutable, pythonScript,
        "--stage", request.getStage(),
        "--request", context.requestFile.toString(),
        "--result", context.resultFile.toString(),
        "--progress-file", context.progressFile.toString());
ProcessBuilder builder = new ProcessBuilder(command)      // List 参数，不走 shell 解析
        .redirectOutput(context.stdoutFile.toFile())      // stdout 落文件，避免管道阻塞
        .redirectError(context.stderrFile.toFile());      // stderr 落文件
builder.directory(Paths.get(fingerprintService.getWorkspace()).toFile()); // 工作目录决定相对路径
processRegistry.prepare(context.taskDir);                 // 启动前先记录，防止不可追踪子进程
Process process = builder.start();                        // 立即返回，不等待
```

逐行解释：

1. `Files.writeString`：把 Java DTO 序列化成 JSON，UTF-8 写入 `request.json`；Python 只读文件，不从命令行拿大 JSON。
2. `List.of(...)`：命令和参数分开，操作系统直接 `exec`，没有 shell 解析，空格/引号/`;` 不会被当成命令分隔符。
3. `--request/--result/--progress-file`：把输入、输出、进度文件路径显式传给 Python，协议清晰。
4. `redirectOutput/redirectError`：stdout/stderr 写文件；如果用管道又不读，子进程写满缓冲区会阻塞。
5. `builder.directory(...)`：设置工作目录，Python 里的相对路径（比如 `dataset/gtsrb_dataset.h5`）以此为基准。
6. `processRegistry.prepare`：启动前先写进程记录；如果记录失败，宁可拒绝启动，也不产生不可追踪的子进程。
7. `builder.start()`：创建 OS 进程后立即返回，后续用 `waitFor` 等待。

**面试话术**：“命令参数我全部用 List 传，不走 shell；用户输入只进 JSON 文件，不拼命令行。工作目录显式设置，是因为 VaB 的 GTSRB 用相对路径 `dataset/gtsrb_dataset.h5`，不设 cwd 会找错。”

**追问**：这样就没有命令注入了吗？参数列表避免了 shell 注入，但如果解释器/脚本路径本身可被用户改，仍有风险；项目路径来自配置，不是用户输入。

### 13.3 管道、重定向与文件描述符

**八股原题**：为什么 `Runtime.exec` 后不读输出会卡住？文件描述符是什么？

**背诵版**：父进程用管道接子进程 stdout/stderr，管道缓冲区有限（Linux 常见 64KB）；子进程写满后阻塞，父进程不读就永远等不到退出。文件描述符是进程打开文件/套接字的整数句柄，进程有上限，泄漏会 `Too many open files`。

**项目落点**：`ProcessBuilder.redirectOutput/redirectError` 把 stdout/stderr 直接写 `stdout.log`/`stderr.log`，没有管道缓冲区；Java 只 `waitFor`，不需要另起线程 drain。日志按 attempt 落盘，`PreDefenseLogQueryService` 再按 offset 读。

**面试话术**：“如果我用 `getInputStream()` 又不读，Python 日志一多就会把管道写满，子进程卡死，Java 还在 `waitFor`，看起来就是任务永远 running。重定向到文件最稳，也方便事后查。”

**追问**：重定向到文件会不会磁盘满？会，项目有 artifact 保留/清理策略；生产要监控磁盘和单文件大小。

### 13.4 进程树、孤儿进程、僵尸进程

**八股原题**：什么是僵尸进程？什么是孤儿进程？怎么杀进程树？

**背诵版**：僵尸进程是子进程已退出、父进程还没 `wait` 回收，保留 PID 和退出状态；孤儿进程是父进程先退出，被 init/系统收养。杀进程树要先找子孙，再逐个终止，最后等父进程回收。

**项目落点**：`PythonProcessWaiter.destroyProcessTree` 先 `process.descendants().forEach(destroyForcibly)`，再 `destroyForcibly` 根进程，最后 `waitFor(2s)`；`ExecutorProcessGuard.ensureGone` 还会读 `python-children.json` 里记录的 PID，校验父链后才杀，防止 PID 复用误杀。

**面试话术**：“只杀父进程不够，适配器可能又起了训练子进程；我先枚举 descendants，再杀根，再等 2 秒确认。如果子进程记录不可靠，我宁可把 GPU 槽位隔离，也不误杀一个复用了 PID 的无关进程。”

**追问**：`destroyForcibly` 和 `destroy` 区别？`destroy` 发 SIGTERM/温和终止，`destroyForcibly` 发 SIGKILL/强制终止；项目在超时/取消时用强制。

### 13.5 `kill -9` 与租约：为什么数据库才是权威

**八股原题**：`kill -9` 能捕获吗？进程崩溃后怎么恢复？

**背诵版**：SIGKILL 不能被捕获、阻塞或忽略；进程没有机会执行 finally/ShutdownHook。恢复只能靠持久化状态 + 启动扫描 + 幂等/条件更新。

**项目落点**：`GpuLeaseService` 的类注释明确写：JVM 的 `synchronized` 或文件锁扛不住 `kill -9`，也协调不了两个进程，所以 GPU 租约必须落 MySQL 行；`fencing_token` 每次获取递增，续约/释放带 token 条件。`TaskRecoveryRunner` 在 `ApplicationReadyEvent` 后扫描遗留 `running/publishing/processing` 状态，按证据补派发或收敛。

**面试话术**：“进程被 kill -9 时，finally 和 ShutdownHook 都不保证执行，所以不能把‘释放 GPU’写在 finally 里就完事。数据库租约 + 启动恢复才是兜底；token 保证旧持有者复活后也不能覆盖新持有者。”

**追问**：租约过期就能直接给别人吗？不能，过期只证明心跳停了，不证明进程死了；项目会先探测进程树，确认不了就隔离槽位（`markBlocked`）。

### 13.6 路径安全与文件操作

**八股原题**：路径穿越是什么？怎么防？

**背诵版**：用户传入 `../../etc/passwd` 之类路径，可能读到/写到预期目录之外。防御：`Path.normalize()` 归一化、`toRealPath()` 解析符号链接、`startsWith(root)` 校验边界、文件名白名单、不要用用户输入直接拼路径。

**项目落点**：`PreDefenseLogQueryService.append` 用 `toRealPath()` 后 `startsWith(realRoot)` 校验；`CleanSubsetExportService.safeDirectory` 校验产物目录；`resolveCommand` 用 `Path.of(...).toAbsolutePath().normalize()` 并比较数据集根目录。

**面试话术**：“日志和导出都要读用户相关文件，我先归一化再解析真实路径，最后确认在产物根目录内；符号链接解析后再比较，避免用 `..` 或软链逃逸。”

**追问**：`normalize()` 够吗？不够，它不解析符号链接；要 `toRealPath()` 再比较。

### 13.7 Linux/Windows 排查命令

**八股原题**：线上 CPU 高、内存高、端口占用怎么排查？

**背诵版**：CPU：`top` → `top -Hp pid` → 线程号转 16 进制 → `jstack` 找 `nid`；内存：`jstat -gcutil`、`jmap -histo:live`；端口：`ss -lntp`/`lsof -i`；进程树：`ps -ef --forest`/`pstree -p`；磁盘：`df -h`、`du -sh`。

**项目落点**：项目同时有 JVM、Python、MySQL、Redis、可选 RabbitMQ。排查要先分层：`jps -l` 找 Java，`ps -ef | grep python` 找训练进程，`ss -lntp` 看 8100/3306/6379/5672，`jstack` 看任务线程，日志看 `stdout.log/stderr.log`。Windows 下用 `Get-Process`、`jps`、`jstack`、资源监视器。

**面试话术**：“这个项目故障先分四层：浏览器/HTTP、Java 线程、Python 进程、MySQL/Redis/Rabbit。先看任务状态和日志，再看线程栈和进程树，最后看中间件。不会一上来就重启。”

## 14. 设计模式与架构

### 14.1 策略模式：执行器和传输都可替换

**八股原题**：策略模式和工厂模式有什么区别？

**背诵版**：策略模式把一组可互换的算法封装起来，让调用方在运行时选择；工厂模式关注对象的创建。策略强调“行为替换”，工厂强调“创建解耦”。

**项目落点**：`DefenseTaskExecutor` 是接口，`PythonLddTaskExecutor` 是 LDD 实现；`DispatchTransport` 是接口，`RabbitDispatchTransport` 是 Rabbit 实现；`AssistantModel` 是接口，`DeepSeekAssistantModel`/`DisabledAssistantModel` 是不同实现。Service 依赖接口，不依赖具体类。

**面试话术**：“任务执行我依赖 `DefenseTaskExecutor` 接口，Service 不知道背后是 Python 还是测试桩；派发依赖 `DispatchTransport`，db 模式不需要 Rabbit 实现。换实现不改业务服务。”

**追问**：策略怎么选？项目用 Spring 注入 + 条件装配，不是运行时 if/else 工厂；测试可以直接 new 另一个实现。

### 14.2 建造者模式

**八股原题**：建造者模式解决什么问题？

**背诵版**：参数多、可选参数多、构造器重载爆炸时，用链式 Builder 分步构建，最后 `build()` 校验并返回不可变对象；可读性好，避免参数顺序错误。

**项目落点**：`DefenseTaskRequest.builder().taskId(...).runId(...).dataset(...).algorithm(...).build()`；`DefenseResourceRef.builder()` 也是 Lombok `@Builder`。

**面试话术**：“执行请求有十几个字段，还有可选的数据集/算法/租约；用 Builder 链式写，一眼能看出哪个字段是什么，不会把两个 Long 传反。”

**追问**：Builder 和 record 怎么选？字段少用 record；字段多、可选多用 Builder。

### 14.3 工厂模式

**八股原题**：简单工厂、工厂方法、抽象工厂的区别？

**背诵版**：简单工厂用一个方法根据参数创建不同产品；工厂方法把创建延迟到子类；抽象工厂创建一族相关产品。项目里常用静态工厂方法，简单直接。

**项目落点**：`VabCifarDataset.fromDirectory(path)`、`VabGtsrbDataset.fromPath(path)`、`VabTinyImageNetDataset.fromDirectory(path)` 根据目录结构判断数据集类型；`resolveCommand` 用它们推断 `dataset` 参数和运行根目录。

**面试话术**：“数据集类型不是用户随便填的，我从目录结构识别：CIFAR 有 `cifar-10-batches-py` 之类结构，GTSRB 有 h5 文件，Tiny 有 `train/` 类别目录。识别失败就拒绝创建，避免跑到一半才报错。”

**追问**：为什么不在数据库存 dataset_type 就够了？存了也要校验文件真实结构；工厂方法把“声明类型”和“实际文件”对上。

### 14.4 注册表 / 白名单

**八股原题**：注册表模式是什么？白名单和黑名单哪个更安全？

**背诵版**：注册表在启动时把一组实现按名字注册到 Map，运行时按名字查找；白名单只允许已知项，默认拒绝，比黑名单更安全。

**项目落点**：`AssistantToolRegistry` 构造器注入 `List<AssistantTool>`，按 `descriptor().name()` 放进 `LinkedHashMap`，重复名字直接启动失败；`find(name)` 找不到就抛 `ASSISTANT_TOOL_NOT_ALLOWED`。没有动态类加载、没有 shell 工具、没有数据库工具。

**面试话术**：“助手工具是显式白名单：Spring 注入多少就注册多少，模型只能从里面选；未知工具直接拒绝。这样即使文档被提示注入，也不能让模型调用任意类或 SQL。”

**追问**：写操作怎么防？工具只能生成预览，真正执行要人工确认，确认时重新校验权限、资源和参数指纹。

### 14.5 代理、责任链、适配器与分层

**八股原题**：JDK 动态代理和 CGLIB 有什么区别？责任链模式用在哪？

**背诵版**：JDK 动态代理基于接口，运行时生成实现接口的代理类；CGLIB 基于继承，生成子类，不能代理 final 类/方法。Spring AOP 有接口默认 JDK，否则 CGLIB（Spring Boot 默认强制 CGLIB）。责任链把处理器串起来，请求依次传递，任一环可短路。

**项目落点**：

- 代理：`@Transactional`/`@Async` 的 Spring AOP；MyBatis Mapper 接口的 JDK 动态代理。
- 责任链：`SecurityFilterChain` 的过滤器链；`OncePerRequestFilter` 的 `filterChain.doFilter`。
- 适配器：`PythonLddTaskExecutor` 把 Java `DefenseTaskRequest` 适配成 Python CLI + 文件协议；`DefenseTaskExecutor` 是端口。
- 分层：`interfaces/web` → `application` → `domain` ← `infrastructure`，依赖指向内层。

**面试话术**：“Controller 只做 HTTP 转换，Application Service 编排事务和领域规则，Infrastructure 实现 Mapper/Redis/Rabbit/Python。换数据库或换 MQ 只动 infrastructure，不改 domain。”

**追问**：为什么 domain 不依赖 Spring？保持领域模型可单测、可迁移；项目 domain 里没有 Spring 注解，MyBatis-Plus 的 `@TableName` 直接标在实体上，是单库项目里接受的轻量妥协。

## 15. Vue 3 前端

### 15.1 响应式：ref、reactive、computed

**八股原题**：Vue 3 的响应式原理是什么？ref 和 reactive 有什么区别？

**背诵版**：Vue 3 用 Proxy 拦截对象的 get/set，依赖收集在 effect 里；组件渲染时访问数据会收集依赖，数据变化触发更新。`ref` 把基本类型包成 `{ value }`，模板自动解包；`reactive` 只能用于对象，返回 Proxy。`computed` 有缓存，依赖不变不重新计算。

**项目落点**：`StatisticsView.vue` 用 `ref` 存 `loading/errorMessage/stats/overview/trendDays`，用 `computed` 算 `totalTasks/successCount/successRate/pendingWork` 等；`onMounted` 拉接口，`watch` 监听 `trendDays` 重新请求。

**面试话术**：“统计页的 KPI 不重复请求，后端返回原始计数，前端用 computed 算成功率和待处理数；computed 有缓存，模板重新渲染不会重复算。基本类型用 ref，模板里自动解包。”

**追问**：为什么不用 method 算？method 每次渲染都执行，computed 只在依赖变化时重算。

### 15.2 生命周期

**八股原题**：Vue 3 的生命周期有哪些？

**背诵版**：创建阶段 `setup` → `beforeMount` → `mounted`；更新 `beforeUpdate` → `updated`；卸载 `beforeUnmount` → `unmounted`。请求数据放 `onMounted`，清理定时器/监听器放 `onUnmounted`。

**项目落点**：各 View 在 `onMounted` 调 API 拉数据；`StatisticsView` 还监听 `trendDays` 变化重新拉趋势。项目没有全局定时轮询，运行监控按需刷新。

**面试话术**：“页面挂载后再请求，避免 SSR/首屏阻塞；如果以后加自动刷新，定时器一定在 `onUnmounted` 清掉，否则路由切换后还在请求。”

### 15.3 路由守卫与懒加载

**八股原题**：Vue Router 的导航守卫有哪些？路由懒加载怎么实现？

**背诵版**：全局 `beforeEach/beforeResolve/afterEach`，路由独享 `beforeEnter`，组件内 `beforeRouteEnter/beforeRouteUpdate/beforeRouteLeave`。懒加载用动态 `import()`，打包时按路由拆 chunk。History 模式需要服务端 fallback 到 `index.html`。

**项目落点**：`router/index.js` 用 `createWebHistory`，每个路由 `component: () => import('../views/...')`；`router.beforeEach` 检查 `localStorage` 里的 token，没有就跳 `/login`；`/` 重定向 `/dashboard`。

**面试话术**：“路由守卫只做前端体验，没 token 先跳登录；真正权限在后端。路由用动态 import，Vite 自动拆包，首屏不用加载所有页面。”

**追问**：History 模式刷新 404 怎么办？静态服务器要 fallback 到 `index.html`；项目用 `scripts/dev/frontend-static-server.mjs` 处理。

### 15.4 axios 拦截器（逐行）

**八股原题**：axios 拦截器怎么用？401 怎么统一处理？

**背诵版**：请求拦截器在发请求前改 config（加 token、加请求 id）；响应拦截器在 then/catch 前处理响应（统一错误、401 跳登录）。拦截器返回 `Promise.reject` 保留错误链，不要吞掉。

**项目落点**：`api/http.js`。

```js
const http = axios.create({ baseURL: '/', timeout: 15000 })

http.interceptors.request.use((config) => {
  const token = localStorage.getItem('security-model-token')
  if (token) config.headers.Authorization =
      token.startsWith('Bearer ') ? token : `Bearer ${token}`
  return config
})

http.interceptors.response.use(
  response => response,
  error => {
    if (error.response?.status === 401 && error.config?.url !== '/auth/login') {
      localStorage.removeItem('security-model-token')
      localStorage.removeItem('security-model-demo')
      if (window.location.pathname !== '/login') window.location.assign('/login')
    }
    return Promise.reject(error)
  }
)
```

逐行解释：

1. `axios.create`：统一 baseURL 和 15 秒超时；开发期 `/` 由 Vite 代理转发。
2. 请求拦截器：从 `localStorage` 取 token，统一加 `Authorization: Bearer ...`；避免每个 API 手写。
3. `startsWith('Bearer ')`：防止 token 被重复加前缀。
4. 响应拦截器成功分支：原样返回 response。
5. 401 分支：清 token 和 demo 标记，跳登录；排除 `/auth/login`，避免登录失败时自己跳自己。
6. `Promise.reject(error)`：把错误继续抛给调用方，页面可以显示具体提示。

**面试话术**：“token 注入和 401 处理放在拦截器，业务 API 只关心数据；401 清 token 跳登录，但登录接口本身不跳，避免循环。错误继续 reject，页面还能拿到 code/message 做提示。”

**追问**：拦截器里能发新请求吗？能，但要防止无限递归；刷新 token 的场景要加标记。

### 15.5 v-if、v-show、key

**八股原题**：v-if 和 v-show 的区别？v-for 为什么要有 key？

**背诵版**：`v-if` 真正销毁/创建 DOM，适合条件不常变；`v-show` 只切 `display:none`，适合频繁切换。`v-for` 的 key 帮 diff 识别节点，稳定唯一 id 最好，不要用 index（列表顺序变化会复用错节点）。

**项目落点**：弹窗、加载态、空状态用 `v-if`；频繁切换的 tab/展开用 `v-show` 或 CSS；任务表 `el-table` 用 `row-key="taskId"`，下拉选项用 `item.value`/`item.datasetId` 作为 key。

**面试话术**：“条件渲染我用 v-if，因为弹窗不常开；频繁切换的显示用 v-show，避免反复创建 DOM。列表 key 优先业务 id，保证 diff 稳定。”

**追问**：key 用 index 会怎样？删除中间项时，后续节点复用错位，输入框/组件状态会串。

### 15.6 前端权限不是安全边界

**八股原题**：前端怎么做权限控制？为什么说前端权限不安全？

**背诵版**：前端权限通常做路由守卫、菜单过滤、按钮隐藏，只是用户体验；攻击者可以直接调接口。真正的权限必须在后端每个请求上校验。

**项目落点**：前端隐藏“编辑/启动/删除”按钮只是体验；后端 `TaskAccessGuard` 对每个任务检查 `owner_user_id`，管理员跨用户读还要 `admin-cross-user-read=true`；`JwtAuthenticationFilter` 每次回查账号状态。`data_origin='demo'` 的行连管理员写都拒绝。

**面试话术**：“前端隐藏按钮不等于安全。我后端每个写操作都查 owner，读也查；管理员跨用户读是显式开关，默认关闭。演示数据谁都不能写。”

**追问**：JWT 里有 `adm`，为什么不直接信？token 可能过期前被禁用；项目每次回查 `sys_user` 的 `enabled/admin`，以数据库为准。

## 16. 项目专属“反八股”八问

这一节是面试最容易被追问的地方：为什么不用某个“标准答案”。

### 16.1 为什么不用 `synchronized` 管 GPU？

**30 秒答**：`synchronized` 只在一个 JVM 内有效，重启/多进程就失效，`kill -9` 也不会释放。GPU 是物理资源，必须用跨进程的持久租约；项目用 `sys_gpu_lease` 单行 + `fencing_token`，获取/续约/释放都带 token 条件，旧持有者不能覆盖新持有者。确认不了进程退出就隔离槽位，不赌。

### 16.2 为什么不用 Redis 分布式锁？

**30 秒答**：Redis 锁会遇到过期、GC 停顿、时钟漂移，可能出现两个持有者；GPU 不能同时跑两个训练。数据库行租约 + fencing token 是更强的一致性边界；Redis 只做缓存，不承担正确性。代价是每次获取/续约一次 DB 往返，单机规模可接受。

### 16.3 为什么不用 `@Cacheable`？

**30 秒答**：`@Cacheable` 能做过期和删除，但很难表达“慢读者不能回填旧值”。项目需要 generation 比较 + Lua 条件回填，普通 cache writer 做不到；而且我只缓存三类目录，自己写 20 行比引入一层缓存抽象更可控。

### 16.4 为什么不让 Python 回调 HTTP？

**30 秒答**：会引入端口分配、鉴权、网络重试、回调幂等和生命周期耦合。项目是同机，文件协议更简单：Java 写 `request.json`，Python 写 `progress.json/result.json`，进程退出就是完成信号；按 attempt 留档，排查确定。

### 16.5 为什么不做 exactly-once？

**30 秒答**：Broker + DB + 业务端到端事务代价极高，RabbitMQ 本身也只保证 at-least-once。项目做“至少一次 + 消费账本 + 任务身份条件”，保证最多一个有效执行、重复消息收敛；不对外承诺 exactly-once。

### 16.6 单机为什么还要 RabbitMQ？

**30 秒答**：不是为了吞吐，是为了验证生产级派发边界：API/Worker 分离、发布确认、路由失败、重复投递、ACK 丢失。单机也能跑真实 Broker，这些故障都会真实发生；不是内存队列模拟。

### 16.7 为什么统计页不用 ECharts？

**30 秒答**：当前数据量小，CSS `conic-gradient` 和堆叠柱足够，减少依赖和包体；代价是没有缩放、刷选、导出。数据量增大或多图联动再引入图表库。面试时不要把它说成“高性能图表方案”。

### 16.8 为什么没有 GPU 利用率、ASR 指标？

**30 秒答**：没有真实采集源。平台只展示从 MySQL 聚合的任务、资源、报告指标；没有采样链路就不展示估算值，避免用户把界面数字当成实验结论。未知指标明确写“未采集”。

## 17. 没有项目锚点的八股：别硬编

| 八股主题 | 项目事实 | 面试怎么答 |
| --- | --- | --- |
| JVM GC 调优、堆参数 | 没有 `-Xmx`、没有 GC 日志 | 讲 G1 默认和通用排查，明确说“项目没做过调优” |
| 类加载器、双亲委派、热部署 | 没有自定义 ClassLoader | 讲通用流程 + Spring Boot `LaunchedURLClassLoader`，不编热部署 |
| TCP 三次握手/四次挥手、TLS | Java↔Python 走文件协议 | 讲通用 TCP，再说明项目为什么不用 HTTP 回调 |
| 分布式事务 Seata/TCC/Saga | 单库本地事务 + Outbox | 讲 2PC/TCC 原理，再讲项目为什么用本地消息表 |
| 分库分表、读写分离 | 单库单表 | 讲什么时候需要、代价是什么，明确项目没做 |
| 微服务、注册中心、K8s | 单机 Spring Boot | 讲边界和拆分时机，不把项目说成微服务 |
| 高并发、秒杀、QPS | 没有压测数据和线程模型 | 讲线程池/队列/拒绝策略的真实配置，不编数字 |
| Elasticsearch | 没有 ES | 讲 MySQL 检索 + 词法/向量回退，不编全文索引 |
| 顺序消息 | 单消费者但不承诺严格顺序 | 讲单消费者降低乱序、重投递仍可能乱序 |
| exactly-once | 明确不承诺 | 讲 at-least-once + 幂等账本 |
| Netty、NIO | 用 Tomcat，不是 Netty | 讲 BIO/NIO 区别，明确项目没自己写网络层 |
| Docker、K8s 部署 | 本机脚本启动 | 讲容器化收益，明确当前是脚本部署 |

**统一话术**：“这块项目没有做，我不硬套。通用原理是……；如果这个项目要继续演进，我会在……条件下引入，因为……。”

面试官更看重你知道边界，而不是把所有名词都塞进项目。

## 18. 七天背诵计划

每天 60–90 分钟，最后都要产出“能说出口”的东西。

| 天 | 读什么 | 产出 |
| --- | --- | --- |
| Day 1 | 第 0–4 节：五句话、事实边界、速查表 | 不看文档画“一次启动的八股地图”，讲 90 秒 |
| Day 2 | 第 5–6 节：Java 基础、并发 | 白板画线程池执行顺序，解释 core=2/max=4/queue=20 |
| Day 3 | 第 8–9 节：Spring、MySQL | 画“Controller → 事务 → 行锁 → 条件更新”时序，标出回滚点 |
| Day 4 | 第 10–11 节：Redis、RabbitMQ | 画缓存竞态图、Outbox 两个崩溃窗口 |
| Day 5 | 第 12–15 节：HTTP/OS/设计模式/Vue | 背状态码表；画进程树；讲 axios 拦截器 |
| Day 6 | 第 16–17 节：反八股、无锚点 | 8 个“为什么不用”各讲 30 秒；弱项列清单 |
| Day 7 | 第 19 节自测 + 模拟面试 | 抽 15 题，录音回听，卡壳的回到对应小节 |

## 19. 自测 20 题

先遮住答案，能讲出“定义 + 项目落点 + 边界”才算过。

1. HashMap 为什么线程不安全？项目哪里用了 ConcurrentHashMap？→ 5.1
2. 泛型擦除后 Jackson 怎么知道 List 的元素类型？→ 5.2
3. 为什么业务异常用 RuntimeException？事务为什么配 `rollbackFor`？→ 5.3
4. 线程池 core=2、max=4、queue=20，第 25 个任务会怎样？→ 6.1
5. `@Async` 为什么可能不生效？事务会传到异步线程吗？→ 6.3
6. ThreadLocal 为什么要 remove？MDC 不清理会怎样？→ 6.4
7. `InterruptedException` 捕获后为什么要恢复中断标志？→ 6.5
8. synchronized 为什么管不了 GPU？fencing token 解决什么？→ 6.6、13.5
9. Spring 事务自调用为什么失效？项目里 `create` 的两个重载怎么算？→ 8.4
10. `REQUIRES_NEW` 和 `MANDATORY` 在幂等表里各自解决什么？→ 8.5
11. `afterCommit` 和 `afterCompletion` 分别用在哪？→ 8.6
12. 为什么显式 db 模式不创建 Rabbit Bean？→ 8.3
13. `idx_owner_status(owner_user_id, status)` 能支持哪些查询？→ 9.1、9.2
14. `FOR UPDATE` 锁什么？为什么还要 `WHERE status='pending'`？→ 9.4
15. 批量删除为什么要按 task_id 排序？→ 9.5
16. Redis 删缓存后，慢读者为什么不能回填旧值？→ 10.2
17. 项目对缓存穿透/击穿/雪崩做了什么、没做什么？→ 10.3
18. Outbox 解决什么问题？Relay 崩在发布后会怎样？→ 11.2、11.4
19. 消费端怎么避免启动两个 Python？→ 11.5
20. JWT 8 小时有效，禁用账号为什么能立即生效？→ 12.3

## 20. 面试前最后十分钟

**五句话**：事务只写库，派发等提交；抢任务靠条件更新，防重靠幂等键，防迟到靠 runId；Redis 只加速目录，MySQL 才是事实；MQ 只传事件，Outbox 保一致，消费账本防重复；进程退出才算释放，确认不了就隔离。

**必须能画的三张图**：

1. 启动时序：Controller → 事务（行锁/条件更新/快照/租约/意图）→ afterCommit → 线程池 → ProcessBuilder → 结果条件回写。
2. 缓存竞态：读 generation → miss → 查库旧值 → 写者 bump generation + DEL → 读者 Lua 比较失败。
3. Outbox 崩溃窗口：发布前崩 → 重新 claim；发布后标记前崩 → 重复发布、消费端去重；消费后 ACK 前崩 → 重投、账本 terminal 去重。

**三个不要**：不要编 QPS/并发数；不要说自己做了 exactly-once；不要把单机项目说成微服务/分库分表。

**三个必须**：必须能指到一个类/方法/SQL；必须能说出一个失败分支；必须能说出一个“为什么不用另一种方案”。

## 21. 相关文档

- 业务主线：[一次 CIFAR-10 实验怎样完成](project-business-flows.md#一次-cifar-10-实验怎样完成)
- 代码走读：[实现指南](project-implementation-guide.md)
- 面试题库：[面试准备与追问题](project-interview-preparation.md)
- 学习路线：[技术栈学习地图](learning/technology-map.md)
- 讲解与演示：[项目讲解与演示](project-introduction-and-interview-guide.md)
- 当前交付事实：[当前交付事实](sdd/26-current-delivery-facts.md)

> 最后提醒：这份文档是“索引 + 话术”，不是替代源码。每一条项目落点，至少打开一次代码；面试时能说出方法名和失败分支，比背一百个名词更有用。
