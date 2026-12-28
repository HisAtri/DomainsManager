import * as Dialog from "@radix-ui/react-dialog";
import * as Switch from "@radix-ui/react-switch";
import {
  Activity,
  AlertCircle,
  AlertTriangle,
  Bell,
  BellOff,
  CheckCircle2,
  ChevronRight,
  ClipboardCheck,
  Clock,
  Eye,
  EyeOff,
  Globe,
  Inbox,
  Info,
  KeyRound,
  Layers,
  LayoutDashboard,
  ListTodo,
  LoaderCircle,
  Lock,
  LogOut,
  Menu,
  Moon,
  Plus,
  Radar,
  RefreshCw,
  RotateCcw,
  Search,
  Settings as SettingsIcon,
  ShieldAlert,
  Sun,
  Trash2,
  UserCog,
  Users,
  UserX,
  X,
  Zap,
  type LucideIcon,
} from "lucide-react";
import { FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { AdminSettingsV2 } from "./admin-site-settings";
import { assetSource, SiteFooter, useSiteConfig, useSiteConfigLoaded } from "./site-config";
import { SelectMenu } from "./select-menu";
import type {
  AdminCheckPage,
  AdminDomain,
  AdminDomainPage,
  AdminSession,
  AdminUser,
  AdminUserPage,
  Check,
  Domain,
  DomainStats,
  NotificationDelivery,
  NotificationRule,
  OperationalMetrics,
  Page,
  SecurityAuditEvent,
  Settings,
  Task,
  User,
} from "./types";
import { PowStatus, solvePow, usePowChallenge } from "./pow-challenge";
import { TurnstileChallenge } from "./turnstile";
import { AccountPassword, OAuthBindings, OAuthCallbackNotice, OAuthLoginButtons } from "./oauth-components";
import { UsernameOnboarding } from "./username-onboarding";

type Route =
  | "dashboard"
  | "onboarding"
  | "domains"
  | "tasks"
  | "notifications"
  | "settings"
  | "admin-users"
  | "admin-domains"
  | "admin-checks"
  | "admin-operations"
  | "admin-audit"
  | "admin-settings";
type Theme = "light" | "dark";
type RouteParams = Record<string, string>;
type FlashTone = "success" | "error" | "info";
type FlashState = { message: string; tone: FlashTone };
type Notify = (message: string, tone: FlashTone) => void;

const VALID_ROUTES: ReadonlySet<Route> = new Set<Route>([
  "dashboard",
  "onboarding",
  "domains",
  "tasks",
  "notifications",
  "settings",
  "admin-users",
  "admin-domains",
  "admin-checks",
  "admin-operations",
  "admin-audit",
  "admin-settings",
]);
const ADMIN_ROUTES: ReadonlySet<Route> = new Set<Route>([
  "admin-users",
  "admin-domains",
  "admin-checks",
  "admin-operations",
  "admin-audit",
  "admin-settings",
]);

const hashPath = () => location.hash.replace(/^#\/?/, "").split("?")[0] || "dashboard";
const hashQuery = () => new URLSearchParams(location.hash.slice(1).split("?")[1] || "");
const routeFromHash = (): Route => {
  const path = hashPath() as Route;
  return VALID_ROUTES.has(path) ? path : "dashboard";
};
const writeHash = (value: Route, params?: RouteParams) => {
  const query = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, item]) => {
    if (item) query.set(key, item);
  });
  const encoded = query.toString();
  location.hash = encoded ? `${value}?${encoded}` : value;
};

const initialTheme = (): Theme => (localStorage.getItem("domainsmanager-theme") === "dark" ? "dark" : "light");
const initialThemeValue = initialTheme();
document.documentElement.dataset.theme = initialThemeValue;

let activeTimeZone: string | undefined;
function setActiveTimeZone(value: string | null | undefined) {
  if (!value) {
    activeTimeZone = undefined;
    return;
  }
  try {
    new Intl.DateTimeFormat("zh-CN", { timeZone: value });
    activeTimeZone = value;
  } catch {
    activeTimeZone = undefined;
  }
}

const date = (value: string | null) =>
  value
    ? new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium",
        timeStyle: "short",
        ...(activeTimeZone ? { timeZone: activeTimeZone } : {}),
      }).format(new Date(value))
    : "—";
const calendarDate = (value: string | null) =>
  value
    ? new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium",
        ...(activeTimeZone ? { timeZone: activeTimeZone } : {}),
      }).format(new Date(value))
    : "—";
const daysUntil = (value: string | null) => {
  if (!value) return null;
  const today = new Date();
  const target = new Date(value);
  return Math.ceil(
    (Date.UTC(target.getFullYear(), target.getMonth(), target.getDate()) -
      Date.UTC(today.getFullYear(), today.getMonth(), today.getDate())) /
      86_400_000,
  );
};
const warningThreshold = (days: number[] | undefined) => (days && days.length ? Math.max(...days) : 30);
const expiryClass = (remaining: number | null, warning = 30) =>
  remaining === null ? "" : remaining < 0 ? "expiry-expired" : remaining <= warning ? "expiry-warning" : "";
const expirationLabel: Record<Domain["expiration_status"], string> = {
  active: "正常",
  grace_period: "宽限期",
  expired: "已过期",
  released: "已释放",
  unknown: "待确认",
};

// 后端存储的是内部字段名与错误码，统一在这里映射成中文，避免把实现细节直接展示给用户。
const changedFieldLabels: Record<string, string> = {
  registrar: "注册商",
  statuses: "域名状态",
  registered_at: "注册时间",
  expires_at: "到期时间",
  registry_expires_at: "注册局到期时间",
  registrar_expires_at: "注册商到期时间",
  expiration_status: "生命周期状态",
  updated_at: "最近更新",
  nameservers: "名称服务器",
  dnssec_enabled: "DNSSEC",
};
const changedFieldText = (fields: string[]) =>
  Array.from(new Set(fields.map((field) => changedFieldLabels[field] ?? "其他信息"))).join("、");

const checkFailureReasons: Record<string, string> = {
  invalid_domain: "域名格式不正确。",
  not_found: "注册局没有该域名的记录。",
  unsupported: "该域名暂不支持查询。",
  rate_limited: "查询过于频繁，稍后会自动重试。",
  temporary_failure: "注册局暂时无响应，稍后会自动重试。",
  unexpected_response: "注册局返回了无法识别的结果，稍后会自动重试。",
  cancelled: "查询已取消。",
};
const checkFailureText = (code: string | null | undefined) =>
  (code && checkFailureReasons[code]) ?? "查询未完成，稍后会自动重试。";

const lifecycleDate = (domain: Domain) => domain.registrar_expires_at;
// ApiError 的 message 已经过 api.ts 白名单清洗；非 ApiError 统一兜底，避免浏览器或第三方异常原文直接曝光。
const errorText = (error: unknown) => (error instanceof ApiError ? error.message : "操作未完成，请稍后重试。");
const snapshotText = (snapshot: Record<string, unknown> | null | undefined, key: string) =>
  snapshot && typeof snapshot[key] === "string" ? String(snapshot[key]) : "";
const checkDomainName = (check: Check) => check.domain_name?.trim() || snapshotText(check.snapshot, "domain") || "";

const timezones = [
  { value: "UTC", label: "协调世界时", offset: "UTC±00:00", cities: "伦敦、雷克雅未克" },
  { value: "Europe/Paris", label: "中欧时间", offset: "UTC+01:00", cities: "巴黎、柏林、马德里" },
  { value: "Europe/Istanbul", label: "东欧时间", offset: "UTC+03:00", cities: "伊斯坦布尔、莫斯科" },
  { value: "Asia/Dubai", label: "海湾标准时间", offset: "UTC+04:00", cities: "迪拜、阿布扎比" },
  { value: "Asia/Kolkata", label: "印度标准时间", offset: "UTC+05:30", cities: "孟买、新德里" },
  { value: "Asia/Bangkok", label: "中南半岛时间", offset: "UTC+07:00", cities: "曼谷、雅加达、胡志明市" },
  { value: "Asia/Shanghai", label: "中国标准时间", offset: "UTC+08:00", cities: "北京、上海、香港、新加坡、台北" },
  { value: "Asia/Tokyo", label: "日本标准时间", offset: "UTC+09:00", cities: "东京、首尔" },
  { value: "Australia/Sydney", label: "澳洲东部时间", offset: "UTC+10:00", cities: "悉尼、墨尔本" },
  { value: "Pacific/Auckland", label: "新西兰时间", offset: "UTC+12:00", cities: "奥克兰、惠灵顿" },
  { value: "America/Los_Angeles", label: "北美太平洋时间", offset: "UTC−08:00", cities: "洛杉矶、温哥华" },
  { value: "America/Denver", label: "北美山地时间", offset: "UTC−07:00", cities: "丹佛、卡尔加里" },
  { value: "America/Chicago", label: "北美中部时间", offset: "UTC−06:00", cities: "芝加哥、墨西哥城" },
  { value: "America/New_York", label: "北美东部时间", offset: "UTC−05:00", cities: "纽约、多伦多、迈阿密" },
  { value: "America/Sao_Paulo", label: "巴西利亚时间", offset: "UTC−03:00", cities: "圣保罗、里约热内卢" },
];

function useRoute() {
  const [route, setRoute] = useState<Route>(routeFromHash);
  useEffect(() => {
    const update = () => setRoute(routeFromHash());
    addEventListener("hashchange", update);
    return () => removeEventListener("hashchange", update);
  }, []);
  return [
    route,
    (value: Route, params?: RouteParams) => {
      writeHash(value, params);
    },
    setRoute,
  ] as const;
}

function useEscapeClose(onClose: () => void) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      // 抽屉内嵌确认弹窗打开时，优先交给弹窗处理 Escape，避免一次按键同时关闭两层。
      if (document.querySelector('[role="dialog"][data-state="open"]')) return;
      onClose();
    };
    addEventListener("keydown", onKeyDown);
    return () => removeEventListener("keydown", onKeyDown);
  }, [onClose]);
}

// 显式区分成功、错误与普通提示，避免靠文案正则猜测导致“密码已设置/会话已撤销”等误判为报错。
function Flash({ flash }: { flash: FlashState | null }) {
  if (!flash) return null;
  const Icon = flash.tone === "success" ? CheckCircle2 : flash.tone === "info" ? Info : AlertCircle;
  return (
    <div className={`flash flash-${flash.tone}`} role={flash.tone === "error" ? "alert" : "status"}>
      <Icon size={17} aria-hidden="true" />
      <span>{flash.message}</span>
    </div>
  );
}

function Status({ status }: { status: Task["status"] | Check["outcome"] }) {
  const failed = status === "failed" || (status !== "success" && status !== "succeeded" && status !== "queued" && status !== "running" && status !== "info" && status !== "warning");
  const pending = status === "queued" || status === "running";
  const warning = status === "warning";
  const label: Record<string, string> = {
    queued: "排队中",
    running: "执行中",
    success: "已完成",
    info: "提示",
    warning: "警告",
    failed: "失败",
    succeeded: "已完成",
    invalid_domain: "域名无效",
    not_found: "未找到",
    unsupported: "暂不支持",
    rate_limited: "请求受限",
    temporary_failure: "临时失败",
    unexpected_response: "响应异常",
    cancelled: "已取消",
  };
  return (
    <span className={`status ${failed ? "status-failed" : pending ? "status-pending" : warning ? "status-attention" : "status-healthy"}`}>
      <i />
      {label[status] ?? "未知状态"}
    </span>
  );
}

function UserStatus({ status }: { status: AdminUser["status"] }) {
  return (
    <span className={`status ${status === "banned" ? "status-failed" : "status-healthy"}`}>
      <i />
      {status === "banned" ? "已封禁" : "正常"}
    </span>
  );
}

function Brand() {
  const config = useSiteConfig();
  return (
    <div className="brand">
      <span className="brand-mark">
        <img src={assetSource(config.site_logo)} alt="" />
      </span>
      <span className="brand-name">{config.site_name}</span>
    </div>
  );
}

const escapeTokenFromPath = (): string | null => {
  const match = location.pathname.match(/^\/escape\/([A-Za-z0-9_-]{16,128})\/?$/);
  return match ? match[1] : null;
};

