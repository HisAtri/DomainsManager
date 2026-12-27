# 分级速率限制

系统将**反机器人（图形验证码 / Cloudflare Turnstile）**与**速率限制**分层解耦。在「系统设置 → 安全设置」中以**人机验证**和**速率限制**为两大一级区域；速率限制区域并列提供三种互补、可按部署拓扑组合或替代的策略：

1. **用户与会话速率限制**（默认启用，不依赖客户端 IP）
2. **匿名接口 IP 速率限制（`X-Real-IP`）**（可选，默认关闭）
3. **算力速率限制（PoW）**（启用反机器人策略时自动生效，不依赖客户端 IP）

## 1. 用户与会话速率限制（默认启用）

管理员可在「系统设置 → 安全设置 → 操作频率限制」中即时调整配额与统计周期：

- **已认证接口（按用户 ID）**：
  - 普通接口：默认每 120 秒 300 次；
  - 高成本接口（新增域名、用户手动刷新域名、管理员手动刷新域名）：默认每 120 秒 30 次。
- **登录接口 `POST /api/v1/auth/login`（按规范化用户名）**：复用高成本策略，防止单账号暴力破解，同时避免同一 CDN/代理出口下的其他用户被波及。
- **刷新接口 `POST /api/v1/auth/token/refresh`（按 Refresh Cookie 摘要）**：复用普通策略；缺失 Cookie 直接返回 `401`。

后台 Worker、Scheduler 和 Notifier 不走 HTTP 速率限制。所有超限请求返回 `429 rate_limited`，并包含 `Retry-After`、`Cache-Control: no-store` 与 `request_id`。

## 2. 匿名接口 IP 速率限制（可选，默认关闭）

针对无稳定用户标识的匿名风险——例如随机撞库或高频拉取挑战——可在「系统设置 → 安全设置 → 操作频率限制」中显式开启 **启用匿名接口 IP 限流（X-Real-IP）**（`anonymous_ip_rate_limit_enabled`，默认 `false`）。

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

## 3. 算力速率限制（PoW）

当无法开启或依赖 IP 限流时，客户端可通过高频发送无效 Turnstile 令牌迫使服务端向 Cloudflare 发起大量 `siteverify` 请求（甚至触发 403），或高频调用图形验证码渲染接口耗尽服务端 CPU。

为此，PoW 被独立为速率限制策略（`domainsmanager_api/pow.py`，可在「系统设置 → 安全设置 → 速率限制」中选择 **PoW 方式**：`关闭` / `PBKDF2/SHA-256`；选择 `PBKDF2/SHA-256` 时可配置 **算力强度**，切回 `关闭` 时隐藏控件并保留原强度配置，且前端按需动态加载，关闭时不加载相关 JS）：

- **统一请求头传参**：所有受保护接口统一通过请求头 `X-PoW-Payload` 传递解载荷，不污染业务表单或 JSON Body。
- **覆盖范围**：
  - 图形验证码模式：保护 `GET /api/v1/anti-bot/captcha` 下发，同时继续作为新增域名、刷新域名的无感校验；
  - Turnstile 模式：保护所有携带 Turnstile 令牌的接口（登录、注册、新增域名、刷新域名），**在请求 Cloudflare `siteverify` 之前**校验 PoW；前端 Web Worker 与 Turnstile 并行计算以降低体感延迟。
- **Deterministic 预生成池与快路径验签**：
  - 后台工作线程通过 OpenSSL 驱动的 `hashlib.pbkdf2_hmac` 小批量平滑预生成 `(salt, nonce, key_prefix, key_signature)` 并常驻内存（未绑定时间戳与操作名，永久有效）。
  - 下发时 `pop()` 合并过期时间戳、`operation` 与 128-bit 随机 `id` 做整包 HMAC 签名；客户端回传校验只需检查时间戳 + 两次 HMAC 验签，零 PBKDF2 运算。
  - 可在「PBKDF2/SHA-256」子区域配置 **预生成池容量**（`pow_pool_size`，默认 `1000`，`0` 表示关闭预生成）和 **自动补充阈值**（`pow_pool_refill_threshold_percent`，`0～100` 整数百分比，默认 `60%`，建议 `20%～80%`）。
  - 若池被抽空，服务端输出节流 `WARNING` 告警并自动临时回退到非确定性实时校验模式（下发零 PBKDF2、校验在工作线程执行），防止刷下发接口打满 CPU。
- **防伪造与防重放**：
  - 两把 HMAC 密钥由主密钥域隔离派生，不新增 `.env` 字段。
  - 无 Redis 轻量部署使用 **双时间窗口集合（Double-Bucket）**，按挑战有效期 `O(1)` 轮换丢弃过期集合并把 128-bit ID 压缩为 16 字节 `bytes` 存储；启用 Redis 时沿用 `SET NX EX`。

## 后端

`DOMAINSMANAGER_RATE_LIMIT_BACKEND=memory` 是默认值，不需要额外服务，适合单进程单实例部署。

多实例部署请安装 `domainsmanager[rate-limit-redis]`，并配置：

```env
DOMAINSMANAGER_RATE_LIMIT_BACKEND=redis
DOMAINSMANAGER_RATE_LIMIT_REDIS_URL=redis://redis:6379/0
DOMAINSMANAGER_RATE_LIMIT_REDIS_KEY_PREFIX=domainsmanager:rate-limit
```

Redis 模式会在服务启动时执行 `PING`。Redis 地址缺失、客户端依赖未安装或 Redis 不可用时，服务会报错退出，且不会回退到内存实现。
