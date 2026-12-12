"use client";

// 개인 기능 API(로그인 회원 본인). 401 이면 로그인 안내를 보여주도록 호출한 쪽에서 처리한다.
export class MeError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

export async function meApi<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  const res = await fetch(path, { ...init, headers, cache: "no-store", credentials: "same-origin" });
  if (!res.ok) {
    let msg = res.statusText;
    try {
      const b = await res.json();
      if (typeof b.detail === "string") msg = b.detail;
    } catch {
      /* 본문 없음 */
    }
    throw new MeError(res.status, msg);
  }
  return (await res.json()) as T;
}

export type Notification = {
  id: number; kind: string; kind_label: string; item_type: string; ref: string; trade_date: string;
  title: string; body: string | null; body_hidden: boolean; link: string | null; read: boolean; created_at: string | null;
};

export type Settings = {
  price_move_pct: number;
  alerts: Record<string, boolean>;
  telegram: { daily: boolean; weekly: boolean; alerts: boolean };
};
