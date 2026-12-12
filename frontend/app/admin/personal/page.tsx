"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Overview = {
  stats: { users: number; telegram_linked: number; watch_items: Record<string, number>; top_watched: { item_type: string; ref: string; users: number }[]; note: string };
  telegram: { configured: boolean; bot_username: string | null; deliveries: { kind: string; period: string; status: string; count: number }[] };
  reports: { id: number; kind: string; title: string; period_end: string; sections: string[]; updated_at: string }[];
};

export default function PersonalAdmin() {
  const [d, setD] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const load = useCallback(() => { api<Overview>("/api/admin/personal").then(setD).catch((e) => setError(e.message)); }, []);
  useEffect(load, [load]);
  async function run(fn: () => Promise<unknown>, msg: (r: unknown) => string) {
    setError(null); setNotice(null);
    try { const r = await fn(); setNotice(msg(r)); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  const post = (path: string, body: unknown = {}) => api(path, { method: "POST", body: JSON.stringify(body) });

  return (
    <>
      <PageHeader title="개인화·리포트" desc="회원 관심 목록 집계(개인 식별 정보 없음), 일간·주간 리포트, 텔레그램 금융 브리핑 상태를 봅니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-4 rounded border border-ok/30 bg-ok/5 px-3 py-2 text-sm text-ok">{notice}</p>}
      {d && (
        <>
          <Section title="회원·관심 목록">
            <p className="text-sm">회원 {d.stats.users}명 · 관심 종목 {d.stats.watch_items.stock ?? 0}건 · 관심 테마 {d.stats.watch_items.theme ?? 0}건 · 텔레그램 연결 {d.stats.telegram_linked}명</p>
            {d.stats.top_watched.length > 0 && (
              <p className="mt-2 text-sm">많이 관심 등록된 항목: {d.stats.top_watched.map((t) => `${t.ref}(${t.users})`).join(", ")}</p>
            )}
            <p className="mt-1 text-xs text-muted">{d.stats.note}</p>
          </Section>

          <Section title="텔레그램 금융 브리핑" aside={d.telegram.configured && <Button onClick={() => run(() => post("/api/admin/personal/telegram-check"), (r) => { const x = r as { username: string; matches_setting: boolean }; return `봇 확인: @${x.username}${x.matches_setting ? "" : " (설정한 봇 이름과 다름)"}`; })}>봇 연결 확인</Button>}>
            {d.telegram.configured ? (
              <p className="text-sm"><Badge tone="ok">설정됨</Badge> {d.telegram.bot_username ? `@${d.telegram.bot_username}` : "봇 이름 미설정(FINANCE_TELEGRAM_BOT_USERNAME)"}</p>
            ) : (
              <p className="text-sm text-muted"><Badge tone="warn">미설정</Badge> 기존 텔레그램 봇과 별개인 금융 전용 봇을 만들어 서버 .env 에 <code className="break-all">FINANCE_TELEGRAM_BOT_TOKEN</code>·<code className="break-all">FINANCE_TELEGRAM_BOT_USERNAME</code> 을 넣으세요. 화면에서는 토큰을 받지 않습니다.</p>
            )}
            <p className="mt-2 text-xs text-muted">메시지에는 public_web·third_party 권한이 모두 확인된 데이터만 싣습니다.</p>
            {d.telegram.deliveries.length > 0 && (
              <div className="mt-3"><Table head={["종류", "기준일", "결과", "건수"]}>
                {d.telegram.deliveries.map((x, i) => <tr key={i}><td>{x.kind === "daily" ? "일간" : x.kind === "weekly" ? "주간" : x.kind}</td><td>{x.period}</td><td><Badge tone={x.status === "sent" ? "ok" : "error"}>{x.status}</Badge></td><td>{x.count}</td></tr>)}
              </Table></div>
            )}
          </Section>

          <Section title="금융 리포트" aside={<span className="flex gap-2">
            <Button onClick={() => run(() => post("/api/admin/reports/build", { kind: "daily" }), (r) => `만듦: ${(r as { title: string }).title}`)}>일간 만들기</Button>
            <Button onClick={() => run(() => post("/api/admin/reports/build", { kind: "weekly" }), (r) => `만듦: ${(r as { title: string }).title}`)}>주간 만들기</Button>
          </span>}>
            <Table head={["종류", "제목", "섹션", "갱신"]}>
              {d.reports.map((r) => <tr key={r.id}><td>{r.kind === "daily" ? "일간" : "주간"}</td><td><Link href={`/reports/${r.id}`} className="hover:underline">{r.title}</Link></td><td className="text-xs">{r.sections.join(", ")}</td><td className="text-xs">{fmtDate(r.updated_at)}</td></tr>)}
              {d.reports.length === 0 && <tr><td colSpan={4} className="text-muted">아직 없습니다.</td></tr>}
            </Table>
          </Section>
        </>
      )}
    </>
  );
}
