"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { KakaoLoginButton } from "@/components/kakao-button";
import { BlockedNote, Change, Empty, H2, PublicShell } from "@/components/public";
import { loginUrl } from "@/lib/auth";
import { MeError, meApi, type Notification, type Settings } from "@/lib/me";
import { num } from "@/lib/public";

type Hidden = Record<string, string[]>;
type StockRow = {
  code: string; name: string | null; market?: string | null; status?: string; missing?: boolean; note?: string | null;
  themes?: { slug: string; name: string }[];
  price?: { trade_date: string; close: number | null; change_rate: number | null };
  leader?: { rank: number | null; ranked: number | null; score: number | null; period: number; trade_date: string; labels: string[] };
  hidden?: { types: string[]; new: string[]; trade_date: string | null };
  hidden_sections?: Hidden;
};
type ThemeRow = {
  slug: string; name: string | null; status?: string; members?: number; missing?: boolean; note?: string | null;
  score?: { trade_date: string | null; score: number | null; rank: number | null; lifecycle: string | null; lifecycle_label: string | null; return_pct: number | null };
  hidden_sections?: Hidden;
};
type Dash = {
  user: { nickname: string | null; telegram_linked: boolean };
  stocks: StockRow[]; themes: ThemeRow[]; notifications: Notification[]; unread: number;
  stories: { id: number; title: string; story_type: string; summary: string | null; published_at: string | null; codes: string[] }[];
  settings: Settings; limits: { max_items: number };
};

function hiddenNote(h: Hidden | undefined) {
  const ds = Object.values(h ?? {}).flat();
  return ds.length ? <span className="text-xs text-muted" title={ds.join(", ")}>권한 확인 전</span> : <span className="text-muted">—</span>;
}

