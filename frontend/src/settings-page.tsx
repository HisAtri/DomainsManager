import * as Switch from "@radix-ui/react-switch";
import { useEffect, useState } from "react";
import { api } from "./api";
import { errorText, timezones } from "./app-format";
import { Notify } from "./app-ui";
import { AccountPassword, OAuthBindings } from "./oauth-components";
import { SelectMenu } from "./select-menu";
import type { Settings, User } from "./types";

export function SettingsPage({
  user,
  onUser,
  onTimeZoneChange,
  onMessage,
}: {
  user: User;
  onUser: (user: User) => void;
  onTimeZoneChange: (timezone: string) => void;
  onMessage: Notify;
}) {
  const [settings, setSettings] = useState<Settings | null>(null);
  const [warningDaysInput, setWarningDaysInput] = useState("");
  const currentEmailValue = user.pending_email || user.email || "";
  const [email, setEmail] = useState(currentEmailValue);
  const [profileBusy, setProfileBusy] = useState(false);
  const [defaultsBusy, setDefaultsBusy] = useState(false);
  const [resendBusy, setResendBusy] = useState(false);
  const [resendCooldown, setResendCooldown] = useState(0);

  useEffect(() => {
    setEmail(currentEmailValue);
  }, [currentEmailValue]);

  useEffect(() => {
    if (!resendCooldown) return;
    const timer = setInterval(() => setResendCooldown((remaining) => Math.max(0, remaining - 1)), 1000);
    return () => clearInterval(timer);
  }, [resendCooldown]);

  useEffect(() => {
    api
      .settings()
      .then((loaded) => {
        setSettings(loaded);
        setWarningDaysInput(loaded.expiration_warning_days.join(", "));
      })
      .catch((e) => onMessage(errorText(e), "error"));
  }, [onMessage]);

  const saveProfile = async () => {
    if (profileBusy) return;
    setProfileBusy(true);
    try {
      const next = await api.updateMe(email);
      onUser(next);
      onMessage(
        next.pending_email ? "验证邮件已发送，请查收邮箱完成确认" : "个人资料已保存",
        "success",
      );
    } catch (error) {
      onMessage(errorText(error), "error");
    } finally {
      setProfileBusy(false);
    }
  };

  // 到期提醒天数保留用户输入草稿，在保存时统一解析校验，避免边输入逗号边被改写导致光标跳动。
  const saveDefaults = async () => {
    if (!settings || defaultsBusy) return;
    const rawTokens = warningDaysInput.split(/[,，\s]+/).filter(Boolean);
    const parsedNumbers = rawTokens.map((item) => Number(item));
    // 提醒天数前后端统一只接受 1 至 365 的正整数，避免输入 0 或非法值被静默丢弃造成前后端口径不一致。
    if (!rawTokens.length || parsedNumbers.some((item) => !Number.isInteger(item) || item < 1 || item > 365)) {
      onMessage("请填写 1 至 365 之间的正整数提醒天数。", "error");
      return;
    }
    const parsedDays = Array.from(new Set(parsedNumbers))
      .sort((a, b) => b - a)
      .slice(0, 10);
    setDefaultsBusy(true);
    try {
      const updated = await api.updateSettings({
        default_monitor_enabled: settings.default_monitor_enabled,
        timezone: settings.timezone,
        expiration_warning_days: parsedDays,
      });
      setSettings(updated);
      setWarningDaysInput(updated.expiration_warning_days.join(", "));
      onTimeZoneChange(updated.timezone);
      onMessage("域名默认值已保存", "success");
    } catch (error) {
      onMessage(errorText(error), "error");
    } finally {
      setDefaultsBusy(false);
    }
  };

  const emailDirty = email.trim() !== currentEmailValue;

  return (
    <div className="personal-settings-page">
      <header className="personal-settings-heading">
        <h1>个人设置</h1>
        <p>查看和更新个人信息、账户安全与域名默认值。</p>
      </header>
      <div className="personal-settings-sections">
        <section className="personal-settings-section">
          <h2>个人资料</h2>
          <div className="personal-settings-list">
            <div className="personal-setting-row">
              <div className="personal-setting-copy">
                <b>用户名</b>
                <small>用户名当前不可修改</small>
              </div>
              <div className="personal-setting-control">
                <input value={user.username} readOnly />
              </div>
            </div>
            <div className="personal-setting-row">
              <div className="personal-setting-copy">
                <b>邮箱地址</b>
                <small>
                  {user.pending_email
                    ? `等待验证：${user.pending_email}；完成验证前邮件通知会暂停。`
                    : user.email_verified_at
                      ? "已验证，可用于接收通知。"
                      : "未验证，邮件通知不会发送。"}
                </small>
              </div>
              <div className={user.pending_email ? "personal-setting-control inline-field-action" : "personal-setting-control"}>
                <input type="email" value={email} onChange={(event) => setEmail(event.target.value)} placeholder="name@example.com" />
                {/* 后端重发验证邮件接口严格要求存在 pending_email，仅在待验证状态下展示重发按钮。 */}
                {user.pending_email && (
                  <button
                    className="secondary"
                    disabled={resendBusy || resendCooldown > 0}
                    onClick={async () => {
                      setResendBusy(true);
                      try {
                        await api.resendEmailVerification();
                        setResendCooldown(60);
                        onMessage("验证邮件已重新发送，请查收邮箱", "success");
                      } catch (error) {
                        onMessage(errorText(error), "error");
                      } finally {
                        setResendBusy(false);
                      }
                    }}
                  >
                    {resendBusy ? "发送中…" : resendCooldown ? `${resendCooldown} 秒后可重发` : "重新发送验证邮件"}
                  </button>
                )}
              </div>
            </div>
            <div className="personal-setting-actions">
              <button className="primary" disabled={profileBusy || !emailDirty} onClick={saveProfile}>
                {profileBusy ? "保存中…" : "保存修改"}
              </button>
            </div>
          </div>
        </section>
        <AccountPassword user={user} onUser={onUser} onMessage={onMessage} />
        <OAuthBindings passwordEnabled={user.password_auth_enabled} />
        {settings && (
          <section className="personal-settings-section">
            <h2>域名默认值</h2>
            <div className="personal-settings-list">
              <div className="personal-setting-row">
                <div className="personal-setting-copy">
                  <b>默认开启监控</b>
                  <small>新增域名后自动加入监控</small>
                </div>
                <div className="personal-setting-control switch-control">
                  <Switch.Root
                    className="switch"
                    checked={settings.default_monitor_enabled}
                    onCheckedChange={(default_monitor_enabled) => setSettings({ ...settings, default_monitor_enabled })}
                  >
                    <Switch.Thumb className="switch-thumb" />
                  </Switch.Root>
                </div>
              </div>
              <div className="personal-setting-row">
                <div className="personal-setting-copy">
                  <b>时区</b>
                  <small>用于到期提醒与页面时间显示</small>
                </div>
                <div className="personal-setting-control">
                  <SelectMenu
                    aria-label="时区"
                    value={settings.timezone}
                    onChange={(value) => setSettings({ ...settings, timezone: value })}
                    options={[
                      ...(!timezones.some((timezone) => timezone.value === settings.timezone)
                        ? [{ value: settings.timezone, label: settings.timezone }]
                        : []),
                      ...timezones.map((timezone) => ({
                        value: timezone.value,
                        label: `${timezone.offset} · ${timezone.label}（${timezone.cities}）`,
                      })),
                    ]}
                  />
                </div>
              </div>
              <div className="personal-setting-row">
                <div className="personal-setting-copy">
                  <b>到期提醒天数</b>
                  <small>填写 1 至 365 之间的正整数，用逗号分隔，例如 30, 7, 1。列表与仪表盘会按最大天数高亮。</small>
                </div>
                <div className="personal-setting-control">
                  <input
                    value={warningDaysInput}
                    onChange={(event) => setWarningDaysInput(event.target.value)}
                    placeholder="30, 7, 1"
                  />
                </div>
              </div>
              <div className="personal-setting-actions">
                <button className="primary" disabled={defaultsBusy} onClick={saveDefaults}>
                  {defaultsBusy ? "保存中…" : "保存修改"}
                </button>
              </div>
            </div>
          </section>
        )}
      </div>
    </div>
  );
}

