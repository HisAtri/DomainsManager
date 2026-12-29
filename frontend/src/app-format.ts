import { ApiError } from "./api";
import type { Check, Domain } from "./types";

export let activeTimeZone: string | undefined;
export function setActiveTimeZone(value: string | null | undefined) {
  if (!value) {
    activeTimeZone = undefined;
    return;
  }
  try {
    new Intl.DateTimeFormat("zh-CN", { timeZone: value });
    activeTimeZone = value;
  } catch {
    activeTimeZone = undefined;
  }
}

export const date = (value: string | null) =>
  value
    ? new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium",
        timeStyle: "short",
        ...(activeTimeZone ? { timeZone: activeTimeZone } : {}),
      }).format(new Date(value))
    : "—";
export const calendarDate = (value: string | null) =>
  value
    ? new Intl.DateTimeFormat("zh-CN", {
        dateStyle: "medium",
        ...(activeTimeZone ? { timeZone: activeTimeZone } : {}),
      }).format(new Date(value))
    : "—";
const calendarDayNumber = (value: Date, timeZone?: string) => {
  // 使用目标时区的日历年月日换算为 UTC 整数日，避免浏览器本地时区偏差与夏令时 23/25 小时偏移。
  const parts = new Intl.DateTimeFormat("en-CA", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    ...(timeZone ? { timeZone } : {}),
  }).formatToParts(value);
  const year = Number(parts.find((part) => part.type === "year")?.value);
  const month = Number(parts.find((part) => part.type === "month")?.value);
  const day = Number(parts.find((part) => part.type === "day")?.value);
  return Math.floor(Date.UTC(year, month - 1, day) / 86_400_000);
};
export const daysUntil = (value: string | null, now = new Date()) => {
  if (!value) return null;
  const target = new Date(value);
  if (Number.isNaN(target.getTime())) return null;
  return calendarDayNumber(target, activeTimeZone) - calendarDayNumber(now, activeTimeZone);
};
// 与后端 warning_days_from_preferences 保持同一口径，仅采纳正整数并回退默认 30 天。
export const warningThreshold = (days: number[] | undefined) => {
  const positive = days?.filter((day) => Number.isInteger(day) && day > 0) ?? [];
  return positive.length ? Math.max(...positive) : 30;
};
export const expiryClass = (remaining: number | null, warning = 30) =>
  remaining === null ? "" : remaining < 0 ? "expiry-expired" : remaining <= warning ? "expiry-warning" : "";
export const expirationLabel: Record<Domain["expiration_status"], string> = {
  active: "正常",
  grace_period: "宽限期",
  expired: "已过期",
  released: "已释放",
  unknown: "待确认",
};

// 后端存储的是内部字段名与错误码，统一在这里映射成中文，避免把实现细节直接展示给用户。
// 后端存储的是内部字段名与错误码，统一在这里映射成中文，避免把实现细节直接展示给用户。
const changedFieldLabels: Record<string, string> = {
  registrar: "注册商",
  statuses: "域名状态",
  registered_at: "注册时间",
  expires_at: "到期时间",
  registry_expires_at: "注册局到期时间",
  registrar_expires_at: "注册商到期时间",
  expiration_status: "生命周期状态",
  updated_at: "最近更新",
  nameservers: "名称服务器",
  dnssec_enabled: "DNSSEC",
};
export const changedFieldText = (fields: string[]) =>
  Array.from(new Set(fields.map((field) => changedFieldLabels[field] ?? "其他信息"))).join("、");

const checkFailureReasons: Record<string, string> = {
  invalid_domain: "域名格式不正确。",
  not_found: "注册局没有该域名的记录。",
  unsupported: "该域名暂不支持查询。",
  rate_limited: "查询过于频繁，稍后会自动重试。",
  temporary_failure: "注册局暂时无响应，稍后会自动重试。",
  unexpected_response: "注册局返回了无法识别的结果，稍后会自动重试。",
  cancelled: "查询已取消。",
};
export const checkFailureText = (code: string | null | undefined) =>
  (code && checkFailureReasons[code]) ?? "查询未完成，稍后会自动重试。";

export const lifecycleDate = (domain: Domain) => domain.registrar_expires_at;
// ApiError 的 message 已经过 api.ts 白名单清洗；非 ApiError 统一兜底，避免浏览器或第三方异常原文直接曝光。
export const errorText = (error: unknown) => (error instanceof ApiError ? error.message : "操作未完成，请稍后重试。");
const snapshotText = (snapshot: Record<string, unknown> | null | undefined, key: string) =>
  snapshot && typeof snapshot[key] === "string" ? String(snapshot[key]) : "";
export const checkDomainName = (check: Check) => check.domain_name?.trim() || snapshotText(check.snapshot, "domain") || "";

export const timezones = [
  { value: "UTC", label: "协调世界时", offset: "UTC±00:00", cities: "伦敦、雷克雅未克" },
  { value: "Europe/Paris", label: "中欧时间", offset: "UTC+01:00", cities: "巴黎、柏林、马德里" },
  { value: "Europe/Istanbul", label: "东欧时间", offset: "UTC+03:00", cities: "伊斯坦布尔、莫斯科" },
  { value: "Asia/Dubai", label: "海湾标准时间", offset: "UTC+04:00", cities: "迪拜、阿布扎比" },
  { value: "Asia/Kolkata", label: "印度标准时间", offset: "UTC+05:30", cities: "孟买、新德里" },
  { value: "Asia/Bangkok", label: "中南半岛时间", offset: "UTC+07:00", cities: "曼谷、雅加达、胡志明市" },
  { value: "Asia/Shanghai", label: "中国标准时间", offset: "UTC+08:00", cities: "北京、上海、香港、新加坡、台北" },
  { value: "Asia/Tokyo", label: "日本标准时间", offset: "UTC+09:00", cities: "东京、首尔" },
  { value: "Australia/Sydney", label: "澳洲东部时间", offset: "UTC+10:00", cities: "悉尼、墨尔本" },
  { value: "Pacific/Auckland", label: "新西兰时间", offset: "UTC+12:00", cities: "奥克兰、惠灵顿" },
  { value: "America/Los_Angeles", label: "北美太平洋时间", offset: "UTC−08:00", cities: "洛杉矶、温哥华" },
  { value: "America/Denver", label: "北美山地时间", offset: "UTC−07:00", cities: "丹佛、卡尔加里" },
  { value: "America/Chicago", label: "北美中部时间", offset: "UTC−06:00", cities: "芝加哥、墨西哥城" },
  { value: "America/New_York", label: "北美东部时间", offset: "UTC−05:00", cities: "纽约、多伦多、迈阿密" },
  { value: "America/Sao_Paulo", label: "巴西利亚时间", offset: "UTC−03:00", cities: "圣保罗、里约热内卢" },
];

// 将日期选择器（YYYY-MM-DD）按浏览器本地时区起止时间换算为 ISO 时间戳，避免与 UTC 零点偏差。
export function localDateBoundary(value: string, endOfDay: boolean): string | undefined {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) return undefined;
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const boundary = endOfDay
    ? new Date(year, month - 1, day, 23, 59, 59, 999)
    : new Date(year, month - 1, day, 0, 0, 0, 0);
  return Number.isNaN(boundary.getTime()) ? undefined : boundary.toISOString();
}

