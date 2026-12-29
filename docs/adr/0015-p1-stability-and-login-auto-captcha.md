# ADR-0015：P1 稳定性修复、非 HTTPS 前端兼容与登录连续失败自动图形验证码

- **状态**：已采纳并实施（2026-12-30）
- **关联文档**：`docs/adr/0009-release-hardening-user-ops-and-worker-resilience.md`、`docs/adr/0010-pow-decoupling-and-p3-hardening.md`

## 1. 背景与设计原则

在发布前整体静态与动态审计中，确认了 6 项需在 Release 前收口的稳定性与边界缺陷，同时进一步明确产品安全设计原则：

- **不对用户运行环境做断言**：不默认用户部署于 HTTPS（例如局域网 HTTP、内网反代等场景均需正常可用），不自行硬性施加默认限流或默认 PoW；项目默认前置网络环境可由 WAF/网关承担流量防护，内置 PoW 与匿名 IP 限流均保持按需启用。
- **登录弱防护兜底**：在未开启匿名 IP 限流且关闭全局反机器人模式（`anti_bot_mode="disabled"`）的场景下，为防止单账号被无门槛暴力撞库，当同一用户连续登录失败 **超过 5 次** 时，自动对该用户触发图形验证码校验。
- **RDAP 不引入额外 SSRF 拦截**：低权限用户无法控制 RDAP 端点发现与 DNS 解析，不对 RDAP 查询增加多余的 SSRF 过滤。

## 2. 决策与变更

### 2.1 后端 P1 稳定性与校验缺陷修复
1. **刷新策略上限对齐（`domainsmanager_api/schemas/refresh_policy.py`）**：`RefreshPolicyPatch.successful_refresh_ttl_seconds` 补齐上限 `le=2_592_000`（与全局配置注册表一致），阻止超大整数落库后导致 `reload_global_policies()` 触发 `OverflowError` 持续崩溃。
2. **清理保留活跃域名最新成功快照（`domainsmanager_api/cleanup.py`）**：`cleanup_statements()["checks"]` 排除每个未软删除（`deleted_at IS NULL`）域名最新一条 `outcome="success"` 的 `DomainCheck`，避免长期未刷新或连续失败的活跃域名被误删唯一成功快照，进而静默破坏到期预警与 `changed_fields` 变更检测。
3. **管理端时间筛选 UTC 规范化（`domainsmanager_api/api/admin.py`）**：为 `GET /admin/security-audit-events`、`GET /admin/domain-checks`、`GET /admin/domains` 统一增加 `_normalize_utc_range()`，将 naive `datetime` 规范为 UTC 并校验起止时间顺序，消除 PostgreSQL `TIMESTAMPTZ` 查询下的 `DataError`（HTTP 500）。
4. **CLI 建号邮箱格式校验（`domainsmanager_api/appctl.py`）**：`appctl user create --email` 使用 `TypeAdapter(EmailStr)` 校验邮箱格式，避免非法字符串落库后导致用户列表与 `/auth/me` 响应序列化 HTTP 500。
5. **邮箱验证并发发信竞态与重发保护（`domainsmanager_api/email_verification.py`、`domainsmanager_api/api/auth.py`）**：
   - 将冷却校验与 challenge 落库前移至外部 SMTP 发送之前（`reserve_challenge` 行锁串行化预占），发信成功后 `finalize_challenge` 更新 `pending_email`，发信失败则 `release_challenge` 回滚删除预占记录；既阻断并发发信穿透 60 秒冷却，又保持发信失败不消耗冷却与不污染原邮箱状态；
   - `POST /auth/me/email-verifications/resend` 补齐与 `PATCH /auth/me` 一致的 `expensive` 限流，并复核 `email_verification_enabled` 与 `email_domain_allowlist`。

### 2.2 无 IP 限流及反机器人时的单用户连续失败自动图形验证码
- **触发条件**：`policies.anti_bot_mode == "disabled"` 且 `not policies.anonymous_ip_rate_limit_enabled`（且未使用 `escape_token` 逃生登录）。
- **计数与生命周期（`domainsmanager_api/rate_limit.py`）**：在 `RateLimitStore`（同时支持内存与 Redis 多实例）新增带 TTL 的计数原语 `get_counter` / `increment_counter` / `reset_counter`，按规范化用户名哈希记录 `login_failures`（TTL 30 分钟，每次失败刷新 TTL，登录成功后立即清零）。
- **前后端交互（`domainsmanager_api/anti_bot.py`、`domainsmanager_api/api/auth.py`、`frontend/src/api.ts`、`frontend/src/auth-pages.tsx`）**：
  - 连续失败次数 `> 5`（第 6 次失败）时，登录错误响应附带 `X-Captcha-Required: true` 响应头，前端立即展示登录图形验证码；
  - 后续未携带验证码提交返回 `422 captcha_required`，携带验证码时复用 `verify_image_captcha()` 原子消费并校验；
  - `GET /api/v1/anti-bot/captcha?operation=login` 在上述降级模式下允许按需下发登录验证码（`operation=register` 仍保持 404）。

### 2.3 前端非 HTTPS 环境兼容与刷新去重（`frontend/src/api.ts`）
- 新增 `createIdempotencyKey()`，在非 HTTPS（无 `crypto.randomUUID`）环境下回退至 `crypto.getRandomValues` 生成标准 UUIDv4，消除局域网/内网 HTTP 部署点击刷新直接抛 `TypeError` 的问题。
- 在 `ApiClient.request()` 中比对发起请求时的 `access_token` 与当前内存令牌，若并发期间其他请求/标签页已完成刷新则直接复用新令牌重试，避免重复触发 Refresh Token 轮换。
- 结合 `BroadcastChannel` 内存广播新令牌（不持久化到 `localStorage`）与 `!navigator.locks` 下的短租约 `localStorage` 互斥锁，降低非 HTTPS 多标签页并发刷新触发 `refresh_token_replayed` 踢下线的风险。

## 3. 验证

- 针对每项修复补充了单元测试与 API 回归测试；
- 运行 Ruff 静态检查、离线 pytest 回归套件与前端生产构建 `npm run build` 均通过。
