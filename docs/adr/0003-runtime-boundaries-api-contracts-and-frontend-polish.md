# ADR-0003：运行边界收口、`.env` 最小化、API 契约对齐与前端交互完善

- **状态**：已采纳并实施
- **日期**：2026-12-26
- **影响范围**：`domainsmanager_lookup/`、`domainsmanager_application/`、`domainsmanager_api/`、`domainsmanager_persistence/`、`frontend/src/`、`docs/`、`.env.example`

## 1. 背景

在完成 Release P0/P1 核心加固（ADR-0002）后，团队确认了第二批架构与质量收敛范围，涵盖：

1. 查询层 HTTP 响应体缺少内存上限（`RdapClient` / `IanaClient`）；
2. `OAuthService` 在并发请求中直接修改共享单例状态；
3. 单进程一体化服务重复创建 4 套连接池，且多进程 API 下全局设置更新不能跨进程生效；
4. `Settings` 仍从 `.env` 读取大量已迁入数据库的业务策略参数，违背 `AGENTS.md` 对 `.env` 最小化的硬性规定；
5. API 契约细节（全局设置上下限未生效、`/site/config` ETag 遗漏字段、管理端/通知 PATCH 空值校验缺陷、管理端缺少跨用户任务查询接口、修改密码后当前 Access Token 立即 401、OpenAPI 漂移）；
6. 前端交互、时区格式化、验证码失败刷新、列表防竞态与无障碍体验缺口。

## 2. 决策

### 2.1 `.env` 与 `Settings` 严格最小化（High 5）
- **决策**：从 `domainsmanager_api/settings.py` 与 `.env.example` 彻底移除已归属 `global_setting` 数据库表的业务运行参数（注册开关、反机器人、限流配额、任务与通知重试策略、检查周期、SMTP 凭据、Webhook 代理、邮箱验证与域名白名单等）。
- **原因**：遵循 `AGENTS.md` 规范，`.env` 的唯一职责是提供无数据库全新启动时的必需信息（数据库连接、监听地址、JWT/Pepper 密钥、默认管理员引导、前端静态目录/CORS/Docs、Redis 限流后端连接信息及本地运行基础项）。业务策略的默认值统一归口到 `RuntimePolicies` 与 `domainsmanager_api/global_setting_registry.py`，运行时由数据库 `global_setting` 表驱动。

### 2.2 单进程共享连接池与多进程策略同步（High 3）
- **决策**：
  - `domainsmanager_api/server.py` 一体化启动时创建单一 `Resources` 实例，由 HTTP API、Worker、Scheduler、Notifier 共享同一 `AsyncEngine` 与连接池，停机时在所有后台任务退出后统一释放；
  - `Resources` 提供轻量 `ensure_fresh_policies()` 懒刷新机制（按短周期节流检查数据库 `global_setting` 版本摘要），使多 API 进程在管理端修改全局配置后自动收敛；
  - 未显式配置 `JWT_SECRET_KEY` / `REFRESH_TOKEN_PEPPER` 时，单进程允许自动生成临时密钥以保持零配置启动体验，但多进程（`--workers > 1`）启动直接拒绝并要求显式配置。

### 2.3 查询响应上限与 `OAuthService` 不可变配置快照（High 1 & High 2）
- `RdapClient` 与 `IanaClient` 改用流式读取并施加 `2 MiB` 响应体上限（与 `WhoisClient` 一致），超限立即中止读取防止 OOM；
- `OAuthService` 每次请求通过不可变 `OAuthRuntimeConfig` 快照执行，不再并发覆写共享实例字段；`unlink()` 内部主动加载最新配置快照，避免最后登录方式保护误判。

### 2.4 API 契约与管理员重置密码路线图保留（Medium 1~6 & Medium 12）
- 恢复 `global_setting_registry.py` 中 `integer()`/`number()` 的声明式上下限校验；
- `/api/v1/site/config` 将 `anti_bot_mode`、`turnstile_site_key`、`email_verification_enabled` 纳入 `ETag` 计算；
- 新增 `GET /api/v1/admin/tasks/{task_id}` 供管理端安全轮询跨用户刷新任务，`POST /api/v1/admin/domains/{domain_id}/refresh` 的 `Location` 改为指向该接口；
- 修改密码与 OAuth 首次设置密码后直接签发新访问令牌（`200 OK` + `Cache-Control: no-store`），保持现有 Refresh Cookie 会话不变，避免调用方紧接着触发 401；
- **关于 `POST /api/v1/admin/users/{user_id}/reset-password`**：该能力仍在产品实现计划内，不予舍弃；本轮在 `docs/api/openapi.yaml`（标注 `x-status: planned`）、`docs/development-plan.md` 与 `docs/api/README.md` 中明确标注其“规划中/待实现”状态，防止遗忘，同时由契约测试保证所有已实现路由与 OpenAPI 严格双向一致。

### 2.5 历史迁移 `e0f1a2b3c4d5` 升级说明（High 4）
- 遵循 `AGENTS.md` 不修改已执行历史迁移的原则；在 `docs/migrations.md` 中记录旧版非空数据库跨越 `d9e0f1a2b3c4 -> e0f1a2b3c4d5` 时的前置数据转换 SQL，首次正式 Release 推荐全新建库。

## 3. 后果与约束

- 后续新增任何业务策略配置时，必须只登记在 `RuntimePolicies` 与 `domainsmanager_api/global_setting_registry.py` 并提供显式默认值，禁止再添加到 `Settings` 或 `.env*.example`；
- 自动化测试如需覆盖业务策略（如开启注册、收紧限流、配置 SMTP），必须通过写入 `global_setting` 表或传递 `RuntimePolicies` 实现，以真实覆盖生产配置链路。
