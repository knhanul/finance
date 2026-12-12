"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { KakaoLoginButton } from "@/components/kakao-button";
import { H2, PublicShell } from "@/components/public";
import { TelegramSection } from "@/components/telegram-section";
import { loginUrl } from "@/lib/auth";
import { MeError, meApi, type Settings } from "@/lib/me";

export default function MeSettingsPage() {
  const [s, setS] = useState<Settings | null>(null);
  const [labels, setLabels] = useState<Record<string, string>>({});
  const [needLogin, setNeedLogin] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [pct, setPct] = useState("");

  const load = useCallback(() => {
    meApi<{ settings: Settings; labels: Record<string, string> }>("/api/me/settings").then((r) => {
      setS(r.settings); setLabels(r.labels); setPct(String(r.settings.price_move_pct));
    }).catch((e) => {
      if (e instanceof MeError && e.status === 401) setNeedLogin(true);
      else setError(e instanceof Error ? e.message : String(e));
    });
  }, []);
  useEffect(load, [load]);

  async function save(patch: Partial<Settings>) {
    setMsg(null); setError(null);
    try {
      const r = await meApi<{ settings: Settings }>("/api/me/settings", { method: "PATCH", body: JSON.stringify(patch) });
      setS(r.settings); setMsg("저장했습니다");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }
  async function deleteAll() {
    if (!window.confirm("관심 목록·알림·설정·텔레그램 연결을 모두 지웁니다. 계속할까요?")) return;
    try { await meApi("/api/me", { method: "DELETE" }); window.location.href = "/"; } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }

  return (
    <PublicShell active="/me">
      <p className="text-sm"><Link href="/me" className="text-muted hover:text-ink">← 내 금융</Link></p>
      <h1 className="mt-2 font-serif text-3xl font-semibold">알림·텔레그램 설정</h1>
      {needLogin && (
        <div className="mt-8 max-w-sm rounded border border-line p-6">
          <p className="text-sm">로그인 후 설정할 수 있습니다.</p>
          <KakaoLoginButton href={loginUrl("/me/settings")} className="mt-4 w-full" />
        </div>
      )}
      {msg && <p className="mt-4 text-sm text-ok">{msg}</p>}
      {error && <p className="mt-4 text-sm text-warn">{error}</p>}

      {s && (
        <div className="mt-8 space-y-12">
          <section>
            <H2>알림 받을 변화</H2>
            <p className="-mt-1 mb-3 text-sm text-muted">관심 종목·테마에 아래 변화가 저장되면 장 마감 계산이 끝난 뒤(평일 15:15) 알림을 만듭니다. 데이터 이용 권한이 확인된 정보만 알립니다.</p>
            <ul className="space-y-2 text-sm">
              {Object.entries(labels).map(([k, v]) => (
                <li key={k}>
                  <label className="inline-flex items-center gap-2">
                    <input type="checkbox" checked={!!s.alerts[k]} onChange={(e) => save({ alerts: { ...s.alerts, [k]: e.target.checked } })} />
                    {v}
                  </label>
                </li>
              ))}
            </ul>
            <form className="mt-4 flex flex-wrap items-center gap-2 text-sm" onSubmit={(e) => { e.preventDefault(); save({ price_move_pct: Number(pct) }); }}>
              <label htmlFor="pct">큰 가격 변동 기준 ±</label>
              <input id="pct" value={pct} onChange={(e) => setPct(e.target.value)} inputMode="decimal" className="w-20 rounded border border-line bg-paper px-2 py-1" />
              <span>% (1~30)</span>
              <button className="rounded border border-line px-3 py-1 hover:border-ink">저장</button>
            </form>
          </section>

          <TelegramSection settings={s} onSave={save} />

          <section>
            <H2>개인 데이터</H2>
            <p className="text-sm text-muted">관심 목록·알림·설정·텔레그램 연결을 지웁니다. 누니 ID 계정은 그대로입니다.</p>
            <button onClick={deleteAll} className="mt-3 rounded border border-up/40 px-3 py-1.5 text-sm text-up hover:border-up">내 개인 데이터 모두 지우기</button>
          </section>
        </div>
      )}
    </PublicShell>
  );
}
