import * as Switch from "@radix-ui/react-switch";
import { AlertTriangle, Code2, Copy, Cpu, Globe, KeyRound, LoaderCircle, Mail, PanelBottom, Plus, RefreshCw, Shield, Trash2, type LucideIcon } from "lucide-react";
import { Fragment, useCallback, useEffect, useMemo, useState } from "react";

import { api } from "./api";
import { assetSource } from "./site-config";
import type { AntiBotEscapeConfig, FooterLink, GlobalSetting } from "./types";
import { SelectMenu } from "./select-menu";

type Draft = Record<string, unknown>;

type SettingsSubsection = { title: string; keys: readonly string[]; when?: (draft: Draft) => boolean };
type SettingsSection = { title?: string; keys: readonly string[]; enabledKey?: string; subsections?: readonly SettingsSubsection[] };
type SettingsGroup = { id: string; title: string; description: string; icon: LucideIcon; sections: readonly SettingsSection[] };

// 速率限制并列包含用户限流、匿名 IP 限流（X-Real-IP）与算力限流（PoW），清晰体现互补与替代关系。
const RATE_LIMIT_SECTION_KEYS = [
  "normal_rate_limit_attempts",
  "normal_rate_limit_window_seconds",
  "expensive_rate_limit_attempts",
  "expensive_rate_limit_window_seconds",
  "anonymous_ip_rate_limit_enabled",
  "pow_mode",
] as const;

// 为系统设置二级导航分配语义化图标，与主侧边栏保持一致的扁平化图标语言。
const SITE_GROUPS: readonly SettingsGroup[] = [
  { id: "site", title: "站点信息", description: "站点名称、Logo 与对外访问地址", icon: Globe, sections: [{ title: "基本信息", keys: ["site_name", "site_url", "site_logo", "site_favicon"] }] },
  {
    id: "security",
    title: "安全设置",
    description: "人机验证与速率限制策略",
    icon: Shield,
    sections: [
      {
        title: "人机验证",
        keys: ["anti_bot_mode"],
        subsections: [
          { title: "图形验证码样式", keys: ["captcha_rotate", "captcha_offset", "captcha_warp"], when: (draft) => draft.anti_bot_mode === "image_captcha" },
          { title: "Cloudflare Turnstile", keys: ["turnstile_site_key", "turnstile_secret_key"], when: (draft) => draft.anti_bot_mode === "turnstile" },
        ],
      },
      {
        title: "速率限制",
        keys: RATE_LIMIT_SECTION_KEYS,
        subsections: [
          {
            title: "PBKDF2/SHA-256",
            keys: ["pow_difficulty", "pow_pool_size", "pow_pool_refill_threshold_percent"],
            when: (draft) => draft.pow_mode === "pbkdf2_sha256",
          },
        ],
      },
    ],
  },
  { id: "oauth", title: "第三方登录", description: "允许用户通过 GitHub 或 LinuxDo 账号登录。", icon: KeyRound, sections: [{ title: "GitHub OAuth App", enabledKey: "github_enabled", keys: ["github_client_id", "github_client_secret"] }, { title: "LinuxDo Connect", enabledKey: "linuxdo_enabled", keys: ["linuxdo_client_id", "linuxdo_client_secret"] }, { title: "登录授权时效", keys: ["oauth_attempt_ttl_seconds"] }] },
  { id: "footer", title: "页脚配置", description: "页脚展示的链接、版权与备案信息", icon: PanelBottom, sections: [{ title: "页脚内容", keys: ["footer_links", "footer_copyright"] }, { title: "备案信息", keys: ["icp_number", "police_record_number"] }] },
  { id: "inject", title: "代码注入", description: "向所有前台页面加入自定义样式、脚本与 HTML", icon: Code2, sections: [{ title: "样式与脚本", keys: ["custom_css", "custom_javascript"] }, { title: "HTML 注入", keys: ["head_html", "body_end_html"] }, { title: "网站统计", keys: ["analytics_code"] }] },
];

