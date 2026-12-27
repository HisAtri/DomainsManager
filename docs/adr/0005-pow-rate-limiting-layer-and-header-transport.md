# ADR-0005：将 PoW 独立为速率限制策略并统一 `X-PoW-Payload` 请求头传参

- 状态：已采纳
- 日期：2026-12-27
- 关联决策：[ADR-0004](0004-turnstile-remoteip-and-opt-in-x-real-ip-rate-limiting.md)

## 背景

在 ADR-0004 将匿名 IP 限流（`X-Real-IP`）设为默认关闭后，若部署环境未开启 IP 限流，反机器人入口仍存在两类无成本放大风险：

1. **Turnstile 校验放大**：攻击者批量发送形式合法的无效 Turnstile 令牌，迫使服务端高频请求 Cloudflare `siteverify`，可能触发 403 或限流。
2. **图形验证码渲染消耗**：攻击者高频调用 `GET /api/v1/anti-bot/captcha`，持续触发 PIL 图像渲染消耗服务端 CPU。

同时，原有设计将 PoW 绑死在 `image_captcha` 模式下（后台设置中也放在“图形验证码样式”下），且 `pow_payload` 混入部分 JSON 请求体中，概念边界不清晰，无法统一保护 `GET`、表单登录和 JSON 接口。

## 决策

1. **明确模块边界：反机器人 vs 速率限制**
   - **反机器人模块（`domainsmanager_api/anti_bot.py`）**：只并列提供两种人机验证方式——**图形验证码**与 **Cloudflare Turnstile**。
   - **速率限制模块（`domainsmanager_api/rate_limit.py` + `domainsmanager_api/pow.py`）**：并列提供三种互补/可替代的速率控制策略——**用户与会话速率限制**、**匿名 IP 速率限制（`X-Real-IP`）**与**算力速率限制（PoW）**。
   - 后台设置页「系统设置 → 安全设置」以 **人机验证** 与 **速率限制** 作为两大一级区块：图形验证码样式与 Cloudflare Turnstile 作为「人机验证」的下级子区域按选项显隐；**PoW 方式**（`pow_mode`：`disabled` / `pbkdf2_sha256`）置于「速率限制」区块内与用户配额、`X-Real-IP` 开关并列，选中 `PBKDF2/SHA-256` 时展开下级难度子区域（`pow_difficulty`），切换选项时仅隐藏控件而保留既有配置值不清空。
   - 前端将 `altcha/lib` 与 `pbkdf2` Worker 改为动态按需 `import()`，当 `pow_mode == "disabled"`（通过 `/api/v1/site/config` 下发并纳入 ETag）时，浏览器不下载也不执行 PoW 相关 JS。

2. **PoW 保护所有高成本反机器人入口**
   - `GET /api/v1/anti-bot/pow` 在任意启用反机器人模式（`image_captcha` 或 `turnstile`）下开放，支持 `operation`：`captcha`、`register`、`login`、`create_domain`、`refresh_domain`。
   - `image_captcha` 模式：`GET /api/v1/anti-bot/captcha` 先校验 `operation=captcha` 的 PoW 再渲染图片；新增与刷新域名继续由 PoW 承担无感校验。
   - `turnstile` 模式：所有携带 Turnstile 令牌的接口在请求 Cloudflare `siteverify` **之前**必须先通过对应 `operation` 的 PoW 校验；前端在 Web Worker 中与 Turnstile 并行计算 PoW，避免叠加等待时间。

3. **统一请求头传参 `X-PoW-Payload`**
   - 移除 `CreateDomainRequest` 与 `RefreshDomainRequest` 请求体中的 `pow_payload` 字段，所有受保护接口（`GET` / Form / JSON）统一通过 `X-PoW-Payload` 请求头提交 PoW 解。
   - `CORSMiddleware` 放行 `X-PoW-Payload`，并在 OpenAPI 契约中声明复用参数 `PowPayloadHeader`。

4. **防伪造、防重放与非阻塞验算**
   - 当前阶段继续沿用 `PBKDF2/SHA-256`（后续算法性能实验另行评估）。
   - 每个 PoW 挑战显式携带服务端 HMAC 签名、128-bit 随机 `id`（`secrets.token_hex(16)`）、`operation` 绑定与过期时间戳 `expires_at`；服务端通过 `asyncio.to_thread(verify_solution, ...)` 在工作线程完成验算，并通过 `rate_limiter.consume_once("pow", id, ttl)` 原子防重放。

## 后果

- **优点**：
  - 在不依赖客户端 IP 限流的默认部署中，依然能有效阻止 Turnstile `siteverify` 放大攻击与图形验证码渲染刷量。
  - 业务 Schema 彻底去除防刷字段，所有 HTTP 方法与内容类型共享同一套 `X-PoW-Payload` 传输协议。
  - 管理员在「安全设置」界面即可清晰理解反机器人（图形验证码 / Turnstile）与速率限制（用户 / IP / PoW）的分层与替代关系。
- **取舍**：
  - `POST /domains` 与 `POST /domains/{id}/refresh` 不再接受请求体内的 `pow_payload`（当前尚未发布 Release，无外部破坏面）。
  - 跨域前后端分离部署下 `GET /anti-bot/captcha` 因携带自定义头会触发一次 CORS 预检（已放行）。
