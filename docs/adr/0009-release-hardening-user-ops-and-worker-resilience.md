# ADR-0009：Release 核心收口、管理端/运维用户管理与 Worker 韧性加固

- **状态**：已采纳并实施（2026-12-28）
- **关联文档**：`docs/adr/0007-release-stability-hardening-and-multi-worker-rate-limit-guard.md`、`docs/adr/0008-release-blockers-and-anti-bot-escape-login.md`、`docs/api/openapi.yaml`

## 1. 背景

在 ADR-0008 后的全量静态与动态审计中，识别出一批影响发布稳定性的缺口，包括：无密码重置与管理端建号/角色管理能力、混传时区查询触发 HTTP 500、验证邮件与设置接口安全漏洞、通知 Outbox 与邮箱验证开关状态脱节、重试失败告警风暴、PyInstaller 打包缺少运行时资源、OpenAPI 契约漂移，以及后台 Worker 启动/取消/清理/重排等韧性隐患。

按讨论结论，本轮有意**跳过**：长期逃生登录链接路径改造（暂不处理）、TLD 支持与 Webhook 数据体/SSRF 方案（另行讨论）、密码复杂度硬性策略。

## 2. 决策与变更

### 2.1 安全、配置与核心业务缺陷收口
1. **日期范围时区规范化**：`DomainListParameters` 与 `list_domain_checks` 将无时区时间统一按 UTC 规范化后再比较，消除混传 naive/aware 时间导致的未捕获 `TypeError`（HTTP 500）。
2. **邮件验证冷却与密钥缓存防护**：`PATCH /api/v1/auth/me` 发验证邮件前强制施加 `expensive` 限流与 60 秒冷却校验；`GET/PUT /api/v1/admin/settings` 及 `PUT /api/v1/admin/settings/{key}` 统一附加 `Cache-Control: no-store`。
3. **邮箱验证状态与邮件通知对齐**：`AuthService.register()` 与 `update_profile()` 不再在关闭邮箱验证时自动写入 `email_verified_at`；邮件通知入队（`tasks.py`）与认领（`notifications.py`）统一依据 `email_verification_enabled` 决定是否要求 `email_verified_at IS NOT NULL`，不满足条件时不入队，避免僵尸 `pending` 与后续补验集中爆发。
4. **失败告警收敛**：`complete_failure()` 仅在终态失败（`retry_at is None`）且域名未软删除时入队 `domain.query_failed`，消除瞬态重试告警风暴。
5. **PyInstaller 资源完整性**：`domainsmanager-server.spec` 纳入 `domainsmanager_api/email_templates` 以及 `captcha` / `tldextract` 包数据文件。
6. **Cookie、CSRF 与安全响应头**：拦截 `refresh_cookie_samesite="none"` 与 `refresh_cookie_secure=False` 组合；为依赖 Refresh Cookie 的 `POST /auth/logout` 与 `POST /auth/token/refresh` 增加同源 `Origin`/`Referer` 校验（无来源头的非浏览器请求保持兼容）；全局中间件默认注入 `X-Content-Type-Options: nosniff`、`X-Frame-Options: DENY` 与 `Referrer-Policy: no-referrer`。
7. **图形验证码单次消费**：`anti_bot.verify()` 在比对答案前即原子消费 `captcha_token` 的 `jti`，防止答错后在同一令牌有效期内无限猜解。
8. **`X-Real-IP` 缺失放行与节流告警**：不增加 `X-Forwarded-For` 回退；显式开启匿名 IP 限流但缺失/非法 `X-Real-IP` 时直接放行不做限流，并每 60 秒最多输出一次 `WARNING` 日志提醒检查反代头转发。
9. **弱密钥启动告警**：启动时检测 `DOMAINSMANAGER_JWT_SECRET_KEY` / `DOMAINSMANAGER_REFRESH_TOKEN_PEPPER` 是否为默认占位符（`replace-me`/`change-me`）或不足 32 字节，输出 `WARNING` 日志但不阻断启动。