const NOTIFICATION_GROUP = "通知设置";
const SMTP_ENCRYPTION_OPTIONS = [
  { value: "none", label: "无加密" },
  { value: "starttls", label: "STARTTLS" },
  { value: "ssl_tls", label: "SSL/TLS" },
] as const;
const SMTP_DEFAULT_PORTS: Record<(typeof SMTP_ENCRYPTION_OPTIONS)[number]["value"], string> = {
  none: "25",
  starttls: "587",
  ssl_tls: "465",
};
const RATE_LIMIT_POLICIES = [
  { title: "日常操作", description: "限制每位用户日常操作（浏览、查看与修改设置）的频率，超出后会被暂时限制。", attemptsKey: "normal_rate_limit_attempts", windowKey: "normal_rate_limit_window_seconds" },
  { title: "添加域名与刷新", description: "限制添加域名与手动刷新的频率；这些操作会查询注册局，超出后会被暂时限制。", attemptsKey: "expensive_rate_limit_attempts", windowKey: "expensive_rate_limit_window_seconds" },
] as const;
type RateLimitKey = (typeof RATE_LIMIT_POLICIES)[number]["attemptsKey" | "windowKey"];
const RATE_LIMIT_KEYS: ReadonlySet<string> = new Set(RATE_LIMIT_POLICIES.flatMap((policy) => [policy.attemptsKey, policy.windowKey]));

const same = (left: unknown, right: unknown) => JSON.stringify(left) === JSON.stringify(right);
const displayValue = (setting: GlobalSetting) => setting.kind === "boolean" ? Boolean(setting.value) : setting.kind === "json" ? setting.value ?? [] : String(setting.value ?? "");
const apiValue = (setting: GlobalSetting, value: unknown) => setting.kind === "boolean" ? Boolean(value) : setting.kind === "integer" || setting.kind === "number" ? Number(value) : value;

function FooterLinksEditor({ value, onChange }: { value: FooterLink[]; onChange: (value: FooterLink[]) => void }) {
  const update = (index: number, key: keyof FooterLink, next: string) => onChange(value.map((item, itemIndex) => itemIndex === index ? { ...item, [key]: next } : item));
  return <div className="footer-links-editor">{value.map((item, index) => <div className="footer-link-row" key={index}><input aria-label={`链接名称 ${index + 1}`} value={item.label} onChange={(event) => update(index, "label", event.target.value)} placeholder="名称" /><input aria-label={`链接地址 ${index + 1}`} value={item.url} onChange={(event) => update(index, "url", event.target.value)} placeholder="https://example.com" /><button type="button" className="icon-action" aria-label="删除链接" onClick={() => onChange(value.filter((_, itemIndex) => itemIndex !== index))}><Trash2 size={15} /></button></div>)}<button type="button" className="text-button add-link" onClick={() => onChange([...value, { label: "", url: "" }])}><Plus size={15} />添加链接</button></div>;
}

function SettingEditor({ setting, value, onChange }: { setting: GlobalSetting; value: unknown; onChange: (value: unknown) => void }) {
  if (setting.kind === "boolean") return <Switch.Root className="switch" checked={Boolean(value)} onCheckedChange={onChange}><Switch.Thumb className="switch-thumb" /></Switch.Root>;
  if (setting.kind === "choice") return <SelectMenu aria-label={setting.label} value={String(value ?? "")} onChange={onChange} options={(setting.choices ?? []).map((choice) => ({ value: choice, label: choiceLabel(setting.key, choice) }))} />;
  if (setting.editor === "links") return <FooterLinksEditor value={(value as FooterLink[]) || []} onChange={onChange} />;
  if (setting.editor === "textarea" || setting.editor === "code" || setting.key === "email_domain_allowlist") return <div className="stacked-editor"><textarea aria-label={setting.label} className={setting.editor === "code" ? "code-editor" : undefined} value={String(value ?? "")} placeholder={setting.placeholder ?? (setting.key === "email_domain_allowlist" ? "@gmail.com" : undefined)} onChange={(event) => onChange(event.target.value)} /></div>;
  return <div className="stacked-editor">{setting.unit ? <label className="setting-input-with-unit"><input aria-label={setting.label} type={setting.kind === "integer" || setting.kind === "number" ? "number" : "text"} step={setting.kind === "number" ? "0.1" : "1"} min={setting.minimum ?? undefined} max={setting.maximum ?? undefined} value={String(value ?? "")} placeholder={setting.key === "webhook_proxy_url" ? "http://proxy.example:8080" : setting.placeholder ?? undefined} onChange={(event) => onChange(event.target.value)} /><small className="setting-unit">{setting.unit}</small></label> : <input aria-label={setting.label} type={setting.kind === "integer" || setting.kind === "number" ? "number" : "text"} step={setting.kind === "number" ? "0.1" : "1"} min={setting.minimum ?? undefined} max={setting.maximum ?? undefined} value={String(value ?? "")} placeholder={setting.key === "webhook_proxy_url" ? "http://proxy.example:8080" : setting.placeholder ?? undefined} onChange={(event) => onChange(event.target.value)} />}{setting.editor === "asset" && String(value ?? "") && <img className="asset-preview" src={assetSource(String(value))} alt={`${setting.label} 预览`} />}</div>;
}

