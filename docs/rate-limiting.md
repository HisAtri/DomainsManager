# 分级速率限制

系统采用分层限流策略，避免在反向代理或 CDN 拓扑不明时误伤共享出口或边缘节点 IP。

## 默认启用的限流（不依赖客户端 IP）

管理员可在「系统设置 → 系统运行 → 操作频率限制」中即时调整配额与统计周期：

- **已认证接口（按用户 ID）**：
  - 普通接口：默认每 120 秒 300 次；
  - 高成本接口（新增域名、用户手动刷新域名、管理员手动刷新域名）：默认每 120 秒 30 次。
- **登录接口 `POST /api/v1/auth/login`（按规范化用户名）**：复用高成本策略，防止单账号暴力破解，同时避免同一 CDN/代理出口下的其他用户被波及。
- **刷新接口 `POST /api/v1/auth/token/refresh`（按 Refresh Cookie 摘要）**：复用普通策略；缺失 Cookie 直接返回 `401`。

后台 Worker、Scheduler 和 Notifier 不走 HTTP 速率限制。所有超限请求返回 `429 rate_limited`，并包含 `Retry-After`、`Cache-Control: no-store` 与 `request_id`。

## 匿名接口 IP 限流（可选，默认关闭）

针对无稳定用户标识的匿名风险——例如随机撞库或伪造形式合法的 Turnstile 令牌经服务端转发放大外部验证请求——可在「系统设置 → 系统运行 → 操作频率限制」中显式开启 **启用匿名接口 IP 限流（X-Real-IP）**（`anonymous_ip_rate_limit_enabled`，默认 `false`）。

开启后，以下匿名入口会在进入核心逻辑及 Turnstile `siteverify` **之前** 执行 IP 限流：

- `POST /api/v1/auth/login`（高成本策略，叠加于用户名限流之前）
- `POST /api/v1/auth/register`（高成本策略）
- `POST /api/v1/auth/token/refresh`（普通策略，叠加于令牌限流之前）
- `POST /api/v1/auth/email-verifications/confirm`（高成本策略）
- `GET /api/v1/anti-bot/captcha`、`GET /api/v1/anti-bot/pow`（普通策略）
- OAuth 授权、绑定与回调入口（高成本策略）

### 为何仅信任 `X-Real-IP` 且默认关闭

- 应用层**只读取 `X-Real-IP`**，严格忽略 `X-Forwarded-For` 与直连 `request.client.host`；IPv6 会规范化（如 `2001:0db8::1` 与 `2001:db8::1` 归为同一桶）。
- 若已开启限流但请求缺失或携带非法 `X-Real-IP`，会统一落入 `missing` 桶，防止客户端通过省略或伪造非法头绕过限流。
- 默认关闭可避免在未经配置代理头的部署中将所有流量归为同一反代或 CDN 边缘 IP，导致大面积误杀 `429`。

> **Turnstile `remoteip`**：服务端校验 Turnstile 时不传递可选的 `remoteip` 参数，避免反代/CDN IP 不准确反而影响校验成功率。

### 反向代理配置示例

开启前请务必确保最外层反向代理**覆写**客户端传入的 `X-Real-IP`（防止客户端伪造）：

**Nginx（直连用户）**

```nginx
proxy_set_header X-Real-IP $remote_addr;
```

**Nginx（位于 Cloudflare CDN 之后）**

```nginx
# 仅在确认源站只接受 Cloudflare 回源 IP 时使用 CF-Connecting-IP
proxy_set_header X-Real-IP $http_cf_connecting_ip;
```

**Caddy（直连用户）**

```caddyfile
reverse_proxy 127.0.0.1:7920 {
    header_up X-Real-IP {remote_host}
}
```

如果使用多层负载均衡或 Cloudflare，请在最外层剥离或覆盖客户端自带的 `X-Real-IP`，再转发给应用。

## 后端

`DOMAINSMANAGER_RATE_LIMIT_BACKEND=memory` 是默认值，不需要额外服务，适合单进程单实例部署。

多实例部署请安装 `domainsmanager[rate-limit-redis]`，并配置：

```env
DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis
DOMAINSMANAGER_RATE_LIMIT_REDIS_URL=redis://redis:6379/0
DOMAINSMANAGER_RATE_LIMIT_REDIS_KEY_PREFIX=domainsmanager:rate-limit
```

Redis 模式会在服务启动时执行 `PING`。Redis 地址缺失、客户端依赖未安装或 Redis 不可用时，服务会报错退出，且不会回退到内存实现。
