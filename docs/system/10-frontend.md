# 10 前端设计与实现

**本篇解决**：论文 4.10 节"系统界面与交互实现"怎么写。重点不是逐个截图，而是说明**页面如何围绕任务生命周期组织，状态如何驱动交互，错误如何呈现**。

---

## 1. 信息架构

前端是单页应用（Vue 3 + Vue Router），路由按"资源—任务—观测—智能"四组组织：

| 路由 | 页面 | 主要职责 | 对应后端 |
| --- | --- | --- | --- |
| `/login` | 登录 | 获取 JWT | `/auth/login` |
| `/dashboard` | 工作台 | 总览、快捷入口、趋势 | `/api/dashboard/*` |
| `/datasets` | 数据集 | 登记、验证、查看统计 | `/api/dataset/*` |
| `/algorithms` | 算法 | 算法列表、模板 | `/api/algorithm/*`、`/api/hyper/*` |
| `/algorithms/:algorithmKey` | 算法详情 | 参数 schema、默认配置 | 同上 |
| `/tasks` | 任务中心 | 创建、启动、报告、日志、导出 | `/api/pre-defense/*`、`/api/task-progress/*` |
| `/runtime-monitor` | 运行监控 | 派发、Outbox、租约、恢复门 | `/api/observability/*` |
| `/knowledge` | 知识库 | 文档列表、检索、索引 | `/api/knowledge/*` |
| `/assistant` | 实验助手 | 场景问答、确认弹窗 | `/api/assistant/*` |
| `/accounts` | 账户管理 | 用户管理（管理员） | `/api/account/*` |
| `/statistics` | 数据统计 | 状态分布、趋势、资源 | `/api/task-progress/*` |
| `/cases` | 案例 | 演示/说明 | 静态或报告 |
| `/defense/:stage` | 防御阶段 | 阶段入口（当前重定向到算法） | — |

### 1.1 为什么任务中心是核心

系统的主对象是"任务"，其他页面都是为任务服务：

- 数据集/算法是任务的输入；
- 报告/日志/导出是任务的输出；
- 监控是任务的运行视图；
- 助手是任务的对话入口。

任务中心因此采用"列表 + 抽屉详情 + 标签页"的结构，避免在多个页面之间跳转丢上下文。

---

## 2. 任务中心：状态驱动的交互

### 2.1 列表

- 默认每 15 秒刷新一次；
- 支持状态筛选、名称/描述模糊搜索；
- 分页大小 1–100，默认 10；
- 演示数据不显示（后端已过滤）。

### 2.2 详情抽屉

点击任务打开抽屉，包含四个标签页：

| 标签 | 内容 | 数据 |
| --- | --- | --- |
| 实验报告 | 样本统计、纯度、产物、快照 | `GET /api/pre-defense/report/{id}` |
| 执行日志 | 增量日志、进度 | `GET /api/pre-defense/logs/{id}` |
| 导出记录 | 各比例导出状态 | 报告中的 `cleanDatasetExports` |
| 审计 | 操作历史 | `/api/audit/*` |

### 2.3 按钮与状态

| 任务状态 | 可用按钮 | 不可用原因 |
| --- | --- | --- |
| `pending` | 启动、编辑、删除 | 还没领取轮次 |
| `running` | 取消、实验助手 | 不能编辑/重试 |
| `failed` | 重试、分析失败、实验助手 | 不能取消 |
| `success` | 查看报告、导出、实验助手 | 不能重跑 |
| `canceled` | 删除、新建 | 不能复活 |

**交互原则**：按钮的可用性由状态计算，不靠用户记规则；但后端仍然做同样的校验，前端隐藏不是安全边界。

### 2.4 运行中的轮询

```js
if (selectedTask.value?.status === 'running') {
  detailTimer = window.setInterval(refreshDetail, 3000)
}
```

- 列表 15 秒；
- 运行中详情 3 秒；
- 抽屉关闭或任务终态时清除定时器。

**为什么详情更快？**
用户打开详情就是要看进展；列表只需要展示大盘。

### 2.5 日志增量合并

```js
const index = logs.value.findIndex(log => key(log) === key(item))
if (index < 0) logs.value.push({ ...item })
else if (item.reset || Number(item.startOffset) === 0) logs.value[index] = { ...item }
else logs.value[index] = { ...logs.value[index], ...item,
  content: `${logs.value[index].content || ''}${item.content || ''}` }
```

