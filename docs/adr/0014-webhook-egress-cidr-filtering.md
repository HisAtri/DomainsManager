# ADR-0014：Webhook 直连出站 CIDR 过滤与代理模式安全边界

- **状态**：已采纳并实施
- **日期**：2026-12-30
- **影响范围**：`domainsmanager_api/webhook_egress.py`、`domainsmanager_api/notifier.py`、`domainsmanager_api/runtime_policies.py`、`domainsmanager_api/global_setting_registry.py`、`domainsmanager_api/api/notifications.py`、`docs/webhook-delivery.md`、`frontend/src/`

## 1. 背景

Webhook 通知允许普通用户填写任意 `https://`（443 端口）端点。在公开部署场景下存在两类实际需求与风险：

1. **SSRF 风险与内网 Webhook 合法需求并存**：低权限用户可能将自控域名的 DNS 记录指向回环、内网、链路本地或云元数据地址（甚至利用 DNS Rebinding）；同时，部分自托管或容器化部署确实需要向内网或容器名对应的 Webhook 服务发送通知，不能硬编码一刀切封禁所有私网，也不宜引入接管 `iptables` 链等重运维方案。
2. **服务器出口 IP 泄露与代理模式的耦合**：管理员可通过 `webhook_proxy_url` 让 Webhook 走代理以隐藏服务器真实出口 IP。若在代理模式下仍在应用本地执行 DNS 解析，会通过权威 DNS 日志泄露服务器（或本地递归 DNS）IP；若仅拦截 IP 字面量而不拦截域名，则会制造无法防住内网域名解析的“伪安全”和不一致逻辑。

## 2. 决策

### 2.1 直连模式：自定义 `httpcore.AsyncNetworkBackend` 连接层目标 IP 过滤
- 新增 [webhook_egress.py](file:///Users/toluene/Program/DomainsManager/domainsmanager_api/webhook_egress.py)，实现 `FilteredAsyncNetworkBackend` 与薄封装的 `WebhookDirectTransport`（继承 `httpx.AsyncHTTPTransport`）。
- 在 `connect_tcp(host, port)` 建立 TCP 连接前，使用系统 `loop.getaddrinfo()` 解析目标主机（天然信任并兼容部署侧系统 DNS 与 `/etc/hosts`，满足容器名互访），将 IPv4-mapped IPv6（如 `::ffff:127.0.0.1`）解包为 IPv4 后按黑白名单过滤候选 IP，仅向策略放行的具体 IP 发起 TCP 连接。
- 若存在多条 A/AAAA 记录，仅过滤掉被禁止的候选 IP，按 RFC 8305（Happy Eyeballs v2）交错排布 IPv6/IPv4 地址族并截断最大候选数（默认 10 条），在统一的总超时预算（`asyncio.timeout`，涵盖 DNS 解析与全部建连尝试）内以 250ms 间隔错峰并发建连：避免多条不可达 IP 将建连耗时放大 $N$ 倍，也避免首 IP 黑洞（如无 IPv6 出口静默丢包）耗尽总超时导致无法回退到可达的 IPv4 地址；任一候选成功后立即取消其余尝试并关闭竞态下产生的多余连接。当全部候选 IP 均被策略拒绝时，抛出 `WebhookDestinationBlockedError` 并记为不可重试失败（`outcome = "blocked_destination"`，脱敏文案不暴露具体解析 IP）。
- 因建连直接使用已校验通过的 IP，而上层 TLS SNI、证书主机名校验与 `Host` 头仍由 `httpcore` 原生保留原始域名，从而在不改写 URL 的前提下彻底消除 DNS Rebinding（TOCTOU）窗口。

### 2.2 代理模式：完全交由代理侧处理，应用层不做本地解析与拦截
- 当管理员配置了 `webhook_proxy_url`（支持 `http://`、`https://`、`socks5://`、`socks5h://`，`httpcore` 均采用远端解析域名）时，投递路径不注入 `WebhookDirectTransport`，本地不发起任何目标 DNS 查询，也不执行本地 IP/CIDR 拦截。
- 相应地，通知规则的创建/更新接口仍只做 URL 语法校验，不混入 IP 拦截逻辑，避免直连与代理模式之间出现行为割裂。
- 在文档与管理后台设置页显式提示代理模式下的 SSRF 边界：建议管理员在代理侧使用可信公共 DNS，并对私网/保留网段配置 `Reject` 而非 `Direct` 规则。

### 2.3 基于 `global_setting` 的可配置 CIDR 黑白名单
- 在 `global_setting` 表（`RuntimePolicies`）新增两项通知设置（遵循 `.env` 仅承载无库启动必需项的约束）：
  - `webhook_blocked_cidrs`：默认预置 RFC 6890 / RFC 8190 及后续更新在 IANA Special-Purpose Address Registry 中标记为 `Globally Reachable = False` 的 33 条 IPv4/IPv6 CIDR；管理员可自由修改或清空（清空表示不拦截）。
  - `webhook_allowed_cidrs`：默认为空；**白名单优先于黑名单**，便于管理员精准放行特定内网主机或容器子网（如 `172.18.0.0/16`）而无需删改整段默认黑名单。
- 同步将 `303`/`307`/`308` 与 `301`/`302` 统一归类为 `redirect_rejected`。

## 3. 后果与约束

- `global_setting.value` 已为 `TEXT` 类型，新增全局配置项无需改表；新增 Alembic 迁移 `b2c3d4e5f601` 仅用于扩展 `notification_outbox.outcome` 的 CHECK 约束以放行 `blocked_destination`。
- 默认开箱即在直连模式下阻断 33 个非全局可达网段的 SSRF 访问；有内网/容器 Webhook 需求的管理员只需在 `webhook_allowed_cidrs` 中添加对应网段或调整黑名单即可。
- 代理服务器的后续转发行为超出本应用控制边界，需由部署方在代理层落实分流与 `Reject` 策略。
