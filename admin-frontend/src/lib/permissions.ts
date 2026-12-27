import type { UserRole } from "@/lib/types";

const ROLE_RANK: Record<UserRole, number> = {
  user: 0,
  moderator: 1,
  admin: 2,
  super_admin: 3,
};

export function hasRole(role: UserRole | undefined | null, minimum: UserRole): boolean {
  return ROLE_RANK[(role || "user") as UserRole] >= ROLE_RANK[minimum];
}

const ADMIN_ROUTE_ROLES: Array<{ prefix: string; minimum: UserRole; exact?: boolean }> = [
  { prefix: "/ai", minimum: "admin" },
  { prefix: "/rag", minimum: "admin" },
  { prefix: "/system", minimum: "admin" },
  { prefix: "/users", minimum: "moderator" },
  { prefix: "/content", minimum: "moderator" },
  { prefix: "/jobs", minimum: "moderator" },
  { prefix: "/security", minimum: "moderator" },
  { prefix: "/account", minimum: "moderator" },
  { prefix: "/", minimum: "moderator", exact: true },
];

export function canAccessAdminPath(role: UserRole | undefined | null, pathname: string): boolean {
  const rule = ADMIN_ROUTE_ROLES.find((item) =>
    item.exact ? pathname === item.prefix : pathname === item.prefix || pathname.startsWith(`${item.prefix}/`),
  );
  return rule ? hasRole(role, rule.minimum) : hasRole(role, "moderator");
}

export function canManageUsers(role: UserRole | undefined | null): boolean {
  return hasRole(role, "admin");
}

export function canManageTargetUser(
  actorRole: UserRole | undefined | null,
  actorId: string | undefined,
  target: { id: string; role: UserRole },
): boolean {
  if (!canManageUsers(actorRole)) return false;
  if (actorRole === "super_admin") return true;
  if (actorId && target.id === actorId) return true;
  return target.role !== "admin" && target.role !== "super_admin";
}

export function grantableRoles(actorRole: UserRole | undefined | null): UserRole[] {
  if (actorRole === "super_admin") return ["user", "moderator", "admin", "super_admin"];
  if (actorRole === "admin") return ["user", "moderator"];
  return [];
}

export function canRevokeAdminSessions(role: UserRole | undefined | null): boolean {
  return hasRole(role, "admin");
}

export function canImpersonateUsers(_role: UserRole | undefined | null): boolean {
  return false;
}