- 新文件：追加一个日志块；
- `reset` 或从头读：替换；
- 增量：拼接内容；
- 记录 `offset`，下次请求带上。

**这解决了什么**：轮询不会重复显示整段日志，也不会因为一次读取上限而丢内容。

---

## 3. 报告页的呈现

### 3.1 样本统计

```text
原始样本 50,000 | 保留样本 45,000 | 移除样本 5,000
```

来自 `cleaningResult.sample_stats`。缺失时显示 `-`，不猜。

### 3.2 纯度表

按保留比例分行：

| 比例 | 清洗纯度 | 保留样本数 | 导出 |
| --- | --- | --- | --- |
| 10% | 100.0% | 5,000 | 可导出/已导出/生成中 |

纯度来自 `metrics.clean_purity_percent_by_isolation_ratio`；样本数来自 `selected_sample_count_by_isolation_ratio`；导出状态来自 `cleanDatasetDownload.availability`。

### 3.3 产物与快照

- 产物按日志、模型、图片、索引分组；
- 快照按 attempt 展开，显示输入、环境、配额、租约；
- 不展示完整命令行与本地绝对路径（避免泄露）。

### 3.4 报告 JSON 下载

前端把当前报告对象序列化为 JSON 下载，便于离线分析。**注意**：这是前端导出，不是后端重新生成；数据与当前页面一致。

---

## 4. 运行监控页

### 4.1 两块数据

| 区块 | 接口 | 内容 |
| --- | --- | --- |
| 运行总览 | `/api/observability/summary` | 任务计数、stale、线程池、GPU 槽位、缓存 |
| 派发总览 | `/api/observability/dispatch` | Outbox、消费账本、租约、恢复门、Worker |

### 4.2 展示原则

- 只显示聚合计数与槽位状态，不显示任务载荷；
- `blocked` 状态高亮，提示"需确认进程退出"；
- `dispatchReady=false` 时提示"恢复未完成，暂不接收新任务"；
- 数据不可读时显示"暂不可用"，不显示 0 冒充正常。

### 4.3 为什么管理员页也要克制

监控页能看到全系统状态，但不返回：

- 任务 ID/runId（除槽位详情）；
- 命令行、路径、用户名；
- 每用户计数。

这是"可运维但不窥私"的边界。

---

## 5. 知识库与助手页面

### 5.1 知识库

- 文档列表：标题、来源、版本、可见性、状态；
- 检索：问题 → 命中片段 + 章节 + 行号 + 分数；
- 管理员可触发重建索引，显示扫描/变更/退役/失败统计；
- 私有报告只显示摘要，不显示原始日志。

### 5.2 助手

- 场景选择：实验助手 / 知识问答；
- 对话区：回答 + 引用卡片 + 工具调用轨迹；
- 写操作：预览卡片显示"将要做什么"，确认按钮 + 过期时间；
- 错误：`ASSISTANT_BUSY`、`DAILY_QUOTA_EXCEEDED`、`CONFIRMATION_STALE` 分别提示。

### 5.3 确认弹窗

```text
操作：启动任务
任务：LDD CIFAR-10 SIG（taskId=42）
影响：领取 GPU、启动训练
有效期：04:32
[取消] [确认执行]
```

确认后：

- 成功：提示并刷新任务；
- `STALE`：提示"任务状态已变化，请重新预览"；
- `EXPIRED`：提示"凭据已过期"；
- `BUSY`：提示"正在处理，请勿重复点击"。

---

## 6. 请求层与错误处理

### 6.1 Axios 实例

```js
const http = axios.create({ baseURL: '/', timeout: 15000 })
http.interceptors.request.use((config) => {
  const token = localStorage.getItem('security-model-token')
  if (token) config.headers.Authorization = token.startsWith('Bearer ') ? token : `Bearer ${token}`
  return config
})
```

- 统一加 Bearer；
- 超时 15 秒（训练不在这里等，启动是快速返回）；
- 401 清 token 并跳登录，但登录接口本身不跳（避免登录失败也刷新页面）。

### 6.2 错误呈现

| HTTP | 场景 | 前端行为 |
| --- | --- | --- |
| 400 | 参数错误 | 显示后端 `message` |
| 401 | token 失效 | 清 token，跳登录 |
| 403 | 无权访问 | 显示"无权访问该任务" |
| 404 | 资源不存在 | 显示"不存在或已删除" |
| 409 | 状态冲突/幂等冲突/确认过期 | 提示刷新后重试 |
| 429 | 配额/助手忙 | 提示稍后重试，不自动重试 |
| 500 | 服务异常 | 显示通用错误 + 请求 ID（如有） |

