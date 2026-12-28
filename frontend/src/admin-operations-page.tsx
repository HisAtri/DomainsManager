import { RefreshCw, RotateCcw, ShieldAlert } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { date, errorText, localDateBoundary } from "./app-format";
import { Loading, EmptyState, ErrorState } from "./app-ui";
import { SelectMenu } from "./select-menu";
import type { OperationalMetrics, Page, SecurityAuditEvent } from "./types";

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

export function AdminOperations() {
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
export function AdminAuditEvents() {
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

