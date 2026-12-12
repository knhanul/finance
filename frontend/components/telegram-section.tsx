"use client";

import { useCallback, useEffect, useState } from "react";
import { H2 } from "@/components/public";
import { meApi, type Settings } from "@/lib/me";

type TgState = { configured: boolean; bot_username: string | null; linked: boolean; linked_at: string | null; pending: boolean; options: Settings["telegram"] };
type Link = { code: string; expires_in_minutes: number; bot_username: string | null; deep_link: string | null };

const OPTS: [keyof Settings["telegram"], string][] = [
  ["daily", "일간 브리핑(평일 장 마감 후)"],
  ["weekly", "주간 브리핑(토요일 오전)"],
  ["alerts", "관심 종목·테마 알림(일간 브리핑에 함께)"],
];

export function TelegramSection({ settings, onSave }: { settings: Settings; onSave: (p: Partial<Settings>) => Promise<void> }) {
  const [st, setSt] = useState<TgState | null>(null);
  const [link, setLink] = useState<Link | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => { meApi<TgState>("/api/me/telegram").then(setSt).catch((e) => setErr(e.message)); }, []);
  useEffect(load, [load]);

  async function run<T>(fn: () => Promise<T>, after?: (r: T) => void) {
    setBusy(true); setErr(null); setMsg(null);
    try { const r = await fn(); after?.(r); } catch (e) { setErr(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }

  return (
    <section>
      <H2>텔레그램 금융 브리핑</H2>
      {!st ? <p className="text-sm text-muted">불러오는 중…</p> : !st.configured ? (
        <p className="text-sm text-muted">텔레그램 브리핑은 아직 준비 중입니다(관리자가 금융 전용 봇을 연결해야 합니다).</p>
      ) : st.linked ? (
        <div className="space-y-4 text-sm">
          <p>연결됨{st.bot_username && <> · <span className="text-muted">@{st.bot_username}</span></>}</p>
          <ul className="space-y-2">
            {OPTS.map(([k, label]) => (
              <li key={k}>
                <label className="inline-flex items-center gap-2">
                  <input type="checkbox" checked={!!settings.telegram[k]} onChange={(e) => onSave({ telegram: { ...settings.telegram, [k]: e.target.checked } })} />
                  {label}
                </label>
              </li>
            ))}
          </ul>
          <p className="text-xs text-muted">데이터 이용 권한(공개·외부 서비스 전달)이 확인된 항목만 메시지에 싣고, 나머지는 사이트에서 보도록 안내합니다. 봇에 /stop 을 보내도 해제됩니다.</p>
          <div className="flex flex-wrap gap-2">
            <button disabled={busy} onClick={() => run(() => meApi("/api/me/telegram/test", { method: "POST" }), () => setMsg("시험 메시지를 보냈습니다"))}
              className="rounded border border-line px-3 py-1.5 hover:border-ink">시험 메시지 보내기</button>
            <button disabled={busy} onClick={() => run(() => meApi<TgState>("/api/me/telegram", { method: "DELETE" }), (r) => { setSt(r); setLink(null); })}
              className="rounded border border-line px-3 py-1.5 text-muted hover:border-ink hover:text-ink">연결 해제</button>
          </div>
        </div>
      ) : (
        <div className="space-y-3 text-sm">
          <p className="text-muted">금융 전용 봇과 대화를 연결합니다. 봇은 브리핑을 보내는 데만 쓰고, 보낸 메시지 내용은 저장하지 않습니다.</p>
          {!link ? (
            <button disabled={busy} onClick={() => run(() => meApi<Link>("/api/me/telegram/link", { method: "POST" }), setLink)}
              className="rounded border border-ink bg-ink px-3 py-1.5 text-paper">연결 코드 받기</button>
          ) : (
            <ol className="list-decimal space-y-2 pl-5">
              <li>
                {link.deep_link ? <a href={link.deep_link} target="_blank" rel="noreferrer" className="text-accent underline">텔레그램에서 @{link.bot_username} 열기</a> : "텔레그램에서 금융 브리핑 봇을 엽니다"}
                {" "}— 열리면 「시작」을 누르세요.
              </li>
              <li>자동으로 보내지지 않으면 봇에게 <code className="rounded bg-line/50 px-1.5 py-0.5 font-mono">/start {link.code}</code> 를 보내세요. ({link.expires_in_minutes}분 안)</li>
              <li>
                <button disabled={busy} onClick={() => run(() => meApi<TgState>("/api/me/telegram/verify", { method: "POST" }), (r) => { setSt(r); setMsg(r.linked ? "연결되었습니다" : "아직 코드를 받지 못했습니다. 잠시 뒤 다시 눌러 주세요."); })}
                  className="rounded border border-line px-3 py-1.5 hover:border-ink">연결 확인</button>
              </li>
            </ol>
          )}
        </div>
      )}
      {msg && <p className="mt-3 text-sm text-ok">{msg}</p>}
      {err && <p className="mt-3 text-sm text-warn">{err}</p>}
    </section>
  );
}
