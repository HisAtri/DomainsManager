# ADR-0016：宽限期到期预警去重保护与快照时间全链路 UTC 归一化

- **状态**：已采纳并实施（2026-12-30）
- **关联文档**：`docs/adr/0009-release-hardening-user-ops-and-worker-resilience.md`、`docs/adr/0012-regional-whois-live-profiles.md`、`docs/rdap-expiration-design.md`、`docs/database-design.md`

## 1. 背景

在代码核查中定位到两项与到期预警去重和时间处理相关的缺陷：

1. **宽限期域名去重记录被误清理**：ADR-0009 在 `domainsmanager_api/cleanup.py` 中新增了到期预警已发送去重记录保护（`active_expiration_dedup`），当时仅以 `ManagedDomain.registrar_expires_at > effective_now` 判定。后续引入双来源到期判定（`docs/rdap-expiration-design.md`）后，调度器与任务后处理会对 `expiration_status IN ('active', 'grace_period')` 生成预警；而域名进入 `grace_period` 时 `registrar_expires_at` 已早于当前时间，执行 `notifications` 清理会误删其已发送去重记录，导致下一轮扫描重复告警。
2. **解析与持久化边界未统一折算 UTC**：RDAP、通用 WHOIS 及部分区域 WHOIS Profile（`.tw`/`.jp`/`.cl` 等）保留了原始非 UTC 时区偏移，持久化边界 `SqlAlchemyTaskRepository._snapshot_datetime()` 也未将 `datetime`/ISO-8601 字符串折算为 UTC 或补齐 naive 时区。这导致：
   - SQLite 写入 `DateTime(timezone=True)` 剥离时区偏移后静默漂移；
   - 即使在 PostgreSQL 下，任务后处理按原始偏移时区 `date()` 拼接的去重键也会与调度器按 UTC `date()` 拼接的去重键不一致，引发跨日重复告警；
   - 直接传入 naive 时间快照会在 `_queue_expiration_notifications()` 与 aware `at` 比较时抛出 `TypeError`。

## 2. 决策与变更

1. **扩展 `cleanup.py` 到期预警去重保护（`domainsmanager_api/cleanup.py`）**：
   - 将 `active_expiration_dedup` 的域名匹配条件扩展为 `or_(ManagedDomain.registrar_expires_at > effective_now, ManagedDomain.expiration_status.in_(("active", "grace_period")))`，确保 `active` 与 `grace_period` 域名的已发送预警去重记录不被误清，同时兼容未显式设置 `expiration_status` 的既有数据；`expired` / `released` 域名及已软删域名的记录继续按期清理。
2. **解析与持久化双边界统一 UTC aware `datetime`**：
   - **上游解析边界**（`domainsmanager_lookup/_internal/parsers/rdap.py`、`whois.py`、`whois_profiles/key_value.py`、`builtin/tw.py`、`builtin/jp.py`、`builtin/cl.py`）：所有带时区偏移的时间解析结果统一 `.astimezone(UTC)`，无时区 WHOIS 日期继续沿用 ADR-0012 约定补 `tzinfo=UTC`，保证 `DomainInfo` 与 `DomainSnapshot` 内部流转一律为 UTC aware `datetime`。
   - **持久化边界**（`domainsmanager_persistence/tasks.py`）：`_snapshot_datetime()` 统一对 ISO-8601 字符串与 `datetime` 对象执行 UTC 归一化（aware 调 `.astimezone(UTC)`，naive 按既有约定 `.replace(tzinfo=UTC)`），消除 SQLite 偏移漂移、跨日去重键分裂与 `TypeError`。

## 3. 验证

- `tests/test_cleanup.py`：新增 `grace_period` 清理保护及清理后调度器不重复入队的集成回归测试；
- `tests/test_snapshot_utc_normalization.py`：新增 `_snapshot_datetime()`、上游解析器 UTC 归一化及 SQLite 落盘/跨日去重键一致性回归测试，并同步更新既有 WHOIS Profile 断言为精确 UTC 时间；
- 全量 Ruff 格式/Lint 校验与离线 pytest 测试套件通过。