**不要把所有错误都弹"操作失败"**。状态冲突要让用户知道"刷新后重试"，配额要让用户知道"等多久/明天再来"。

### 6.3 幂等键

创建/启动/重试在前端生成 `Idempotency-Key`（UUID），随请求头发送：

```js
http.post(`/api/pre-defense/retry/${taskId}`, null, {
  headers: { 'Idempotency-Key': idempotencyKey }
})
```

- 用户重复点击：同键，后端回放第一次响应；
- 用户改参数再提交：新键，正常执行；
- 页面刷新后重试：新键，视为新请求。

---

## 7. 状态管理：诚实说明

`package.json` 里有 Pinia，但当前页面的状态主要在组件内用 `ref/computed` 管理，没有建立全局 store。

**为什么可以这样？**

- 页面之间共享的状态很少（token 在 localStorage）；
- 任务详情是抽屉内局部状态，不需要跨页共享；
- 轮询与请求都在组件生命周期内。

**代价**：

- 跨页共享（如"从助手跳转到任务详情"）需要靠路由参数/查询参数；
- 复杂页面（任务中心 600+ 行）维护成本高。

论文里不要写"采用 Pinia 进行全局状态管理"。准确写法是"前端以 Vue 3 Composition API 组织页面状态，登录态存于 localStorage，任务详情采用组件内状态与定时轮询；Pinia 作为依赖保留，未承担核心状态管理"。

---

## 8. 构建与部署

### 8.1 开发

```bash
cd migration-frontend
npm install
npm run dev
```

- Vite 端口 8014；
- `/api`、`/auth` 代理到 `http://localhost:8100`；
- 可用 `SECURITY_MODEL_VITE_BACKEND` 改后端地址。

### 8.2 生产

```bash
npm run build
```

- 产物在 `dist/`；
- 由静态服务器（Nginx 或项目脚本）托管；
- `/api` 反向代理到后端 8100；
- 需要 history fallback（所有非静态路径回 `index.html`），否则刷新 `/tasks` 会 404。

### 8.3 分包

```js
manualChunks: {
  vue: ['vue', 'vue-router', 'pinia'],
  element: ['element-plus', '@element-plus/icons-vue']
}
```

把框架与组件库拆成独立 chunk，业务代码更新时不必重新下载大依赖。

---

## 9. 论文可写（可直接改写的段落）

**段一：页面组织**

> 前端采用单页应用结构，按资源、任务、观测、智能四组组织路由。任务中心是核心页面，以列表加抽屉详情的方式承载创建、启动、报告、日志、导出与助手入口，使用户在同一上下文中完成实验全流程操作。页面按钮的可用性由任务状态计算，但服务端仍执行同样的状态与权限校验，前端隐藏不作为安全边界。

**段二：轮询与增量日志**

> 任务列表每 15 秒刷新，运行中详情每 3 秒刷新；日志接口按字节偏移返回增量内容，前端按文件标识合并片段，遇到重置标记则替换整段。该设计避免了对 WebSocket 的依赖，同时在页面刷新与网络中断后仍可从上次偏移继续读取。

**段三：错误呈现**

> 前端区分参数错误、认证失效、权限拒绝、状态冲突、配额限流与服务异常，分别给出可操作的提示。状态冲突提示用户刷新后重试，配额限流提示稍后重试，避免将所有失败统一呈现为"操作失败"而掩盖真实原因。

---

## 10. 自测

1. **为什么任务列表 15 秒、详情 3 秒？**
   列表关注大盘，详情关注当前任务进展；不同刷新频率平衡及时性与请求量。

2. **日志为什么要前端合并而不是后端返回全量？**
   全量日志会随训练增长到很大；增量协议只传新增字节，前端按偏移拼接，刷新后可续读。

3. **前端隐藏按钮能当权限控制吗？**
   不能。后端在 `TaskAccessGuard` 和查询层都做了 owner 校验；前端隐藏只是体验优化。

4. **Pinia 装了为什么没用？**
   当前页面状态局部化，跨页共享少；这是务实选择，不是架构缺陷。论文里要如实写，不要虚构"全局状态管理"。

5. **生产部署最容易漏什么？**
   history fallback 和 `/api` 反向代理。漏了会导致刷新 404 或接口 404。
