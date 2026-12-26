# ADR-0004：移除 Turnstile `remoteip` 与默认关闭的 `X-Real-IP` 匿名限流

- 状态：已采纳
- 日期：2026-12-27
- 关联审计项：Medium 7（反向代理客户端 IP 与匿名限流）

## 背景

此前代码在 4 处直接使用直连地址 `request.client.host`：

1. Cloudflare Turnstile `siteverify` 请求携带 `remoteip`；
2. 未登录认证接口（`/auth/login`、`/auth/register`、`/auth/token/refresh`、`/auth/email-verifications/confirm`）按直连 IP 限流；
3. `/anti-bot/captcha` 与 `/anti-bot/pow` 按直连 IP 限流；
4. OAuth 入口按直连 IP 限流。

由于本项目面向自托管与多拓扑部署，无法预设使用者位于直连、Nginx/Caddy 反代、多层负载均衡还是 CDN 之后：

- 若 CDN 或反代未正确配置 `X-Forwarded-For` 或可信代理链，应用层直接取 `request.client.host` 会把大量正常用户归入同一代理/CDN 边缘节点 IP，导致大面积 `429` 误杀，且向 Turnstile 传递错误 `remoteip` 会影响人机校验。
- 若应用层默认盲信 `X-Forwarded-For`，客户端可伪造请求头绕过限流。
- 反之，若完全移除匿名 IP 限流，则匿名入口暴露两类风险：
  1. 登录接口遭受随机用户名撞库或压测；
  2. 客户端伪造形式合法的 Turnstile 令牌，以服务端为跳板高频请求 Cloudflare `siteverify`。

## 决策

1. **移除 Turnstile `remoteip` 参数**
   - `remoteip` 在 Cloudflare Turnstile API 中为可选参数；不再发送可避免传递内网或 CDN 边缘 IP。

2. **认证入口默认按稳定主体限流，不依赖客户端 IP**
   - `POST /api/v1/auth/login` 默认按规范化用户名摘要限流（`expensive` 策略）；
   - `POST /api/v1/auth/token/refresh` 默认按 Refresh Cookie 摘要限流（`normal` 策略），缺失 Cookie 直接 `401`；
   - 已认证接口继续按用户 ID 限流。

3. **提供默认关闭的匿名接口 IP 限流开关，仅信任 `X-Real-IP`**
   - 在数据库 `global_setting` 与 `RuntimePolicies` 中新增 `anonymous_ip_rate_limit_enabled`（默认 `false`），遵循 `.env` 最小化原则，不加入 `.env`。
   - 仅当管理员在「系统设置 → 系统运行 → 操作频率限制」中显式开启时，登录、注册、令牌刷新、邮箱验证确认、人机挑战签发与 OAuth 入口会在进入业务逻辑及 Turnstile `siteverify` **之前**执行 IP 限流。
   - IP 提取仅读取并规范化 `X-Real-IP` 请求头（`ipaddress.ip_address(...).compressed`），明确忽略 `X-Forwarded-For` 与 `request.client.host`。
   - 若开关已开启但请求缺失或携带非法 `X-Real-IP`，统一归入 `missing` 桶，防止通过省略或伪造非法头绕过限流。

## 后果

- **优点**：
  - 开箱即用部署在任何 CDN/反代拓扑下均不会因共享边缘节点 IP 触发大面积 `429`。
  - 管理员出于防攻击需求开启限流时，可在设置页直接找到明确开关并对照文档正确配置 `X-Real-IP`。
  - 开启后可有效拦截随机撞库以及伪造 Turnstile 令牌引发的服务端验证请求放大。
- **取舍与要求**：
  - 默认关闭状态下，随机撞库、注册接口与匿名挑战签发需依赖管理员开启本开关或由反代/CDN 层进行 IP 限流。
  - 开启 `anonymous_ip_rate_limit_enabled` 的部署者必须确保最外层反向代理覆写客户端提交的 `X-Real-IP`。
  - 详见 [rate-limiting.md](../rate-limiting.md) 中的 Nginx、Cloudflare 与 Caddy 配置示例。