### 2.2 用户管理闭环、`appctl` 命令树与审计增强
1. **管理端用户接口与前端 UI**：
   - 新增 `POST /api/v1/admin/users`（不受公开注册开关 `registration_enabled` 限制）；
   - 扩展 `PATCH /api/v1/admin/users/{user_id}` 支持角色调整，禁止自降级与降级最后一名活跃管理员；
   - 新增 `POST /api/v1/admin/users/{user_id}/reset-password`，**必须显式传入 `new_password`**（不做自动生成），附 `Cache-Control: no-store` 并立即吊销全部既有会话与刷新令牌；
   - 前端用户管理与详情页同步补齐「新建用户 / 调整角色 / 重置密码」界面，并修复 `oauth_password_already_set` 错误码映射。
2. **`appctl` 分层命令树**：保留顶层 `escape-login` 兼容，新增 `user list|get|create|set-role|reset-password|delete`。删除用户保护最后一名活跃管理员，保留审计记录（将 `actor_user_id` 置空后写入 `cli.user_deleted`），依赖数据库已启用的级联/置空外键清理所属记录（SQLite 连接默认开启 `PRAGMA foreign_keys=ON`）。
3. **安全审计完善**：`get_auth_context()` 基于 `X-Real-IP` 填充单向哈希 `ip_hash`（不存明文 IP）；补齐 `auth.login_failed`、`auth.escape_login_failed`、`auth.email_verification_requested`、`auth.email_verified`、`admin.test_email_sent`、`admin.domain_refresh_requested` 事件；审计响应暴露 `request_id` 与脱敏 `event_metadata`（仍不暴露 `ip_hash`），并在前端补齐中文事件名。
4. **OpenAPI 契约对齐**：`docs/api/openapi.yaml` 同步纳入新增/变更接口与请求响应 Schema，移除过时字段与未使用的 `Idempotency-Key` 声明，双向契约测试全部通过。

### 2.3 后台队列、清理与 Worker 韧性
1. **僵尸 `running` 租约收口**：`claim()` 与 `claim_outbox()` 在租约过期回收阶段优先收敛已软删除域名任务（`info`/`domain_deleted`）及已删域名/已停用或已删规则通知（`skipped`/`suppressed`），不受 `attempt_count < max_attempts` 限制。
2. **`cleanup.py` 安全增强**：`checks` 清理排除被 `NotificationOutbox` 引用的记录；`notifications` 清理保留尚未过期域名的 `domain.expiration_warning` 已发去重键；按依赖拓扑序删除并以真实 `rowcount` 返回计数；新增 `escape_tokens` 与 `endpoint_gates` 目标。
3. **Worker 启动防护与一体化监督**：`worker`/`scheduler`/`notifier_worker` 将首次策略加载移入 `try/finally` 与重试循环；`server.py` 一体化模式为三个后台协程增加监督循环，异常退出记录堆栈日志、将 `Resources.background_health` 标为不健康（`/health/ready` 返回 503）并带指数退避自动重拉。
4. **在途任务取消与 SMTP 配置优先级**：外部取消刷新或投递时先取消并回收子协程，通知续租失败主动中断在途投递；`delivery_settings()` 仅在缺失 `smtp_encryption` 时回退读取历史 `smtp_starttls`。
5. **启动错峰与原子 PATCH**：移除 `worker.py` 启动时重复调用的 `spread_overdue()`，并在 `spread_due()` 引入 `min(5m, interval/2)` 逾期宽限期避免误推迟刚入队的正常定时任务；将 `PATCH /notification-rules/{rule_id}` 收敛至单一加锁事务消除并发覆盖竞态。

## 3. 验证

- 每一项修复均独立完成「修改 → 回归测试 → Ruff 检查 → 独立 Git Commit」；
- 最终执行全量 Ruff 检查/格式化校验、离线 pytest 回归套件与前端生产构建 `npm run build`。
