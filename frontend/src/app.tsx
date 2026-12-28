import * as Dialog from "@radix-ui/react-dialog";
import {
  Activity,
  AlertCircle,
  Bell,
  ClipboardCheck,
  Globe,
  Layers,
  LayoutDashboard,
  ListTodo,
  LoaderCircle,
  LogOut,
  Menu,
  Moon,
  Radar,
  Settings as SettingsIcon,
  ShieldAlert,
  Sun,
  UserCog,
  Users,
  X,
  type LucideIcon,
} from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { AdminChecks } from "./admin-checks-page";
import { AdminDomains } from "./admin-domains-page";
import { AdminAuditEvents, AdminOperations } from "./admin-operations-page";
import { AdminSettingsV2 } from "./admin-site-settings";
import { AdminUsers } from "./admin-users-page";
import { api } from "./api";
import { activeTimeZone, setActiveTimeZone } from "./app-format";
import {
  ADMIN_ROUTES,
  escapeTokenFromPath,
  hashPath,
  routeFromHash,
  useRoute,
  VALID_ROUTES,
  writeHash,
  type Route,
  type RouteParams,
} from "./app-routing";
import { Brand, ConfirmActionButton, Flash, type FlashState, type Notify } from "./app-ui";
import { AuthScreen, EmailVerificationPage, EscapeLoginPage } from "./auth-pages";
import { Dashboard } from "./dashboard-page";
import { Domains } from "./domains-page";
import { NotificationsPage } from "./notifications-page";
import { OAuthCallbackNotice } from "./oauth-components";
import { SettingsPage } from "./settings-page";
import { SiteFooter, useSiteConfig } from "./site-config";
import { Tasks } from "./tasks-page";
import type { User } from "./types";
import { UsernameOnboarding } from "./username-onboarding";

type Theme = "light" | "dark";

const initialTheme = (): Theme => (localStorage.getItem("domainsmanager-theme") === "dark" ? "dark" : "light");
const initialThemeValue = initialTheme();
document.documentElement.dataset.theme = initialThemeValue;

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

