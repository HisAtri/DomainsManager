import type { AdminCheckPage, AdminDomain, AdminDomainPage, AdminSession, AdminUser, AdminUserPage, AntiBotEscapeConfig, AuthResult, Check, CheckRawResponse, Domain, DomainStats, GlobalSetting, NotificationDelivery, NotificationRule, NotificationRuleInput, NotificationRuleUpdate, OperationalMetrics, Page, PublicSiteConfig, SecurityAuditEvent, Settings, Task, Tokens, User } from "./types";

import type { OAuthAccounts, OAuthAvailability, OAuthProvider } from "./types";

type ApiErrorDetail = { location?: string; message?: string; code?: string };
type ApiErrorBody = { code?: string; message?: string; details?: ApiErrorDetail[]; request_id?: string };

// 所有面向用户的错误文案均由前端按错误码白名单映射，绝不透传后端原始异常文本。
const errorMessages: Record<string, string> = {
  oauth_reauthentication_required: "请退出后重新登录，再进行此操作。",
  oauth_invalid_state: "授权已过期，请重新尝试。",
  oauth_provider_error: "第三方授权服务暂不可用，请稍后重试。",
  oauth_provider_not_found: "该第三方登录方式暂不可用。",
  oauth_provider_disabled: "该第三方登录方式已停用。",
  oauth_config_invalid: "该第三方登录方式配置异常，请联系管理员。",
  oauth_identity_changed: "第三方账号状态已变化，请重新授权。",
  oauth_identity_in_use: "该第三方账号已被其他用户绑定。",
  oauth_identity_not_found: "未找到对应的第三方账号绑定。",
  oauth_provider_already_linked: "已绑定该提供商的账号，请先解除原绑定。",
  oauth_last_login_method: "无法解除最后一个登录方式，请先设置密码或绑定其他账号。",
  oauth_inactive_identity: "该第三方账号当前不可用，请使用其他登录方式。",
  oauth_session_changed: "登录会话已变化，请重新登录后再操作。",
  account_banned: "账号已被禁用。",
  cannot_ban_self: "不能封禁当前登录的管理员账号。",
  cannot_demote_self: "不能降级当前登录的管理员账号。",
  cannot_revoke_current_session: "不能撤销当前正在使用的登录会话。",
  csrf_origin_mismatch: "检测到跨站请求来源，操作已被拒绝。",
  configuration_encryption_unavailable: "当前无法保存敏感配置，请联系管理员。",
  domain_already_managed: "该域名已在您的列表中。",
  domain_error: "域名操作未能完成，请稍后重试。",
  email_domain_not_allowed: "该邮箱域名不在允许范围内，请更换其他邮箱。",
  email_verification_configuration_error: "当前邮件验证服务暂不可用，请联系管理员。",
  email_verification_delivery_failed: "验证邮件发送失败，请稍后重试。",
  email_verification_not_pending: "当前没有待验证的邮箱地址。",
  email_verification_required: "请填写有效的邮箱地址后再继续。",
  email_verification_resend_cooldown: "发送过于频繁，请稍后再试。",
  idempotency_conflict: "该操作与先前请求冲突，请刷新后重试。",
  invalid_credentials: "用户名或密码不正确。",
  invalid_domain: "域名格式不正确。",
  invalid_email_verification_token: "验证链接无效或已过期，请重新发送验证邮件。",
  invalid_token: "登录已失效，请重新登录。",
  last_admin_required: "系统必须至少保留一名活跃管理员。",
  not_found: "未找到相关资源。",
  notification_rule_error: "通知规则操作未能完成，请检查配置后重试。",
  oauth_password_already_set: "当前账号已设置密码，请使用修改密码功能。",
  password_mismatch: "当前密码不正确。",
  password_reused: "新密码不能与当前密码相同。",
  precondition_required: "记录已更新，请刷新后重试。",
  rate_limited: "请求过于频繁，请稍后再试。",
  raw_response_unavailable: "该次检查未保存注册局原始报文，请刷新域名后再试。",
  refresh_token_replayed: "登录已失效，请重新登录。",
  registration_disabled: "当前不允许注册新账号。",
  subdomain_not_supported: "仅支持可注册域名，不支持子域名。",
  task_error: "任务操作未能完成，请稍后重试。",
  test_email_failed: "测试邮件发送失败，请检查邮件服务配置。",
  username_already_set: "用户名已设置，无法再次修改。",
  username_taken: "该用户名已被使用。",
  version_conflict: "记录已被更新，请刷新后重试。",
  anti_bot_verification_failed: "安全校验失败，请重试。",
};

