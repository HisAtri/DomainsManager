import { ListTodo, RefreshCw, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "./api";
import { date, checkFailureText, errorText } from "./app-format";
import { Status, Loading, EmptyState, ErrorState } from "./app-ui";
import { SelectMenu } from "./select-menu";
import type { Page, Task } from "./types";

// 刷新任务列表移除内部 UUID 编号列，并将任务失败原因统一通过 checkFailureText 映射，避免后端异常原文透出。
export function Tasks() {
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

