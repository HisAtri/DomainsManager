import * as Dialog from "@radix-ui/react-dialog";
import { AlertCircle, Bell, BellOff, LoaderCircle, Plus, RefreshCw, X } from "lucide-react";
import { FormEvent, useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { date, errorText } from "./app-format";
import { Notify, ConfirmActionButton, Loading, EmptyState } from "./app-ui";
import { SelectMenu } from "./select-menu";
import { useSiteConfig } from "./site-config";
import type { Domain, NotificationDelivery, NotificationRule } from "./types";

function NotificationStatus({ status }: { status: NotificationDelivery["status"] }) {
  const label = { pending: "等待发送", running: "发送中", sent: "已发送", dead_letter: "发送失败", skipped: "已跳过" }[status];
  const tone =
    status === "sent"
      ? "status-healthy"
      : status === "dead_letter"
        ? "status-failed"
        : status === "skipped"
          ? "status-attention"
          : "status-pending";
  return (
    <span className={`status ${tone}`}>
      <i />
      {label}
    </span>
  );
}

const notificationEventLabel = (event: NotificationRule["event_type"]) =>
  ({ "domain.expiration_warning": "到期提醒", "domain.status_changed": "状态变化", "domain.query_failed": "查询失败" })[event];

// 通知发送结果严格按 outcome 枚举映射，绝不回退展示后端原始 failure_reason。
const notificationDeliveryResult = (delivery: NotificationDelivery) => {
  if (delivery.outcome === "success") return delivery.response_status ? `HTTP ${delivery.response_status} · 发送成功` : "发送成功";
  if (delivery.outcome === "blocked_destination") return "目标地址被出站策略拦截";
  if (delivery.outcome === "redirect_rejected") return `${delivery.response_status || "3xx"} · 已拒绝重定向`;
  if (delivery.outcome === "rate_limited") return "429 · 超过速率限制";
  if (delivery.outcome === "http_error") {
    return delivery.response_status ? `HTTP ${delivery.response_status} · 目标服务返回错误` : "目标服务返回错误";
  }
  if (delivery.outcome === "tls_error") return "TLS 证书验证失败";
  if (delivery.outcome === "proxy_error") return "代理连接失败";
  if (delivery.outcome === "network_error") return "网络连接失败";
  if (delivery.outcome === "configuration_error") return "通知通道配置无效";
  if (delivery.outcome === "auth_error") return "邮件服务认证失败";
  if (delivery.outcome === "recipient_rejected") return "收件邮箱被拒收";
  if (delivery.outcome === "smtp_error") return "邮件服务器返回错误";
  if (delivery.outcome === "lease_expired_exhausted") return "投递超时且已达最大重试次数";
  if (delivery.outcome === "suppressed") return "按当前设置无需发送";
  if (delivery.status === "sent") return "发送成功";
  if (delivery.status === "dead_letter") return "发送失败，请检查通道配置";
  return "—";
};

const maskWebhookUrl = (value: string | null) => {
  if (!value) return "—";
  try {
    const url = new URL(value);
    return `${url.protocol}//${url.host}/***`;
  } catch {
    return "已配置 Webhook";
  }
};

export function NotificationsPage({ onMessage }: { onMessage: Notify }) {
  const [tab, setTab] = useState<"rules" | "deliveries">("rules");
  const [rules, setRules] = useState<NotificationRule[] | null>(null);
  const [deliveries, setDeliveries] = useState<NotificationDelivery[] | null>(null);
  const [deliveriesBusy, setDeliveriesBusy] = useState(false);
  const [domains, setDomains] = useState<Domain[]>([]);
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<NotificationRule | null>(null);
  const [actionId, setActionId] = useState<string | null>(null);
  const siteConfig = useSiteConfig();

  const loadRules = useCallback(
    () => api.notificationRules().then(setRules).catch((error) => onMessage(errorText(error), "error")),
    [onMessage],
  );
  const loadDeliveries = useCallback(() => {
    setDeliveriesBusy(true);
    return api
      .notificationDeliveries(50)
      .then(setDeliveries)
      .catch((error) => onMessage(errorText(error), "error"))
      .finally(() => setDeliveriesBusy(false));
  }, [onMessage]);

  useEffect(() => {
    loadRules();
    // 分页拉取全部有效域名，避免域名超过 100 条时规则与发送记录缺少域名名称。
    let cancelled = false;
    (async () => {
      try {
        const all: Domain[] = [];
        for (let pageNum = 1; pageNum <= 20; pageNum += 1) {
          const result = await api.domains({ page: pageNum, page_size: 100, sort: "name" });
          all.push(...result.items);
          if (all.length >= result.total || !result.items.length) break;
        }
        if (!cancelled) setDomains(all);
      } catch (error) {
        if (!cancelled) onMessage(errorText(error), "error");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [loadRules, onMessage]);

  useEffect(() => {
    if (tab === "deliveries") loadDeliveries();
  }, [tab, loadDeliveries]);

  async function changeEnabled(rule: NotificationRule) {
    setActionId(rule.id);
    try {
      await api.updateNotificationRule(rule.id, { enabled: !rule.enabled });
      await loadRules();
      onMessage(rule.enabled ? "通知规则已停用" : "通知规则已启用", "success");
    } catch (error) {
      onMessage(errorText(error), "error");
    } finally {
      setActionId(null);
    }
  }

  async function removeRule(rule: NotificationRule) {
    setActionId(rule.id);
    try {
      await api.deleteNotificationRule(rule.id);
      await loadRules();
      onMessage("通知规则已删除", "success");
    } finally {
      setActionId(null);
    }
  }

  return (
    <>
      <header className="page-head">
        <div>
          <h1>通知中心</h1>
          <p>配置域名事件通知，并查看每条通知的发送结果。</p>
        </div>
        <button className="primary" onClick={() => setOpen(true)}>
          <Plus size={17} />
          新建规则
        </button>
      </header>
      {!siteConfig.smtp_enabled && (
        <div className="notification-warning">
          <AlertCircle size={18} />
          <span>邮件通知当前不可用，请联系管理员开启；Webhook 通知不受影响。</span>
        </div>
      )}
      <div className="notification-tabs" role="tablist">
        <button role="tab" aria-selected={tab === "rules"} className={tab === "rules" ? "active" : ""} onClick={() => setTab("rules")}>
          通知规则
        </button>
        <button
          role="tab"
          aria-selected={tab === "deliveries"}
          className={tab === "deliveries" ? "active" : ""}
          onClick={() => setTab("deliveries")}
        >
          发送记录
        </button>
      </div>
      {tab === "rules" ? (
        <NotificationRules
          rules={rules}
          domains={domains}
          actionId={actionId}
          onEdit={setEditing}
          onToggle={changeEnabled}
          onDelete={removeRule}
        />
      ) : (
        <NotificationDeliveries deliveries={deliveries} domains={domains} busy={deliveriesBusy} onRefresh={loadDeliveries} />
      )}
      <NotificationRuleDialog
        open={open}
        domains={domains}
        onOpenChange={setOpen}
        onCreated={() => {
          setOpen(false);
          loadRules();
          onMessage("通知规则已创建", "success");
        }}
        onMessage={onMessage}
      />
      <EditNotificationRuleDialog
        rule={editing}
        domains={domains}
        onOpenChange={(value) => {
          if (!value) setEditing(null);
        }}
        onSaved={() => {
          setEditing(null);
          loadRules();
          onMessage("通知规则已更新", "success");
        }}
        onMessage={onMessage}
      />
    </>
  );
}

function NotificationRules({
  rules,
  domains,
  actionId,
  onEdit,
  onToggle,
  onDelete,
}: {
  rules: NotificationRule[] | null;
  domains: Domain[];
  actionId: string | null;
  onEdit: (rule: NotificationRule) => void;
  onToggle: (rule: NotificationRule) => void;
  onDelete: (rule: NotificationRule) => Promise<void> | void;
}) {
  const domainName = (id: string) => domains.find((domain) => domain.id === id)?.identity.unicode_name || "指定域名";
  return (
    <section className="panel notification-panel">
      {!rules ? (
        <Loading />
      ) : !rules.length ? (
        <EmptyState icon={BellOff} title="暂未创建通知规则" description="创建后，系统会在条件满足时发送通知。" />
      ) : (
        <div className="table-wrap table-scroll-hint">
          <table className="notification-table">
            <thead>
              <tr>
                <th>适用范围</th>
                <th>事件</th>
                <th>条件</th>
                <th>通道</th>
                <th>配置</th>
                <th>创建时间</th>
                <th>状态</th>
                <th className="align-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {rules.map((rule) => (
                <tr key={rule.id}>
                  <td>{rule.domain_id ? domainName(rule.domain_id) : "全部域名"}</td>
                  <td>{notificationEventLabel(rule.event_type)}</td>
                  <td>{rule.event_type === "domain.expiration_warning" ? `到期前 ${rule.days_before} 天` : "触发时通知"}</td>
                  <td>{rule.channel === "email" ? "邮件" : "Webhook"}</td>
                  <td className="webhook-value" title={rule.webhook_name || undefined}>
                    {rule.channel === "webhook" ? `${rule.webhook_name} · ${maskWebhookUrl(rule.webhook_url)}` : "—"}
                  </td>
                  <td className="muted date-cell">{date(rule.created_at)}</td>
                  <td>
                    <span className={`status ${rule.enabled ? "status-healthy" : "status-attention"}`}>
                      <i />
                      {rule.enabled ? "已启用" : "已停用"}
                    </span>
                  </td>
                  <td className="align-right">
                    <div className="notification-actions">
                      <button className="action-button" disabled={actionId === rule.id} onClick={() => onEdit(rule)}>
                        编辑
                      </button>
                      <button className="action-button" disabled={actionId === rule.id} onClick={() => onToggle(rule)}>
                        {rule.enabled ? "停用" : "启用"}
                      </button>
                      <ConfirmActionButton
                        className="action-button danger-action"
                        title="删除通知规则？"
                        description="规则将停止生效，历史发送记录仍会保留。"
                        confirmLabel="删除规则"
                        onConfirm={() => onDelete(rule)}
                      >
                        删除
                      </ConfirmActionButton>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function NotificationDeliveries({
  deliveries,
  domains,
  busy,
  onRefresh,
}: {
  deliveries: NotificationDelivery[] | null;
  domains: Domain[];
  busy: boolean;
  onRefresh: () => void;
}) {
  const domainNames = new Map(domains.map((domain) => [domain.id, domain.identity.unicode_name]));
  return (
    <section className="panel notification-panel">
      <div className="list-toolbar">
        <span className="result-count">{deliveries ? `共 ${deliveries.length} 条记录` : "正在加载发送记录…"}</span>
        <button type="button" className="secondary" disabled={busy} onClick={onRefresh}>
          <RefreshCw size={15} className={busy ? "spin" : undefined} />
          刷新
        </button>
      </div>
      {!deliveries ? (
        <Loading />
      ) : !deliveries.length ? (
        <EmptyState icon={Bell} title="暂时没有通知发送记录" description="规则触发并完成发送后，记录会显示在这里。" />
      ) : (
        <div className="table-wrap table-scroll-hint">
          <table className="notification-delivery-table">
            <thead>
              <tr>
                <th>状态</th>
                <th>域名</th>
                <th>事件</th>
                <th>通道</th>
                <th>重试次数</th>
                <th>创建时间</th>
                <th>发送时间</th>
                <th>发送结果</th>
              </tr>
            </thead>
            <tbody>
              {deliveries.map((delivery) => {
                const outcomeText = notificationDeliveryResult(delivery);
                const isFailure = delivery.status === "dead_letter" || (delivery.outcome !== null && delivery.outcome !== "success" && delivery.outcome !== "suppressed");
                return (
                  <tr key={delivery.id}>
                    <td>
                      <NotificationStatus status={delivery.status} />
                    </td>
                    <td>{domainNames.get(delivery.domain_id) || "已删除域名"}</td>
                    <td>{notificationEventLabel(delivery.event_type)}</td>
                    <td>{delivery.channel === "email" ? "邮件" : "Webhook"}</td>
                    <td>{delivery.attempt_count}</td>
                    <td className="muted date-cell">{date(delivery.created_at)}</td>
                    <td className="muted date-cell">{date(delivery.sent_at)}</td>
                    <td className={isFailure ? "failure-reason" : "muted"}>{outcomeText}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function EditNotificationRuleDialog({
  rule,
  domains,
  onOpenChange,
  onSaved,
}: {
  rule: NotificationRule | null;
  domains: Domain[];
  onOpenChange: (value: boolean) => void;
  onSaved: () => void;
  onMessage: Notify;
}) {
  const [scope, setScope] = useState<"all" | "domain">("all");
  const [domainId, setDomainId] = useState("");
  const [eventType, setEventType] = useState<NotificationRule["event_type"]>("domain.expiration_warning");
  const [daysBefore, setDaysBefore] = useState("30");
  const [channel, setChannel] = useState<NotificationRule["channel"]>("email");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookName, setWebhookName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!rule) return;
    setScope(rule.domain_id ? "domain" : "all");
    setDomainId(rule.domain_id || "");
    setEventType(rule.event_type);
    setDaysBefore(String(rule.days_before ?? 30));
    setChannel(rule.channel);
    setWebhookUrl(rule.webhook_url || "");
    setWebhookName(rule.webhook_name || "");
    setError(null);
  }, [rule]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!rule) return;
    setError(null);
    const days = Number(daysBefore);
    if (scope === "domain" && !domainId) {
      setError("请选择适用域名。");
      return;
    }
    if (eventType === "domain.expiration_warning" && (!Number.isInteger(days) || days < 0 || days > 365)) {
      setError("提前天数应为 0 到 365 之间的整数。");
      return;
    }
    if (channel === "webhook" && (!webhookUrl || !webhookName.trim())) {
      setError("请输入 Webhook 名称和地址。");
      return;
    }
    setBusy(true);
    try {
      await api.updateNotificationRule(rule.id, {
        domain_id: scope === "domain" ? domainId : null,
        event_type: eventType,
        days_before: eventType === "domain.expiration_warning" ? days : null,
        channel,
        webhook_url: channel === "webhook" ? webhookUrl : null,
        webhook_name: channel === "webhook" ? webhookName.trim() : null,
      });
      onSaved();
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog.Root open={Boolean(rule)} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog notification-dialog">
          <Dialog.Close className="dialog-close" aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <Dialog.Title>编辑通知规则</Dialog.Title>
          <Dialog.Description>修改后会立即应用于后续通知；已产生的发送记录不会受到影响。</Dialog.Description>
          <form onSubmit={submit}>
            <label className="field-label">
              适用范围
              <SelectMenu
                aria-label="适用范围"
                value={scope}
                onChange={(value) => setScope(value as "all" | "domain")}
                options={[
                  { value: "all", label: "全部域名" },
                  { value: "domain", label: "指定域名" },
                ]}
              />
            </label>
            {scope === "domain" && (
              <label className="field-label">
                域名
                <SelectMenu
                  aria-label="选择域名"
                  value={domainId}
                  onChange={setDomainId}
                  options={[
                    { value: "", label: "请选择域名" },
                    ...domains.map((domain) => ({ value: domain.id, label: domain.identity.unicode_name })),
                  ]}
                />
              </label>
            )}
            <label className="field-label">
              通知事件
              <SelectMenu
                aria-label="通知事件"
                value={eventType}
                onChange={(value) => setEventType(value as NotificationRule["event_type"])}
                options={[
                  { value: "domain.expiration_warning", label: "域名即将到期" },
                  { value: "domain.status_changed", label: "域名状态变化" },
                  { value: "domain.query_failed", label: "查询失败" },
                ]}
              />
            </label>
            {eventType === "domain.expiration_warning" && (
              <label className="field-label">
                提前天数
                <input
                  type="number"
                  min="0"
                  max="365"
                  step="1"
                  required
                  value={daysBefore}
                  onChange={(event) => setDaysBefore(event.target.value)}
                />
              </label>
            )}
            <label className="field-label">
              通知通道
              <SelectMenu
                aria-label="通知通道"
                value={channel}
                onChange={(value) => setChannel(value as NotificationRule["channel"])}
                options={[
                  { value: "email", label: "邮件" },
                  { value: "webhook", label: "Webhook" },
                ]}
              />
            </label>
            {channel === "webhook" && (
              <>
                <label className="field-label">
                  Webhook 名称
                  <input
                    required
                    maxLength={128}
                    value={webhookName}
                    onChange={(event) => setWebhookName(event.target.value)}
                    placeholder="生产环境告警"
                  />
                </label>
                <label className="field-label">
                  Webhook 地址
                  <input
                    type="url"
                    required
                    value={webhookUrl}
                    onChange={(event) => setWebhookUrl(event.target.value)}
                    placeholder="https://hooks.example.com/domain"
                  />
                  <small>仅支持 HTTPS 默认端口 443。</small>
                </label>
              </>
            )}
            {error && <div className="form-error">{error}</div>}
            <div className="dialog-actions">
              <Dialog.Close asChild>
                <button type="button" className="secondary">
                  取消
                </button>
              </Dialog.Close>
              <button className="primary" disabled={busy}>
                {busy && <LoaderCircle className="spin" size={16} />}
                保存修改
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function NotificationRuleDialog({
  open,
  domains,
  onOpenChange,
  onCreated,
  onMessage,
}: {
  open: boolean;
  domains: Domain[];
  onOpenChange: (value: boolean) => void;
  onCreated: () => void;
  onMessage: Notify;
}) {
  const [scope, setScope] = useState<"all" | "domain">("all");
  const [domainId, setDomainId] = useState("");
  const [eventType, setEventType] = useState<NotificationRule["event_type"]>("domain.expiration_warning");
  const [daysBefore, setDaysBefore] = useState("30");
  const [channel, setChannel] = useState<NotificationRule["channel"]>("email");
  const [webhookUrl, setWebhookUrl] = useState("");
  const [webhookName, setWebhookName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) {
      setScope("all");
      setDomainId("");
      setEventType("domain.expiration_warning");
      setDaysBefore("30");
      setChannel("email");
      setWebhookUrl("");
      setWebhookName("");
      setError(null);
    }
  }, [open]);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError(null);
    const days = Number(daysBefore);
    if (scope === "domain" && !domainId) {
      setError("请选择适用域名。");
      return;
    }
    if (eventType === "domain.expiration_warning" && (!Number.isInteger(days) || days < 0 || days > 365)) {
      setError("提前天数应为 0 到 365 之间的整数。");
      return;
    }
    if (channel === "webhook" && (!webhookUrl || !webhookName.trim())) {
      setError("请输入 Webhook 名称和地址。");
      return;
    }
    setBusy(true);
    try {
      await api.createNotificationRule({
        domain_id: scope === "domain" ? domainId : null,
        event_type: eventType,
        days_before: eventType === "domain.expiration_warning" ? days : null,
        channel,
        ...(channel === "webhook" ? { webhook_url: webhookUrl, webhook_name: webhookName.trim() } : {}),
      });
      onCreated();
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog notification-dialog">
          <Dialog.Close className="dialog-close" aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <Dialog.Title>新建通知规则</Dialog.Title>
          <Dialog.Description>规则可针对全部域名或指定域名生效；Webhook 地址会在列表中脱敏展示。</Dialog.Description>
          <form onSubmit={submit}>
            <label className="field-label">
              适用范围
              <SelectMenu
                aria-label="适用范围"
                value={scope}
                onChange={(value) => setScope(value as "all" | "domain")}
                options={[
                  { value: "all", label: "全部域名" },
                  { value: "domain", label: "指定域名" },
                ]}
              />
            </label>
            {scope === "domain" && (
              <label className="field-label">
                域名
                <SelectMenu
                  aria-label="选择域名"
                  value={domainId}
                  onChange={setDomainId}
                  options={[
                    { value: "", label: "请选择域名" },
                    ...domains.map((domain) => ({ value: domain.id, label: domain.identity.unicode_name })),
                  ]}
                />
              </label>
            )}
            <label className="field-label">
              通知事件
              <SelectMenu
                aria-label="通知事件"
                value={eventType}
                onChange={(value) => setEventType(value as NotificationRule["event_type"])}
                options={[
                  { value: "domain.expiration_warning", label: "域名即将到期" },
                  { value: "domain.status_changed", label: "域名状态变化" },
                  { value: "domain.query_failed", label: "查询失败" },
                ]}
              />
            </label>
            {eventType === "domain.expiration_warning" && (
              <label className="field-label">
                提前天数
                <input
                  type="number"
                  min="0"
                  max="365"
                  step="1"
                  required
                  value={daysBefore}
                  onChange={(event) => setDaysBefore(event.target.value)}
                />
              </label>
            )}
            <label className="field-label">
              通知通道
              <SelectMenu
                aria-label="通知通道"
                value={channel}
                onChange={(value) => setChannel(value as NotificationRule["channel"])}
                options={[
                  { value: "email", label: "邮件" },
                  { value: "webhook", label: "Webhook" },
                ]}
              />
            </label>
            {channel === "webhook" && (
              <>
                <label className="field-label">
                  Webhook 名称
                  <input
                    required
                    maxLength={128}
                    value={webhookName}
                    onChange={(event) => setWebhookName(event.target.value)}
                    placeholder="生产环境告警"
                  />
                </label>
                <label className="field-label">
                  Webhook 地址
                  <input
                    type="url"
                    required
                    value={webhookUrl}
                    onChange={(event) => setWebhookUrl(event.target.value)}
                    placeholder="https://hooks.example.com/domain"
                  />
                  <small>仅支持 HTTPS 默认端口 443。</small>
                </label>
              </>
            )}
            {error && <div className="form-error">{error}</div>}
            <div className="dialog-actions">
              <Dialog.Close asChild>
                <button type="button" className="secondary">
                  取消
                </button>
              </Dialog.Close>
              <button className="primary" disabled={busy}>
                {busy && <LoaderCircle className="spin" size={16} />}
                创建规则
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

