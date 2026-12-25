# ADR-0001：前端 UI/UX 规范化、错误信息脱敏与管理界面去 UUID 化

- **状态**：已采纳并实施
- **日期**：2026-12-26
- **影响范围**：`frontend/src/`、`domainsmanager_api/api/auth.py`、`domainsmanager_api/api/admin.py`

## 1. 背景

在前端全量审计中，发现 4 类违背产品级企业界面规范的核心问题：

1. **图标重复与语义错位**：侧边栏同一分区重复出现多个 `Activity` 与 `ShieldCheck`，底部“个人设置”与“系统设置”共用齿轮图标，空状态全站硬编码地球图标，系统设置二级菜单缺失图标。
2. **布局与交互引导偏离规范**：仪表盘顶部放置了与左侧常驻导航重复的快捷卡片并挤压 KPI 指标；域名详情抽屉将危险操作（移除域名）与主操作（刷新）同权并排；全局表格所有行均展示手型指针造成伪可点击误导；管理端用户与域名列表缺失分页。
3. **后端错误信息泄漏与提示误判**：`api.ts` 在未命中错误码映射时回退返回后端原始 `message`（其中 `email_verification_configuration_error` 直接返回 Python `ValueError` 原文）；刷新任务、检查历史、通知发送记录与 `LookupResult` 存在绕过中文映射直接展示原始错误文本或内部 JSON 快照的路径；`Flash` Toast 依赖中文正则猜测成功/失败，导致“密码已设置”“用户会话已撤销”误显示为红色报错。
4. **管理界面与任务列表裸露 UUID**：安全审计、检查记录、刷新任务及全局域名详情直接展示 36 位或截断 UUID，且管理端筛选框要求管理员手动粘贴完整 UUID。

## 2. 决策

### 2.1 严格的错误信息白名单边界
- **后端清洗**：`domainsmanager_api/api/auth.py` 中 `email_verification_configuration_error` 统一返回固定脱敏文案，禁止把 `str(error)` 直接写入 API 响应。
- **前端白名单**：`frontend/src/api.ts` 补齐所有后端业务错误码与校验文案映射，并移除 `return message || ...` 的原始透传兜底；未知错误一律返回统一中文提示。
- **禁止前端日志化**：移除普通用户端与管理端表格/抽屉中直接展示 `task.error.message`、`check.error_message`、`delivery.failure_reason`、`snapshot` 原始 JSON 及内部事件码的逻辑，统一经前端语义映射展示。
- **显式 Toast 语义**：`Flash` 改为 `{ message, tone: "success" | "error" | "info" }`，彻底废弃正则猜测。

### 2.2 前后端协同去 UUID 化
- **后端扩展**：在 `domainsmanager_api/api/admin.py` 中，为 `GET /api/v1/admin/domain-checks` 新增可选参数 `domain_query`、`username`，为 `GET /api/v1/admin/security-audit-events` 新增可选参数 `actor_username`，同时保留原有 UUID 参数以确保向后兼容。
- **前端清理**：移除安全审计、检查记录、刷新任务及全局域名详情中的裸露 UUID 展示，筛选栏统一升级为按域名关键词与用户名检索，并补齐“重置筛选”按钮。

### 2.3 统一扁平化图标体系与布局规范
- 为主侧边栏、系统设置二级导航、域名状态标签、刷新按钮、封禁弹窗及各模块空状态建立互不重复的语义图标映射。
- 重构仪表盘首屏为“带图标与语义色阶的 4 项 KPI 卡片 → 最近管理的域名”；重构域名详情抽屉，将刷新主操作置顶、备注改为显式保存、危险移除操作隔离至底部 `danger-zone`。
- 取消全局表格行 `cursor: pointer`，仅对真实支持行点击的表格启用 `.table-clickable`；为 `AdminUsers` 与 `AdminDomains` 补齐分页。
- 修复 `styles.css` 未闭合注释、`SelectMenu` 丢失 `aria-label`、个人设置提醒天数输入跳动及弹窗关闭未重置等基础缺陷。

## 3. 后果与约束

- 后续后端新增错误码时，必须同步在 `frontend/src/api.ts` 的 `errorMessages` 中补充中文映射；未映射错误将安全降级为通用中文提示而不会泄漏英文异常原文。
- 管理端后续新增列表筛选时，优先提供面向人类可读字段（域名、用户名、状态枚举）的筛选条件，禁止在主视图表格中直接裸露数据库 UUID。
