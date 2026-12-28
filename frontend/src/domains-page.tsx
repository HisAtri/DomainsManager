import * as Dialog from "@radix-ui/react-dialog";
import * as Switch from "@radix-ui/react-switch";
import { Globe, LoaderCircle, Lock, Plus, Radar, RotateCcw, Search, X } from "lucide-react";
import { FormEvent, type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { date, calendarDate, daysUntil, warningThreshold, expiryClass, lifecycleDate, errorText } from "./app-format";
import { hashQuery, writeHash } from "./app-routing";
import { Notify, Loading, EmptyState } from "./app-ui";
import { DomainDetail } from "./domain-detail";
import { PowStatus, usePowChallenge } from "./pow-challenge";
import { SelectMenu } from "./select-menu";
import { useSiteConfig } from "./site-config";
import { TurnstileChallenge } from "./turnstile";
import type { Domain, Page } from "./types";

function domainListFilters() {
  const query = hashQuery();
  return { monitor: query.get("monitor") || "", lifecycle: query.get("lifecycle") || "" };
}

export function Domains({ onMessage }: { onMessage: Notify }) {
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

export function DomainTable({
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

export function AddDomain({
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