function choiceLabel(key: string, value: string) {
  const labels: Record<string, Record<string, string>> = {
    anti_bot_mode: { disabled: "关闭", image_captcha: "图形验证码", turnstile: "Turnstile" },
    pow_mode: { disabled: "关闭", pbkdf2_sha256: "PBKDF2/SHA-256" },
    pow_difficulty: { easy: "简单", medium: "中等", hard: "困难" },
    smtp_encryption: { none: "无加密", starttls: "STARTTLS", ssl_tls: "SSL/TLS" },
  };
  return labels[key]?.[value] ?? value;
}

function RateLimitSettings({ settings, draft, onChange }: { settings: GlobalSetting[]; draft: Draft; onChange: (key: RateLimitKey, value: string) => void }) {
  const byKey = new Map(settings.map((setting) => [setting.key, setting]));
  return <div className="rate-limit-policies">{RATE_LIMIT_POLICIES.map((policy) => {
    const attempts = byKey.get(policy.attemptsKey);
    const window = byKey.get(policy.windowKey);
    if (!attempts || !window) return null;
    return <section className="rate-limit-policy" key={policy.attemptsKey}><div className="rate-limit-policy-copy"><b>{policy.title}</b><small>{policy.description}</small></div><div className="rate-limit-fields"><label><span>每</span><input aria-label={`${policy.title}统计周期`} type="number" min={window.minimum ?? undefined} max={window.maximum ?? undefined} value={String(draft[window.key] ?? "")} onChange={(event) => onChange(policy.windowKey, event.target.value)} /><em>秒</em></label><span className="rate-limit-connector">最多</span><label><input aria-label={`${policy.title}次数上限`} type="number" min={attempts.minimum ?? undefined} max={attempts.maximum ?? undefined} value={String(draft[attempts.key] ?? "")} onChange={(event) => onChange(policy.attemptsKey, event.target.value)} /><em>次</em></label></div></section>;
  })}</div>;
}

function TestEmailControl({ onMessage }: { onMessage: (message: string, tone: "success" | "error" | "info") => void }) {
  const [email, setEmail] = useState("");
  const [busy, setBusy] = useState(false);
  return <section className="picasso-setting-section"><header><h2>发送测试邮件</h2></header><div className="picasso-setting-list"><div className="picasso-setting-row"><div className="picasso-setting-copy"><b>测试邮箱</b><small>向该地址发送一封测试邮件，用于检查邮件通知能否正常送达。</small></div><div className="picasso-setting-editor inline-field-action"><div className="setting-input-wrap"><input type="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="test@example.com" /></div><button className="primary" disabled={busy || !email} onClick={async () => { setBusy(true); try { await api.sendTestEmail(email); onMessage("测试邮件已发送，请查收", "success"); } catch (error) { onMessage(error instanceof Error ? error.message : "测试邮件发送失败", "error"); } finally { setBusy(false); } }}>{busy ? "发送中…" : "发送"}</button></div></div></div></section>;
}

