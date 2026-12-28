import * as Dialog from "@radix-ui/react-dialog";
import { KeyRound, LoaderCircle, Plus, Search, UserCog, Users, UserX, X } from "lucide-react";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { date, errorText } from "./app-format";
import { Notify, useEscapeClose, UserStatus, ConfirmActionButton, Loading, EmptyState } from "./app-ui";
import { SelectMenu } from "./select-menu";
import type { AdminSession, AdminUser, AdminUserPage, Page } from "./types";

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

export function AdminUsers({ onMessage }: { onMessage: Notify }) {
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
