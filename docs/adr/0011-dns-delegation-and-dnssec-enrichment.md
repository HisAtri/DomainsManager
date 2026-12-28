# ADR-0011：标准化 DNSSEC（DS）与父区委派 NS 补全

- **状态**：已采纳并实施（2026-12-29）
- **关联文档**：`docs/architecture.md`、`docs/tld-support-matrix.md`、`docs/global-configuration-management.md`

## 1. 背景

域名监控链路已将 `dnssec_enabled` 与 `nameservers` 作为一等字段持久化、展示并参与 `changed_fields` 变更通知，但现有 WHOIS 数据源存在明显缺口：

1. 内置 44 个 WHOIS Profile 中有 30 个没有解析 DNSSEC 字段（其中 `.de`、`.ru`/`.su`、`.br`、`.be`、`.eu`、`.tr`、`.sk` 等主流 ccTLD 注册局的 WHOIS 报文自身就不返回 DNSSEC），导致列表页长期停留在「待获取」；
2. 另有 13 个 Profile 需要重写分块解析逻辑去适配不同格式的 NS 与 DNSSEC 字段；
3. 后续仍有 72 个可用 ccTLD 待扩展，而 DNS 协议对 `DS` 与 `NS` 提供了全球统一的 RFC 标准查询方式。

## 2. 协议语义边界与优先级

为了避免混入子区（DNS 托管商）视角导致状态漂移或告警震荡，`dnssec_enabled` 与 `nameservers` 均严格锚定在**父区（注册局）委派视角**：

### 2.1 DNSSEC 启用状态（`dnssec_enabled`）

- 统一通过公共 DNS（或系统默认 DNS）查询可注册域名的 `DS` 记录（`RD=1, CD=1`）。`DS` 仅托管于父区权威区，DNS 托管商无权修改；设置 `CD=1` 避免因上游校验型解析器在签名损坏时返回 `SERVFAIL` 而丢失真实发布状态。
- 响应判定规则：
  - `NOERROR` 且 `Answer` 段存在该域名的非空 `DS` 记录 → `True`；
  - `NOERROR` 且无 `DS` 记录（NODATA） → `False`；
  - `NXDOMAIN`（可能处于 `clientHold`/`serverHold` 临时停解）、`SERVFAIL`、超时或其他异常 → 返回 `None`，**回退保留 RDAP/WHOIS 的解析值**，防止域名被 Hold 或网络抖动时误写为 `False` 并触发告警。

### 2.2 原始委派 NS（`nameservers`）

- 普通递归查询 `NS` 会被子区（DNS 托管商）权威应答（`AA=1`）覆盖，与 WHOIS/RDAP 的父区委派 NS 语义不一致。
- 因此采用以下顺序：
  1. 优先采用 RDAP / WHOIS 解析出的非空 `nameservers`，非空即结束，不发起额外 DNS NS 查询；
  2. 仅当主查询成功、`expiration_status != "released"` 且 `nameservers` 为空时，通过公共/系统 DNS 查询 `domain.public_suffix` 的权威 `NS`（若无结果且与 `tld` 不同则退一级查 `domain.tld`，结果按 `public_suffix` 缓存）；
  3. 对最多 2 台父区权威服务器 IP 发起直连 UDP/TCP 53 **非递归查询（`RD=0`）**：
     - `AA=0` 时读取 `Authority` 段中 owner 严格等于 `registrable_domain` 的 `NS` 记录（忽略上级后缀的中间层转介）；
     - `AA=1` 时读取 `Answer` 段中 owner 严格等于 `registrable_domain` 的 `NS` 记录（兼容父子同区场景）；
     - 对主机名做 IDNA ASCII 小写、去尾点、去重并排序；
  4. 53 端口不可达、超时或异常时严格 fail-open，静默保持空列表，不影响主刷新任务成功，也不降级为递归 NS 混入子区数据。

### 2.3 已释放域名与失败隔离

- 当 `expiration_status == "released"` 时跳过全部 DNS 补全。
- 任一 DNS 补全步骤抛出的网络、超时或协议异常均被独立捕获，绝不阻塞另一步骤或使整次 `DomainLookupService.lookup()` 失败。

## 3. 依赖选型与传输实现

- 在 `pyproject.toml` 中显式声明 `dnspython>=2.7.0`（不再依赖 `email-validator` 的传递依赖），统一复用其 RFC 1035 / 4035 / 6891 / 7858 / 8484 协议实现与报文编解码，不自行拼装 DNS 二进制协议。
- **DoH（`https://`）说明**：`dnspython 2.9.x` 的内置可选依赖 `dnspython[doh]` 底层绑定 `httpx2` + `httpcore2` + `h2`，而本项目已使用 `httpx`（含 SOCKS 代理与服务级连接池）。为避免引入第二套 HTTP 客户端栈，DoH 仅使用 `dnspython` 的 `to_wire()` / `from_wire()` 完成 RFC 8484 报文编解码，HTTP `POST`（`application/dns-message`）复用现有 `httpx.AsyncClient`。
- **DoT（`tls://`）说明**：对 IP 字面量与域名统一传入 `server_hostname` 以启用 TLS 证书/IP SAN 校验；域名形式的 DoT 先通过系统默认 DNS 引导解析出 IP（带内存缓存），再将原域名作为 SNI 与证书校验名。
- **强制 `tcp://`**：直接调用 `dns.asyncquery.tcp`；`udp://` 先调用 `dns.asyncquery.udp(..., raise_on_truncation=True)`，遇 `TC=1` 截断自动回退 TCP。

## 4. 配置设计（`dns_upstreams`）

- 按 `AGENTS.md` 规范，不在 `.env` 中新增项，也不单独添加开关布尔项；在 `global_setting` 表及 `RuntimePolicies` 的「域名监控」分组下新增多行文本配置 `dns_upstreams`（前端由既有 `editor="textarea"` 自动渲染，无需改动前端代码）。
- 使用标准库 `urllib.parse.urlsplit` 解析多行文本，每行一个 URI，按书写顺序故障转移（Failover），最多 10 条并保序去重；留空表示使用运行环境默认 DNS（由 `dnspython` 读取 `/etc/resolv.conf` 或 Windows 注册表）：
  - `udp://` / `tcp://`：默认端口 `53`，Host 必须是合法 IPv4/IPv6 字面量（避免循环依赖），禁止 path / query / fragment / userinfo；
  - `tls://`：默认端口 `853`，Host 允许 IP 或域名，禁止 path / query / fragment / userinfo；
  - `https://`：默认端口 `443`，Host 允许 IP 或域名，path 为空时补齐 `/dns-query`，禁止 fragment / userinfo。
- 拒绝裸 IP（防止 `urlsplit("1.1.1.1:53")` 误把 IP 当 scheme）。配置保存时经由 `RuntimePolicies` 立即校验，非法输入返回 HTTP 422；保存成功后 API 与独立 Worker 在 5 秒内热重载生效。

## 5. 验证

- `tests/test_dns_enrichment.py`：离线覆盖 URI 解析校验、`DS` / `RD=0` 父区委派解析、多上游 Failover、UDP 截断转 TCP、DoH RFC 8484 报文编解码、DoT SNI 传参、缓存与 `force_refresh` 以及 `DomainLookupService` 集成；
- `tests/api/test_settings.py`：验证 `dns_upstreams` 默认值、合法更新与热生效、清空回退与非法 URI 返回 422；
- 最终运行 Ruff 格式/Lint 检查与离线 pytest 回归套件。
