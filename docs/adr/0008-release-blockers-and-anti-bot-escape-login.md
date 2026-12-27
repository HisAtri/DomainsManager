# ADR-0008：Release 阻断缺陷收口与反机器人双模式逃生登录入口

- **状态**：已采纳并实施（2026-12-28）
- **关联文档**：`docs/adr/0002-release-hardening-and-admin-secret-visibility.md`、`docs/adr/0007-release-stability-hardening-and-multi-worker-rate-limit-guard.md`、`docs/api/openapi.yaml`

## 1. 背景

在 ADR-0007 之后的 Release 前全量静态与动态审计中，发现 2 项会直接导致运行时数据库约束违例或 HTTP 500 的阻断级缺陷，以及若干配置校验、调度韧性、邮箱状态与契约一致性缺陷：

1. **通知 Outbox CHECK 约束缺失**：`notification_outbox_valid_outcome` 未覆盖 SMTP 失败分类（`auth_error`、`recipient_rejected`、`smtp_error`）与租约耗尽结果码（`lease_expired_exhausted`），且 `notifier.py` 使用了 `"config_error"` 而非约束允许的 `"configuration_error"`，任意 SMTP 失败或毒丸租约过期均会触发 `IntegrityError` 并阻塞全局通知 Worker。
2. **任务结果码校验缺失**：软删除带排队任务的域名时持久化写入 `result_code="domain_deleted"`，但 `TaskResultResponse.code` 未纳入该值，导致任务列表与详情接口返回 HTTP 500。
3. **调度与任务边界**：到期预警扫描未对大集合 `IN (...)` 分片查询（SQLite 超过 999 参数报错）；首次刷新触发意外异常并耗尽重试时未回填 `next_check_at`；软删除期间运行中任务完成仍写入僵尸 `pending` 通知。
4. **认证与配置边界**：绕过 `cli.py` 直接以多 Worker 启动 `uvicorn` 时未校验 JWT/Refresh Pepper；邮箱变更提前清空已验证状态、清空/管理员修改邮箱未清理 `pending_email`、白名单仅在开启邮箱验证时生效；管理端保存 `turnstile` 模式未校验密钥非空、保存 `site_url` / `smtp_from` 未做格式校验；前端 SMTP 加密方式下拉框存在死代码分支；`docs/api/openapi.yaml` 存在多处字段漂移。
5. **反机器人误配置自锁风险**：即便在保存时拦截了 Turnstile 空密钥，管理员仍可能填入错误/失效的 Turnstile Key，或遇到外部验证服务不可用，导致管理员本人无法通过登录页进入后台恢复配置。

## 2. 决策

### 2.1 修复阻断与高优先级稳定性缺陷
- **通知约束对齐**：统一 `"config_error"` -> `"configuration_error"`，通过前向迁移 `9e0f12345678` 扩展 `notification_outbox_valid_outcome` 约束并在前端补齐中文结果映射。
- **任务结果码对齐**：在 `TaskResultResponse.code`、前端类型及展示逻辑中纳入 `"domain_deleted"`。
- **调度与刷新韧性**：`enqueue_due_expiration_warnings` 按 500 键分片去重并在满足 `limit` 后提前停止；意外异常终态失败补填 `next_check_at`；`complete_success` / `complete_failure` 仅对未软删除域名入队通知。
- **认证与配置强校验**：`main.py` lifespan 补齐多 Worker 密钥非空校验；`email_verification.begin()` 保留原已验证邮箱的 `email_verified_at` 直至新邮箱确认，自助/管理端改邮同步清除 `pending_email`，`email_domain_allowlist` 独立于邮箱验证开关生效；`RuntimePolicies` 要求 `turnstile` 模式密钥非空，`admin.py` 保存时校验 `site_url`（拒绝含 query/fragment/凭据）与 `smtp_from`。

### 2.2 反机器人双模式逃生登录入口（管理端长期链接 + 独立 `appctl` 一次性 CLI）
为彻底解决图形验证码或 Turnstile 误配置/不可用时的自锁问题，引入统一表 `anti_bot_escape_token`（前向迁移 `a1b2c3d4e5f6`），承接两类逃生令牌：

1. **模式 A：管理员长期绑定逃生入口（`persistent_admin`）**
   - 在管理端“安全设置 -> 人机验证”下方提供配置区块，可指定一名活跃管理员并生成 256-bit 随机子路径 `/escape/<token>`，支持随时重新生成（旧链接立即作废）或停用。
   - 仅允许所绑定的活跃管理员通过该路径免除反机器人验证登录；其他账号使用该路径统一返回通用校验失败（不泄露绑定对象）。
   - 按 ADR-0002 的管理端密钥回显原则，`persistent_admin` 允许在管理端页面回显复制，对应接口统一附加 `Cache-Control: no-store`。
2. **模式 B：独立运维 CLI `appctl escape-login`（`one_time_emergency`）**
   - 不采用主进程 `stdin` 监听，而是提供独立入口 `appctl`（`domainsmanager_api.appctl:main`），与 API 进程共享同一套 `.env`/环境变量与数据库。
   - 原因：多 Worker `uvicorn --workers`、systemd 服务与 Docker 后台容器均不适合交互式 `stdin`，且阻塞式 `stdin.readline` 会干扰优雅停机；独立 `appctl` 在全部署形态下行为完全一致，并为后续运维 CLI 能力预留清晰入口。
   - 每次执行 `appctl escape-login` 生成 15 分钟有效、一次性、不限登录用户的随机路径 `/escape/<token>`，数据库仅存 SHA-256 摘要（不存明文），登录成功后通过 `synchronize_session=False` 的条件更新原子消费，防止并发重放。
3. **统一安全边界**
   - 逃生入口**仅豁免**反机器人验证（图形验证码 / Turnstile / PoW），**绝不绕过**匿名 IP 限流、用户名限流、密码校验与封禁状态校验；
   - 不提供 `/escape/<token>` 有效性探测接口，前端直接渲染登录表单并提交至 `POST /api/v1/auth/login` 统一校验，登录成功后立即通过 `history.replaceState` 清理地址栏中的逃生路径；
   - 逃生入口的创建、更新、停用与每次逃生登录成功均写入 `SecurityAuditEvent`。

## 3. 验证与影响

- 所有核心改动均附带 SQLite 持久化与 API 回归测试；
- 前向迁移链保持单一线性头 `a1b2c3d4e5f6`；
- 静态检查（Ruff）、前端编译（`tsc -b && vite build`）及离线测试套件均通过。