const validationMessages: Record<string, string> = {
  "body.email": "邮箱格式不正确。",
  "body.name": "域名格式不正确。",
  "body.notes": "备注长度不能超过 5000 个字符。",
  "body.password": "密码长度需为 6 至 256 个字符。",
  "body.new_password": "新密码长度需为 6 至 256 个字符。",
  "body.reason": "封禁原因至少需 3 个字符。",
  "body.username": "用户名格式不正确。",
  "body.webhook_url": "Webhook 地址格式不正确。",
};

const validationMessageTexts: Record<string, string> = {
  "days_before is required for expiration rules": "到期提醒规则必须填写提前天数。",
  "days_before is only valid for expiration rules": "仅到期提醒规则可设置提前天数。",
  "duplicate setting keys": "设置项不能重复。",
  "email is required": "请输入邮箱地址。",
  "no fields supplied": "请至少修改一项内容。",
  "no settings supplied": "请至少修改一项设置。",
  "setting value conflicts with the active runtime policy": "设置组合不符合当前运行规则。",
  "setting value is invalid": "设置值无效。",
  "settings conflict with the active runtime policy": "设置组合不符合当前运行规则。",
  "webhook_name is required for webhook rules": "请输入 Webhook 名称。",
  "webhook_name is only valid for webhook rules": "仅 Webhook 通道可设置 Webhook 名称。",
  "webhook_url is required for webhook rules": "请输入 Webhook 地址。",
  "webhook_url is only valid for webhook rules": "仅 Webhook 通道可设置 Webhook 地址。",
};

function messageForError(status: number, code?: string, message?: string, details: ApiErrorDetail[] = []) {
  if (code && errorMessages[code]) return errorMessages[code];
  if (code === "validation_error") {
    const detailMessage = details.map((detail) => detail.location && validationMessages[detail.location]).find(Boolean);
    return detailMessage || (message && validationMessageTexts[message]) || "输入内容不符合要求。";
  }
  if (status === 401) return "登录已失效，请重新登录。";
  if (status === 403) return "您没有执行此操作的权限。";
  if (status === 404) return "未找到相关资源。";
  if (status === 409) return "操作与当前状态冲突，请刷新后重试。";
  if (status === 422) return "提交的数据不符合要求，请检查后重试。";
  if (status === 429) return "请求过于频繁，请稍后再试。";
  if (status >= 500) return "服务暂时不可用，请稍后再试。";
  // 禁止回退到后端原始 message，避免未映射的英文或内部异常文本泄漏到界面。
  return "操作未完成，请稍后重试。";
}

export class ApiError extends Error {
  constructor(public status: number, message: string, public code?: string, public details: ApiErrorDetail[] = [], public requestId?: string) { super(message); }
}

