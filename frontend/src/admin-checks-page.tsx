import { ClipboardCheck, RefreshCw, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { date, checkFailureText, errorText, checkDomainName, localDateBoundary } from "./app-format";
import { Notify, Loading, EmptyState, ErrorState } from "./app-ui";
import { AdminDomainDetail } from "./admin-domains-page";
import { SelectMenu } from "./select-menu";
import type { AdminCheckPage, AdminDomain } from "./types";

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

// 检查记录采用域名与用户名语义化检索，彻底隐藏内部 UUID 与底层异常文本。
export function AdminChecks({ onMessage }: { onMessage: Notify }) {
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

