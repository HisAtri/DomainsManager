import { useEffect, useState } from "react";

export type Route =
  | "dashboard"
  | "onboarding"
  | "domains"
  | "tasks"
  | "notifications"
  | "settings"
  | "admin-users"
  | "admin-domains"
  | "admin-checks"
  | "admin-operations"
  | "admin-audit"
  | "admin-settings";
export type RouteParams = Record<string, string>;

export const VALID_ROUTES: ReadonlySet<Route> = new Set<Route>([
  "dashboard",
  "onboarding",
  "domains",
  "tasks",
  "notifications",
  "settings",
  "admin-users",
  "admin-domains",
  "admin-checks",
  "admin-operations",
  "admin-audit",
  "admin-settings",
]);
export const ADMIN_ROUTES: ReadonlySet<Route> = new Set<Route>([
  "admin-users",
  "admin-domains",
  "admin-checks",
  "admin-operations",
  "admin-audit",
  "admin-settings",
]);

export const hashPath = () => location.hash.replace(/^#\/?/, "").split("?")[0] || "dashboard";
export const hashQuery = () => new URLSearchParams(location.hash.slice(1).split("?")[1] || "");
export const routeFromHash = (): Route => {
  const path = hashPath() as Route;
  return VALID_ROUTES.has(path) ? path : "dashboard";
};
export const writeHash = (value: Route, params?: RouteParams) => {
  const query = new URLSearchParams();
  Object.entries(params || {}).forEach(([key, item]) => {
    if (item) query.set(key, item);
  });
  const encoded = query.toString();
  location.hash = encoded ? `${value}?${encoded}` : value;
};

export const escapeTokenFromPath = (): string | null => {
  const match = location.pathname.match(/^\/escape\/([A-Za-z0-9_-]{16,128})\/?$/);
  return match ? match[1] : null;
};

export function useRoute() {
  const [route, setRoute] = useState<Route>(routeFromHash);
  useEffect(() => {
    const update = () => setRoute(routeFromHash());
    addEventListener("hashchange", update);
    return () => removeEventListener("hashchange", update);
  }, []);
  return [
    route,
    (value: Route, params?: RouteParams) => {
      writeHash(value, params);
    },
    setRoute,
  ] as const;
}
