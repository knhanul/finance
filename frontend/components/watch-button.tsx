"use client";

import { useEffect, useState } from "react";
import { loginUrl, useMe } from "@/lib/auth";
import { meApi } from "@/lib/me";

/** 관심 종목·테마 등록 버튼. 비로그인이면 카카오 로그인으로 안내한다. */
export function WatchButton({ itemType, refId, label }: { itemType: "stock" | "theme"; refId: string; label?: string }) {
  const me = useMe();
  const [on, setOn] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    if (!me?.logged_in) return;
    meApi<{ watching: boolean }>(`/api/me/watch?item_type=${itemType}&ref=${encodeURIComponent(refId)}`)
      .then((r) => setOn(r.watching)).catch(() => setOn(false));
  }, [me, itemType, refId]);
  if (!me) return null;
  const name = label ?? (itemType === "stock" ? "관심 종목" : "관심 테마");
  if (!me.logged_in) {
    return <a href={loginUrl()} className="inline-flex items-center gap-1 rounded border border-line px-2.5 py-1 text-xs text-muted hover:border-ink hover:text-ink">☆ {name} 추가(로그인)</a>;
  }
  async function toggle() {
    setBusy(true); setErr(null);
    try {
      const r = on
        ? await meApi<{ watching: boolean }>(`/api/me/watchlist/${itemType}/${encodeURIComponent(refId)}`, { method: "DELETE" })
        : await meApi<{ watching: boolean }>("/api/me/watchlist", { method: "POST", body: JSON.stringify({ item_type: itemType, ref: refId }) });
      setOn(r.watching);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <span className="inline-flex items-center gap-2">
      <button type="button" onClick={toggle} disabled={busy || on === null} aria-pressed={!!on}
        className={`inline-flex items-center gap-1 rounded border px-2.5 py-1 text-xs ${on ? "border-ink bg-ink text-paper" : "border-line text-ink hover:border-ink"}`}>
        {on ? "★" : "☆"} {on ? `${name}에 있음` : `${name} 추가`}
      </button>
      {err && <span className="text-xs text-warn">{err}</span>}
    </span>
  );
}
