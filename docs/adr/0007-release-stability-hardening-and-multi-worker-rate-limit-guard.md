# ADR-0007：Release 前核心稳定性加固与多 Worker 内存限流强校验

- **状态**：已采纳（2026-12-28）
- **关联文档**：`docs/rate-limiting.md`、`docs/adr/0003-runtime-boundaries-api-contracts-and-frontend-polish.md`、`docs/adr/0006-deterministic-pow-pool-and-double-window-replay.md`

## 背景

在 Release 前整体静态与动态审计中，发现若干影响服务可用性、并发一致性与运维安全的核心缺陷：

1. **全局策略热重载与批量校验缺陷**：`Resources.reload_global_policies()` 将所有 `string` 类型空值归一化为 `None`，导致不可空字符串策略（`turnstile_site_key`、`turnstile_secret_key`、`email_domain_allowlist`）清空后永久触发 `ValidationError`；同时 `PUT /admin/settings` 误用 `Settings`（`extra="ignore"`）做预校验，绕过了 `RuntimePolicies` 跨字段约束。
2. **Wheel 部署就绪探针失效**：`Resources.database_ready()` 硬编码仓库根路径下的 `alembic.ini`，未复用 `create_alembic_config()`，导致 wheel 安装后 `/health/ready` 恒返 503。
3. **多 Worker 模式下内存限流与防重放失效**：`MemoryRateLimitStore` 的计数窗口与双窗口防重放集合仅驻留在单进程内存中，多 Worker 下会造成配额放大 N 倍及 PoW/CAPTCHA 跨进程重放；且内存窗口字典无容量上限，存在随机 key 洪泛 OOM 风险。
4. **任务调度、通知投递与查询层稳定性隐患**：首次刷新终态失败的域名 `next_check_at` 保持 `NULL` 导致永久脱离调度；上游 5xx 与 TCP 传输错误未归类为可重试故障；无上限 `Retry-After` 可永久封锁端点；过期租约重领未检查 `max_attempts`；SQLite 下 Outbox 终态写回缺少 `lease_token` 条件更新围栏；邮箱验证发信失败未回滚状态；前端 `/email/verify#token=...` 会被路由守卫覆写且 `source_url` 未校验协议。

## 决策

1. **多 Worker 模式强制要求 Redis 限流后端（Fail-Fast）**：
   - 在 `domainsmanager_api/cli.py` 与 `domainsmanager_api/main.py` lifespan 启动阶段，当检测到 `DOMAINSMANAGER_WORKERS > 1` 或 `WEB_CONCURRENCY > 1` 且 `rate_limit_backend == "memory"` 时直接拒绝启动，明确要求配置 `DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis`。
   - 不引入数据库限流表或本机 IPC 协调进程，避免写锁放大与过度设计，也不向 `.env` 新增逃生开关。
   - 单进程内存限流存储 `MemoryRateLimitStore` 增加默认 `max_entries=100_000` 有界上限，超限时先清理过期键、仍满则淘汰最旧条目。
2. **全局策略序列化与乐观锁一致化**：
   - `reload_global_policies()` 仅对 `RuntimePolicies` 中默认值为 `None` 的可空字符串字段执行 `raw or None`，非空 `str` 字段保留 `""`。
   - `PUT /admin/settings` 统一改用 `RuntimePolicies.model_validate(...)`，并与单键更新一并改用条件 `UPDATE ... WHERE key = :k AND version = :v` + `IntegrityError -> 409` 防护并发写覆盖。
3. **邮箱验证先发信后落库**：
   - `PATCH /auth/me` 与 `POST /auth/me/email-verifications/resend` 先生成令牌并发信，成功后再写入 `EmailVerificationChallenge` 与 `pending_email`，避免发信失败污染已验证邮箱或白白消耗 60 秒重发冷却。
   - `POST /auth/register` 在账号已提交后若发信失败，仅记录 `pending_email`（不建挑战、不消耗冷却）并正常返回登录态，引导用户稍后重发。
4. **任务、Outbox 与查询客户端容错闭环**：
   - 租约过期且已耗尽 `max_attempts` 的任务与通知在认领阶段直接收口为终态（`failed` / `dead_letter`）。
   - 首次刷新终态失败或命中新鲜度短路时，为开启监控且 `next_check_at is None` 的域名补齐下次检查时间。
   - 上游 5xx 与 `httpx.TransportError`/`OSError` 归类为 `temporary_failure` 支持退避重试；上游 `Retry-After` 在解析、Endpoint Gate 封锁与任务延期三处均受上限约束。
   - `DomainLookupService` 共享单一 `httpx.AsyncClient` 连接池并在 `Resources.close()` 统一关闭，所有流式读取统一受 `asyncio.timeout` 总耗时约束；`NotificationOutbox` 终态写回改用 `lease_token` 条件更新围栏。
5. **前端安全与落地页修复**：
   - `guardHashNavigation` 放行 `/email/verify` 落地页以保护 `#token=...`；`LookupResult` 仅对 `http(s)://` 渲染可点击外链；未登录/引导页统一挂载 `SiteFooter`；`AuthScreen` 等待 `/api/v1/site/config` 加载完成后再允许提交。

## 影响与暂缓项

- Webhook 规则细化、SSRF 统一防护（含 Webhook、RDAP 重定向/referral、WHOIS DNS 内网拦截）、Webhook HMAC 签名以及 `GET /anti-bot/pow` 匿名限流策略留待后续专题决策，不在本 ADR 范围内。