function EscapeLoginPage({
  token,
  onSuccess,
  theme,
  onToggleTheme,
}: {
  token: string;
  onSuccess: (result: { user: User; tokens: { access_token: string; expires_in: number } }) => void;
  theme: "light" | "dark";
  onToggleTheme: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const username = String(form.get("username") || "").trim();
    const password = String(form.get("password") || "");
    if (!username || !password) return;
    setBusy(true);
    setError(null);
    try {
      const result = await api.login(username, password, undefined, undefined, undefined, token);
      // 登录成功后立即清理地址栏中的逃生子路径，防止令牌残留在浏览器历史记录中。
      history.replaceState(null, "", "/#dashboard");
      onSuccess(result);
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth">
      <button className="icon-button theme-float" onClick={onToggleTheme} aria-label="切换主题">
        {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
      </button>
      <section className="auth-card">
        <Brand />
        <h1>应急逃生登录</h1>
        <p>此入口免除人机验证，仍需校验账号密码并受频率限制保护。</p>
        {error && (
          <div className="form-error" role="alert">
            <AlertCircle size={16} />
            {error}
          </div>
        )}
        <form onSubmit={submit}>
          <label>
            用户名
            <input name="username" autoComplete="username" placeholder="输入用户名" required />
          </label>
          <label>
            密码
            <PasswordField name="password" placeholder="输入密码" autoComplete="current-password" />
          </label>
          <button type="submit" className="primary wide" disabled={busy}>
            {busy ? "正在登录…" : "通过逃生入口登录"}
          </button>
        </form>
      </section>
      <SiteFooter />
    </div>
  );
}

function EmailVerificationPage() {
  const [message, setMessage] = useState("正在验证邮箱…");
  const submitted = useRef(false);
  useEffect(() => {
    if (submitted.current) return;
    submitted.current = true;
    const token = new URLSearchParams(location.hash.slice(1)).get("token");
    if (!token) {
      setMessage("验证链接无效或已过期。");
      return;
    }
    api.confirmEmailVerification(token).then(
      () => setMessage("邮箱验证成功，可以关闭此页面。"),
      (error: unknown) => setMessage(errorText(error)),
    );
  }, []);
  return (
    <div className="auth">
      <section className="auth-card">
        <Brand />
        <h1>邮箱验证</h1>
        <p>{message}</p>
        <button type="button" className="primary wide" onClick={() => { location.href = "/"; }}>
          返回首页
        </button>
      </section>
      <SiteFooter />
    </div>
  );
}

function ConfirmActionButton({
  children,
  className,
  title,
  description,
  confirmLabel,
  onConfirm,
}: {
  children: ReactNode;
  className: string;
  title: string;
  description: string;
  confirmLabel: string;
  onConfirm: () => Promise<void> | void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const changeOpen = (value: boolean) => {
    if (busy) return;
    setOpen(value);
    if (!value) setError(null);
  };
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      setOpen(false);
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog.Root open={open} onOpenChange={changeOpen}>
      <Dialog.Trigger asChild>
        <button type="button" className={className}>
          {children}
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog action-dialog">
          <Dialog.Close className="dialog-close" disabled={busy} aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <div className="action-dialog-heading">
            <span>
              <AlertCircle size={20} />
            </span>
            <div>
              <Dialog.Title>{title}</Dialog.Title>
              <Dialog.Description>{description}</Dialog.Description>
            </div>
          </div>
          {error && (
            <div className="dialog-error" role="alert">
              {error}
            </div>
          )}
          <div className="dialog-actions">
            <Dialog.Close asChild>
              <button type="button" className="secondary" disabled={busy}>
                取消
              </button>
            </Dialog.Close>
            <button type="button" className="primary danger-primary" disabled={busy} onClick={confirm}>
              {busy && <LoaderCircle className="spin" size={16} />}
              {confirmLabel}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function BanUserButton({ user, onBanned }: { user: AdminUser; onBanned: (reason: string) => Promise<void> }) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const normalizedReason = reason.trim();
  const changeOpen = (value: boolean) => {
    if (busy) return;
    setOpen(value);
    if (!value) {
      setReason("");
      setError(null);
    }
  };
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (normalizedReason.length < 3) {
      setError("封禁原因至少需要 3 个字符。");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await onBanned(normalizedReason);
      setOpen(false);
      setReason("");
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog.Root open={open} onOpenChange={changeOpen}>
      <Dialog.Trigger asChild>
        <button type="button" className="action-button danger-action">
          封禁用户
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog action-dialog ban-user-dialog">
          <Dialog.Close className="dialog-close" disabled={busy} aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <div className="action-dialog-heading">
            <span>
              <UserX size={20} />
            </span>
            <div>
              <Dialog.Title>封禁用户</Dialog.Title>
              <Dialog.Description>封禁后该用户无法登录，其所有登录会话会被撤销。</Dialog.Description>
            </div>
          </div>
          <div className="dialog-target-user">
            <b>{user.username}</b>
            <span>{user.email || "未设置邮箱"}</span>
          </div>
          <form onSubmit={submit}>
            <label className="field-label" htmlFor={`ban-reason-${user.id}`}>
              封禁原因
              <textarea
                id={`ban-reason-${user.id}`}
                autoFocus
                required
                minLength={3}
                maxLength={500}
                value={reason}
                onChange={(event) => {
                  setReason(event.target.value);
                  if (error) setError(null);
                }}
                placeholder="说明封禁原因，至少 3 个字符"
              />
            </label>
            <div className="field-meta">
              <span>该原因会记录在安全审计中</span>
              <span>{reason.length}/500</span>
            </div>
            {error && (
              <div className="dialog-error" role="alert">
                {error}
              </div>
            )}
            <div className="dialog-actions">
              <Dialog.Close asChild>
                <button type="button" className="secondary" disabled={busy}>
                  取消
                </button>
              </Dialog.Close>
              <button className="primary danger-primary" disabled={busy || normalizedReason.length < 3}>
                {busy && <LoaderCircle className="spin" size={16} />}
                确认封禁
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function App() {
  const siteConfig = useSiteConfig();
  const [user, setUser] = useState<User | null>(null);
  const [ready, setReady] = useState(false);
  const [route, routeGo, setRouteState] = useRoute();
  const [flash, setFlash] = useState<FlashState | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [theme, setTheme] = useState<Theme>(initialThemeValue);
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [pendingRoute, setPendingRoute] = useState<Route | null>(null);
  const [, setTimeZoneVersion] = useState(0);

  const notify = useCallback<Notify>((message, tone) => {
    setFlash({ message, tone });
  }, []);

  const applyTimeZone = useCallback((value?: string | null) => {
    const previous = activeTimeZone;
    setActiveTimeZone(value);
    if (previous !== activeTimeZone) setTimeZoneVersion((version) => version + 1);
  }, []);

  useEffect(() => {
    api.setOnUnauthorized(() => {
      setUser(null);
      applyTimeZone(null);
      setSettingsDirty(false);
      setPendingRoute(null);
      notify("登录已失效，请重新登录。", "error");
    });
    return () => api.setOnUnauthorized(null);
  }, [notify, applyTimeZone]);

  useEffect(() => {
    if (!user) {
      applyTimeZone(null);
      return;
    }
    api
      .settings()
      .then((loaded) => applyTimeZone(loaded.timezone))
      .catch(() => undefined);
  }, [user, applyTimeZone]);

  useEffect(() => {
    // 邮箱验证页与应急逃生登录页为独立匿名落地页，跳过会话恢复以避免触发无关的 401 刷新与失效提示。
    if (location.pathname.endsWith("/email/verify") || escapeTokenFromPath()) {
      setReady(true);
      return;
    }
    api
      .restoreTokens()
      .then((tokens) =>
        tokens
          ? api
              .me()
              .then((next) => setUser(next))
              .catch(() => api.setTokens(null))
          : undefined,
      )
      .finally(() => setReady(true));
  }, []);

  useEffect(() => {
    if (!flash) return;
    const id = setTimeout(() => setFlash(null), 4200);
    return () => clearTimeout(id);
  }, [flash]);

  useEffect(() => {
    const close = (event: KeyboardEvent) => {
      if (event.key === "Escape") setMobileNavOpen(false);
    };
    addEventListener("keydown", close);
    return () => removeEventListener("keydown", close);
  }, []);

  useEffect(() => {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("domainsmanager-theme", theme);
  }, [theme]);

  useEffect(() => {
    // 邮箱验证落地页与逃生登录页依赖当前 pathname / hash，不得执行 SPA 路由守卫覆写。
    if (location.pathname.endsWith("/email/verify") || escapeTokenFromPath()) return;
    const guardHashNavigation = () => {
      const rawPath = hashPath();
      const next = routeFromHash();
      if (!VALID_ROUTES.has(rawPath as Route)) {
        history.replaceState(null, "", "#dashboard");
        setRouteState("dashboard");
        return;
      }
      if (user && ADMIN_ROUTES.has(next) && user.role !== "admin") {
        history.replaceState(null, "", "#dashboard");
        setRouteState("dashboard");
        notify("您没有访问该管理页面的权限。", "error");
        return;
      }
      if (!settingsDirty || route !== "admin-settings" || next === route) return;
      history.replaceState(null, "", "#admin-settings");
      setRouteState("admin-settings");
      setPendingRoute(next);
    };
    guardHashNavigation();
    addEventListener("hashchange", guardHashNavigation);
    return () => removeEventListener("hashchange", guardHashNavigation);
  }, [route, settingsDirty, setRouteState, user, notify]);

  const toggleTheme = () => setTheme((current) => (current === "light" ? "dark" : "light"));

  // 依据持久化状态恢复引导，刷新、重登或手动改 URL 都不会丢失一次性设置机会。
  useEffect(() => {
    if (!user) return;
    if (user.username_setup_required && route !== "onboarding") writeHash("onboarding");
    else if (!user.username_setup_required && route === "onboarding") writeHash("dashboard");
  }, [user, route]);

  const go = (next: Route, params?: RouteParams) => {
    if (settingsDirty && route === "admin-settings" && next !== route) setPendingRoute(next);
    else routeGo(next, params);
  };

  const authenticate = (result: { user: User; tokens: { access_token: string; expires_in: number } }) => {
    api.setTokens(result.tokens);
    setUser(result.user);
    if (result.user.pending_email) {
      notify(`验证邮件已发送至 ${result.user.pending_email}，请点击邮件中的链接完成验证。`, "info");
    }
    location.hash = "dashboard";
  };

  if (location.pathname.endsWith("/email/verify")) return <EmailVerificationPage />;
  const escapeToken = escapeTokenFromPath();
  if (!ready) {
    return (
      <div className="loading-screen">
        <LoaderCircle className="spin" /> 正在连接服务…
      </div>
    );
  }
  if (!user && escapeToken) {
    return <EscapeLoginPage token={escapeToken} onSuccess={authenticate} theme={theme} onToggleTheme={toggleTheme} />;
  }
  if (!user) return <AuthScreen onSuccess={authenticate} theme={theme} onToggleTheme={toggleTheme} />;

  const logout = () =>
    api.logout().finally(() => {
      setMobileNavOpen(false);
      setUser(null);
      applyTimeZone(null);
      location.hash = "dashboard";
    });

  if (user.username_setup_required) {
    return (
      <UsernameOnboarding
        brand={<Brand />}
        onComplete={(next) => {
          setUser(next);
          writeHash("dashboard");
        }}
        onLogout={logout}
      />
    );
  }

  return (
    <div className="shell">
      <Sidebar user={user} route={route} go={go} onLogout={logout} theme={theme} onToggleTheme={toggleTheme} />
      <div className="mobile-header">
        <button
          className="mobile-nav-toggle"
          type="button"
          aria-label="打开导航菜单"
          aria-expanded={mobileNavOpen}
          onClick={() => setMobileNavOpen(true)}
        >
          <Menu size={22} />
        </button>
        <span>{siteConfig.site_name}</span>
      </div>
      {mobileNavOpen && (
        <div className="mobile-nav-layer" role="presentation" onMouseDown={() => setMobileNavOpen(false)}>
          <div
            className="mobile-nav-drawer"
            role="dialog"
            aria-modal="true"
            aria-label="主导航"
            onMouseDown={(event) => event.stopPropagation()}
          >
            <button
              className="mobile-nav-close"
              type="button"
              aria-label="关闭导航菜单"
              onClick={() => setMobileNavOpen(false)}
            >
              <X size={20} />
            </button>
            <Sidebar
              user={user}
              route={route}
              go={go}
              onLogout={logout}
              theme={theme}
              onToggleTheme={toggleTheme}
              onNavigate={() => setMobileNavOpen(false)}
            />
          </div>
        </div>
      )}
      <main className="content">
        <div className="content-body">
          <OAuthCallbackNotice authenticated />
          <Flash flash={flash} />
          {route === "dashboard" && <Dashboard user={user} go={go} onMessage={notify} />}
          {route === "domains" && <Domains onMessage={notify} />}
          {route === "tasks" && <Tasks />}
          {route === "notifications" && <NotificationsPage onMessage={notify} />}
          {route === "settings" && (
            <SettingsPage
              user={user}
              onUser={setUser}
              onTimeZoneChange={applyTimeZone}
              onMessage={notify}
            />
          )}
          {route === "admin-users" && user.role === "admin" && <AdminUsers onMessage={notify} />}
          {route === "admin-domains" && user.role === "admin" && <AdminDomains onMessage={notify} />}
          {route === "admin-checks" && user.role === "admin" && <AdminChecks onMessage={notify} />}
          {route === "admin-operations" && user.role === "admin" && <AdminOperations />}
          {route === "admin-audit" && user.role === "admin" && <AdminAuditEvents />}
          {route === "admin-settings" && user.role === "admin" && (
            <AdminSettingsV2 onMessage={notify} onDirtyChange={setSettingsDirty} />
          )}
        </div>
        <SiteFooter />
      </main>
      <Dialog.Root
        open={pendingRoute !== null}
        onOpenChange={(open) => {
          if (!open) setPendingRoute(null);
        }}
      >
        <Dialog.Portal>
          <Dialog.Overlay className="overlay" />
          <Dialog.Content className="dialog action-dialog">
            <Dialog.Close className="dialog-close" aria-label="关闭">
              <X size={18} />
            </Dialog.Close>
            <div className="action-dialog-heading unsaved-dialog-heading">
              <span>
                <AlertCircle size={20} />
              </span>
              <div>
                <Dialog.Title>放弃未保存的修改？</Dialog.Title>
                <Dialog.Description>离开系统设置后，当前修改将不会被保留。</Dialog.Description>
              </div>
            </div>
            <div className="dialog-actions">
              <Dialog.Close asChild>
                <button type="button" className="secondary">
                  继续编辑
                </button>
              </Dialog.Close>
              <button
                type="button"
                className="primary danger-primary"
                onClick={() => {
                  const next = pendingRoute;
                  setSettingsDirty(false);
                  setPendingRoute(null);
                  if (next) routeGo(next);
                }}
              >
                放弃并离开
              </button>
            </div>
          </Dialog.Content>
        </Dialog.Portal>
      </Dialog.Root>
    </div>
  );
}

function PasswordField({
  name,
  placeholder,
  autoComplete,
  minLength,
}: {
  name: string;
  placeholder: string;
  autoComplete: string;
  minLength?: number;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="password-field">
      <input
        name={name}
        type={visible ? "text" : "password"}
        required
        minLength={minLength}
        placeholder={placeholder}
        autoComplete={autoComplete}
      />
      <button
        type="button"
        className="password-toggle"
        onClick={() => setVisible((value) => !value)}
        aria-label={visible ? "隐藏密码" : "显示密码"}
      >
        {visible ? <EyeOff size={16} /> : <Eye size={16} />}
      </button>
    </div>
  );
}

function ImageCaptcha({
  operation,
  generation,
  onChange,
}: {
  operation: "login" | "register";
  generation: number;
  onChange: (value: { token: string; answer: string } | null) => void;
}) {
  const siteConfig = useSiteConfig();
  const powEnabled = siteConfig.pow_mode !== "disabled";
  const [challenge, setChallenge] = useState<{ image: string; token: string } | null>(null);
  const [answer, setAnswer] = useState("");
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(false);
  const abortRef = useRef<AbortController | null>(null);

  const load = useCallback(() => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setAnswer("");
    setLoading(true);
    setLoadError(false);
    onChange(null);
    // 仅在启用 PoW 时按需加载并计算前置算力证明；关闭时直接请求验证码，不加载任何 PoW JS。
    const requestChallenge = powEnabled
      ? solvePow("captcha", controller.signal).then((powPayload) =>
          controller.signal.aborted ? null : api.captcha(operation, powPayload),
        )
      : api.captcha(operation);
    requestChallenge.then(
      (next) => {
        if (controller.signal.aborted || !next) return;
        setChallenge(next);
        setLoading(false);
      },
      () => {
        if (controller.signal.aborted) return;
        setChallenge(null);
        setLoadError(true);
        setLoading(false);
      },
    );
  }, [operation, powEnabled, onChange]);

  useEffect(() => {
    load();
    return () => abortRef.current?.abort();
  }, [load, generation]);
  useEffect(() => {
    onChange(challenge && answer.trim() ? { token: challenge.token, answer } : null);
  }, [answer, challenge, onChange]);
  if (loading && !challenge) return <div className="muted">正在加载验证码…</div>;
  if (loadError || !challenge) {
    return (
      <div className="form-error">
        验证码加载失败，
        <button type="button" className="text-button" onClick={load}>
          点击重试
        </button>
      </div>
    );
  }
  return (
    <label>
      图形验证码
      <div className="captcha-row">
        <input
          required
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
          placeholder="请输入图片字符"
          autoComplete="off"
        />
        <button type="button" className="captcha-refresh" onClick={load} aria-label="刷新图形验证码">
          <img className="captcha-image" src={challenge.image} alt="图形验证码" />
        </button>
      </div>
    </label>
  );
}

function AuthScreen({
  onSuccess,
  theme,
  onToggleTheme,
}: {
  onSuccess: (result: { user: User; tokens: { access_token: string; expires_in: number } }) => void;
  theme: Theme;
  onToggleTheme: () => void;
}) {
  const siteConfig = useSiteConfig();
  const siteConfigLoaded = useSiteConfigLoaded();
  const [register, setRegister] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [captcha, setCaptcha] = useState<{ token: string; answer: string } | null>(null);
  const [captchaGeneration, setCaptchaGeneration] = useState(0);
  const [turnstileToken, setTurnstileToken] = useState<string | null>(null);
  const [turnstileGeneration, setTurnstileGeneration] = useState(0);
  const canRegister = siteConfig.registration_enabled;
  const showRegister = register && canRegister;
  // PoW 作为独立速率限制层：在关闭人机验证或使用 Turnstile 时直接保护登录/注册；
  // 图形验证码模式下取图接口已校验 captcha PoW，避免重复计算两次。
  const authPowEnabled = siteConfig.pow_mode !== "disabled" && siteConfig.anti_bot_mode !== "image_captcha";
  const pow = usePowChallenge({
    operation: showRegister ? "register" : "login",
    enabled: authPowEnabled,
    active: true,
  });
  const challengeReady =
    (siteConfig.anti_bot_mode === "disabled" && pow.ready) ||
    (siteConfig.anti_bot_mode === "image_captcha" && Boolean(captcha)) ||
    (siteConfig.anti_bot_mode === "turnstile" && Boolean(turnstileToken) && pow.ready);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!challengeReady) {
      setError(
        siteConfig.anti_bot_mode === "turnstile"
          ? "请完成人机校验"
          : siteConfig.anti_bot_mode === "image_captcha"
            ? "请完成图形验证码"
            : "请等待安全校验完成",
      );
      return;
    }
    const data = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      const username = String(data.get("username"));
      const password = String(data.get("password"));
      onSuccess(
        showRegister
          ? await api.register(
              username,
              password,
              String(data.get("email") || ""),
              captcha || undefined,
              turnstileToken || undefined,
              pow.payload || undefined,
            )
          : await api.login(
              username,
              password,
              captcha || undefined,
              turnstileToken || undefined,
              pow.payload || undefined,
            ),
      );
    } catch (e) {
      setError(errorText(e));
      if (siteConfig.anti_bot_mode === "image_captcha") {
        // 挑战令牌一次性失效，提交失败后主动换图并清空答案，避免用户重复提交旧验证码。
        setCaptcha(null);
        setCaptchaGeneration((value) => value + 1);
      }
      if (siteConfig.anti_bot_mode === "turnstile") {
        setTurnstileToken(null);
        setTurnstileGeneration((value) => value + 1);
      }
      if (authPowEnabled) pow.retry();
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="auth">
      <button
        type="button"
        className="auth-theme-toggle"
        onClick={onToggleTheme}
        aria-label={theme === "light" ? "切换到深色模式" : "切换到浅色模式"}
      >
        {theme === "light" ? <Moon size={18} /> : <Sun size={18} />}
      </button>
      <section className="auth-card">
        <Brand />
        <OAuthCallbackNotice authenticated={false} />
        <h1>{showRegister ? "创建账号" : "欢迎回来"}</h1>
        <p>{showRegister ? "开始集中管理你的域名资产。" : "登录后继续管理域名资产。"}</p>
        <form onSubmit={submit}>
          {showRegister && (
            <label>
              邮箱
              <input
                name="email"
                type="email"
                required={siteConfig.email_verification_enabled}
                placeholder="name@example.com"
              />
            </label>
          )}
          <label>
            用户名
            <input name="username" required minLength={3} placeholder="请输入用户名" autoComplete="username" />
          </label>
          <label>
            密码
            <PasswordField
              name="password"
              placeholder="至少 6 位字符"
              autoComplete={showRegister ? "new-password" : "current-password"}
              minLength={6}
            />
          </label>
          {siteConfig.anti_bot_mode === "disabled" && authPowEnabled && pow.state !== "verified" && (
            <PowStatus state={pow.state} onRetry={pow.retry} />
          )}
          {siteConfig.anti_bot_mode === "image_captcha" && (
            <ImageCaptcha
              operation={showRegister ? "register" : "login"}
              generation={captchaGeneration}
              onChange={setCaptcha}
            />
          )}
          {siteConfig.anti_bot_mode === "turnstile" && (
            <>
              <TurnstileChallenge
                key={`${showRegister ? "register" : "login"}-${turnstileGeneration}`}
                siteKey={siteConfig.turnstile_site_key}
                action={showRegister ? "register" : "login"}
                onChange={setTurnstileToken}
              />
              {authPowEnabled && pow.state !== "verified" && <PowStatus state={pow.state} onRetry={pow.retry} />}
            </>
          )}
          {error && <div className="form-error">{error}</div>}
          <button className="primary wide" disabled={busy || !siteConfigLoaded || !challengeReady}>
            {(busy || !siteConfigLoaded) && <LoaderCircle className="spin" size={17} />}
            {!siteConfigLoaded ? "正在加载站点配置…" : showRegister ? "创建并登录" : "登录"}
          </button>
        </form>
        <OAuthLoginButtons />
        {canRegister ? (
          <button
            className="auth-switch"
            onClick={() => {
              setCaptcha(null);
              setTurnstileToken(null);
              setRegister(!register);
            }}
          >
            {showRegister ? "已有账号？登录" : "没有账号？注册"}
          </button>
        ) : (
          <p className="auth-hint">当前未开放自行注册。</p>
        )}
      </section>
      <SiteFooter />
    </div>
  );
}

// 侧边栏所有导航项使用互不重复的语义图标，提升扁平化导航的可扫描性。
function Sidebar({
  user,
  route,
  go,
  onLogout,
  theme,
  onToggleTheme,
  onNavigate,
}: {
  user: User;
  route: Route;
  go: (r: Route) => void;
  onLogout: () => void;
  theme: Theme;
  onToggleTheme: () => void;
  onNavigate?: () => void;
}) {
  const Item = ({ value, icon: Icon, children }: { value: Route; icon: LucideIcon; children: string }) => (
    <button
      onClick={() => {
        go(value);
        onNavigate?.();
      }}
      className={`nav-item ${route === value ? "nav-active" : ""}`}
    >
      <Icon size={18} aria-hidden="true" />
      {children}
    </button>
  );

  return (
    <aside className="sidebar">
      <div className="sidebar-brand">
        <Brand />
      </div>
      <nav aria-label="主导航">
        <p className="nav-label">工作台</p>
        <Item value="dashboard" icon={LayoutDashboard}>
          仪表盘
        </Item>
        <Item value="domains" icon={Globe}>
          我的域名
        </Item>
        <Item value="tasks" icon={ListTodo}>
          刷新任务
        </Item>
        <Item value="notifications" icon={Bell}>
          通知中心
        </Item>
        {user.role === "admin" && (
          <>
            <p className="nav-label nav-spaced">管理</p>
            <Item value="admin-users" icon={Users}>
              用户管理
            </Item>
            <Item value="admin-domains" icon={Layers}>
              全局域名
            </Item>
            <Item value="admin-checks" icon={ClipboardCheck}>
              检查记录
            </Item>
            <Item value="admin-operations" icon={Activity}>
              运行状态
            </Item>
            <Item value="admin-audit" icon={ShieldAlert}>
              安全审计
            </Item>
            <Item value="admin-settings" icon={SettingsIcon}>
              系统设置
            </Item>
          </>
        )}
      </nav>
      <div className="sidebar-footer">
        <div className="signed-user">
          <b>{user.username.slice(0, 1).toUpperCase()}</b>
          <span>
            {user.username}
            <small>{user.role === "admin" ? "管理员" : "普通用户"}</small>
          </span>
          <div className="user-chips">
            <button
              type="button"
              className={`user-chip${route === "settings" ? " nav-active" : ""}`}
              onClick={() => {
                go("settings");
                onNavigate?.();
              }}
              aria-label="个人设置"
              title="个人设置"
            >
              <UserCog size={16} />
            </button>
            <button
              type="button"
              className="user-chip"
              onClick={onToggleTheme}
              aria-label={theme === "light" ? "切换到深色模式" : "切换到浅色模式"}
              title={theme === "light" ? "切换到深色模式" : "切换到浅色模式"}
            >
              {theme === "light" ? <Moon size={16} /> : <Sun size={16} />}
            </button>
          </div>
        </div>
        <ConfirmActionButton
          className="logout-button"
          title="退出登录？"
          description="当前浏览器中的登录状态将被清除。"
          confirmLabel="退出登录"
          onConfirm={onLogout}
        >
          <LogOut size={16} />
          退出登录
        </ConfirmActionButton>
      </div>
    </aside>
  );
}

// 仪表盘首屏遵循“核心 KPI 指标 -> 最近域名资产”的倒金字塔层级，移除与左侧栏重复的快捷导航卡片。
function Dashboard({
  user,
  go,
  onMessage,
}: {
  user: User;
  go: (route: Route, params?: RouteParams) => void;
  onMessage: Notify;
}) {
  const [data, setData] = useState<Page<Domain> | null>(null);
  const [stats, setStats] = useState<DomainStats | null>(null);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const [selected, setSelected] = useState<Domain | null>(null);

  const load = useCallback(
    () =>
      Promise.all([
        api.domainStats(),
        api.domains({ page_size: 6, sort: "-created_at" }),
        api.settings().catch(() => null),
      ])
        .then(([nextStats, page, nextSettings]) => {
          setStats(nextStats);
          setData(page);
          setSettings(nextSettings);
          setError(null);
        })
        .catch((e) => setError(errorText(e))),
    [],
  );

  useEffect(() => {
    load();
  }, [load]);

  if (error) return <ErrorState message={error} />;
  if (!data || !stats) return <Loading />;

  const warning = warningThreshold(settings?.expiration_warning_days);
  return (
    <>
      <header className="page-head dashboard-head">
        <div>
          <h1>欢迎回来，{user.username}</h1>
          <p>这是你的域名资产控制台，点击指标卡可快速筛选对应域名。</p>
        </div>
        <button className="primary" onClick={() => setAddOpen(true)}>
          <Plus size={17} />
          添加域名
        </button>
      </header>
      <section className="metrics" aria-label="域名概览">
        <Metric label="管理中的域名" value={String(stats.managed)} icon={Globe} onClick={() => go("domains")} />
        <Metric
          label="开启监控"
          value={String(stats.monitored)}
          icon={Radar}
          tone={stats.monitored > 0 ? "healthy" : "neutral"}
          onClick={() => go("domains", { monitor: "true" })}
        />
        <Metric
          label="即将到期"
          value={String(stats.expiring)}
          icon={Clock}
          tone={stats.expiring > 0 ? "warning" : "neutral"}
          onClick={() => go("domains", { lifecycle: "expiring" })}
        />
        <Metric
          label="已过期"
          value={String(stats.expired)}
          icon={AlertTriangle}
          tone={stats.expired > 0 ? "danger" : "neutral"}
          onClick={() => go("domains", { lifecycle: "expired" })}
        />
      </section>
      <section className="panel">
        <div className="panel-head">
          <h2>最近管理的域名</h2>
          <button className="text-button" onClick={() => go("domains")}>
            全部域名 <ChevronRight size={16} />
          </button>
        </div>
        <DomainTable items={data.items.slice(0, 6)} warningDays={warning} onSelect={setSelected} />
      </section>
      <AddDomain
        open={addOpen}
        onOpenChange={setAddOpen}
        onCreated={() => {
          setAddOpen(false);
          onMessage("域名已添加", "success");
          load();
        }}
      />
      {selected && (
        <DomainDetail
          initial={selected}
          warningDays={warning}
          onClose={() => {
            setSelected(null);
            load();
          }}
          onMessage={onMessage}
        />
      )}
    </>
  );
}

function Metric({
  label,
  value,
  icon: Icon,
  tone = "neutral",
  onClick,
}: {
  label: string;
  value: string;
  icon: LucideIcon;
  tone?: "neutral" | "healthy" | "warning" | "danger";
  onClick?: () => void;
}) {
  return (
    <button type="button" className={`metric-card metric-${tone}`} onClick={onClick}>
      <div className="metric-head">
        <p>{label}</p>
        <span className="metric-icon" aria-hidden="true">
          <Icon size={17} />
        </span>
      </div>
      <strong>{value}</strong>
    </button>
  );
}

function domainListFilters() {
  const query = hashQuery();
  return { monitor: query.get("monitor") || "", lifecycle: query.get("lifecycle") || "" };
}

function Domains({ onMessage }: { onMessage: Notify }) {
  const initial = domainListFilters();
  const [data, setData] = useState<Page<Domain> | null>(null);
  const [query, setQuery] = useState("");
  const [monitor, setMonitor] = useState(initial.monitor);
  const [lifecycle, setLifecycle] = useState(initial.lifecycle);
  const [sort, setSort] = useState("-created_at");
  const [page, setPage] = useState(1);
  const [warningDays, setWarningDays] = useState(30);
  const [selected, setSelected] = useState<Domain | null>(null);
  const [addOpen, setAddOpen] = useState(false);
  const seqRef = useRef(0);

  useEffect(() => {
    api
      .settings()
      .then((settings) => setWarningDays(warningThreshold(settings.expiration_warning_days)))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    const sync = () => {
      const next = domainListFilters();
      setMonitor(next.monitor);
      setLifecycle(next.lifecycle);
    };
    addEventListener("hashchange", sync);
    return () => removeEventListener("hashchange", sync);
  }, []);

  const writeDomainFilters = (nextMonitor: string, nextLifecycle: string) => {
    setPage(1);
    setMonitor(nextMonitor);
    setLifecycle(nextLifecycle);
    writeHash("domains", { monitor: nextMonitor, lifecycle: nextLifecycle });
  };

  const load = useCallback(() => {
    const seq = ++seqRef.current;
    return api
      .domains({
        query: query || undefined,
        monitor_enabled: monitor === "" ? undefined : monitor === "true",
        lifecycle: lifecycle || undefined,
        page,
        page_size: 20,
        sort,
      })
      .then((result) => {
        if (seq === seqRef.current) setData(result);
      })
      .catch((e) => {
        if (seq === seqRef.current) onMessage(errorText(e), "error");
      });
  }, [query, monitor, lifecycle, sort, page, onMessage]);

  useEffect(() => {
    const timer = setTimeout(load, 180);
    return () => clearTimeout(timer);
  }, [load]);

  const changeFilter = (setter: (value: string) => void, value: string) => {
    setPage(1);
    setter(value);
  };

  const hasFilters = Boolean(query || monitor || lifecycle);

  return (
    <>
      <header className="page-head">
        <div>
          <h1>我的域名</h1>
          <p>注册信息由系统自动查询更新；监控、续期方式与备注可随时修改。</p>
        </div>
        <button className="primary" onClick={() => setAddOpen(true)}>
          <Plus size={17} />
          添加域名
        </button>
      </header>
      <section className="panel">
        <div className="toolbar">
          <label className="search">
            <Search size={18} />
            <input value={query} onChange={(e) => changeFilter(setQuery, e.target.value)} placeholder="搜索域名" />
          </label>
          <SelectMenu
            className="filter-select"
            aria-label="监控状态"
            value={monitor}
            onChange={(value) => writeDomainFilters(value, lifecycle)}
            options={[
              { value: "", label: "全部监控状态" },
              { value: "true", label: "已开启监控" },
              { value: "false", label: "未开启监控" },
            ]}
          />
          <SelectMenu
            className="filter-select"
            aria-label="到期状态"
            value={lifecycle}
            onChange={(value) => writeDomainFilters(monitor, value)}
            options={[
              { value: "", label: "全部到期状态" },
              { value: "expiring", label: "即将到期" },
              { value: "expired", label: "已过期" },
            ]}
          />
          <SelectMenu
            className="filter-select"
            aria-label="排序"
            value={sort}
            onChange={(value) => changeFilter(setSort, value)}
            options={[
              { value: "-created_at", label: "最新创建" },
              { value: "name", label: "域名升序" },
              { value: "expires_at", label: "最早到期" },
              { value: "-expires_at", label: "最晚到期" },
              { value: "-last_check_at", label: "最近检查" },
            ]}
          />
          {hasFilters && (
            <button
              type="button"
              className="filter-reset"
              onClick={() => {
                setQuery("");
                writeDomainFilters("", "");
              }}
            >
              <RotateCcw size={14} />
              重置
            </button>
          )}
          <span className="table-count">{data?.total ?? "—"} 个域名</span>
        </div>
        {data ? <DomainTable items={data.items} warningDays={warningDays} filtered={hasFilters} onSelect={setSelected} /> : <Loading />}
        {data && data.total > data.page_size && (
          <div className="pagination">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span>
              第 {page} 页，共 {Math.ceil(data.total / data.page_size)} 页
            </span>
            <button className="secondary" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>
              下一页
            </button>
          </div>
        )}
      </section>
      <AddDomain
        open={addOpen}
        onOpenChange={setAddOpen}
        onCreated={(domain) => {
          setAddOpen(false);
          setSelected(domain);
          onMessage("域名已添加", "success");
          load();
        }}
      />
      {selected && (
        <DomainDetail
          initial={selected}
          warningDays={warningDays}
          onClose={() => {
            setSelected(null);
            load();
          }}
          onMessage={onMessage}
        />
      )}
    </>
  );
}

function DomainStateTag({
  label,
  state,
  children,
}: {
  label: string;
  state: "enabled" | "disabled" | "unknown";
  children: ReactNode;
}) {
  return (
    <span className={`domain-state-tag ${state}`} tabIndex={0} aria-label={label} data-tooltip={label}>
      {children}
    </span>
  );
}

function DomainTable({
  items,
  onSelect,
  warningDays = 30,
  filtered = false,
}: {
  items: Domain[];
  onSelect?: (domain: Domain) => void;
  warningDays?: number;
  filtered?: boolean;
}) {
  if (!items.length) {
    return (
      <EmptyState
        icon={Globe}
        title={filtered ? "没有匹配的域名" : "尚未添加域名"}
        description={filtered ? "请调整搜索或筛选条件后重试。" : "添加域名后，可在这里查看注册、到期和刷新信息。"}
      />
    );
  }
  return (
    <div className="table-wrap">
      <table className={`domain-table${onSelect ? " table-clickable" : ""}`}>
        <thead>
          <tr>
            <th>域名</th>
            <th>注册时间</th>
            <th>到期时间</th>
            <th>剩余天数</th>
            <th>最近更新</th>
          </tr>
        </thead>
        <tbody>
          {items.map((domain) => {
            const remainingDays = daysUntil(lifecycleDate(domain));
            const isExpired = remainingDays !== null && remainingDays < 0;
            const dnssecState =
              domain.dnssec_enabled === true ? "enabled" : domain.dnssec_enabled === false ? "disabled" : "unknown";
            return (
              <tr
                key={domain.id}
                tabIndex={onSelect ? 0 : undefined}
                onClick={() => onSelect?.(domain)}
                onKeyDown={
                  onSelect
                    ? (event) => {
                        if (event.key !== "Enter" && event.key !== " ") return;
                        if (event.target !== event.currentTarget) return;
                        event.preventDefault();
                        onSelect(domain);
                      }
                    : undefined
                }
              >
                <td>
                  <div className="domain-cell">
                    <strong className="domain-name">{domain.identity.unicode_name}</strong>
                    <span className="domain-states">
                      <DomainStateTag
                        state={dnssecState}
                        label={
                          domain.dnssec_enabled === true
                            ? "DNSSEC 已开启"
                            : domain.dnssec_enabled === false
                              ? "DNSSEC 未开启"
                              : "DNSSEC 状态待获取"
                        }
                      >
                        <Lock size={13} />
                      </DomainStateTag>
                      <DomainStateTag
                        state={domain.monitor_enabled ? "enabled" : "disabled"}
                        label={domain.monitor_enabled ? "域名监控已开启" : "域名监控未开启"}
                      >
                        <Radar size={13} />
                      </DomainStateTag>
                    </span>
                  </div>
                </td>
                <td>{calendarDate(domain.registered_at)}</td>
                <td className={isExpired ? "expiry-expired" : ""}>{calendarDate(lifecycleDate(domain))}</td>
                <td className={expiryClass(remainingDays, warningDays)}>
                  {remainingDays === null ? "—" : remainingDays < 0 ? `已过期 ${Math.abs(remainingDays)} 天` : `${remainingDays} 天`}
                </td>
                <td className="muted">{date(domain.registry_updated_at || domain.updated_at)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function AddDomain({
  open,
  onOpenChange,
  onCreated,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onCreated: (domain: Domain) => void;
}) {
  const siteConfig = useSiteConfig();
  const [name, setName] = useState("");
  const [monitor, setMonitor] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [turnstileToken, setTurnstileToken] = useState<string | null>(null);
  const [turnstileGeneration, setTurnstileGeneration] = useState(0);
  // PoW 作为独立速率限制层，仅由 pow_mode 控制。
  const powEnabled = siteConfig.pow_mode !== "disabled";
  const pow = usePowChallenge({
    operation: "create_domain",
    enabled: powEnabled,
    active: open,
  });

  useEffect(() => {
    if (!open) {
      setName("");
      setError(null);
      setTurnstileToken(null);
      setTurnstileGeneration((value) => value + 1);
      return;
    }
    api
      .settings()
      .then((settings) => setMonitor(settings.default_monitor_enabled))
      .catch(() => undefined);
  }, [open]);

  async function submit(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onCreated(await api.createDomain(name, monitor, pow.payload || undefined, turnstileToken || undefined));
      setName("");
    } catch (err) {
      // 提交一旦到达服务端验证就会消耗一次性 PoW，无论业务或校验失败均需重新计算。
      if (powEnabled) pow.retry();
      if (siteConfig.anti_bot_mode === "turnstile") {
        setTurnstileToken(null);
        setTurnstileGeneration((value) => value + 1);
      }
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Dialog.Root open={open} onOpenChange={onOpenChange}>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog">
          <Dialog.Close className="dialog-close" aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <Dialog.Title>添加域名</Dialog.Title>
          <Dialog.Description>请输入主域名，例如 example.com；不支持子域名，中文域名会自动转换。</Dialog.Description>
          <form onSubmit={submit}>
            <label className="field-label">
              域名
              <input
                autoFocus
                required
                value={name}
                onChange={(e) => {
                  setName(e.target.value);
                  if (error) setError(null);
                }}
                placeholder="例如 example.com"
              />
            </label>
            <label className="toggle-line">
              <span>
                <b>启用监控</b>
                <small>默认值来自个人设置，添加后可随时调整</small>
              </span>
              <Switch.Root className="switch" checked={monitor} onCheckedChange={setMonitor}>
                <Switch.Thumb className="switch-thumb" />
              </Switch.Root>
            </label>
            {siteConfig.anti_bot_mode !== "turnstile" && powEnabled && <PowStatus state={pow.state} onRetry={pow.retry} />}
            {siteConfig.anti_bot_mode === "turnstile" && (
              <>
                <TurnstileChallenge
                  key={`create-domain-${turnstileGeneration}`}
                  siteKey={siteConfig.turnstile_site_key}
                  action="create_domain"
                  onChange={setTurnstileToken}
                />
                {powEnabled && pow.state !== "verified" && <PowStatus state={pow.state} onRetry={pow.retry} />}
              </>
            )}
            {error && (
              <div className="dialog-error" role="alert">
                {error}
              </div>
            )}
            <div className="dialog-actions">
              <Dialog.Close asChild>
                <button type="button" className="secondary">
                  取消
                </button>
              </Dialog.Close>
              <button
                className="primary"
                disabled={busy || !pow.ready || (siteConfig.anti_bot_mode === "turnstile" && !turnstileToken)}
              >
                {busy && <LoaderCircle className="spin" size={16} />}
                添加域名
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

// 注册局查询结果仅展示结构化、本地化格式化后的业务字段，不再向前端裸露后端原始 JSON 快照。
function LookupResult({ check }: { check: Check | undefined }) {
  if (!check?.snapshot) {
    return (
      <section className="lookup-result empty-result">
        <div className="section-title">
          <b>WHOIS / RDAP 信息</b>
        </div>
        <p>尚未获得可展示的查询结果。完成一次成功刷新后，注册商、到期日、状态和名称服务器会显示在这里。</p>
      </section>
    );
  }
  const snapshot = check.snapshot;
  const registrar =
    typeof snapshot.registrar === "object" && snapshot.registrar !== null
      ? (snapshot.registrar as Record<string, unknown>)
      : null;
  const nameservers = Array.isArray(snapshot.nameservers)
    ? snapshot.nameservers.filter((item): item is string => typeof item === "string")
    : [];
  const statuses = Array.isArray(snapshot.statuses)
    ? snapshot.statuses.filter((item): item is string => typeof item === "string")
    : [];
  const sourceUrl = typeof snapshot.source_url === "string" ? snapshot.source_url : null;
  const dateField = (key: string, includeTime = false) => {
    const raw = typeof snapshot[key] === "string" ? String(snapshot[key]) : null;
    if (!raw) return "—";
    const parsed = new Date(raw);
    if (Number.isNaN(parsed.getTime())) return "—";
    return includeTime ? date(raw) : calendarDate(raw);
  };
  const registrarName = registrar && typeof registrar.name === "string" ? registrar.name : "—";
  const lifecycle =
    typeof snapshot.expiration_status === "string" && snapshot.expiration_status in expirationLabel
      ? expirationLabel[snapshot.expiration_status as Domain["expiration_status"]]
      : "待确认";

  return (
    <section className="lookup-result">
      <div className="section-title">
        <div>
          <b>WHOIS / RDAP 信息</b>
          <small>
            最近成功查询：{date(check.checked_at)} · {check.protocol?.toUpperCase() || "—"}
          </small>
        </div>
        {sourceUrl &&
          (/^https?:\/\//i.test(sourceUrl) ? (
            <a href={sourceUrl} target="_blank" rel="noreferrer">
              查询来源
            </a>
          ) : (
            <span className="muted">{sourceUrl}</span>
          ))}
      </div>
      <dl className="lookup-grid">
        <div>
          <dt>注册商</dt>
          <dd>{registrarName}</dd>
        </div>
        <div>
          <dt>注册日期</dt>
          <dd>{dateField("registered_at")}</dd>
        </div>
        <div>
          <dt>注册商到期</dt>
          <dd>{dateField("registrar_expires_at")}</dd>
        </div>
        <div>
          <dt>注册局到期</dt>
          <dd>{dateField("registry_expires_at")}</dd>
        </div>
        <div>
          <dt>生命周期</dt>
          <dd>{lifecycle}</dd>
        </div>
        <div>
          <dt>最近更新</dt>
          <dd>{dateField("updated_at", true)}</dd>
        </div>
        <div>
          <dt>DNSSEC</dt>
          <dd>{snapshot.dnssec_enabled === true ? "已启用" : snapshot.dnssec_enabled === false ? "未启用" : "—"}</dd>
        </div>
        <div>
          <dt>查询耗时</dt>
          <dd>{check.duration_ms === null ? "—" : `${check.duration_ms} ms`}</dd>
        </div>
      </dl>
      <div className="lookup-list">
        <b>域名状态</b>
        {statuses.length ? (
          <div>
            {statuses.map((item) => (
              <span className="plain-badge" key={item}>
                {item}
              </span>
            ))}
          </div>
        ) : (
          <small>注册局未提供状态信息</small>
        )}
      </div>
      <div className="lookup-list">
        <b>名称服务器</b>
        {nameservers.length ? (
          <ul>
            {nameservers.map((item) => (
              <li key={item}>{item}</li>
            ))}
          </ul>
        ) : (
          <small>注册局未返回名称服务器</small>
        )}
      </div>
    </section>
  );
}

function DomainDetail({
  initial,
  warningDays = 30,
  onClose,
  onMessage,
}: {
  initial: Domain;
  warningDays?: number;
  onClose: () => void;
  onMessage: Notify;
}) {
  const siteConfig = useSiteConfig();
  const [domain, setDomain] = useState(initial);
  const [notesDraft, setNotesDraft] = useState(initial.notes || "");
  const [checks, setChecks] = useState<Check[]>([]);
  const [task, setTask] = useState<Task | null>(null);
  const [saving, setSaving] = useState(false);
  const [refreshMode, setRefreshMode] = useState<"force" | "normal" | null>(null);
  const [powSolving, setPowSolving] = useState(false);
  const [turnstileToken, setTurnstileToken] = useState<string | null>(null);
  const [turnstileGeneration, setTurnstileGeneration] = useState(0);
  const powAbort = useRef<AbortController | null>(null);

  const load = useCallback(async () => {
    try {
      const [current, history] = await Promise.all([api.domain(initial.id), api.checks(initial.id, { page_size: 20 })]);
      setDomain(current.data);
      setNotesDraft(current.data.notes || "");
      setChecks(history.items);
    } catch (error) {
      onMessage(errorText(error), "error");
    }
  }, [initial.id, onMessage]);

  useEffect(() => {
    load();
  }, [load]);
  useEffect(() => () => powAbort.current?.abort(), []);

  // 排队/执行期间每 2 秒轮询任务；轮询失败时提示并收起状态条，避免控件一直停在请求中。
  useEffect(() => {
    if (!task || (task.status !== "queued" && task.status !== "running")) return;
    const timer = setTimeout(async () => {
      try {
        setTask(await api.task(task.id));
      } catch (error) {
        onMessage(errorText(error), "error");
        setRefreshMode(null);
        setTask(null);
      }
    }, 2000);
    return () => clearTimeout(timer);
  }, [task, onMessage]);

  // 任务进入终态后重新请求域名与检查历史；状态条保留 5 秒后自动收起。
  useEffect(() => {
    if (!task || task.status === "queued" || task.status === "running") return;
    setRefreshMode(null);
    load();
    const timer = setTimeout(() => setTask(null), 5000);
    return () => clearTimeout(timer);
  }, [task, load]);

  async function save(values: Partial<Pick<Domain, "monitor_enabled" | "renewal_mode" | "notes">>, feedback?: string) {
    setSaving(true);
    try {
      const next = await api.updateDomain(domain.id, domain.version, values);
      setDomain(next.data);
      setNotesDraft(next.data.notes || "");
      if (feedback) onMessage(feedback, "success");
    } catch (error) {
      onMessage(
        error instanceof ApiError && error.status === 409 ? "记录已被更新，请关闭后重新打开。" : errorText(error),
        "error",
      );
    } finally {
      setSaving(false);
    }
  }

  async function refresh(force: boolean) {
    powAbort.current?.abort();
    const controller = new AbortController();
    powAbort.current = controller;
    setRefreshMode(force ? "force" : "normal");
    try {
      let payload: string | undefined;
      if (siteConfig.pow_mode !== "disabled") {
        setPowSolving(true);
        payload = await solvePow("refresh_domain", controller.signal);
        if (controller.signal.aborted) return;
      }
      setTask(await api.refreshDomain(domain.id, force, payload, turnstileToken || undefined));
    } catch (error) {
      if (controller.signal.aborted) return;
      onMessage(errorText(error), "error");
    } finally {
      if (!controller.signal.aborted) setPowSolving(false);
      if (siteConfig.anti_bot_mode === "turnstile") {
        setTurnstileToken(null);
        setTurnstileGeneration((value) => value + 1);
      }
    }
  }

  const taskRunning = Boolean(task && ["queued", "running"].includes(task.status));
  const turnstileReady = siteConfig.anti_bot_mode !== "turnstile" || Boolean(turnstileToken);
  const refreshBusy = (mode: "force" | "normal") => refreshMode === mode && (powSolving || taskRunning);
  const refreshLabel = (mode: "force" | "normal", idle: string) =>
    refreshBusy(mode) ? (taskRunning ? "刷新中…" : "正在校验…") : idle;
  const remainingDays = daysUntil(lifecycleDate(domain));
  const notesDirty = notesDraft !== (domain.notes || "");
  useEscapeClose(onClose);

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="drawer wide-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${domain.identity.unicode_name} 域名详情`}
        onClick={(e) => e.stopPropagation()}
      >
        <button className="drawer-close" onClick={onClose} aria-label="关闭">
          <X size={19} />
        </button>
        <span className="eyebrow">域名详情</span>
        <h2>{domain.identity.unicode_name}</h2>
        <dl className="domain-meta">
          <div>
            <dt>到期时间</dt>
            <dd>{calendarDate(lifecycleDate(domain))}</dd>
          </div>
          <div>
            <dt>剩余天数</dt>
            <dd className={expiryClass(remainingDays, warningDays)}>
              {remainingDays === null ? "待获取" : remainingDays < 0 ? `已过期 ${Math.abs(remainingDays)} 天` : `${remainingDays} 天`}
            </dd>
          </div>
          <div>
            <dt>ASCII 域名</dt>
            <dd>{domain.identity.ascii_name}</dd>
          </div>
          <div>
            <dt>域名后缀</dt>
            <dd>.{domain.identity.public_suffix}</dd>
          </div>
        </dl>

        {siteConfig.anti_bot_mode === "turnstile" && (
          <TurnstileChallenge
            key={`refresh-domain-${turnstileGeneration}`}
            siteKey={siteConfig.turnstile_site_key}
            action="refresh_domain"
            onChange={setTurnstileToken}
          />
        )}

        {/* 主操作与强制刷新置顶于核心区，危险移除操作隔离至抽屉底部，避免误触。 */}
        <div className="refresh-row">
          <button
            className="primary"
            onClick={() => refresh(false)}
            disabled={saving || powSolving || taskRunning || !turnstileReady}
          >
            <RefreshCw size={15} className={refreshBusy("normal") ? "spin" : ""} />
            {refreshLabel("normal", "立即刷新")}
          </button>
          <button
            className="secondary"
            onClick={() => refresh(true)}
            disabled={saving || powSolving || taskRunning || !turnstileReady}
            title="忽略近期缓存，直接向注册局重新查询"
          >
            {refreshBusy("force") ? <LoaderCircle size={15} className="spin" /> : <Zap size={15} />}
            {refreshLabel("force", "强制刷新")}
          </button>
        </div>

        {task && (
          <div className="task-inline">
            <span>刷新任务</span>
            <Status status={task.status} />
            {task.error && <small>{checkFailureText(task.error.code)}</small>}
            {!task.error && task.result?.code === "domain_deleted" && <small className="task-inline-info">域名已移除，刷新已取消</small>}
            {!task.error && task.result?.code !== "domain_deleted" && task.result?.message && <small className="task-inline-info">{task.result.message}</small>}
          </div>
        )}

        <LookupResult check={checks.find((check) => check.outcome === "success" && check.snapshot !== null)} />

        <section className="detail-grid">
          <label className="toggle-line">
            <span>
              <b>域名监控</b>
              <small>按计划自动检查域名信息</small>
            </span>
            <Switch.Root
              className="switch"
              checked={domain.monitor_enabled}
              disabled={saving}
              onCheckedChange={(monitor_enabled) => save({ monitor_enabled }, monitor_enabled ? "已开启监控" : "已关闭监控")}
            >
              <Switch.Thumb className="switch-thumb" />
            </Switch.Root>
          </label>
          <label className="field-label">
            续期方式
            <SelectMenu
              aria-label="续期方式"
              value={domain.renewal_mode || "unknown"}
              disabled={saving}
              onChange={(value) => save({ renewal_mode: value as Domain["renewal_mode"] }, "续期方式已更新")}
              options={[
                { value: "unknown", label: "未知" },
                { value: "automatic", label: "自动续期" },
                { value: "manual", label: "手动续期" },
              ]}
            />
          </label>
          <div className="field-label full">
            <label htmlFor={`domain-notes-${domain.id}`}>备注</label>
            <textarea
              id={`domain-notes-${domain.id}`}
              maxLength={5000}
              value={notesDraft}
              disabled={saving}
              onChange={(e) => setNotesDraft(e.target.value)}
              placeholder="记录续费、所有权或操作说明"
            />
            {notesDirty && (
              <div className="notes-field-actions">
                <button
                  type="button"
                  className="secondary"
                  disabled={saving}
                  onClick={() => setNotesDraft(domain.notes || "")}
                >
                  取消
                </button>
                <button
                  type="button"
                  className="primary"
                  disabled={saving}
                  onClick={() => save({ notes: notesDraft }, "备注已保存")}
                >
                  {saving && <LoaderCircle className="spin" size={14} />}
                  保存备注
                </button>
              </div>
            )}
          </div>
        </section>

        <section className="history">
          <div className="section-title">
            <b>检查历史</b>
          </div>
          {checks.map((check) => (
            <article className="history-row" key={check.id}>
              <span>
                <Status status={check.outcome} />
                <b>{date(check.checked_at)}</b>
                <small>
                  {check.protocol?.toUpperCase() || "—"}
                  {check.duration_ms !== null ? ` · ${check.duration_ms} ms` : ""}
                </small>
              </span>
              <div className="history-detail">
                {check.outcome !== "success" && <em>{checkFailureText(check.outcome)}</em>}
                {check.changed_fields.length > 0 && (
                  <em className="history-changed">已变更：{changedFieldText(check.changed_fields)}</em>
                )}
              </div>
            </article>
          ))}
          {!checks.length && <EmptyState icon={ClipboardCheck} text="暂无检查记录；可点击“立即刷新”创建任务。" />}
        </section>

        <section className="danger-zone">
          <div>
            <b>移除域名</b>
            <small>从当前账户移除 {domain.identity.unicode_name}，历史检查记录仍会保留。</small>
          </div>
          <ConfirmActionButton
            className="ghost ghost-danger"
            title="移除这个域名？"
            description={`将从当前账户移除 ${domain.identity.unicode_name}，已有历史记录仍会保留。`}
            confirmLabel="移除域名"
            onConfirm={async () => {
              await api.deleteDomain(domain.id);
              onMessage("域名已移除", "success");
              onClose();
            }}
          >
            <Trash2 size={15} />
            移除域名
          </ConfirmActionButton>
        </section>
      </aside>
    </div>
  );
}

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
  if (delivery.outcome === "redirect_rejected") return `${delivery.response_status || "301/302"} · 已拒绝重定向`;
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

function NotificationsPage({ onMessage }: { onMessage: Notify }) {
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

// 刷新任务列表移除内部 UUID 编号列，并将任务失败原因统一通过 checkFailureText 映射，避免后端异常原文透出。
function Tasks() {
  const [data, setData] = useState<Page<Task> | null>(null);
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState("");
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .tasks({ page, page_size: 20, status: status || undefined })
        .then((next) => {
          setData(next);
          setError(null);
        })
        .catch((e) => setError(errorText(e))),
    [page, status],
  );

  useEffect(() => {
    load();
  }, [load]);

  const tasks = data?.items || [];
  const taskResult = (task: Task) => {
    if (task.error) return checkFailureText(task.error.code);
    if (task.result?.code === "domain_deleted") return "域名已移除，刷新已取消";
    if (task.result?.code === "data_fresh" && task.result.message) return task.result.message;
    if (task.result?.code === "refreshed" || task.check_id) return "已更新域名信息";
    return "—";
  };

  return (
    <>
      <header className="page-head">
        <div>
          <h1>刷新任务</h1>
          <p>跟踪域名信息更新的处理进度与结果。</p>
        </div>
        <button className="secondary" onClick={load}>
          <RefreshCw size={16} />
          刷新列表
        </button>
      </header>
      {error && <ErrorState message={error} />}
      <section className="panel task-panel">
        <div className="toolbar">
          <SelectMenu
            className="filter-select"
            aria-label="任务状态"
            value={status}
            onChange={(value) => {
              setPage(1);
              setStatus(value);
            }}
            options={[
              { value: "", label: "全部状态" },
              { value: "queued", label: "排队中" },
              { value: "running", label: "执行中" },
              { value: "success", label: "已完成" },
              { value: "info", label: "提示" },
              { value: "warning", label: "警告" },
              { value: "failed", label: "失败" },
            ]}
          />
          {status && (
            <button
              type="button"
              className="filter-reset"
              onClick={() => {
                setPage(1);
                setStatus("");
              }}
            >
              <RotateCcw size={14} />
              重置
            </button>
          )}
          <span className="table-count">{data?.total ?? "—"} 个任务</span>
        </div>
        {!data ? (
          <Loading />
        ) : !tasks.length && !error ? (
          <EmptyState icon={ListTodo} title="尚无刷新任务" description="刷新域名信息后，可在这里查看处理进度与结果。" />
        ) : (
          <div className="table-wrap table-scroll-hint">
            <table className="task-table">
              <thead>
                <tr>
                  <th>状态</th>
                  <th>域名</th>
                  <th>创建时间</th>
                  <th>完成时间</th>
                  <th>结果</th>
                </tr>
              </thead>
              <tbody>
                {tasks.map((task) => {
                  const summary = taskResult(task);
                  return (
                    <tr key={task.id}>
                      <td>
                        <Status status={task.status} />
                      </td>
                      <td>
                        <strong className="domain-name">{task.domain_name}</strong>
                      </td>
                      <td className="date-cell muted">{date(task.created_at)}</td>
                      <td className="date-cell muted">{date(task.completed_at)}</td>
                      <td className="task-result" title={summary}>
                        {summary}
                        {task.result?.fresh_until && <small>有效至 {date(task.result.fresh_until)}</small>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > data.page_size && (
          <div className="pagination">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span>
              第 {page} 页，共 {Math.ceil(data.total / data.page_size)} 页
            </span>
            <button className="secondary" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>
              下一页
            </button>
          </div>
        )}
      </section>
    </>
  );
}

function SettingsPage({
  user,
  onUser,
  onTimeZoneChange,
  onMessage,
}: {
  user: User;
  onUser: (user: User) => void;
  onTimeZoneChange: (timezone: string) => void;
  onMessage: Notify;
}) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [warningDaysInput, setWarningDaysInput] = useState("");
  const currentEmailValue = user.pending_email || user.email || "";
  const [email, setEmail] = useState(currentEmailValue);
  const [profileBusy, setProfileBusy] = useState(false);
  const [defaultsBusy, setDefaultsBusy] = useState(false);
  const [resendBusy, setResendBusy] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);

  useEffect(() => {
    setEmail(currentEmailValue);
  }, [currentEmailValue]);

  useEffect(() => {
    if (!resendCooldown) return;
    const timer = setInterval(() => setResendCooldown((remaining) => Math.max(0, remaining - 1)), 1000);
    return () => clearInterval(timer);
  }, [resendCooldown]);

  useEffect(() => {
    api
      .settings()
      .then((loaded) => {
        setSettings(loaded);
        setWarningDaysInput(loaded.expiration_warning_days.join(", "));
      })
      .catch((e) => onMessage(errorText(e), "error"));
  }, [onMessage]);

  const saveProfile = async () => {
    if (profileBusy) return;
    setProfileBusy(true);
    try {
      const next = await api.updateMe(email);
      onUser(next);
      onMessage(
        next.pending_email ? "验证邮件已发送，请查收邮箱完成确认" : "个人资料已保存",
        "success",
      );
    } catch (error) {
      onMessage(errorText(error), "error");
    } finally {
      setProfileBusy(false);
    }
  };

  // 到期提醒天数保留用户输入草稿，在保存时统一解析校验，避免边输入逗号边被改写导致光标跳动。
  const saveDefaults = async () => {
    if (!settings || defaultsBusy) return;
    const parsedDays = Array.from(
      new Set(
        warningDaysInput
          .split(/[,，\s]+/)
          .filter(Boolean)
          .map((item) => Number(item))
          .filter((item) => Number.isInteger(item) && item >= 0 && item <= 365),
      ),
    )
      .sort((a, b) => b - a)
      .slice(0, 10);
    if (!parsedDays.length) {
      onMessage("请至少填写一个 0 至 365 之间的提醒天数。", "error");
      return;
    }
    setDefaultsBusy(true);
    try {
      const updated = await api.updateSettings({
        default_monitor_enabled: settings.default_monitor_enabled,
        timezone: settings.timezone,
        expiration_warning_days: parsedDays,
      });
      setSettings(updated);
      setWarningDaysInput(updated.expiration_warning_days.join(", "));
      onTimeZoneChange(updated.timezone);
      onMessage("域名默认值已保存", "success");
    } catch (error) {
      onMessage(errorText(error), "error");
    } finally {
      setDefaultsBusy(false);
    }
  };

  const emailDirty = email.trim() !== currentEmailValue;

  return (
    <div className="personal-settings-page">
      <header className="personal-settings-heading">
        <h1>个人设置</h1>
        <p>查看和更新个人信息、账户安全与域名默认值。</p>
      </header>
      <div className="personal-settings-sections">
        <section className="personal-settings-section">
          <h2>个人资料</h2>
          <div className="personal-settings-list">
            <div className="personal-setting-row">
              <div className="personal-setting-copy">
                <b>用户名</b>
                <small>用户名当前不可修改</small>
              </div>
              <div className="personal-setting-control">
                <input value={user.username} readOnly />
              </div>
            </div>
            <div className="personal-setting-row">
              <div className="personal-setting-copy">
                <b>邮箱地址</b>
                <small>
                  {user.pending_email
                    ? `等待验证：${user.pending_email}；完成验证前邮件通知会暂停。`
                    : user.email_verified_at
                      ? "已验证，可用于接收通知。"
                      : "未验证，邮件通知不会发送。"}
                </small>
              </div>
              <div className={user.pending_email ? "personal-setting-control inline-field-action" : "personal-setting-control"}>
                <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@example.com" />
                {/* 后端重发验证邮件接口严格要求存在 pending_email，仅在待验证状态下展示重发按钮。 */}
                {user.pending_email && (
                  <button
                    className="secondary"
                    disabled={resendBusy || resendCooldown > 0}
                    onClick={async () => {
                      setResendBusy(true);
                      try {
                        await api.resendEmailVerification();
                        setResendCooldown(60);
                        onMessage("验证邮件已重新发送，请查收邮箱", "success");
                      } catch (error) {
                        onMessage(errorText(error), "error");
                      } finally {
                        setResendBusy(false);
                      }
                    }}
                  >
                    {resendBusy ? "发送中…" : resendCooldown ? `${resendCooldown} 秒后可重发` : "重新发送验证邮件"}
                  </button>
                )}
              </div>
            </div>
            <div className="personal-setting-actions">
              <button className="primary" disabled={profileBusy || !emailDirty} onClick={saveProfile}>
                {profileBusy ? "保存中…" : "保存修改"}
              </button>
            </div>
          </div>
        </section>
        <AccountPassword user={user} onUser={onUser} onMessage={onMessage} />
        <OAuthBindings passwordEnabled={user.password_auth_enabled} />
        {settings && (
          <section className="personal-settings-section">
            <h2>域名默认值</h2>
            <div className="personal-settings-list">
              <div className="personal-setting-row">
                <div className="personal-setting-copy">
                  <b>默认开启监控</b>
                  <small>新增域名后自动加入监控</small>
                </div>
                <div className="personal-setting-control switch-control">
                  <Switch.Root
                    className="switch"
                    checked={settings.default_monitor_enabled}
                    onCheckedChange={(default_monitor_enabled) => setSettings({ ...settings, default_monitor_enabled })}
                  >
                    <Switch.Thumb className="switch-thumb" />
                  </Switch.Root>
                </div>
              </div>
              <div className="personal-setting-row">
                <div className="personal-setting-copy">
                  <b>时区</b>
                  <small>用于到期提醒与页面时间显示</small>
                </div>
                <div className="personal-setting-control">
                  <SelectMenu
                    aria-label="时区"
                    value={settings.timezone}
                    onChange={(value) => setSettings({ ...settings, timezone: value })}
                    options={[
                      ...(!timezones.some((timezone) => timezone.value === settings.timezone)
                        ? [{ value: settings.timezone, label: settings.timezone }]
                        : []),
                      ...timezones.map((timezone) => ({
                        value: timezone.value,
                        label: `${timezone.offset} · ${timezone.label}（${timezone.cities}）`,
                      })),
                    ]}
                  />
                </div>
              </div>
              <div className="personal-setting-row">
                <div className="personal-setting-copy">
                  <b>到期提醒天数</b>
                  <small>用逗号分隔，例如 30, 7, 1。列表与仪表盘会按最大天数高亮。</small>
                </div>
                <div className="personal-setting-control">
                  <input
                    value={warningDaysInput}
                    onChange={(event) => setWarningDaysInput(event.target.value)}
                    placeholder="30, 7, 1"
                  />
                </div>
              </div>
              <div className="personal-setting-actions">
                <button className="primary" disabled={defaultsBusy} onClick={saveDefaults}>
                  {defaultsBusy ? "保存中…" : "保存修改"}
                </button>
              </div>
            </div>
          </section>
        )}
      </div>
    </div>
  );
}

function CreateAdminUserButton({ onCreated }: { onCreated: (user: AdminUser) => Promise<void> | void }) {
  const [open, setOpen] = useState(false);
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<"user" | "admin">("user");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reset = () => {
    setUsername("");
    setPassword("");
    setEmail("");
    setRole("user");
    setError(null);
  };

  const changeOpen = (value: boolean) => {
    if (busy) return;
    setOpen(value);
    if (!value) reset();
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const trimmedUsername = username.trim();
    if (trimmedUsername.length < 3) {
      setError("用户名至少需要 3 个字符。");
      return;
    }
    if (password.length < 6) {
      setError("密码至少需要 6 个字符。");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const created = await api.createAdminUser({
        username: trimmedUsername,
        password,
        email: email.trim() || null,
        role,
      });
      await onCreated(created);
      setOpen(false);
      reset();
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog.Root open={open} onOpenChange={changeOpen}>
      <Dialog.Trigger asChild>
        <button type="button" className="primary">
          <Plus size={16} />
          新建用户
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog action-dialog">
          <Dialog.Close className="dialog-close" disabled={busy} aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <div className="action-dialog-heading">
            <span>
              <UserCog size={20} />
            </span>
            <div>
              <Dialog.Title>新建用户</Dialog.Title>
              <Dialog.Description>管理员手动创建账号不受公开注册开关限制。</Dialog.Description>
            </div>
          </div>
          <form className="dialog-form" onSubmit={submit}>
            {error && <div className="form-error">{error}</div>}
            <label className="field-label">
              用户名
              <input value={username} onChange={(event) => setUsername(event.target.value)} autoComplete="off" placeholder="例如 alice" required />
            </label>
            <label className="field-label">
              初始密码
              <input type="password" value={password} onChange={(event) => setPassword(event.target.value)} autoComplete="new-password" placeholder="至少 6 个字符" required />
            </label>
            <label className="field-label">
              邮箱地址（可选）
              <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@example.com" />
            </label>
            <label className="field-label">
              角色
              <SelectMenu
                aria-label="新用户角色"
                value={role}
                onChange={(value) => setRole(value as "user" | "admin")}
                options={[
                  { value: "user", label: "普通用户" },
                  { value: "admin", label: "管理员" },
                ]}
              />
            </label>
            <div className="dialog-actions">
              <button type="button" className="secondary" disabled={busy} onClick={() => changeOpen(false)}>
                取消
              </button>
              <button type="submit" className="primary" disabled={busy}>
                {busy && <LoaderCircle className="spin" size={16} />}
                创建用户
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function ResetUserPasswordButton({
  user,
  onReset,
}: {
  user: AdminUser;
  onReset: (updated: AdminUser) => void;
}) {
  const [open, setOpen] = useState(false);
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const reset = () => {
    setNewPassword("");
    setConfirmPassword("");
    setError(null);
  };

  const changeOpen = (value: boolean) => {
    if (busy) return;
    setOpen(value);
    if (!value) reset();
  };

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (newPassword.length < 6) {
      setError("新密码至少需要 6 个字符。");
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("两次输入的新密码不一致。");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const updated = await api.resetAdminUserPassword(user.id, newPassword);
      onReset(updated);
      setOpen(false);
      reset();
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };

  return (
    <Dialog.Root open={open} onOpenChange={changeOpen}>
      <Dialog.Trigger asChild>
        <button type="button" className="secondary">
          <KeyRound size={16} />
          重置密码
        </button>
      </Dialog.Trigger>
      <Dialog.Portal>
        <Dialog.Overlay className="overlay" />
        <Dialog.Content className="dialog action-dialog">
          <Dialog.Close className="dialog-close" disabled={busy} aria-label="关闭">
            <X size={18} />
          </Dialog.Close>
          <div className="action-dialog-heading">
            <span>
              <KeyRound size={20} />
            </span>
            <div>
              <Dialog.Title>重置密码</Dialog.Title>
              <Dialog.Description>重置后该用户所有已登录会话将立即失效，需使用新密码重新登录。</Dialog.Description>
            </div>
          </div>
          <div className="dialog-target-user">
            <b>{user.username}</b>
          </div>
          <form className="dialog-form" onSubmit={submit}>
            {error && <div className="form-error">{error}</div>}
            <label className="field-label">
              新密码
              <input type="password" value={newPassword} onChange={(event) => setNewPassword(event.target.value)} autoComplete="new-password" placeholder="至少 6 个字符" required />
            </label>
            <label className="field-label">
              确认新密码
              <input type="password" value={confirmPassword} onChange={(event) => setConfirmPassword(event.target.value)} autoComplete="new-password" placeholder="再次输入新密码" required />
            </label>
            <div className="dialog-actions">
              <button type="button" className="secondary" disabled={busy} onClick={() => changeOpen(false)}>
                取消
              </button>
              <button type="submit" className="primary" disabled={busy}>
                {busy && <LoaderCircle className="spin" size={16} />}
                确认重置
              </button>
            </div>
          </form>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

function AdminUserDetail({
  user: initial,
  onClose,
  onChanged,
  onMessage,
}: {
  user: AdminUser;
  onClose: () => void;
  onChanged: (user: AdminUser) => void;
  onMessage: Notify;
}) {
  const [user, setUser] = useState(initial);
  const [email, setEmail] = useState(initial.email || "");
  const [role, setRole] = useState<"user" | "admin">(initial.role);
  const [sessionPage, setSessionPage] = useState(1);
  const [sessionsData, setSessionsData] = useState<Page<AdminSession> | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const detail = await api.adminUser(initial.id);
      setUser(detail);
      setEmail(detail.email || "");
      setRole(detail.role);
    } catch (error) {
      onMessage(errorText(error), "error");
    }
  }, [initial.id, onMessage]);

  const loadSessions = useCallback(async () => {
    try {
      setSessionsData(await api.adminSessions(initial.id, sessionPage, 20));
    } catch (error) {
      onMessage(errorText(error), "error");
    }
  }, [initial.id, sessionPage, onMessage]);

  useEffect(() => {
    load();
  }, [load]);

  useEffect(() => {
    loadSessions();
  }, [loadSessions]);

  const profileDirty = email !== (user.email || "") || role !== user.role;

  async function saveProfile() {
    setSaving(true);
    try {
      const payload: { email?: string | null; role?: "user" | "admin" } = {};
      if (email !== (user.email || "")) payload.email = email.trim() || null;
      if (role !== user.role) payload.role = role;
      const updated = await api.updateAdminUser(user.id, payload);
      setUser(updated);
      setEmail(updated.email || "");
      setRole(updated.role);
      onChanged(updated);
      onMessage("用户资料已保存", "success");
    } catch (error) {
      onMessage(errorText(error), "error");
    } finally {
      setSaving(false);
    }
  }

  async function revoke(session: AdminSession) {
    const updated = await api.revokeAdminSession(user.id, session.id);
    setSessionsData((current) =>
      current
        ? { ...current, items: current.items.map((item) => (item.id === updated.id ? updated : item)) }
        : null,
    );
    onMessage("用户会话已撤销", "success");
  }

  useEscapeClose(onClose);

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="drawer wide-drawer admin-user-detail"
        role="dialog"
        aria-modal="true"
        aria-label={`${user.username} 用户详情`}
        onClick={(event) => event.stopPropagation()}
      >
        <button className="drawer-close" onClick={onClose} aria-label="关闭">
          <X size={19} />
        </button>
        <span className="eyebrow">用户详情</span>
        <h2>{user.username}</h2>
        <div className="detail-summary">
          <div>
            <span>角色</span>
            <b>{user.role === "admin" ? "管理员" : "普通用户"}</b>
          </div>
          <div>
            <span>状态</span>
            <UserStatus status={user.status} />
          </div>
          <div>
            <span>域名数量</span>
            <b>{user.domain_count}</b>
          </div>
          <div>
            <span>最近登录</span>
            <b>{date(user.last_login_at)}</b>
          </div>
        </div>
        {(user.banned_at || user.ban_reason) && (
          <div className="form-error">
            {user.banned_at ? `封禁时间：${date(user.banned_at)}` : "账号已封禁"}
            {user.ban_reason ? ` · 原因：${user.ban_reason}` : ""}
          </div>
        )}
        <section className="admin-user-profile">
          <label className="field-label">
            邮箱地址
            <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@example.com" />
          </label>
          <label className="field-label">
            角色
            <SelectMenu
              aria-label="用户角色"
              value={role}
              onChange={(value) => setRole(value as "user" | "admin")}
              options={[
                { value: "user", label: "普通用户" },
                { value: "admin", label: "管理员" },
              ]}
            />
          </label>
          <div className="dialog-actions">
            <ResetUserPasswordButton
              user={user}
              onReset={(updated) => {
                setUser(updated);
                onChanged(updated);
                loadSessions();
                onMessage(`已重置用户 ${updated.username} 的密码`, "success");
              }}
            />
            <button className="primary" disabled={saving || !profileDirty} onClick={saveProfile}>
              {saving && <LoaderCircle className="spin" size={16} />}
              保存资料
            </button>
          </div>
        </section>
        <section className="history admin-session-history">
          <div className="section-title">
            <b>登录会话</b>
            <small>撤销后不可恢复</small>
          </div>
          {sessionsData === null ? (
            <Loading />
          ) : sessionsData.items.length === 0 ? (
            <EmptyState icon={KeyRound} text="暂无会话" />
          ) : (
            <>
              {sessionsData.items.map((session) => (
                <article className="history-row admin-session-row" key={session.id}>
                  <span>
                    <b>{date(session.created_at)}</b>
                    <small>最近使用 {date(session.last_seen_at)}</small>
                    <small>
                      {session.revoked_at ? `已撤销 · ${date(session.revoked_at)}` : `有效至 ${date(session.absolute_expires_at)}`}
                    </small>
                  </span>
                  {session.revoked_at ? (
                    <em>已撤销</em>
                  ) : (
                    <ConfirmActionButton
                      className="action-button danger-action"
                      title="撤销这个会话？"
                      description={`用户 ${user.username} 将无法再使用此会话访问系统。`}
                      confirmLabel="撤销会话"
                      onConfirm={() => revoke(session)}
                    >
                      撤销
                    </ConfirmActionButton>
                  )}
                </article>
              ))}
              {sessionsData.total > sessionsData.page_size && (
                <div className="pagination">
                  <button
                    className="secondary"
                    disabled={sessionPage === 1}
                    onClick={() => setSessionPage(sessionPage - 1)}
                  >
                    上一页
                  </button>
                  <span>
                    第 {sessionPage} 页，共 {Math.ceil(sessionsData.total / sessionsData.page_size)} 页
                  </span>
                  <button
                    className="secondary"
                    disabled={sessionPage * sessionsData.page_size >= sessionsData.total}
                    onClick={() => setSessionPage(sessionPage + 1)}
                  >
                    下一页
                  </button>
                </div>
              )}
            </>
          )}
        </section>
      </aside>
    </div>
  );
}

function AdminUsers({ onMessage }: { onMessage: Notify }) {
  const [data, setData] = useState<AdminUserPage | null>(null);
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState<"" | "active" | "banned">("");
  const [sort, setSort] = useState<"username" | "-created_at" | "-last_login_at">("username");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<AdminUser | null>(null);
  const seqRef = useRef(0);

  const load = useCallback(() => {
    const seq = ++seqRef.current;
    return api
      .adminUsers({
        query: query || undefined,
        status: status || undefined,
        sort,
        page,
        page_size: 20,
      })
      .then((result) => {
        if (seq === seqRef.current) setData(result);
      })
      .catch((error) => {
        if (seq === seqRef.current) onMessage(errorText(error), "error");
      });
  }, [query, status, sort, page, onMessage]);

  useEffect(() => {
    const id = setTimeout(load, 180);
    return () => clearTimeout(id);
  }, [load]);

  const banUser = async (item: AdminUser, reason: string) => {
    await api.banUser(item.id, reason);
    await load();
    onMessage(`已封禁用户 ${item.username}`, "success");
  };
  const unbanUser = async (item: AdminUser) => {
    try {
      await api.unbanUser(item.id);
      await load();
      onMessage(`已解除用户 ${item.username} 的封禁`, "success");
    } catch (error) {
      onMessage(errorText(error), "error");
    }
  };

  const userAction = (item: AdminUser) => (
    <div className="admin-user-actions">
      <button className="action-button" onClick={() => setSelected(item)}>
        查看详情
      </button>
      {item.status === "banned" ? (
        <button className="action-button" onClick={() => unbanUser(item)}>
          解除封禁
        </button>
      ) : (
        <BanUserButton user={item} onBanned={(reason) => banUser(item, reason)} />
      )}
    </div>
  );

  return (
    <>
      <header className="page-head compact-head">
        <div>
          <h1>用户管理</h1>
          <p>管理系统账户状态、邮箱资料与登录会话。</p>
        </div>
        <CreateAdminUserButton
          onCreated={async (created) => {
            await load();
            onMessage(`已创建用户 ${created.username}`, "success");
          }}
        />
      </header>
      <section className="admin-summary">
        <div>
          <span>用户总数</span>
          <b>{data?.summary.total ?? "—"}</b>
        </div>
        <div>
          <span>管理员</span>
          <b>{data?.summary.admins ?? "—"}</b>
        </div>
        <div>
          <span>已封禁</span>
          <b>{data?.summary.banned ?? "—"}</b>
        </div>
      </section>
      <section className="panel data-panel">
        <div className="list-toolbar admin-domain-toolbar">
          <label className="search">
            <Search size={18} />
            <input
              value={query}
              onChange={(event) => {
                setPage(1);
                setQuery(event.target.value);
              }}
              placeholder="搜索用户名或邮箱"
            />
          </label>
          <SelectMenu
            className="filter-select"
            aria-label="用户状态"
            value={status}
            onChange={(value) => {
              setPage(1);
              setStatus(value as typeof status);
            }}
            options={[
              { value: "", label: "全部状态" },
              { value: "active", label: "正常" },
              { value: "banned", label: "已封禁" },
            ]}
          />
          <SelectMenu
            className="filter-select"
            aria-label="排序"
            value={sort}
            onChange={(value) => {
              setPage(1);
              setSort(value as typeof sort);
            }}
            options={[
              { value: "username", label: "用户名升序" },
              { value: "-created_at", label: "最新创建" },
              { value: "-last_login_at", label: "最近登录" },
            ]}
          />
          <span className="result-count">
            {query || status ? `找到 ${data?.total ?? 0} 个结果` : `共 ${data?.total ?? "—"} 位用户`}
          </span>
        </div>
        {!data ? (
          <Loading />
        ) : !data.items.length ? (
          <EmptyState
            icon={Users}
            title={query || status ? "没有匹配的用户" : "当前没有用户记录"}
            description={query || status ? "请调整筛选条件后重试。" : "新注册用户会显示在这里。"}
          />
        ) : (
          <>
            <div className="table-wrap table-scroll-hint">
              <table className="admin-users-table">
                <thead>
                  <tr>
                    <th>用户</th>
                    <th>角色</th>
                    <th>域名数</th>
                    <th>状态</th>
                    <th className="align-right">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <div className="user-cell">
                          <span>{item.username.slice(0, 1).toUpperCase()}</span>
                          <div>
                            <strong>{item.username}</strong>
                            <small>{item.email || "未设置邮箱"}</small>
                          </div>
                        </div>
                      </td>
                      <td>
                        <span className="plain-badge">{item.role === "admin" ? "管理员" : "普通用户"}</span>
                      </td>
                      <td>{item.domain_count}</td>
                      <td>
                        <UserStatus status={item.status} />
                      </td>
                      <td className="align-right">{userAction(item)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="mobile-admin-list">
              {data.items.map((item) => (
                <article className="mobile-admin-card" key={item.id}>
                  <div className="user-cell">
                    <span>{item.username.slice(0, 1).toUpperCase()}</span>
                    <div>
                      <strong>{item.username}</strong>
                      <small>{item.email || "未设置邮箱"}</small>
                    </div>
                  </div>
                  <div className="mobile-admin-meta">
                    <span className="plain-badge">{item.role === "admin" ? "管理员" : "普通用户"}</span>
                    <span>{item.domain_count} 个域名</span>
                    <UserStatus status={item.status} />
                  </div>
                  {userAction(item)}
                </article>
              ))}
            </div>
          </>
        )}
        {data && data.total > data.page_size && (
          <div className="pagination">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span>
              第 {page} 页，共 {Math.ceil(data.total / data.page_size)} 页
            </span>
            <button className="secondary" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>
              下一页
            </button>
          </div>
        )}
      </section>
      {selected && (
        <AdminUserDetail
          user={selected}
          onClose={() => setSelected(null)}
          onChanged={(updated) => {
            setSelected(updated);
            setData((prev) =>
              prev ? { ...prev, items: prev.items.map((item) => (item.id === updated.id ? updated : item)) } : prev,
            );
          }}
          onMessage={onMessage}
        />
      )}
    </>
  );
}

const checkOutcomeLabels: Record<string, string> = {
  success: "成功",
  invalid_domain: "域名无效",
  not_found: "未找到",
  unsupported: "不支持",
  rate_limited: "请求受限",
  temporary_failure: "临时失败",
  unexpected_response: "响应异常",
  cancelled: "已取消",
};

function CheckOutcomeStatus({ outcome }: { outcome: string }) {
  return (
    <span className={`status ${outcome === "success" ? "status-healthy" : "status-failed"}`}>
      <i />
      {checkOutcomeLabels[outcome] ?? "未知结果"}
    </span>
  );
}

// 审计事件码统一展示中文名称，不向管理界面裸露内部英文事件标识。
const auditEventLabels: Record<string, string> = {
  "user.registered": "用户注册",
  "user.bootstrap_admin_created": "创建初始管理员",
  "user.profile_updated": "更新个人资料",
  "user.settings_updated": "更新个人偏好",
  "user.password_changed": "修改密码",
  "user.password_set": "首次设置密码",
  "user.username_set": "设置用户名",
  "session.created": "登录成功",
  "session.refreshed": "会话续期",
  "session.revoked": "退出登录",
  "session.refresh_replayed": "检测到可疑的会话续期",
  "oauth.login": "第三方登录",
  "oauth.linked": "关联第三方账号",
  "oauth.unlinked": "解除第三方账号关联",
  "auth.login_failed": "登录失败",
  "auth.escape_login_failed": "逃生入口登录失败",
  "auth.email_verification_requested": "发起邮箱验证",
  "auth.email_verified": "完成邮箱验证",
  "admin.user_created": "管理员创建用户",
  "admin.user_updated": "管理员更新用户资料",
  "admin.user_password_reset": "管理员重置用户密码",
  "admin.user_banned": "管理员封禁用户",
  "admin.user_unbanned": "管理员解除封禁",
  "admin.session_revoked": "管理员撤销用户会话",
  "admin.global_setting_updated": "管理员修改系统设置",
  "admin.test_email_sent": "管理员发送测试邮件",
  "admin.anti_bot_escape_updated": "管理员更新逃生登录入口",
  "admin.anti_bot_escape_revoked": "管理员停用逃生登录入口",
  "cli.anti_bot_escape_created": "运维命令生成一次性逃生入口",
  "cli.user_created": "运维命令创建用户",
  "cli.user_role_updated": "运维命令调整用户角色",
  "cli.user_password_reset": "运维命令重置用户密码",
  "cli.user_deleted": "运维命令删除用户",
  "auth.escape_login.succeeded": "通过逃生入口登录成功",
  "admin.domain_refresh_requested": "管理员触发域名刷新",
  "admin.domain_updated": "管理员修改域名设置",
  "admin.domain_deleted": "管理员移除域名",
};
const auditTargetLabels: Record<string, string> = {
  user: "用户",
  session: "登录会话",
  domain: "域名",
  setting: "系统设置",
  global_setting: "系统设置",
};

// 将日期选择器（YYYY-MM-DD）按浏览器本地时区起止时间换算为 ISO 时间戳，避免与 UTC 零点偏差。
function localDateBoundary(value: string, endOfDay: boolean): string | undefined {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return undefined;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const boundary = endOfDay
    ? new Date(year, month - 1, day, 23, 59, 59, 999)
    : new Date(year, month - 1, day, 0, 0, 0, 0);
  return Number.isNaN(boundary.getTime()) ? undefined : boundary.toISOString();
}

// 检查记录采用域名与用户名语义化检索，彻底隐藏内部 UUID 与底层异常文本。
function AdminChecks({ onMessage }: { onMessage: Notify }) {
  const [data, setData] = useState<AdminCheckPage | null>(null);
  const [page, setPage] = useState(1);
  const [outcome, setOutcome] = useState("");
  const [domainQuery, setDomainQuery] = useState("");
  const [username, setUsername] = useState("");
  const [checkedFrom, setCheckedFrom] = useState("");
  const [checkedTo, setCheckedTo] = useState("");
  const [selected, setSelected] = useState<AdminDomain | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  const load = useCallback(() => {
    const seq = ++seqRef.current;
    return api
      .adminChecks({
        page,
        page_size: 20,
        outcome: outcome || undefined,
        domain_query: domainQuery.trim() || undefined,
        username: username.trim() || undefined,
        checked_from: checkedFrom ? localDateBoundary(checkedFrom, false) : undefined,
        checked_to: checkedTo ? localDateBoundary(checkedTo, true) : undefined,
      })
      .then((result) => {
        if (seq !== seqRef.current) return;
        setData(result);
        setError(null);
      })
      .catch((requestError) => {
        if (seq === seqRef.current) setError(errorText(requestError));
      });
  }, [page, outcome, domainQuery, username, checkedFrom, checkedTo]);

  useEffect(() => {
    const id = setTimeout(load, 180);
    return () => clearTimeout(id);
  }, [load]);

  const changeFilter = (setter: (value: string) => void, value: string) => {
    setPage(1);
    setter(value);
  };
  const openDomain = async (id: string) => {
    try {
      setSelected(await api.adminDomain(id));
    } catch (requestError) {
      onMessage(errorText(requestError), "error");
    }
  };
  const hasFilters = Boolean(outcome || domainQuery.trim() || username.trim() || checkedFrom || checkedTo);
  const resetFilters = () => {
    setPage(1);
    setOutcome("");
    setDomainQuery("");
    setUsername("");
    setCheckedFrom("");
    setCheckedTo("");
  };

  const counts = data?.statistics.count_by_outcome || {};
  const successful = counts.success || 0;
  const failures = data ? data.total - successful : 0;

  return (
    <>
      <header className="page-head compact-head">
        <div>
          <h1>检查记录</h1>
          <p>按域名、所有者、结果或时间范围筛选全局检查历史。</p>
        </div>
        <button className="secondary" onClick={load}>
          <RefreshCw size={16} />
          刷新列表
        </button>
      </header>
      <section className="admin-summary">
        <div>
          <span>匹配记录</span>
          <b>{data?.total ?? "—"}</b>
        </div>
        <div>
          <span>成功</span>
          <b>{data ? successful : "—"}</b>
        </div>
        <div>
          <span>失败</span>
          <b>{data ? failures : "—"}</b>
        </div>
      </section>
      <section className="panel data-panel">
        <div className="admin-check-filters">
          <label>
            结果
            <SelectMenu
              className="filter-select"
              aria-label="结果"
              value={outcome}
              onChange={(value) => changeFilter(setOutcome, value)}
              options={[
                { value: "", label: "全部结果" },
                ...Object.entries(checkOutcomeLabels).map(([value, label]) => ({ value, label })),
              ]}
            />
          </label>
          <label>
            域名
            <input
              value={domainQuery}
              onChange={(event) => changeFilter(setDomainQuery, event.target.value)}
              placeholder="输入域名关键词"
            />
          </label>
          <label>
            所有者
            <input
              value={username}
              onChange={(event) => changeFilter(setUsername, event.target.value)}
              placeholder="输入用户名"
            />
          </label>
          <label>
            开始日期
            <input type="date" value={checkedFrom} onChange={(event) => changeFilter(setCheckedFrom, event.target.value)} />
          </label>
          <label>
            结束日期
            <input type="date" value={checkedTo} onChange={(event) => changeFilter(setCheckedTo, event.target.value)} />
          </label>
          {hasFilters && (
            <div className="filter-actions-cell">
              <button type="button" className="filter-reset" onClick={resetFilters}>
                <RotateCcw size={14} />
                重置筛选
              </button>
            </div>
          )}
        </div>
        {error ? (
          <ErrorState message={error} />
        ) : !data ? (
          <Loading />
        ) : !data.items.length ? (
          <EmptyState icon={ClipboardCheck} title="没有匹配的检查记录" description="请调整筛选条件后重试。" />
        ) : (
          <div className="table-wrap table-scroll-hint">
            <table className="admin-checks-table">
              <thead>
                <tr>
                  <th>结果</th>
                  <th>检查时间</th>
                  <th>域名</th>
                  <th>协议 / 耗时</th>
                  <th>说明</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((check) => (
                  <tr key={check.id}>
                    <td>
                      <CheckOutcomeStatus outcome={check.outcome} />
                    </td>
                    <td className="date-cell muted">{date(check.checked_at)}</td>
                    <td>
                      <button type="button" className="resource-link" onClick={() => openDomain(check.domain_id)}>
                        <strong>{checkDomainName(check) || "未命名域名"}</strong>
                      </button>
                    </td>
                    <td>
                      {check.protocol?.toUpperCase() || "—"}
                      <small>{check.duration_ms === null ? "" : ` · ${check.duration_ms} ms`}</small>
                    </td>
                    <td>
                      <span className={check.outcome !== "success" ? "failure-text" : "muted"}>
                        {check.outcome !== "success" ? checkFailureText(check.outcome) : "正常完成"}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > data.page_size && (
          <div className="pagination">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span>
              第 {page} 页，共 {Math.ceil(data.total / data.page_size)} 页
            </span>
            <button className="secondary" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>
              下一页
            </button>
          </div>
        )}
      </section>
      {selected && (
        <AdminDomainDetail
          initial={selected}
          onClose={() => setSelected(null)}
          onChanged={setSelected}
          onDeleted={() => {
            setSelected(null);
            load();
            onMessage("域名已移除", "success");
          }}
          onMessage={onMessage}
        />
      )}
    </>
  );
}

function AdminDomainStatus({ domain }: { domain: AdminDomain }) {
  const failed = domain.deleted_at || (domain.last_outcome && domain.last_outcome !== "success");
  const label = domain.deleted_at
    ? "已删除"
    : domain.last_outcome === "success"
      ? "正常"
      : domain.last_outcome
        ? "查询失败"
        : "待查询";
  return (
    <span className={`status ${failed ? "status-failed" : domain.last_outcome ? "status-healthy" : "status-attention"}`}>
      <i />
      {label}
    </span>
  );
}

function AdminOperations() {
  const [data, setData] = useState<OperationalMetrics | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(
    () =>
      api
        .operationalMetrics()
        .then((result) => {
          setData(result);
          setError(null);
        })
        .catch((requestError) => setError(errorText(requestError))),
    [],
  );
  useEffect(() => {
    load();
  }, [load]);

  const attention = data
    ? data.refresh_tasks.expired_leases +
      data.notification_outbox.dead_letter +
      data.notification_outbox.expired_leases +
      data.overdue_monitored_domains
    : null;

  return (
    <>
      <header className="page-head compact-head">
        <div>
          <h1>运行状态</h1>
          <p>查看后台处理的积压与异常。</p>
        </div>
        <button className="secondary" onClick={load}>
          <RefreshCw size={16} />
          刷新状态
        </button>
      </header>
      <section className="admin-summary">
        <div>
          <span>待处理刷新</span>
          <b>{data?.refresh_tasks.queued ?? "—"}</b>
        </div>
        <div>
          <span>待发送通知</span>
          <b>{data?.notification_outbox.pending ?? "—"}</b>
        </div>
        <div>
          <span>需关注项</span>
          <b>{attention ?? "—"}</b>
        </div>
      </section>
      {error ? (
        <ErrorState message={error} />
      ) : !data ? (
        <Loading />
      ) : (
        <section className="panel operations-panel">
          <div className="operations-grid">
            <article className="operation-card">
              <h2>刷新任务</h2>
              <dl>
                <div>
                  <dt>待处理</dt>
                  <dd>{data.refresh_tasks.queued}</dd>
                </div>
                <div>
                  <dt>处理中</dt>
                  <dd>{data.refresh_tasks.running}</dd>
                </div>
                <div>
                  <dt>超时未完成</dt>
                  <dd>{data.refresh_tasks.expired_leases}</dd>
                </div>
              </dl>
            </article>
            <article className="operation-card">
              <h2>通知发送</h2>
              <dl>
                <div>
                  <dt>待发送</dt>
                  <dd>{data.notification_outbox.pending}</dd>
                </div>
                <div>
                  <dt>发送中</dt>
                  <dd>{data.notification_outbox.running}</dd>
                </div>
                <div>
                  <dt>多次重试仍失败</dt>
                  <dd>{data.notification_outbox.dead_letter}</dd>
                </div>
                <div>
                  <dt>超时未完成</dt>
                  <dd>{data.notification_outbox.expired_leases}</dd>
                </div>
              </dl>
            </article>
            <article className="operation-card">
              <h2>自动检查</h2>
              <dl>
                <div>
                  <dt>超过计划未检查</dt>
                  <dd>{data.overdue_monitored_domains}</dd>
                </div>
              </dl>
            </article>
          </div>
          <p className="operation-timestamp">更新时间：{date(data.generated_at)}。数据为加载时的快照。</p>
        </section>
      )}
    </>
  );
}

// 安全审计列表隐藏操作者与目标的 UUID 以及底层英文事件码，改为按操作者用户名筛选。
function AdminAuditEvents() {
  const [data, setData] = useState<Page<SecurityAuditEvent> | null>(null);
  const [eventType, setEventType] = useState("");
  const [actorUsername, setActorUsername] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);

  const load = useCallback(() => {
    const seq = ++seqRef.current;
    return api
      .securityAuditEvents({
        page,
        page_size: 20,
        event_type: eventType || undefined,
        actor_username: actorUsername.trim() || undefined,
        occurred_from: from ? localDateBoundary(from, false) : undefined,
        occurred_to: to ? localDateBoundary(to, true) : undefined,
      })
      .then((result) => {
        if (seq !== seqRef.current) return;
        setData(result);
        setError(null);
      })
      .catch((requestError) => {
        if (seq === seqRef.current) setError(errorText(requestError));
      });
  }, [page, eventType, actorUsername, from, to]);

  useEffect(() => {
    const id = setTimeout(load, 180);
    return () => clearTimeout(id);
  }, [load]);

  const change = (setter: (value: string) => void, value: string) => {
    setPage(1);
    setter(value);
  };
  const hasFilters = Boolean(eventType || actorUsername.trim() || from || to);
  const resetFilters = () => {
    setPage(1);
    setEventType("");
    setActorUsername("");
    setFrom("");
    setTo("");
  };

  return (
    <>
      <header className="page-head compact-head">
        <div>
          <h1>安全审计</h1>
          <p>查看账户登录、权限变更与管理员操作记录。</p>
        </div>
        <button className="secondary" onClick={load}>
          <RefreshCw size={16} />
          刷新列表
        </button>
      </header>
      <section className="panel data-panel">
        <div className="admin-check-filters">
          <label>
            事件类型
            <SelectMenu
              className="filter-select"
              aria-label="事件类型"
              value={eventType}
              onChange={(value) => change(setEventType, value)}
              options={[
                { value: "", label: "全部事件" },
                ...Object.entries(auditEventLabels).map(([value, label]) => ({ value, label })),
              ]}
            />
          </label>
          <label>
            操作者
            <input
              value={actorUsername}
              onChange={(event) => change(setActorUsername, event.target.value)}
              placeholder="输入用户名"
            />
          </label>
          <label>
            开始日期
            <input type="date" value={from} onChange={(event) => change(setFrom, event.target.value)} />
          </label>
          <label>
            结束日期
            <input type="date" value={to} onChange={(event) => change(setTo, event.target.value)} />
          </label>
          {hasFilters && (
            <div className="filter-actions-cell">
              <button type="button" className="filter-reset" onClick={resetFilters}>
                <RotateCcw size={14} />
                重置筛选
              </button>
            </div>
          )}
        </div>
        {error ? (
          <ErrorState message={error} />
        ) : !data ? (
          <Loading />
        ) : !data.items.length ? (
          <EmptyState icon={ShieldAlert} title="没有匹配的审计记录" description="请调整筛选条件后重试。" />
        ) : (
          <div className="table-wrap table-scroll-hint">
            <table className="admin-audit-table">
              <thead>
                <tr>
                  <th>事件</th>
                  <th>发生时间</th>
                  <th>操作者</th>
                  <th>目标</th>
                </tr>
              </thead>
              <tbody>
                {data.items.map((item) => {
                  const targetTypeLabel = item.target_type ? auditTargetLabels[item.target_type] ?? "资源" : null;
                  return (
                    <tr key={item.id}>
                      <td>
                        <b>{auditEventLabels[item.event_type] ?? "系统事件"}</b>
                      </td>
                      <td className="date-cell muted">{date(item.occurred_at)}</td>
                      <td>
                        <b>{item.actor_username || "系统"}</b>
                      </td>
                      <td>
                        <b>{item.target_name || targetTypeLabel || "—"}</b>
                        {item.target_name && targetTypeLabel && <small>{targetTypeLabel}</small>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > data.page_size && (
          <div className="pagination">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span>
              第 {page} 页，共 {Math.ceil(data.total / data.page_size)} 页
            </span>
            <button className="secondary" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>
              下一页
            </button>
          </div>
        )}
      </section>
    </>
  );
}

function AdminDomainDetail({
  initial,
  onClose,
  onChanged,
  onDeleted,
  onMessage,
}: {
  initial: AdminDomain;
  onClose: () => void;
  onChanged: (domain: AdminDomain) => void;
  onDeleted: () => void;
  onMessage: Notify;
}) {
  const [domain, setDomain] = useState(initial);
  const [notesDraft, setNotesDraft] = useState(initial.notes || "");
  const [checks, setChecks] = useState<Check[] | null>(null);
  const [task, setTask] = useState<Task | null>(null);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    try {
      const [detail, history] = await Promise.all([
        api.adminDomain(initial.id),
        api.adminChecks({ domain_id: initial.id, page_size: 20 }),
      ]);
      setDomain(detail);
      setNotesDraft(detail.notes || "");
      setChecks(history.items);
    } catch (error) {
      onMessage(errorText(error), "error");
    }
  }, [initial.id, onMessage]);

  useEffect(() => {
    load();
  }, [load]);

  // 排队或执行中每 2 秒轮询管理员任务接口，终态后自动刷新详情与检查历史。
  useEffect(() => {
    if (!task || (task.status !== "queued" && task.status !== "running")) return;
    const timer = setTimeout(async () => {
      try {
        setTask(await api.adminTask(task.id));
      } catch (error) {
        onMessage(errorText(error), "error");
        setTask(null);
      }
    }, 2000);
    return () => clearTimeout(timer);
  }, [task, onMessage]);

  useEffect(() => {
    if (!task || task.status === "queued" || task.status === "running") return;
    load();
    const timer = setTimeout(() => setTask(null), 5000);
    return () => clearTimeout(timer);
  }, [task, load]);

  async function save(values: Partial<Pick<AdminDomain, "monitor_enabled" | "renewal_mode" | "notes">>) {
    setSaving(true);
    try {
      const updated = await api.updateAdminDomain(domain.id, domain.version, values);
      setDomain(updated);
      setNotesDraft(updated.notes || "");
      onChanged(updated);
      onMessage("域名设置已保存", "success");
    } catch (error) {
      onMessage(
        error instanceof ApiError && error.status === 409 ? "域名已被其他操作更新，请重新加载。" : errorText(error),
        "error",
      );
    } finally {
      setSaving(false);
    }
  }

  async function reloadResults() {
    await load();
    setTask(null);
  }

  async function refresh() {
    try {
      const queued = await api.refreshAdminDomain(domain.id);
      setTask(queued);
      onMessage("刷新已开始", "success");
    } catch (error) {
      onMessage(errorText(error), "error");
    }
  }

  const notesDirty = notesDraft !== (domain.notes || "");
  useEscapeClose(onClose);

  return (
    <div className="drawer-backdrop" onClick={onClose}>
      <aside
        className="drawer wide-drawer"
        role="dialog"
        aria-modal="true"
        aria-label={`${domain.identity.unicode_name} 全局域名详情`}
        onClick={(event) => event.stopPropagation()}
      >
        <button className="drawer-close" onClick={onClose} aria-label="关闭">
          <X size={19} />
        </button>
        <span className="eyebrow">全局域名详情</span>
        <h2>{domain.identity.unicode_name}</h2>
        <dl className="domain-meta">
          <div>
            <dt>所有者</dt>
            <dd>{domain.owner.username}</dd>
          </div>
          <div>
            <dt>状态</dt>
            <dd>
              <AdminDomainStatus domain={domain} />
            </dd>
          </div>
          <div>
            <dt>ASCII 域名</dt>
            <dd>{domain.identity.ascii_name}</dd>
          </div>
          <div>
            <dt>域名后缀</dt>
            <dd>.{domain.identity.public_suffix}</dd>
          </div>
        </dl>

        {!domain.deleted_at && (
          <div className="refresh-row">
            <button
              className="primary"
              onClick={refresh}
              disabled={Boolean(task && ["queued", "running"].includes(task.status))}
            >
              <Zap size={15} />
              强制刷新
            </button>
          </div>
        )}

        {task && (
          <div className="task-inline">
            <span>刷新任务</span>
            <Status status={task.status} />
            {task.status === "failed" && task.error && (
              <small>{checkFailureText(task.error.code)}</small>
            )}
            <button className="text-button" onClick={reloadResults}>
              重新加载结果
            </button>
          </div>
        )}

        <section className="detail-grid">
          <label className="toggle-line">
            <span>
              <b>域名监控</b>
              <small>控制后续自动检查</small>
            </span>
            <Switch.Root
              className="switch"
              checked={domain.monitor_enabled}
              disabled={saving || Boolean(domain.deleted_at)}
              onCheckedChange={(monitor_enabled) => save({ monitor_enabled })}
            >
              <Switch.Thumb className="switch-thumb" />
            </Switch.Root>
          </label>
          <label className="field-label">
            续期方式
            <SelectMenu
              aria-label="续期方式"
              disabled={saving || Boolean(domain.deleted_at)}
              value={domain.renewal_mode || "unknown"}
              onChange={(value) => save({ renewal_mode: value as AdminDomain["renewal_mode"] })}
              options={[
                { value: "unknown", label: "未知" },
                { value: "automatic", label: "自动续期" },
                { value: "manual", label: "手动续期" },
              ]}
            />
          </label>
          <div className="field-label full">
            <label htmlFor={`admin-domain-notes-${domain.id}`}>备注</label>
            <textarea
              id={`admin-domain-notes-${domain.id}`}
              maxLength={5000}
              disabled={saving || Boolean(domain.deleted_at)}
              value={notesDraft}
              onChange={(event) => setNotesDraft(event.target.value)}
              placeholder="管理员备注"
            />
            {notesDirty && !domain.deleted_at && (
              <div className="notes-field-actions">
                <button
                  type="button"
                  className="secondary"
                  disabled={saving}
                  onClick={() => setNotesDraft(domain.notes || "")}
                >
                  取消
                </button>
                <button
                  type="button"
                  className="primary"
                  disabled={saving}
                  onClick={() => save({ notes: notesDraft })}
                >
                  {saving && <LoaderCircle className="spin" size={14} />}
                  保存备注
                </button>
              </div>
            )}
          </div>
        </section>

        <section className="history">
          <div className="section-title">
            <b>检查历史</b>
            <small>最近 20 条全局检查记录</small>
          </div>
          {checks === null ? (
            <Loading />
          ) : checks.length === 0 ? (
            <EmptyState icon={ClipboardCheck} text="暂无检查记录" />
          ) : (
            checks.map((check) => (
              <article className="history-row" key={check.id}>
                <span>
                  <Status status={check.outcome} />
                  <b>{date(check.checked_at)}</b>
                  <small>{check.protocol?.toUpperCase() || "—"}</small>
                </span>
                {check.outcome !== "success" && (
                  <div className="history-detail">
                    <em>{checkFailureText(check.outcome)}</em>
                  </div>
                )}
              </article>
            ))
          )}
        </section>

        {!domain.deleted_at && (
          <section className="danger-zone">
            <div>
              <b>移除域名</b>
              <small>从所有者 {domain.owner.username} 的有效域名中移除，历史记录仍会保留。</small>
            </div>
            <ConfirmActionButton
              className="ghost ghost-danger"
              title="移除这个域名？"
              description={`将从所有者 ${domain.owner.username} 的有效域名中移除 ${domain.identity.unicode_name}，历史记录仍会保留。`}
              confirmLabel="确认移除"
              onConfirm={async () => {
                await api.deleteAdminDomain(domain.id);
                onDeleted();
              }}
            >
              <Trash2 size={15} />
              移除域名
            </ConfirmActionButton>
          </section>
        )}
      </aside>
    </div>
  );
}

function AdminDomains({ onMessage }: { onMessage: Notify }) {
  const [data, setData] = useState<AdminDomainPage | null>(null);
  const [query, setQuery] = useState("");
  const [deleted, setDeleted] = useState<"exclude" | "include" | "only">("exclude");
  const [monitorEnabled, setMonitorEnabled] = useState<"" | "true" | "false">("");
  const [lastOutcome, setLastOutcome] = useState("");
  const [sort, setSort] = useState("name");
  const [page, setPage] = useState(1);
  const [selected, setSelected] = useState<AdminDomain | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seqRef = useRef(0);
  const hasFilters = Boolean(query || monitorEnabled || lastOutcome || deleted !== "exclude");

  const load = useCallback(() => {
    const seq = ++seqRef.current;
    return api
      .adminDomains({
        query: query || undefined,
        deleted,
        monitor_enabled: monitorEnabled || undefined,
        last_outcome: lastOutcome || undefined,
        sort,
        page,
        page_size: 20,
      })
      .then((result) => {
        if (seq !== seqRef.current) return;
        setData(result);
        setError(null);
      })
      .catch((requestError) => {
        if (seq === seqRef.current) setError(errorText(requestError));
      });
  }, [query, deleted, monitorEnabled, lastOutcome, sort, page]);

  useEffect(() => {
    const id = setTimeout(load, 180);
    return () => clearTimeout(id);
  }, [load]);

  if (error) return <ErrorState message={error} />;

  return (
    <>
      <header className="page-head compact-head">
        <div>
          <h1>全局域名</h1>
          <p>查看所有用户的域名资产、监控状态与归属关系。</p>
        </div>
      </header>
      <section className="admin-summary">
        <div>
          <span>域名总数</span>
          <b>{data?.summary.total ?? "—"}</b>
        </div>
        <div>
          <span>开启监控</span>
          <b>{data?.summary.monitored ?? "—"}</b>
        </div>
        <div>
          <span>已删除</span>
          <b>{data?.summary.deleted ?? "—"}</b>
        </div>
      </section>
      <section className="panel data-panel">
        <div className="list-toolbar admin-domain-toolbar">
          <label className="search">
            <Search size={18} />
            <input
              value={query}
              onChange={(event) => {
                setPage(1);
                setQuery(event.target.value);
              }}
              placeholder="搜索域名"
            />
          </label>
          <SelectMenu
            className="filter-select"
            aria-label="删除状态"
            value={deleted}
            onChange={(value) => {
              setPage(1);
              setDeleted(value as typeof deleted);
            }}
            options={[
              { value: "exclude", label: "有效域名" },
              { value: "include", label: "全部域名" },
              { value: "only", label: "已删除域名" },
            ]}
          />
          <SelectMenu
            className="filter-select"
            aria-label="监控状态"
            value={monitorEnabled}
            onChange={(value) => {
              setPage(1);
              setMonitorEnabled(value as typeof monitorEnabled);
            }}
            options={[
              { value: "", label: "全部监控" },
              { value: "true", label: "已开启监控" },
              { value: "false", label: "未开启监控" },
            ]}
          />
          <SelectMenu
            className="filter-select"
            aria-label="最近检查结果"
            value={lastOutcome}
            onChange={(value) => {
              setPage(1);
              setLastOutcome(value);
            }}
            options={[
              { value: "", label: "全部结果" },
              { value: "success", label: "正常完成" },
              { value: "not_found", label: "未找到记录" },
              { value: "temporary_failure", label: "暂时失败" },
              { value: "rate_limited", label: "触发限流" },
              { value: "unsupported", label: "暂不支持" },
            ]}
          />
          <SelectMenu
            className="filter-select"
            aria-label="排序"
            value={sort}
            onChange={(value) => {
              setPage(1);
              setSort(value);
            }}
            options={[
              { value: "name", label: "域名升序" },
              { value: "-created_at", label: "最新创建" },
              { value: "expires_at", label: "最早到期" },
              { value: "-last_check_at", label: "最近检查" },
            ]}
          />
          <span className="result-count">{hasFilters ? `找到 ${data?.total ?? 0} 个结果` : `共 ${data?.total ?? "—"} 个域名`}</span>
        </div>
        {!data ? (
          <Loading />
        ) : !data.items.length ? (
          <EmptyState
            icon={Layers}
            title={hasFilters ? "没有匹配的域名" : "当前没有域名记录"}
            description={hasFilters ? "请调整筛选条件后重试。" : "用户添加的域名会显示在这里。"}
          />
        ) : (
          <>
            <div className="table-wrap table-scroll-hint">
              <table className="admin-domains-table">
                <thead>
                  <tr>
                    <th>域名</th>
                    <th>所有者</th>
                    <th>监控</th>
                    <th>状态</th>
                    <th>创建时间</th>
                    <th className="align-right">操作</th>
                  </tr>
                </thead>
                <tbody>
                  {data.items.map((item) => (
                    <tr key={item.id}>
                      <td>
                        <strong className="domain-name">{item.identity.unicode_name}</strong>
                        <small>
                          {item.identity.ascii_name} · .{item.identity.tld}
                        </small>
                      </td>
                      <td>
                        <div className="owner-cell">
                          <span>{item.owner.username.slice(0, 1).toUpperCase()}</span>
                          {item.owner.username}
                        </div>
                      </td>
                      <td>
                        {item.monitor_enabled ? (
                          <span className="verified">
                            <CheckCircle2 size={16} />
                            已开启
                          </span>
                        ) : (
                          <span className="muted">未开启</span>
                        )}
                      </td>
                      <td>
                        <AdminDomainStatus domain={item} />
                      </td>
                      <td className="muted date-cell">{date(item.created_at)}</td>
                      <td className="align-right">
                        <button className="action-button" onClick={() => setSelected(item)}>
                          查看详情
                        </button>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="mobile-admin-list">
              {data.items.map((item) => (
                <article className="mobile-admin-card" key={item.id}>
                  <strong className="domain-name">{item.identity.unicode_name}</strong>
                  <small>{item.identity.ascii_name}</small>
                  <div className="owner-cell">
                    <span>{item.owner.username.slice(0, 1).toUpperCase()}</span>
                    {item.owner.username}
                  </div>
                  <div className="mobile-admin-meta">
                    {item.monitor_enabled ? (
                      <span className="verified">
                        <CheckCircle2 size={16} />
                        已开启
                      </span>
                    ) : (
                      <span className="muted">未开启</span>
                    )}
                    <AdminDomainStatus domain={item} />
                    <span className="muted">{date(item.created_at)}</span>
                  </div>
                  <button className="action-button" onClick={() => setSelected(item)}>
                    查看详情
                  </button>
                </article>
              ))}
            </div>
          </>
        )}
        {data && data.total > data.page_size && (
          <div className="pagination">
            <button className="secondary" disabled={page === 1} onClick={() => setPage(page - 1)}>
              上一页
            </button>
            <span>
              第 {page} 页，共 {Math.ceil(data.total / data.page_size)} 页
            </span>
            <button className="secondary" disabled={page * data.page_size >= data.total} onClick={() => setPage(page + 1)}>
              下一页
            </button>
          </div>
        )}
      </section>
      {selected && (
        <AdminDomainDetail
          initial={selected}
          onClose={() => setSelected(null)}
          onChanged={(updated) => {
            setSelected(updated);
            setData((prev) =>
              prev ? { ...prev, items: prev.items.map((item) => (item.id === updated.id ? updated : item)) } : prev,
            );
          }}
          onDeleted={() => {
            setSelected(null);
            load();
            onMessage("域名已移除", "success");
          }}
          onMessage={onMessage}
        />
      )}
    </>
  );
}

function Loading() {
  return (
    <div className="loading-state">
      <LoaderCircle className="spin" size={20} />
      加载中…
    </div>
  );
}

function EmptyState({
  icon: Icon = Inbox,
  title,
  description,
  text,
}: {
  icon?: LucideIcon;
  title?: string;
  description?: string;
  text?: string;
}) {
  const heading = title || text || "暂无数据";
  return (
    <div className="empty-state">
      <Icon size={28} aria-hidden="true" />
      <div>
        <b>{heading}</b>
        {description && <p>{description}</p>}
      </div>
    </div>
  );
}

function ErrorState({ message }: { message: string }) {
  return (
    <div className="empty-state error-state">
      <AlertCircle size={28} aria-hidden="true" />
      <div>
        <b>加载失败</b>
        <p>{message}</p>
      </div>
    </div>
  );
}
