import { createContext, useCallback, useContext, useEffect, useState, type ReactNode } from "react";
import { ApiError, get, post } from "./api";

export type RoleCode = "ADMIN" | "LEADER" | "ASSISTANT" | "SALES" | "FINANCE";

export type Me = {
  id: number;
  username: string;
  name: string;
  role: RoleCode;
  roles?: RoleCode[];
  role_label: string;
  role_labels?: string[];
  caps: string[];
  flags: { performance_confirm_mode: string; project_visibility: string; mode: string; https: boolean };
  version: string;
};

// expired：本页曾登录、随后会话失效（超时/被停用/改角色/他处退出）或主动退出 → 登录门户提示“登录已失效或已退出”
type Ctx = {
  me: Me | null;
  loading: boolean;
  expired: boolean;
  can: (cap: string) => boolean;
  hasRole: (role: RoleCode) => boolean;
  isSalesRestricted: boolean;
  login: (u: string, p: string) => Promise<void>;
  logout: () => Promise<void>;
};
const AuthCtx = createContext<Ctx>(null as unknown as Ctx);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [me, setMe] = useState<Me | null>(null);
  const [loading, setLoading] = useState(true);
  const [expired, setExpired] = useState(false);
  useEffect(() => {
    // 刷新/直接打开深链接：以服务端 Session 为准恢复登录态（Cookie 仍有效即无需重新登录）
    get<Me>("/auth/me/")
      .then(setMe)
      .catch((e) => {
        if (!(e instanceof ApiError)) console.error(e);
      })
      .finally(() => setLoading(false));
  }, []);
  const login = useCallback(async (username: string, password: string) => {
    setMe(await post<Me>("/auth/login/", { username, password }));
    setExpired(false);
  }, []);
  const logout = useCallback(async () => {
    try {
      await post("/auth/logout/");
    } finally {
      setMe(null);
      setExpired(true);
    }
  }, []);
  // 会话失效（被停用/改角色/超时/他处退出）：任何业务 API 返回 not_authenticated 时回到登录门户
  useEffect(() => {
    const h = () => {
      setMe((cur) => {
        if (cur) setExpired(true);
        return null;
      });
    };
    window.addEventListener("ish:unauthorized", h);
    return () => window.removeEventListener("ish:unauthorized", h);
  }, []);
  const can = useCallback((cap: string) => !!me?.caps.includes(cap), [me]);
  const hasRole = useCallback((role: RoleCode) => {
    if (!me) return false;
    const list = me.roles && me.roles.length ? me.roles : [me.role];
    return list.includes(role);
  }, [me]);
  const isSalesRestricted = hasRole("SALES") && !can("project.edit_any");
  return <AuthCtx.Provider value={{ me, loading, expired, can, hasRole, isSalesRestricted, login, logout }}>{children}</AuthCtx.Provider>;
}

export const useAuth = () => useContext(AuthCtx);
