import { Check as CheckIcon, ChevronDown, ChevronLeft, ChevronRight, LoaderCircle, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { errorText } from "./app-format";
import type { Domain } from "./types";

const PAGE_SIZE = 20;

// 面向大规模域名列表的按需搜索与分页选择器，替代页面初始化时全量拉取域名列表。
export function DomainPicker({
  value,
  selectedName,
  onChange,
  disabled,
  ariaLabel = "选择域名",
}: {
  value: string;
  selectedName: string;
  onChange: (domainId: string, domainName: string) => void;
  disabled?: boolean;
  ariaLabel?: string;
}) {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [debouncedQuery, setDebouncedQuery] = useState("");
  const [page, setPage] = useState(1);
  const [items, setItems] = useState<Domain[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const searchInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(query.trim());
      setPage(1);
    }, 250);
    return () => window.clearTimeout(timer);
  }, [query]);

  useEffect(() => {
    if (!open) return;
    searchInputRef.current?.focus();
    const handlePointerDown = (event: MouseEvent) => {
      if (!containerRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    };
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        event.stopPropagation();
        setOpen(false);
      }
    };
    document.addEventListener("mousedown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    setLoading(true);
    setError(null);
    api
      .domains({
        page,
        page_size: PAGE_SIZE,
        sort: "name",
        ...(debouncedQuery ? { query: debouncedQuery } : {}),
      })
      .then((result) => {
        if (cancelled) return;
        setItems(result.items);
        setTotal(result.total);
      })
      .catch((requestError) => {
        if (cancelled) return;
        setError(errorText(requestError));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, page, debouncedQuery]);

  const totalPages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  const triggerLabel = selectedName || (value ? "已选择域名" : "请选择域名");

  return (
    <div className="domain-picker" ref={containerRef}>
      <button
        type="button"
        className="field-select"
        aria-label={ariaLabel}
        aria-expanded={open}
        data-state={open ? "open" : "closed"}
        disabled={disabled}
        onClick={() => setOpen((current) => !current)}
      >
        <span>{triggerLabel}</span>
        <ChevronDown size={15} aria-hidden />
      </button>
      {open && (
        <div className="domain-picker-panel" role="listbox" aria-label={ariaLabel}>
          <div className="domain-picker-search">
            <Search size={14} aria-hidden />
            <input
              ref={searchInputRef}
              type="search"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索域名…"
              aria-label="搜索域名"
            />
          </div>
          <div className="domain-picker-list">
            {loading ? (
              <div className="domain-picker-state">
                <LoaderCircle size={14} className="spin" aria-hidden />
                <span>正在加载域名…</span>
              </div>
            ) : error ? (
              <div className="domain-picker-state domain-picker-error">{error}</div>
            ) : !items.length ? (
              <div className="domain-picker-state">{debouncedQuery ? "未找到匹配的域名" : "暂无可选域名"}</div>
            ) : (
              items.map((domain) => {
                const selected = domain.id === value;
                return (
                  <button
                    key={domain.id}
                    type="button"
                    role="option"
                    aria-selected={selected}
                    className="select-menu-item domain-picker-option"
                    data-current={selected ? "true" : undefined}
                    onClick={() => {
                      onChange(domain.id, domain.identity.unicode_name);
                      setOpen(false);
                    }}
                  >
                    <span>{domain.identity.unicode_name}</span>
                    {selected ? <CheckIcon size={14} aria-hidden /> : null}
                  </button>
                );
              })
            )}
          </div>
          {total > 0 && (
            <div className="domain-picker-footer">
              <span>
                第 {page} / {totalPages} 页 · 共 {total} 个
              </span>
              <div className="domain-picker-pager">
                <button
                  type="button"
                  className="domain-picker-page-btn"
                  aria-label="上一页"
                  disabled={loading || page <= 1}
                  onClick={() => setPage((current) => Math.max(1, current - 1))}
                >
                  <ChevronLeft size={14} aria-hidden />
                </button>
                <button
                  type="button"
                  className="domain-picker-page-btn"
                  aria-label="下一页"
                  disabled={loading || page >= totalPages}
                  onClick={() => setPage((current) => Math.min(totalPages, current + 1))}
                >
                  <ChevronRight size={14} aria-hidden />
                </button>
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
