"use client";

import { useEffect, useState } from "react";

// 로그인 상태(누니 ID 카카오 로그인). 서버 /api/auth/me 가 기준이다.
export type Me =
  | { logged_in: false; is_admin: false }
  | { logged_in: true; sub: string; nickname: string; is_admin: boolean };

/** 카카오(누니 ID) 로그인 시작 주소. 로그인 후 next 경로로 돌아온다. */
export function loginUrl(next?: string): string {
  const n = next ?? (typeof window !== "undefined" ? window.location.pathname + window.location.search : "/");
  return `/api/auth/nuni/login?next=${encodeURIComponent(n || "/")}`;
}

export async function fetchMe(): Promise<Me> {
  const res = await fetch("/api/auth/me", { cache: "no-store", credentials: "same-origin" });
  if (!res.ok) return { logged_in: false, is_admin: false };
  return (await res.json()) as Me;
}

/** 로그인 상태 훅. null = 확인 중. */
export function useMe(): Me | null {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    fetchMe().then(setMe).catch(() => setMe({ logged_in: false, is_admin: false }));
  }, []);
  return me;
}

/** 로그아웃: 세션 쿠키를 지우고 누니 ID 통합 로그아웃으로 이동한다. */
export async function logout(): Promise<void> {
  let to = "/";
  try {
    const res = await fetch("/api/auth/logout", { method: "POST", credentials: "same-origin" });
    const body = (await res.json()) as { redirect?: string };
    if (body.redirect) to = body.redirect;
  } catch {
    /* 실패해도 첫 화면으로 */
  }
  window.location.href = to;
}
