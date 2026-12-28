import * as Dialog from "@radix-ui/react-dialog";
import { AlertCircle, CheckCircle2, Eye, EyeOff, Inbox, Info, LoaderCircle, X, type LucideIcon } from "lucide-react";
import { type ReactNode, useEffect, useState } from "react";
import { errorText } from "./app-format";
import { assetSource, useSiteConfig } from "./site-config";
import type { AdminUser, Check, Task } from "./types";

export type FlashTone = "success" | "error" | "info";
export type FlashState = { message: string; tone: FlashTone };
export type Notify = (message: string, tone: FlashTone) => void;

export function useEscapeClose(onClose: () => void) {
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      // 抽屉内嵌确认弹窗打开时，优先交给弹窗处理 Escape，避免一次按键同时关闭两层。
      if (document.querySelector('[role="dialog"][data-state="open"]')) return;
      onClose();
    };
    addEventListener("keydown", onKeyDown);
    return () => removeEventListener("keydown", onKeyDown);
  }, [onClose]);
}

// 显式区分成功、错误与普通提示，避免靠文案正则猜测导致“密码已设置/会话已撤销”等误判为报错。
// 显式区分成功、错误与普通提示，避免靠文案正则猜测导致“密码已设置/会话已撤销”等误判为报错。
export function Flash({ flash }: { flash: FlashState | null }) {
  if (!flash) return null;
  const Icon = flash.tone === "success" ? CheckCircle2 : flash.tone === "info" ? Info : AlertCircle;
  return (
    <div className={`flash flash-${flash.tone}`} role={flash.tone === "error" ? "alert" : "status"}>
      <Icon size={17} aria-hidden="true" />
      <span>{flash.message}</span>
    </div>
  );
}

export function Status({ status }: { status: Task["status"] | Check["outcome"] }) {
  const failed = status === "failed" || (status !== "success" && status !== "succeeded" && status !== "queued" && status !== "running" && status !== "info" && status !== "warning");
  const pending = status === "queued" || status === "running";
  const warning = status === "warning";
  const label: Record<string, string> = {
    queued: "排队中",
    running: "执行中",
    success: "已完成",
    info: "提示",
    warning: "警告",
    failed: "失败",
    succeeded: "已完成",
    invalid_domain: "域名无效",
    not_found: "未找到",
    unsupported: "暂不支持",
    rate_limited: "请求受限",
    temporary_failure: "临时失败",
    unexpected_response: "响应异常",
    cancelled: "已取消",
  };
  return (
    <span className={`status ${failed ? "status-failed" : pending ? "status-pending" : warning ? "status-attention" : "status-healthy"}`}>
      <i />
      {label[status] ?? "未知状态"}
    </span>
  );
}

export function UserStatus({ status }: { status: AdminUser["status"] }) {
  return (
    <span className={`status ${status === "banned" ? "status-failed" : "status-healthy"}`}>
      <i />
      {status === "banned" ? "已封禁" : "正常"}
    </span>
  );
}

export function Brand() {
  const config = useSiteConfig();
  return (
    <div className="brand">
      <span className="brand-mark">
        <img src={assetSource(config.site_logo)} alt="" />
      </span>
      <span className="brand-name">{config.site_name}</span>
    </div>
  );
}

export function ConfirmActionButton({
  children,
  className,
  title,
  description,
  confirmLabel,
  onConfirm,
}: {
  children: ReactNode;
  className: string;
  title: string;
  description: string;
  confirmLabel: string;
  onConfirm: () => Promise<void> | void;
}) {
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const changeOpen = (value: boolean) => {
    if (busy) return;
    setOpen(value);
    if (!value) setError(null);
  };
  const confirm = async () => {
    setBusy(true);
    setError(null);
    try {
      await onConfirm();
      setOpen(false);
    } catch (requestError) {
      setError(errorText(requestError));
    } finally {
      setBusy(false);
    }
  };
  return (
    <Dialog.Root open={open} onOpenChange={changeOpen}>
      <Dialog.Trigger asChild>
        <button type="button" className={className}>
          {children}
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
              <AlertCircle size={20} />
            </span>
            <div>
              <Dialog.Title>{title}</Dialog.Title>
              <Dialog.Description>{description}</Dialog.Description>
            </div>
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
            <button type="button" className="primary danger-primary" disabled={busy} onClick={confirm}>
              {busy && <LoaderCircle className="spin" size={16} />}
              {confirmLabel}
            </button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

export function PasswordField({
  name,
  placeholder,
  autoComplete,
  minLength,
}: {
  name: string;
  placeholder: string;
  autoComplete: string;
  minLength?: number;
}) {
  const [visible, setVisible] = useState(false);
  return (
    <div className="password-field">
      <input
        name={name}
        type={visible ? "text" : "password"}
        required
        minLength={minLength}
        placeholder={placeholder}
        autoComplete={autoComplete}
      />
      <button
        type="button"
        className="password-toggle"
        onClick={() => setVisible((value) => !value)}
        aria-label={visible ? "隐藏密码" : "显示密码"}
      >
        {visible ? <EyeOff size={16} /> : <Eye size={16} />}
      </button>
    </div>
  );
}

export function Loading() {
  return (
    <div className="loading-state">
      <LoaderCircle className="spin" size={20} />
      加载中…
    </div>
  );
}

export function EmptyState({
  icon: Icon = Inbox,
  title,
  description,
  text,
}: {
  icon?: LucideIcon;
  title?: string;
  description?: string;
  text?: string;
}) {
  const heading = title || text || "暂无数据";
  return (
    <div className="empty-state">
      <Icon size={28} aria-hidden="true" />
      <div>
        <b>{heading}</b>
        {description && <p>{description}</p>}
      </div>
    </div>
  );
}

export function ErrorState({ message }: { message: string }) {
  return (
    <div className="empty-state error-state">
      <AlertCircle size={28} aria-hidden="true" />
      <div>
        <b>加载失败</b>
        <p>{message}</p>
      </div>
    </div>
  );
}
