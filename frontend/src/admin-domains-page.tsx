import * as Switch from "@radix-ui/react-switch";
import { CheckCircle2, ClipboardCheck, Layers, LoaderCircle, Search, Trash2, X, Zap } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { date, checkFailureText, errorText } from "./app-format";
import { Notify, useEscapeClose, Status, ConfirmActionButton, Loading, EmptyState, ErrorState } from "./app-ui";
import { SelectMenu } from "./select-menu";
import type { AdminDomain, AdminDomainPage, Check, Task } from "./types";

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


export function AdminDomainDetail({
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

export function AdminDomains({ onMessage }: { onMessage: Notify }) {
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

