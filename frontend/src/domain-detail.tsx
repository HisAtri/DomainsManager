import * as Switch from "@radix-ui/react-switch";
import { ClipboardCheck, LoaderCircle, RefreshCw, Trash2, X, Zap } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError } from "./api";
import { date, calendarDate, daysUntil, expiryClass, expirationLabel, changedFieldText, checkFailureText, lifecycleDate, errorText } from "./app-format";
import { Notify, useEscapeClose, Status, ConfirmActionButton, EmptyState } from "./app-ui";
import { solvePow } from "./pow-challenge";
import { SelectMenu } from "./select-menu";
import { useSiteConfig } from "./site-config";
import { TurnstileChallenge } from "./turnstile";
import type { Check, Domain, Task } from "./types";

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

export function DomainDetail({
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

