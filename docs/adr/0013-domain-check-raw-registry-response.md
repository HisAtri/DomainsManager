# ADR-0013：域名详情按需查看注册局原始 RDAP / WHOIS 报文

- **状态**：已采纳并实施
- **日期**：2026-12-29
- **影响范围**：`domainsmanager_lookup/`、`domainsmanager_persistence/`、`domainsmanager_application/`、`domainsmanager_api/`、`docs/api/openapi.yaml`、`frontend/src/`

## 1. 背景

域名详情抽屉的“WHOIS / RDAP 信息”区块原先在右上角展示“查询来源”：当协议为 RDAP 时是一个外部链接，浏览器直接访问常遇到未格式化 JSON 或上游限流；当协议为 WHOIS 时则仅渲染不可点击的主机名文本。

用户在核对到期日、域名状态码、名称服务器或排查注册商解析差异时，经常需要查阅最近一次向注册局查询得到的权威原始报文。

## 2. 决策

### 2.1 复用既有持久化基础设施，不新增表结构或迁移
- 系统已通过 `lookup_record` 表以 `json+gzip` 压缩存储所有上游 RDAP / WHOIS 原始响应，且 `domain_check` 表已预留外键 `lookup_record_id -> lookup_record.id (ON DELETE SET NULL)`，`cleanup.py` 亦已保护仍被 `domain_check.lookup_record_id` 引用的记录。
- 打通 `LookupStore.publish()` → `StoredDomainResponseCache` → `DomainLookupService` → `LookupOutcome.lookup_record_id` → `SqlAlchemyTaskRepository.complete_success()` 链路，将每次成功检查对应的注册局主响应记录 ID 持久化写入 `domain_check.lookup_record_id`。
- 仅关联注册局主响应（`LookupResult.response`，即注册局 RDAP 或 WHOIS），不引入额外的多报文关联表。

### 2.2 独立按需接口与权限边界
- 保持 `GET /api/v1/domains/{domain_id}/checks` 与 `GET /api/v1/domains/{domain_id}/checks/{check_id}` 轻量化，仅新增布尔字段 `has_raw_response`，不内联原始报文正文，也不暴露内部 `lookup_record_id` UUID（遵循 ADR-0001 去 UUID 化约束）。
- 新增专用接口 `GET /api/v1/domains/{domain_id}/checks/{check_id}/raw-response`，校验当前用户对域名的归属权后按需读取并解压 `lookup_record`，并设置 `Cache-Control: private, max-age=300`。
- 对上线前产生的历史检查记录（`lookup_record_id IS NULL`）或已被清理的归档记录，返回 HTTP 404 及业务错误码 `raw_response_unavailable`，由前端白名单映射为友好中文提示，不做跨时间点猜测兜底。

### 2.3 与 ADR-0001 前端规范的边界澄清
- ADR-0001 禁止的是将后端内部结构（`snapshot` JSON）或英文异常日志直接铺陈在主视图。
- 上游注册局返回的 RDAP / WHOIS 原始报文属于面向用户的权威外部数据，采用**按需弹窗**交互呈现：顶部展示协议、采集时间、来源地址（HTTP 地址保留外链）及一键复制按钮，正文以 `<pre><code>` 文本节点渲染（RDAP 自动格式化 JSON，WHOIS 等宽原样展示），不破坏主界面扁平、聚焦的业务展示。

## 3. 后果与约束

- 无需执行新的 Alembic 数据库迁移，对既有接口保持向后兼容。
- 历史存量域名在执行一次新的成功刷新后，即可查看对应的注册局原始报文。
- 原始报文清理生命周期继续由 `cleanup.py` 统一托管：当对应 `domain_check` 被清理后，不再被引用的过期 `lookup_record` 会自动进入可回收范围。