function AntiBotEscapeControl({ onMessage }: { onMessage: (message: string, tone: "success" | "error" | "info") => void }) {
  const [config, setConfig] = useState<AntiBotEscapeConfig | null>(null);
  const [targetUserId, setTargetUserId] = useState("");
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoadError(null);
    api.antiBotEscape().then((loaded) => {
      setConfig(loaded);
      setTargetUserId(loaded.target_user_id || loaded.admin_options[0]?.id || "");
    }).catch((error: unknown) => {
      // 显式展示加载失败原因并提供重试入口，避免下拉框静默留空导致管理员误以为无可选账号。
      setLoadError(error instanceof Error ? error.message : "加载逃生入口配置失败");
    });
  }, []);

  useEffect(() => { load(); }, [load]);

  const fullLink = config?.enabled && config.path ? (config.url || `${location.origin}${config.path}`) : "";

  const saveEscape = async (regenerate: boolean) => {
    if (!targetUserId) {
      onMessage("请先选择绑定的管理员账号", "error");
      return;
    }
    setBusy(true);
    try {
      const updated = await api.updateAntiBotEscape(targetUserId, regenerate);
      setConfig(updated);
      setTargetUserId(updated.target_user_id || targetUserId);
      onMessage(regenerate ? "已生成新的管理员逃生入口链接" : "已更新逃生入口绑定管理员", "success");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "更新逃生入口失败", "error");
    } finally {
      setBusy(false);
    }
  };

  const revokeEscape = async () => {
    setBusy(true);
    try {
      await api.deleteAntiBotEscape();
      load();
      onMessage("已停用管理员逃生入口", "info");
    } catch (error) {
      onMessage(error instanceof Error ? error.message : "停用逃生入口失败", "error");
    } finally {
      setBusy(false);
    }
  };

  const copyLink = async () => {
    if (!fullLink) return;
    try {
      await navigator.clipboard.writeText(fullLink);
      onMessage("逃生入口链接已复制，请妥善保管", "success");
    } catch {
      onMessage("复制失败，请手动选中复制", "error");
    }
  };

  return (
    <div className="picasso-setting-subsection">
      <h3>管理员逃生登录入口</h3>
      {loadError ? (
        <div className="notification-warning" role="alert">
          <AlertTriangle size={16} aria-hidden="true" />
          <span style={{ flex: 1 }}>{loadError}</span>
          <button type="button" className="secondary" onClick={load}>
            <RefreshCw size={14} aria-hidden="true" />重试
          </button>
        </div>
      ) : null}
      <div className="picasso-setting-list">
        <div className="picasso-setting-row">
          <div className="picasso-setting-copy">
            <b>指定管理员账号</b>
          </div>
          <div className="picasso-setting-editor">
            <SelectMenu
              aria-label="指定逃生登录管理员"
              value={targetUserId}
              onChange={(value) => setTargetUserId(value)}
              options={(config?.admin_options ?? []).map((item) => ({ value: item.id, label: item.username }))}
            />
          </div>
        </div>
        <div className="picasso-setting-row">
          <div className="picasso-setting-copy">
            <b>入口链接</b>
            <small>因配置错误导致无法登录时，指定管理员可通过该链接免除反机器人验证登录。</small>
          </div>
          <div className="picasso-setting-editor stacked-editor">
            {fullLink ? (
              <>
                <input aria-label="管理员逃生入口链接" type="text" readOnly value={fullLink} onFocus={(event) => event.currentTarget.select()} />
                <div className="inline-field-action" style={{ marginTop: "8px", flexWrap: "wrap" }}>
                  <button type="button" className="secondary" disabled={busy} onClick={copyLink}><Copy size={14} />复制链接</button>
                  <button type="button" className="secondary" disabled={busy || !targetUserId} onClick={() => saveEscape(false)}>更新绑定</button>
                  <button type="button" className="secondary" disabled={busy || !targetUserId} onClick={() => saveEscape(true)}><RefreshCw size={14} />重新生成</button>
                  <button type="button" className="text-button" disabled={busy} onClick={revokeEscape}>停用入口</button>
                </div>
              </>
            ) : (
              <div>
                <button type="button" className="secondary" disabled={busy || !targetUserId} onClick={() => saveEscape(true)}>
                  {busy ? "生成中…" : "生成逃生入口链接"}
                </button>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}

export function AdminSettingsV2({ onMessage, onDirtyChange }: { onMessage: (message: string, tone: "success" | "error" | "info") => void; onDirtyChange: (dirty: boolean) => void }) {
  const [settings, setSettings] = useState<GlobalSetting[]>([]);
  const [draft, setDraft] = useState<Draft>({});
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const [saving, setSaving] = useState(false);
  const [activeId, setActiveId] = useState("site");
  const load = useCallback(() => {
    setLoading(true);
    setLoadError(false);
    return api.globalSettings().then((items) => {
      setSettings(items);
      setDraft(Object.fromEntries(items.map((item) => [item.key, displayValue(item)])));
      setLoading(false);
    }).catch((error: unknown) => {
      setLoadError(true);
      setLoading(false);
      onMessage(error instanceof Error ? error.message : "设置加载失败", "error");
    });
  }, [onMessage]);
  useEffect(() => { load(); }, [load]);
  const runtimeGroup: SettingsGroup | null = useMemo(() => {
    const runtimeSettings = settings.filter((item) => item.group !== "站点信息" && item.group !== "页面配置" && item.group !== "安全设置" && item.group !== "操作频率限制" && item.group !== "第三方登录" && item.group !== NOTIFICATION_GROUP);
    if (!runtimeSettings.length) return null;
    const names = Array.from(new Set(runtimeSettings.map((item) => item.group)));
    return {
      id: "runtime",
      title: "系统运行",
      description: "账户注册、域名自动检查与后台处理参数",
      icon: Cpu,
      sections: names.map((name) => ({ title: name, keys: runtimeSettings.filter((item) => item.group === name).map((item) => item.key) })),
    };
  }, [settings]);
  const notificationGroup: SettingsGroup | null = useMemo(() => {
    const notificationSettings = settings.filter((item) => item.group === NOTIFICATION_GROUP);
    if (!notificationSettings.length) return null;
    return {
      id: "notifications",
      title: NOTIFICATION_GROUP,
      description: "配置通知发送方式、专用网络与邮件服务",
      icon: Mail,
      sections: [
        { title: "Webhook 通知", keys: notificationSettings.filter((item) => !item.key.startsWith("smtp_")).map((item) => item.key) },
        { title: "邮件设置", keys: notificationSettings.filter((item) => item.key.startsWith("smtp_")).map((item) => item.key) },
      ],
    };
  }, [settings]);
  const groups: readonly SettingsGroup[] = [...SITE_GROUPS, ...(runtimeGroup ? [runtimeGroup] : []), ...(notificationGroup ? [notificationGroup] : [])];
  const activeGroup = groups.find((group) => group.id === activeId) ?? groups[0];
  // 下级子区域仅按草稿选项显隐，切走时绝不清空或覆盖 draft 中已保留的参数值。
  const sections = (activeGroup?.sections ?? []).map((section) => ({
    title: section.title,
    enabledKey: section.enabledKey,
    settings: section.keys.map((key) => settings.find((item) => item.key === key)).filter((item): item is GlobalSetting => Boolean(item)),
    subsections: (section.subsections ?? [])
      .filter((subsection) => !subsection.when || subsection.when(draft))
      .map((subsection) => ({
        title: subsection.title,
        settings: subsection.keys.map((key) => settings.find((item) => item.key === key)).filter((item): item is GlobalSetting => Boolean(item)),
      }))
      .filter((subsection) => subsection.settings.length),
  })).filter((section) => section.settings.length || section.subsections.length);
  const dirtySettings = settings.filter((item) => !same(draft[item.key], displayValue(item)));
  const dirty = dirtySettings.length > 0;
  useEffect(() => { onDirtyChange(dirty); return () => onDirtyChange(false); }, [dirty, onDirtyChange]);
  useEffect(() => { const warn = (event: BeforeUnloadEvent) => { if (!dirty) return; event.preventDefault(); event.returnValue = ""; }; addEventListener("beforeunload", warn); return () => removeEventListener("beforeunload", warn); }, [dirty]);
  const change = (key: string, value: unknown) => setDraft((current) => {
    if (key === "smtp_encryption" && typeof value === "string" && value in SMTP_DEFAULT_PORTS) {
      return { ...current, [key]: value, smtp_port: SMTP_DEFAULT_PORTS[value as keyof typeof SMTP_DEFAULT_PORTS] };
    }
    return { ...current, [key]: value };
  });
  const save = async () => {
    if (!dirty) return;
    // 禁止空字符串在 Number("") 时被静默转换为 0 提交。
    for (const item of dirtySettings) {
      if (item.kind === "integer" || item.kind === "number") {
        const raw = String(draft[item.key] ?? "").trim();
        const parsed = Number(raw);
        if (!raw || !Number.isFinite(parsed) || (item.kind === "integer" && !Number.isInteger(parsed))) {
          onMessage(`「${item.label}」请输入有效的${item.kind === "integer" ? "整数" : "数字"}`, "error");
          return;
        }
      }
    }
    setSaving(true);
    try {
      const updated = await api.updateGlobalSettings(dirtySettings.map((item) => ({ key: item.key, version: item.version, value: apiValue(item, draft[item.key]) })));
      const byKey = new Map(updated.map((item) => [item.key, item]));
      const merged = settings.map((item) => byKey.get(item.key) ?? item);
      setSettings(merged);
      setDraft(Object.fromEntries(merged.map((item) => [item.key, displayValue(item)])));
      dispatchEvent(new Event("site-config-updated"));
      onMessage("设置已保存", "success");
    } catch (error) { onMessage(error instanceof Error ? error.message : "设置保存失败", "error"); } finally { setSaving(false); }
  };
  const showOpenRegistrationWarning =
    activeGroup?.id === "security" &&
    draft.registration_enabled === true &&
    draft.anti_bot_mode === "disabled" &&
    draft.pow_mode === "disabled" &&
    draft.anonymous_ip_rate_limit_enabled === false;
  const showWebhookProxyWarning =
    activeGroup?.id === "notifications" &&
    Boolean(String(draft.webhook_proxy_url ?? "").trim());
  return <div className="settings-route-shell picasso-settings"><aside className="settings-index" aria-label="系统设置分类"><div className="settings-index-title"><b>系统设置</b></div><nav>{groups.map((group) => { const Icon = group.icon; return <button key={group.id} className={group.id === activeGroup?.id ? "active" : ""} onClick={() => setActiveId(group.id)}><Icon size={16} aria-hidden="true" /><span>{group.title}</span></button>; })}</nav></aside><div className="settings-route-main"><header className="picasso-settings-head"><div><h1>{activeGroup?.title || "系统设置"}</h1><p>{activeGroup?.description}</p></div><div className="admin-settings-actions">{dirty && <span className="unsaved-indicator"><i />有未保存的修改</span>}<button className="primary" onClick={save} disabled={saving || !dirty}>{saving && <LoaderCircle className="spin" size={16} />}保存设置</button></div></header><section className="picasso-settings-form">{showOpenRegistrationWarning && <div className="notification-warning" role="status"><AlertTriangle size={16} aria-hidden="true" /><span>当前已开放匿名注册，但未启用人机验证、算力验证（PoW）或匿名 IP 速率限制，建议至少开启其中一项以降低批量注册风险。</span></div>}{sections.map((section) => <section className="picasso-setting-section" key={section.title || "default"}>
    {section.title && <header className={section.enabledKey ? "oauth-provider-heading" : undefined}><h2>{section.title}</h2>{section.enabledKey && <Switch.Root className="switch" aria-label={`启用 ${section.title} 登录`} checked={Boolean(draft[section.enabledKey])} disabled={saving} onCheckedChange={(value) => change(section.enabledKey!, value)}><Switch.Thumb className="switch-thumb" /></Switch.Root>}</header>}
    {section.settings.some((setting) => RATE_LIMIT_KEYS.has(setting.key)) && <RateLimitSettings settings={section.settings} draft={draft} onChange={change} />}
    {section.settings.some((setting) => !RATE_LIMIT_KEYS.has(setting.key)) && <div className="picasso-setting-list">{section.settings.filter((setting) => !RATE_LIMIT_KEYS.has(setting.key)).map((setting) => <Fragment key={setting.key}><div className={`picasso-setting-row editor-${setting.editor}`}><div className="picasso-setting-copy"><b>{setting.label}</b><small>{setting.description}</small></div><div className="picasso-setting-editor"><SettingEditor setting={setting} value={draft[setting.key]} onChange={(value) => change(setting.key, value)} /></div></div>{showWebhookProxyWarning && setting.key === "webhook_proxy_url" && <div className="notification-warning" role="status"><AlertTriangle size={16} aria-hidden="true" /><span>启用代理设置后，Webhook 目标黑白名单不生效。为防止 SSRF，如无特殊需要，请在代理侧使用可信公共 DNS，并对内网网段配置 Reject 规则。</span></div>}</Fragment>)}</div>}
    {section.subsections.map((subsection) => <div className="picasso-setting-subsection" key={subsection.title}><h3>{subsection.title}</h3><div className="picasso-setting-list">{subsection.settings.map((setting) => <div className={`picasso-setting-row editor-${setting.editor}`} key={setting.key}><div className="picasso-setting-copy"><b>{setting.label}</b><small>{setting.description}</small></div><div className="picasso-setting-editor"><SettingEditor setting={setting} value={draft[setting.key]} onChange={(value) => change(setting.key, value)} /></div></div>)}</div></div>)}
    {activeGroup?.id === "security" && section.title === "人机验证" && <AntiBotEscapeControl onMessage={onMessage} />}
  </section>)}{activeGroup?.id === "notifications" && <TestEmailControl onMessage={onMessage} />}{!settings.length && (loadError ? <div className="empty"><p>设置加载失败，请重试。</p><button type="button" className="secondary" onClick={load}>重新加载</button></div> : loading ? <div className="empty">正在读取设置…</div> : <div className="empty">暂无可配置设置</div>)}</section></div></div>;
}
