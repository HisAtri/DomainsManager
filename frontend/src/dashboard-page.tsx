import { AlertTriangle, ChevronRight, Clock, Globe, Plus, Radar, type LucideIcon } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { warningThreshold, errorText } from "./app-format";
import { Route, RouteParams } from "./app-routing";
import { Notify, Loading, ErrorState } from "./app-ui";
import { DomainDetail } from "./domain-detail";
import { AddDomain, DomainTable } from "./domains-page";
import type { Domain, DomainStats, Page, Settings, User } from "./types";

// 仪表盘首屏遵循“核心 KPI 指标 -> 最近域名资产”的倒金字塔层级，移除与左侧栏重复的快捷导航卡片。
export function Dashboard({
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

