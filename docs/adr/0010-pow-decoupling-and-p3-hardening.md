# ADR-0010：PoW 与人机验证解耦、迁移诊断及 P3 加固

- **状态**：已采纳并实施（2026-12-28）
- **关联文档**：`docs/adr/0009-release-hardening-user-ops-and-worker-resilience.md`、`docs/api/openapi.yaml`、`docs/migrations.md`

## 1. 背景

在完成 ADR-0009 与前端 P2 修复后，对项目剩余的 P3 问题进行了复核，并确认了以下设计与运维诉求：

1. **PoW 与人机验证耦合**：此前 `pow_mode` 绑定在 `anti_bot_mode` 开启状态之下，导致管理员无法在关闭图形验证码 / Turnstile 时单独启用工作量证明（PoW）作为轻量算力限流手段。
2. **存量 SQLite 数据库迁移感知不足**：当本地或升级环境数据库落后于代码版本（例如缺少 `anti_bot_escape_token` 表）时，后端启动日志未给出待执行迁移告警，前端逃生入口设置卡片亦静默吞掉 500 错误，排查体验差。
3. **P3 A 类 / B 类细节缺口**：包含邮箱验证封禁校验、登录字段长度上限、管理端 IDN 与 LIKE 通配符搜索、独立 Worker 无需预热 PoW 题池、调度器到期告警分批查询与计数、逃生链接撤销校验/重放容量/改密限流/SQLite 路径加固、ORM 与 Alembic `CheckConstraint` 一致性、`GET /notification-rules?domain_id=` 暴露以及若干前端交互与筛选补齐。

本轮有意将 C 类低优先级/架构演进项延期至 v1.1+，且继续遵守「不修改已执行的历史迁移脚本」「不触碰本地既有业务数据库」原则。

## 2. 决策与变更

### 2.1 PoW 解耦与默认策略
- 将 `pow_mode` 从 `anti_bot_mode` 解耦，与 `anti_bot_mode`、`anonymous_ip_rate_limit_enabled` 并列作为独立安全防线，默认值设为 `"disabled"`（按需开启）。
- 当 `pow_mode="pbkdf2_sha256"` 且 `anti_bot_mode="disabled"` 时，`GET /anti-bot/pow`、`verify()`、`pow_pool` 以及前端 `AuthScreen` / `AddDomain` / `DomainDetail` 均独立执行 PoW；逃生登录页 `EscapeLoginPage` 保持独立并继续绕过 PoW。
- 独立后台进程（`worker.py`、`scheduler.py`、`notifier_worker.py`）通过 `create_resources(..., enable_pow_pool=False)` 关闭 PoW 题池预生成，仅 API / 一体化服务维持预热。

### 2.2 迁移与配置启动诊断
- 后端启动时检测数据库当前 Alembic revision 是否落后于 `head` 以及是否启用了过严的 `SameSite=Strict` Cookie 策略，输出 `WARNING` 日志但不自动改写存量数据库、不阻断启动；存量数据库升级仍由运维显式执行 `domainsmanager-migrate`。
- 前端 `AntiBotEscapeControl` 移除静默吞错（`.catch(() => undefined)`），显式展示加载失败提示并提供「重试」按钮。
- 安全设置页在 `registration_enabled === true` 且 `anti_bot_mode === "disabled"`、`pow_mode === "disabled"`、`anonymous_ip_rate_limit_enabled === false` 时展示温和提示横幅，建议至少开启一项防护。

### 2.3 P3 安全、性能与接口一致性加固
1. **认证与输入边界**：邮箱确认接口拒绝已封禁账号；登录表单增加字段长度上限校验；改密接口补齐限流保护；加固逃生链接撤销态校验、重放记录容量上限与 SQLite 路径处理。
2. **管理端搜索与筛选**：管理端查询支持 IDN 域名检索并转义 SQL `LIKE` 通配符（`\` / `%` / `_`）；前端用户管理补充 `status` / `sort`，全局域名补充 `monitor_enabled` / `last_outcome` 筛选并同步修正空态文案。
3. **调度器效率与可观测性**：到期告警用户查询改为分批读取，`run_once()` 计入已处理的告警数量。
4. **ORM 与契约对齐**：在 `domainsmanager_persistence/models.py` 中补齐 `ManagedDomain.expiration_status` 与 `DomainRefreshTask.max_attempts` 的 `CheckConstraint` 定义，通过临时 SQLite 库 `alembic upgrade head && alembic check` 验证无差异；同时保留历史迁移 `0f4c2a9d8b71` 与 `f1a2b3c4d5e6` 在 PostgreSQL 上产生的双重前缀约束名，按只读规范不重写。在 `GET /api/v1/notification-rules` 与 `docs/api/openapi.yaml` 暴露 `domain_id` 查询参数并映射 404 错误。
5. **前端细节收口**：`EmailVerificationPage` 使用 `errorText(error)` 展示失败原因；`DomainDetail` 接入用户配置的 `warningDays` 阈值；`AdminDomainDetail` 在刷新任务失败时通过 `checkFailureText(task.error.code)` 显示用户友好提示。

## 3. 验证

- 每一项变更均按「修改 → 回归测试 / 构建 → Ruff 检查 → 独立 Git Commit」完成；
- 最终运行全量 Ruff 校验、离线 pytest 回归套件、临时 SQLite 库 `alembic check` 与前端生产构建 `npm run build`。
