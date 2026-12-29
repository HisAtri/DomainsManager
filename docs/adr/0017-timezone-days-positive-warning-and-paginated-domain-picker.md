# ADR-0017：剩余天数时区一致化、提醒天数正整数约束与通知页域名按需检索

- **状态**：已采纳并实施（2026-12-30）
- **关联文档**：`docs/adr/0003-runtime-boundaries-api-contracts-and-frontend-polish.md`、`docs/adr/0009-release-hardening-user-ops-and-worker-resilience.md`

## 1. 背景

在代码核查中定位到三项前后端契约与展示一致性缺陷：

1. **剩余天数计算忽略用户时区设置**：`frontend/src/app-format.ts` 中 `date()` 与 `calendarDate()` 均使用用户配置的 `activeTimeZone` 格式化日期，但 `daysUntil()` 仍通过浏览器本地时区的 `getFullYear()/getMonth()/getDate()` 计算天数差。当用户配置时区与浏览器本地时区存在跨日差时，页面显示的到期日期与剩余天数相差 1 天。
2. **提醒天数设置为 `0` 时前后端行为不一致**：个人设置页与后端 Pydantic Schema（`UserSettings`、`UserSettingsPatch`、`DomainStatsResponse`）原先允许 `expiration_warning_days` 为 `0`，但应用层 `warning_days_from_preferences()` 会过滤所有非正整数并在结果为空时回退至默认 `30` 天，导致仅设置 `[0]` 时前端按 `0` 天高亮而后端统计与临期筛选回退按 `30` 天计算。
3. **通知页面存在 2,000 域名全量加载上限**：`frontend/src/notifications-page.tsx` 初始化时通过循环拉取最多 20 页（`2,000` 条）域名用于规则选择器以及规则/发送记录的域名名称反查。域名规模超过 2,000 后，后续正常域名既无法在规则选择器中被选中，也会在发送记录中被误判为“已删除域名”。

## 2. 决策与变更

1. **统一 `daysUntil()` 按 `activeTimeZone` 计算日历天数差（`frontend/src/app-format.ts`）**：
   - 新增内部辅助函数 `calendarDayNumber(value, timeZone)`，通过 `Intl.DateTimeFormat("en-CA", ...).formatToParts()` 提取目标时区的自然年月日并换算为 UTC 整数日做差，消除浏览器本地时区偏差与夏令时偏移。
2. **提醒天数统一严格限制为正整数 `1–365`**：
   - **后端契约**（`domainsmanager_api/schemas/auth.py`、`domainsmanager_api/schemas/domains.py`）：将 `expiration_warning_days` 元素约束与 `DomainStatsResponse.warning_days` 统一收紧为 `Field(ge=1, le=365)`，在 API 入口直接拒绝 `0`（返回 `422`）。
   - **历史数据兼容**（`domainsmanager_api/api/auth.py`）：读取已落库 `preferences` 时在 `_settings_from_preferences()` 中过滤历史遗留的非正整数项，防止老数据在 `GET/PATCH /api/v1/auth/me/settings` 时触发 500。
   - **前端校验**（`frontend/src/settings-page.tsx`、`frontend/src/app-format.ts`）：保存时严格校验所有输入均为 `1–365` 的正整数并明确错误提示；`warningThreshold()` 同步仅采纳正整数并在无有效值时回退 `30` 天。
3. **通知响应直出 `domain_name` 并改为后端搜索分页选择域名**：
   - **后端**（`domainsmanager_application/notifications.py`、`domainsmanager_persistence/notifications.py`、`domainsmanager_api/schemas/notifications.py`、`domainsmanager_api/api/notifications.py`）：规则列表/单条查询与投递历史查询通过 `LEFT OUTER JOIN managed_domain`（限定 `deleted_at IS NULL`）直接返回 `domain_name`；创建与更新规则复用已校验的域名对象填充 `domain_name`；`for_update=True` 路径保持仅锁规则表以兼容 PostgreSQL。
   - **前端**（`frontend/src/domain-picker.tsx`、`frontend/src/notifications-page.tsx`、`frontend/src/types.ts`、`frontend/src/styles.css`）：移除 2,000 条全量预加载，列表与投递历史直接使用后端返回的 `domain_name`；新增按需搜索与分页的 `DomainPicker` 组件，复用 `GET /api/v1/domains` 的 `query`/`page`/`page_size`/`sort` 能力。

## 3. 验证

- `tests/api/test_auth.py`：补充 `expiration_warning_days` 为 `[0]` 与 `[30, 0]` 时返回 `422` 的回归测试；
- `tests/api/test_notifications.py`：补充规则创建/查询/更新、全局规则与投递历史返回 `domain_name`，以及域名软删除后返回 `None` 的回归测试；
- 运行 Ruff 检查/格式化、离线 pytest 测试套件及前端 `npm run build` 全部验证通过。