class ApiClient {
  private tokens: Tokens | null = null;
  private refreshInFlight: Promise<Tokens> | null = null;
  private onUnauthorized: (() => void) | null = null;
  setTokens(tokens: Tokens | null) { this.tokens = tokens; }
  setOnUnauthorized(handler: (() => void) | null) { this.onUnauthorized = handler; }
  async restoreTokens() { try { const tokens = await this.refresh(); this.setTokens(tokens); return tokens; } catch { this.setTokens(null); return null; } }
  private async request<T>(path: string, init: RequestInit = {}, retry = true): Promise<{ data: T; etag: string | null }> {
    const headers = new Headers(init.headers); headers.set("Accept", "application/json");
    if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    if (this.tokens) headers.set("Authorization", `Bearer ${this.tokens.access_token}`);
    let response = await fetch(`/api/v1${path}`, { ...init, headers });
    if (response.status === 401 && retry && path !== "/auth/token/refresh") {
      try { const refreshed = await this.refresh(); this.setTokens(refreshed); return this.request(path, init, false); } catch {
        // 刷新令牌失效或会话被吊销时通知顶层应用退回登录页，避免用户停留在已失效的控制台。
        this.setTokens(null);
        this.onUnauthorized?.();
      }
    }
    if (!response.ok) {
      const body = await response.json().catch(() => ({})) as ApiErrorBody;
      const details = Array.isArray(body.details) ? body.details : [];
      throw new ApiError(response.status, messageForError(response.status, body.code, body.message, details), body.code, details, body.request_id);
    }
    return { data: response.status === 204 ? undefined as T : await response.json() as T, etag: response.headers.get("ETag") };
  }
  private async refresh() {
    if (this.refreshInFlight) return this.refreshInFlight;
    this.refreshInFlight = this.withRefreshLock(async () => {
      const result = await this.request<Tokens>("/auth/token/refresh", { method: "POST" }, false);
      return result.data;
    });
    try { return await this.refreshInFlight; } finally { this.refreshInFlight = null; }
  }
  private async withRefreshLock<T>(action: () => Promise<T>): Promise<T> {
    if (!navigator.locks) return action();
    return navigator.locks.request("domainsmanager.refresh-token", { mode: "exclusive" }, action);
  }
  captcha(operation: "login" | "register", powPayload?: string) { return this.request<{ image: string; token: string }>(`/anti-bot/captcha?operation=${operation}`, { headers: powPayload ? { "X-PoW-Payload": powPayload } : undefined }, false).then((r) => r.data); }
  powChallenge(operation: "captcha" | "register" | "login" | "create_domain" | "refresh_domain") { return this.request<Record<string, unknown>>(`/anti-bot/pow?operation=${operation}`, {}, false).then((r) => r.data); }
  login(username: string, password: string, captcha?: { token: string; answer: string }, turnstileToken?: string, powPayload?: string, escapeToken?: string) { const body = new URLSearchParams({ username, password, ...(captcha ? { captcha_token: captcha.token, captcha_answer: captcha.answer } : {}), ...(turnstileToken ? { turnstile_token: turnstileToken } : {}), ...(escapeToken ? { escape_token: escapeToken } : {}) }); return this.request<AuthResult>("/auth/login", { method: "POST", headers: { "Content-Type": "application/x-www-form-urlencoded", ...(powPayload ? { "X-PoW-Payload": powPayload } : {}) }, body }, false).then((r) => r.data); }
  register(username: string, password: string, email?: string, captcha?: { token: string; answer: string }, turnstileToken?: string, powPayload?: string) { return this.request<AuthResult>("/auth/register", { method: "POST", headers: powPayload ? { "X-PoW-Payload": powPayload } : undefined, body: JSON.stringify({ username, password, email: email || null, ...(captcha ? { captcha_token: captcha.token, captcha_answer: captcha.answer } : {}), ...(turnstileToken ? { turnstile_token: turnstileToken } : {}) }) }, false).then((r) => r.data); }
  async logout() { await this.request<void>("/auth/logout", { method: "POST" }, false).catch(() => undefined); this.setTokens(null); }
  me() { return this.request<User>("/auth/me").then((r) => r.data); }
  setInitialUsername(username: string) { return this.request<User>("/auth/me/username", { method: "POST", body: JSON.stringify({ username }) }).then((r) => r.data); }
  oauthAvailability() { return this.request<OAuthAvailability>("/auth/oauth2/availability", {}, false).then((r) => r.data); }
  oauthLogin(provider: OAuthProvider["key"]) { location.assign(provider === "github" ? "/api/v1/auth/oauth2/github/authorize" : "/api/v1/auth/oauth2/linuxdo/authorize"); }
  oauthLink(provider: OAuthProvider["key"]) { const path = provider === "github" ? "/auth/oauth2/github/authorize" : "/auth/oauth2/linuxdo/authorize"; return this.request<{ authorization_url: string }>(path, { method: "POST" }).then((r) => r.data); }
  oauthAccounts() { return this.request<OAuthAccounts>("/auth/oauth2/accounts").then((r) => r.data); }
  oauthUnlink(provider: OAuthProvider["key"]) { const path = provider === "github" ? "/auth/oauth2/github" : "/auth/oauth2/linuxdo"; return this.request<void>(path, { method: "DELETE" }); }
  async setPassword(new_password: string) { const result = await this.request<Tokens>("/auth/me/password/set", { method: "POST", body: JSON.stringify({ new_password }) }); this.setTokens(result.data); return result.data; }
  updateMe(email: string) { return this.request<User>("/auth/me", { method: "PATCH", body: JSON.stringify({ email: email || null }) }).then((r) => r.data); }
  async changePassword(current_password: string, new_password: string) { const result = await this.request<Tokens>("/auth/me/password", { method: "POST", body: JSON.stringify({ current_password, new_password }) }); this.setTokens(result.data); return result.data; }
  settings() { return this.request<Settings>("/auth/me/settings").then((r) => r.data); }
  updateSettings(values: Partial<Settings>) { return this.request<Settings>("/auth/me/settings", { method: "PATCH", body: JSON.stringify(values) }).then((r) => r.data); }
  domains(params: Record<string, string | number | boolean | undefined> = {}) { return this.request<Page<Domain>>(`/domains?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}`).then((r) => r.data); }
  domainStats() { return this.request<DomainStats>("/domains/stats").then((r) => r.data); }
  domain(id: string) { return this.request<Domain>(`/domains/${id}`); }
  createDomain(name: string, monitor_enabled: boolean, pow_payload?: string, turnstile_token?: string) { return this.request<{ domain: Domain }>("/domains", { method: "POST", headers: pow_payload ? { "X-PoW-Payload": pow_payload } : undefined, body: JSON.stringify({ name, monitor_enabled, ...(turnstile_token ? { turnstile_token } : {}) }) }).then((r) => r.data.domain); }
  updateDomain(id: string, version: number, values: Partial<Pick<Domain, "monitor_enabled" | "renewal_mode" | "notes">>) { return this.request<Domain>(`/domains/${id}`, { method: "PATCH", headers: { "If-Match": `"${version}"` }, body: JSON.stringify(values) }); }
  deleteDomain(id: string) { return this.request<void>(`/domains/${id}`, { method: "DELETE" }); }
  refreshDomain(id: string, force_refresh = false, pow_payload?: string, turnstile_token?: string) { return this.request<Task>(`/domains/${id}/refresh`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID(), ...(pow_payload ? { "X-PoW-Payload": pow_payload } : {}) }, body: JSON.stringify({ force_refresh, ...(turnstile_token ? { turnstile_token } : {}) }) }).then((r) => r.data); }
  checks(id: string, params: Record<string, string | number | undefined> = {}) { return this.request<Page<Check>>(`/domains/${id}/checks?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}`).then((r) => r.data); }
  checkRawResponse(domainId: string, checkId: string) { return this.request<CheckRawResponse>(`/domains/${domainId}/checks/${checkId}/raw-response`).then((r) => r.data); }
  tasks(params: Record<string, string | number | undefined> = {}) { return this.request<Page<Task>>(`/tasks?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}`).then((r) => r.data); }
  task(id: string) { return this.request<Task>(`/tasks/${id}`).then((r) => r.data); }
  notificationRules() { return this.request<NotificationRule[]>("/notification-rules").then((r) => r.data); }
  notificationRule(id: string) { return this.request<NotificationRule>(`/notification-rules/${id}`).then((r) => r.data); }
  createNotificationRule(values: NotificationRuleInput) { return this.request<NotificationRule>("/notification-rules", { method: "POST", body: JSON.stringify(values) }).then((r) => r.data); }
  updateNotificationRule(id: string, values: NotificationRuleUpdate) { return this.request<NotificationRule>(`/notification-rules/${id}`, { method: "PATCH", body: JSON.stringify(values) }).then((r) => r.data); }
  deleteNotificationRule(id: string) { return this.request<void>(`/notification-rules/${id}`, { method: "DELETE" }); }
  notificationDeliveries(limit = 50) { return this.request<NotificationDelivery[]>(`/notification-rules/deliveries?limit=${limit}`).then((r) => r.data); }
  adminUsers(params: Record<string, string | number | undefined> = {}) { return this.request<AdminUserPage>(`/admin/users?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}`).then((r) => r.data); }
  adminUser(id: string) { return this.request<AdminUser>(`/admin/users/${id}`).then((r) => r.data); }
  createAdminUser(payload: { username: string; password: string; email?: string | null; role: "user" | "admin" }) { return this.request<AdminUser>("/admin/users", { method: "POST", body: JSON.stringify(payload) }).then((r) => r.data); }
  updateAdminUser(id: string, payload: { email?: string | null; role?: "user" | "admin" }) { return this.request<AdminUser>(`/admin/users/${id}`, { method: "PATCH", body: JSON.stringify(payload) }).then((r) => r.data); }
  resetAdminUserPassword(id: string, new_password: string) { return this.request<AdminUser>(`/admin/users/${id}/reset-password`, { method: "POST", body: JSON.stringify({ new_password }) }).then((r) => r.data); }
  banUser(id: string, reason: string) { return this.request<AdminUser>(`/admin/users/${id}/ban`, { method: "POST", body: JSON.stringify({ reason }) }).then((r) => r.data); }
  unbanUser(id: string) { return this.request<AdminUser>(`/admin/users/${id}/unban`, { method: "POST" }).then((r) => r.data); }
  adminSessions(id: string, page = 1, page_size = 20) { return this.request<Page<AdminSession>>(`/admin/users/${id}/sessions?page=${page}&page_size=${page_size}`).then((r) => r.data); }
  revokeAdminSession(userId: string, sessionId: string) { return this.request<AdminSession>(`/admin/users/${userId}/sessions/${sessionId}/revoke`, { method: "POST" }).then((r) => r.data); }
  adminDomains(params: Record<string, string | number | undefined> = {}) { return this.request<AdminDomainPage>(`/admin/domains?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([k, v]) => [k, String(v)])).toString()}`).then((r) => r.data); }
  adminDomain(id: string) { return this.request<AdminDomain>(`/admin/domains/${id}`).then((r) => r.data); }
  updateAdminDomain(id: string, version: number, values: Partial<Pick<AdminDomain, "monitor_enabled" | "renewal_mode" | "notes">>) { return this.request<AdminDomain>(`/admin/domains/${id}`, { method: "PATCH", headers: { "If-Match": `"${version}"` }, body: JSON.stringify(values) }).then((r) => r.data); }
  deleteAdminDomain(id: string) { return this.request<void>(`/admin/domains/${id}`, { method: "DELETE", headers: { "X-Confirm-Action": "soft-delete" } }); }
  refreshAdminDomain(id: string) { return this.request<Task>(`/admin/domains/${id}/refresh`, { method: "POST", headers: { "Idempotency-Key": crypto.randomUUID() } }).then((r) => r.data); }
  adminTask(id: string) { return this.request<Task>(`/admin/tasks/${id}`).then((r) => r.data); }
  adminChecks(params: Record<string, string | number | undefined> = {}) { return this.request<AdminCheckPage>(`/admin/domain-checks?${new URLSearchParams(Object.entries(params).filter(([, v]) => v !== undefined).map(([key, value]) => [key, String(value)])).toString()}`).then((r) => r.data); }
  operationalMetrics() { return this.request<OperationalMetrics>("/admin/operations/metrics").then((r) => r.data); }
  securityAuditEvents(params: Record<string, string | number | undefined> = {}) { return this.request<Page<SecurityAuditEvent>>(`/admin/security-audit-events?${new URLSearchParams(Object.entries(params).filter(([, value]) => value !== undefined).map(([key, value]) => [key, String(value)])).toString()}`).then((r) => r.data); }
  globalSettings() { return this.request<GlobalSetting[]>("/admin/settings").then((r) => r.data); }
  antiBotEscape() { return this.request<AntiBotEscapeConfig>("/admin/settings/anti-bot-escape").then((r) => r.data); }
  updateAntiBotEscape(target_user_id: string, regenerate = false) { return this.request<AntiBotEscapeConfig>("/admin/settings/anti-bot-escape", { method: "PUT", body: JSON.stringify({ target_user_id, regenerate }) }).then((r) => r.data); }
  deleteAntiBotEscape() { return this.request<void>("/admin/settings/anti-bot-escape", { method: "DELETE" }); }
  updateGlobalSetting(key: string, value: unknown, version: number) { return this.request<GlobalSetting>(`/admin/settings/${key}`, { method: "PUT", headers: { "If-Match": String(version) }, body: JSON.stringify({ value }) }).then((r) => r.data); }
  updateGlobalSettings(settings: { key: string; value: unknown; version: number }[]) { return this.request<GlobalSetting[]>("/admin/settings", { method: "PUT", body: JSON.stringify({ settings }) }).then((r) => r.data); }
  sendTestEmail(email: string) { return this.request<{ status: string }>("/admin/settings/test-email", { method: "POST", body: JSON.stringify({ email }) }).then((r) => r.data); }
  confirmEmailVerification(token: string) { return this.request<{ status: string; email: string | null }>("/auth/email-verifications/confirm", { method: "POST", body: JSON.stringify({ token }) }).then((r) => r.data); }
  resendEmailVerification() { return this.request<{ status: string; pending_email: string | null }>("/auth/me/email-verifications/resend", { method: "POST" }).then((r) => r.data); }
  siteConfig() { return this.request<PublicSiteConfig>("/site/config", { method: "GET" }, false).then((r) => r.data); }
}
export const api = new ApiClient();
