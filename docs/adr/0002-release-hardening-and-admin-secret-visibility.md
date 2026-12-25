# ADR-0002：Release 发布加固决策与管理端密钥明文回显边界

- **状态**：已采纳并实施
- **日期**：2026-12-26
- **影响范围**：`domainsmanager_api/`、`domainsmanager_application/`、`domainsmanager_lookup/`、`domainsmanager_persistence/`、`migrations/`、`frontend/src/`、`.github/workflows/`

## 1. 背景

在 DomainsManager 首次正式 Release 前的全量静态与动态审计中，暴露出安全防重放、未登录限流、邮箱验证顺序、强制刷新与到期通知正确性、后台 Worker 稳定性、数据库迁移漂移、前端会话失效处理以及交付基线等多项问题。同时，团队需要明确两项高敏感设计边界：

1. 管理端全局设置页面中的密钥类配置（`smtp_password`、`turnstile_secret_key`、`github_client_secret`、`linuxdo_client_secret`）是否允许明文回显；
2. 出站 Webhook / RDAP 的 SSRF 限制与用户本地/内网 Webhook 使用场景之间的权衡。

## 2. 决策

### 2.1 管理端全局设置允许密钥明文响应与展示
- **决策**：`GET /api/v1/admin/settings` 与 `PUT /api/v1/admin/settings` 维持明文返回密钥值，管理端设置表单继续明文展示，以方便管理员核对与排查配置问题。
- **原因**：管理端设置页本身属于最高权限页面，仅对 `admin` 角色开放；在自托管与小团队运维场景下，完全隐藏密钥会显著增加排查 OAuth / SMTP / Turnstile 配置错误的成本。
- **同步约束**：
  - 修正 `domainsmanager_api/global_setting_registry.py` 中 `smtp_password` 的提示文案，消除“保存后不会回显”与实际行为的矛盾；
  - 严格限制仅 `admin` 角色可访问全局设置 API；
  - 后端结构化日志与安全审计事件严禁记录任何密钥值；
  - 生产环境要求通过 HTTPS 暴露管理端，避免传输层明文泄露。

### 2.2 出站 SSRF 限制暂缓，待内网白名单方案明确
- **决策**：本轮 Release 暂不对 Webhook 与查询链路强制一刀切封禁私网/回环 IP。
- **原因**：自托管用户普遍存在将 Webhook 推送至局域网或本机通知网关（如内网机器人、本地告警代理）的合理需求。后续将结合“显式内网允许开关 / CIDR 白名单”独立设计并评审后再落地。

### 2.3 本轮 Release 核心加固边界
1. **反机器人防重放与未登录入口限流**：图片验证码增加 `jti`、ALTCHA PoW 按 challenge 哈希实现单次消费防重放；为未登录认证与反机器人接口接入基于客户端 IP 的限流，并将 PIL 图像渲染移至工作线程。
2. **注册邮箱验证前置**：注册前完成邮箱必填与域名白名单校验，开启验证时绝不提前写入 `email` 或 `email_verified_at`。
3. **核心刷新与通知正确性**：`force_refresh=True` 跳过新鲜度短路并穿透注册商 RDAP 缓存；全局到期预警去重键纳入 `managed_domain_id`；补齐软删除规则与域名过滤。
4. **后台常驻任务韧性与优雅停机**：Worker / Scheduler / Notifier 捕获瞬时异常并指数退避恢复，注册 `SIGTERM`/`SIGINT` 优雅退出；任务与通知认领分别具备租约心跳与并发写围栏。
5. **前向迁移与配置基线**：严格遵循不修改已执行历史迁移的原则，通过新增前向迁移补齐缺失外键与索引，并开启 SQLite WAL 模式；清理示例配置与打包基线，扩大 CI Ruff 检查至全仓库。

## 3. 后果与约束

- 若未来需要支持“只读审计员”等次级管理角色，必须先将全局设置密钥改为脱敏回显或拆分为独立高权限接口。
- 后续推进 SSRF 防护时，应通过新 ADR 记录内网 Webhook 白名单配置模型与默认策略。
