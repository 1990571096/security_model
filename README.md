# 面向数据清洗的安全模型训练系统

本项目是一个面向图像分类的训练前数据清洗实验平台。实验人员可以登记数据集、配置防御算法、启动清洗任务，并在任务详情中查看筛选结果、保留样本索引和运行日志。平台通过统一的 Java–Python 执行协议调用外部 VaB 算法仓库。

## 已实现功能

| 功能 | 已实现内容 |
| --- | --- |
| 资源管理 | 数据集登记与校验、算法目录、超参数模板、账号管理和跨用户访问控制。 |
| 实验任务 | 参数预览与运行快照、显式启动、进度查询、取消与重试。每次执行用 `run_id` 和 `attempt` 隔离。 |
| 训练前防御 | LDD、ABL、DCM、MI-DCM、Meta-Sift、Spectral Signature、SPECTRE、Telltale 共八种算法，通过 VaB 适配器调用。 |
| 报告与产物 | 展示日志和选样结果，记录保留样本索引及运行环境。使用带投毒真值的实验数据时可报告干净子集纯度。LDD 支持将 CIFAR-10 保留样本异步导出为 ZIP。 |
| 派发与恢复 | 支持进程内派发和 RabbitMQ 独立 Worker。通过事务 Outbox、消费账本、请求幂等及 GPU 租约管理任务执行，并提供运行监控、故障恢复和共享产物读取。 |
| 实验助手 | 提供带引用的知识检索、参数校验、任务预检、报告解释和失败诊断。涉及写操作时先生成预览，由用户确认。 |

VaB 适配器支持 CIFAR-10、CIFAR-100 和 GTSRB 的指定本地数据布局。各算法的输入约束、参数和预检方式见 [VaB 适配文档](algorithm-runtime/vab/README.md)。

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | Vue 3、Vite 6、Element Plus、Pinia、Vue Router 4、Axios |
| 后端 | Java 17、Spring Boot 3.5、Spring Security 6、JWT、MyBatis-Plus |
| 数据与缓存 | MySQL 8.0/8.4 存储任务、配置、租约和账本，Redis 8.0 用于资源缓存与可选知识向量检索 |
| 任务派发 | RabbitMQ 4.1、事务 Outbox、独立 Worker，另支持 `db` 模式下的进程内派发 |
| 算法运行 | Python 3.9、PyTorch、CUDA、NumPy。算法源码、数据和权重由独立 VaB 环境提供 |
| 构建与测试 | Maven、JUnit 5、Surefire、Failsafe、Python `unittest`、Vite、GitHub Actions |

前端 CI 使用 Node.js 20，Python 适配器 CI 使用 Python 3.11。实际训练使用与 VaB、PyTorch 和 CUDA 兼容的独立 Python 环境。

## 本地启动

准备 JDK 17、Maven、Node.js 20、PowerShell 7 和正在运行的本地 MySQL。以下命令从仓库根目录执行，使用 `security_model_demo` 隔离库和进程内派发，适合浏览界面。

```powershell
$env:MYSQL_IT_PASSWORD = Read-Host '本地 MySQL 密码' -MaskInput
$jwtBytes = [byte[]]::new(32)
[System.Security.Cryptography.RandomNumberGenerator]::Fill($jwtBytes)
$env:SECURITY_MODEL_JWT_SECRET = [Convert]::ToBase64String($jwtBytes)

pwsh -File scripts/dev/InitializeSecurityModelDatabase.ps1 -SchemaName security_model_demo
mvn -B -f migration-backend/pom.xml package -DskipTests
pwsh -File scripts/dev/Start-SecurityModelStack.ps1 -Mode db -Role api -SchemaName security_model_demo

npm --prefix migration-frontend ci
npm --prefix migration-frontend run build
pwsh -File scripts/dev/Start-FrontendStatic.ps1 -StaticPort 8014 -ApiPort 8100
```

在浏览器打开 `http://127.0.0.1:8014`，使用初始化脚本登记的演示账号。后端就绪检查地址为 `http://127.0.0.1:8100/actuator/health/readiness`。启动脚本也支持 `rabbit/all`，此模式需要 RabbitMQ，并在单机启动一个 API 和一个 Worker。

运行真实算法前，按 [VaB 适配文档](algorithm-runtime/vab/README.md) 配置 `VAB_ROOT`、Python 解释器和本地数据集，再在平台完成数据验证、任务配置与显式启动。新库通过初始化脚本登记八种算法。已有平台数据库可应用 [VaB 增量登记 SQL](sql/security_model_vab_seed.sql)，现有登记项由管理员维护。

```powershell
pwsh -File scripts/dev/Stop-FrontendStatic.ps1
pwsh -File scripts/dev/Stop-SecurityModelStack.ps1 -StateRoot tmp/deploy-stack/security_model_demo/db
```

## 仓库结构

| 目录 | 内容 |
| --- | --- |
| `migration-frontend/` | Web 界面、路由和 API 客户端 |
| `migration-backend/` | 权限、资源、任务、派发、报告和执行器 |
| `algorithm-runtime/vab/` | VaB 参数校验、进程适配和结果协议 |
| `sql/` | 基础 schema、增量迁移和算法登记 |
| `scripts/dev/` | 隔离环境初始化、启停和验收脚本 |
| `docs/`、`knowledge-base/` | 设计、部署、验收记录和实验知识 |

## 验证与文档

```powershell
mvn -B -f migration-backend/pom.xml test
python -m unittest discover -s algorithm-runtime/vab/tests
npm --prefix migration-frontend run build
```

- [M4 工程验收](docs/sdd/40-m4-acceptance.md)覆盖单机多实例、协议桩执行器、派发和故障恢复。跨物理机高可用和真实多 GPU 调度属于独立验证范围。
- [LDD 工程验收](docs/sdd/25-ldd-real-acceptance-checklist.md)记录真实 GPU 运行的核验口径。七种新增算法已接入统一执行协议，源脚本预检覆盖生成脚本编译和启动参数解析。完整训练和论文效果比较需要独立实验。
- [文档索引](docs/README.md)汇总设计与部署资料，[实验助手指南](docs/agent-rag-demo.md)提供知识检索和失败诊断的操作说明。
