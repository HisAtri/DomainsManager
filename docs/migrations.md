# 数据库迁移运行方式

API、Worker、Scheduler 和 Notifier 不会在启动时自动执行 migration。部署流程应在发布应用实例前，使用相同数据库环境变量运行：

```powershell
domainsmanager-migrate
```

命令默认升级到 `head`，也可传入 Alembic revision。失败时不得启动新版本应用；成功后再按滚动发布流程启动 API 与后台组件。

`DOMAINSMANAGER_MIGRATE_ON_STARTUP=true` 仅用于本地开发和兼容性测试，生产部署不得设置。升级前完成备份，回滚前先验证目标 revision 与应用版本兼容性。

## 历史迁移 `e0f1a2b3c4d5` 存量升级说明

首次正式 Release 建议直接初始化全新数据库。若需要从历史 revision `d9e0f1a2b3c4` 升级**非空**旧库到 `e0f1a2b3c4d5`（该迁移收紧了 `notification_rule` 的 `event_type` 与 `webhook_name` CHECK 约束，未内置旧数据转换），请先备份数据库，并在执行 `domainsmanager-migrate` 之前运行以下前置转换 SQL（PostgreSQL / SQLite 通用）：

```sql
UPDATE notification_rule
SET event_type = CASE event_type
    WHEN 'expiration' THEN 'domain.expiration_warning'
    WHEN 'status_change' THEN 'domain.status_changed'
    WHEN 'query_failure' THEN 'domain.query_failed'
    ELSE event_type
END;

UPDATE notification_rule
SET webhook_name = 'Legacy Webhook'
WHERE channel = 'webhook'
  AND (webhook_name IS NULL OR length(trim(webhook_name)) = 0);

UPDATE notification_rule
SET webhook_name = NULL
WHERE channel = 'email'
  AND webhook_name IS NOT NULL;
```

转换完成后再执行 `domainsmanager-migrate upgrade head`。按仓库规范，已执行过的历史迁移脚本 `e0f1a2b3c4d5_rework_webhook_deliveries.py` 保持只读不再修改。
