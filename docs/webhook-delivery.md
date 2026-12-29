# Webhook 投递规范

## 事件格式

Webhook 使用 HTTPS `POST` 投递 JSON。每次入队生成不可变事件，重试沿用相同的 `id`：

```json
{
  "id": "f3491fd7-ef27-48a0-8f44-57e9d9a4680c",
  "type": "domain.status_changed",
  "api_version": "2026-08-30",
  "created_at": "2026-08-30T12:34:56Z",
  "webhook": {
    "id": "c56e3b6c-d0cd-4f17-a21a-2811495a76ce",
    "name": "生产环境告警"
  },
  "data": {
    "domain_id": "…",
    "check_id": "…",
    "changed_fields": ["statuses"]
  }
}
```

支持的事件为 `domain.expiration_warning`、`domain.status_changed` 和
`domain.query_failed`。`webhook.name` 是用户配置名称的入队时快照；规则改名不改变已入队事件。

## 出站安全边界

- Endpoint 只允许 `https`，端口必须省略或为 `443`；URL 不允许凭据和 fragment。
- TLS 证书严格验证，请求方法固定为 `POST`，禁止跟随重定向。
- **直连模式**（`webhook_proxy_url` 为空）：在 TCP 建连前通过系统 DNS / `/etc/hosts` 解析并按管理员配置的 CIDR 黑白名单过滤目标 IP，并直接连接校验通过的 IP 以防止 DNS Rebinding。
  - `webhook_blocked_cidrs` 默认预置 RFC/IANA 规定的 33 个 `Globally Reachable = False` IPv4/IPv6 网段，管理员可修改或清空。
  - `webhook_allowed_cidrs` 优先级高于黑名单，用于精准放行特定内网服务或容器子网。
- **代理模式**（配置了 `webhook_proxy_url`）：Webhook Client 不读取环境代理，仅使用管理员配置的代理地址（支持 `http`、`https`、`socks5`、`socks5h`，域名均交由代理远端解析）。代理模式下本地不做 DNS 解析，也不执行本地目标 IP 拦截，以避免 DNS 泄露源站 IP 或造成规则不一致；请在代理侧使用可信公共 DNS，并对内网/保留网段配置 `Reject` 而非 `Direct` 规则以防 SSRF。
- 响应采用流式接口，只读取状态与必要的 `Retry-After` 头，随后关闭响应；不读取或解压响应体。
- 当前不提供 HMAC 签名，Endpoint URL 应视为 bearer endpoint。

## 成功、失败与重试

- `2xx`：成功。
- `301`/`302`/`303`/`307`/`308`：拒绝重定向，不重试。
- `429`：速率受限并重试，优先采用 `Retry-After`。
- `408` 和 `5xx`：重试；其他 HTTP 状态终止自动重试。
- 直连目标被出站 CIDR 策略拦截（`blocked_destination`）：不重试，且不向用户暴露解析出的目标 IP。
- 网络、代理和连接中断可重试；TLS 验证失败不重试。

投递历史只向用户返回脱敏结果。`2xx`、`301`、`302`、`303`、`307`、`308`、`429` 显示实际状态码，其他状态只显示
`3**`、`4**` 或 `5**`。响应头、响应体、Endpoint、代理地址和底层异常原文均不写入用户投递历史。