export default function MePage() {
  const [d, setD] = useState<Dash | null>(null);
  const [needLogin, setNeedLogin] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => {
    meApi<Dash>("/api/me").then((r) => { setD(r); setError(null); }).catch((e) => {
      if (e instanceof MeError && e.status === 401) setNeedLogin(true);
      else setError(e instanceof Error ? e.message : String(e));
    });
  }, []);
  useEffect(load, [load]);

  async function act(fn: () => Promise<unknown>) {
    setBusy(true); setError(null);
    try { await fn(); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); } finally { setBusy(false); }
  }
  const remove = (t: string, ref: string) => act(() => meApi(`/api/me/watchlist/${t}/${encodeURIComponent(ref)}`, { method: "DELETE" }));
  const readAll = () => act(() => meApi("/api/me/notifications/read", { method: "POST", body: JSON.stringify({}) }));

  return (
    <PublicShell active="/me">
      <h1 className="font-serif text-3xl font-semibold">내 금융</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">관심 종목·테마의 오늘 상태와 변화 알림을 한곳에서 봅니다. 관심 목록은 본인만 볼 수 있습니다.</p>

      {needLogin && (
        <div className="mt-8 max-w-sm rounded border border-line p-6">
          <p className="text-sm">관심 종목과 알림은 로그인 후 사용할 수 있습니다.</p>
          <KakaoLoginButton href={loginUrl("/me")} className="mt-4 w-full" />
        </div>
      )}
      {error && <p className="mt-6 text-sm text-warn">{error}</p>}

      {d && (
        <div className="mt-8 space-y-12">
          <section>
            <H2 aside={<span>{d.stocks.length}/{d.limits.max_items}</span>}>관심 종목</H2>
            <form className="mb-4 flex flex-wrap gap-2 text-sm" onSubmit={(e) => {
              e.preventDefault();
              const c = code.trim();
              if (!c) return;
              act(() => meApi("/api/me/watchlist", { method: "POST", body: JSON.stringify({ item_type: "stock", ref: c }) })).then(() => setCode(""));
            }}>
              <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="종목코드 6자리" aria-label="추가할 종목코드"
                className="w-36 rounded border border-line bg-paper px-2 py-1.5" />
              <button disabled={busy} className="rounded border border-line px-3 py-1.5 hover:border-ink">추가</button>
              <span className="self-center text-xs text-muted">기업 이야기·테마 화면의 ☆ 버튼으로도 추가할 수 있습니다.</span>
            </form>
            {d.stocks.length === 0 ? <Empty>관심 종목이 없습니다.</Empty> : (
              <div className="overflow-x-auto">
                <table className="w-full text-sm md:min-w-[640px]">
                  <thead className="text-left text-xs text-muted">
                    <tr className="border-b border-line"><th className="py-2 pr-3">종목</th><th className="pr-3 text-right">종가</th><th className="pr-3 text-right">등락</th><th className="pr-3">주도주 순위</th><th className="hidden pr-3 md:table-cell">숨은 상승주</th><th className="hidden pr-3 md:table-cell">테마</th><th /></tr>
                  </thead>
                  <tbody>
                    {d.stocks.map((s) => (
                      <tr key={s.code} className="border-b border-line/60 align-top">
                        <td className="py-2 pr-3">
                          {s.missing ? <span className="text-muted">{s.code} (없는 종목)</span> : (
                            <Link href={`/stocks/${s.code}`} className="hover:underline">{s.name} <span className="text-xs text-muted">{s.code}</span></Link>
                          )}
                          {s.status && s.status !== "listed" && <span className="ml-1 text-xs text-muted">상장폐지</span>}
                        </td>
                        <td className="py-2 pr-3 text-right" style={{ fontVariantNumeric: "tabular-nums" }}>
                          {s.price ? <span title={`${s.price.trade_date} 종가`}>{num(s.price.close, 0)}</span> : hiddenNote(s.hidden_sections?.price ? { p: s.hidden_sections.price } : undefined)}
                        </td>
                        <td className="whitespace-nowrap py-2 pr-3 text-right">{s.price ? <Change value={s.price.change_rate} /> : <span className="text-muted">—</span>}</td>
                        <td className="py-2 pr-3">
                          {s.leader ? <span>{s.leader.rank ?? "—"}위{s.leader.ranked ? <span className="text-xs text-muted"> / {s.leader.ranked}</span> : null}{s.leader.labels.length > 0 && <span className="ml-1 text-xs text-muted">{s.leader.labels.join("·")}</span>}</span>
                            : hiddenNote(s.hidden_sections?.leader ? { l: s.hidden_sections.leader } : undefined)}
                        </td>
                        <td className="hidden py-2 pr-3 text-xs md:table-cell">
                          {s.hidden ? <>{s.hidden.types.join(", ")}{s.hidden.new.length > 0 && <span className="ml-1 rounded bg-up/10 px-1 text-up">새로 발견</span>}</>
                            : hiddenNote(s.hidden_sections?.hidden ? { h: s.hidden_sections.hidden } : undefined)}
                        </td>
                        <td className="hidden py-2 pr-3 text-xs md:table-cell">{(s.themes ?? []).map((t, i) => <span key={t.slug}>{i > 0 && ", "}<Link href={`/themes/${t.slug}`} className="hover:underline">{t.name}</Link></span>)}</td>
                        <td className="py-2 text-right"><button onClick={() => remove("stock", s.code)} className="text-xs text-muted hover:text-ink" aria-label={`${s.name ?? s.code} 관심 해제`}>해제</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section>
            <H2 aside={<span>{d.themes.length}/{d.limits.max_items}</span>}>관심 테마</H2>
            {d.themes.length === 0 ? <Empty>관심 테마가 없습니다. <Link href="/themes" className="underline">테마</Link> 화면에서 ☆ 버튼으로 추가하세요.</Empty> : (
              <div className="overflow-x-auto">
                <table className="w-full min-w-[520px] text-sm">
                  <thead className="text-left text-xs text-muted">
                    <tr className="border-b border-line"><th className="py-2 pr-3">테마</th><th className="pr-3 text-right">온도</th><th className="pr-3 text-right">순위</th><th className="pr-3">생애주기</th><th className="pr-3 text-right">구성 종목</th><th /></tr>
                  </thead>
                  <tbody>
                    {d.themes.map((t) => (
                      <tr key={t.slug} className="border-b border-line/60">
                        <td className="py-2 pr-3">{t.missing ? <span className="text-muted">{t.slug} (없는 테마)</span> : <Link href={`/themes/${t.slug}`} className="hover:underline">{t.name}</Link>}{t.status && t.status !== "active" && <span className="ml-1 text-xs text-muted">운영 안 함</span>}</td>
                        <td className="py-2 pr-3 text-right">{t.score ? num(t.score.score, 1) : hiddenNote(t.hidden_sections)}</td>
                        <td className="py-2 pr-3 text-right">{t.score?.rank ?? "—"}</td>
                        <td className="py-2 pr-3">{t.score?.lifecycle_label ?? "—"}</td>
                        <td className="py-2 pr-3 text-right">{t.members ?? "—"}</td>
                        <td className="py-2 text-right"><button onClick={() => remove("theme", t.slug)} className="text-xs text-muted hover:text-ink" aria-label={`${t.name ?? t.slug} 관심 해제`}>해제</button></td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          <section>
            <H2 aside={d.unread > 0 ? <button onClick={readAll} className="text-accent hover:underline">모두 읽음 ({d.unread})</button> : <Link href="/me/settings" className="text-accent hover:underline">알림 설정</Link>}>알림</H2>
            {d.notifications.length === 0 ? <Empty>아직 알림이 없습니다. 관심 종목·테마에 큰 가격 변동, 주도주 진입·이탈, 숨은 상승주 발견, 테마 생애주기 변화가 생기면 알려 드립니다.</Empty> : (
              <ul className="divide-y divide-line/60">
                {d.notifications.map((n) => (
                  <li key={n.id} className={`py-3 ${n.read ? "" : "border-l-2 border-ink pl-3"}`}>
                    <p className="text-xs text-muted">{n.trade_date} · {n.kind_label}</p>
                    <p className="mt-0.5 text-sm font-semibold">{n.link ? <Link href={n.link} className="hover:underline">{n.title}</Link> : n.title}</p>
                    {n.body && <p className="mt-0.5 text-sm text-ink/80">{n.body}</p>}
                    {n.body_hidden && <p className="mt-0.5 text-xs text-muted">세부 내용은 데이터 이용 권한 확인 전이라 숨겼습니다.</p>}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section>
            <H2>관심 종목이 나온 이야기</H2>
            {d.stories.length === 0 ? <Empty>관심 종목이 언급된 게시 이야기가 없습니다.</Empty> : (
              <ul className="space-y-3">
                {d.stories.map((s) => (
                  <li key={s.id}>
                    <Link href={`/stories/${s.id}`} className="font-semibold hover:underline">{s.title}</Link>
                    {s.summary && <p className="text-sm text-ink/80">{s.summary}</p>}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section>
            <H2>설정</H2>
            <p className="text-sm">
              가격 변동 알림 기준 ±{num(d.settings.price_move_pct, 1)}% · 텔레그램 {d.user.telegram_linked ? "연결됨" : "연결 안 됨"} ·{" "}
              <Link href="/me/settings" className="text-accent hover:underline">알림·텔레그램 설정 →</Link>
            </p>
          </section>
          {Object.values(d.stocks).some((s) => s.hidden_sections && Object.keys(s.hidden_sections).length) && (
            <BlockedNote message="일부 값은 데이터 이용 권한(공개 웹사이트 제공)을 확인하기 전이라 표시하지 않습니다." />
          )}
        </div>
      )}
    </PublicShell>
  );
}
