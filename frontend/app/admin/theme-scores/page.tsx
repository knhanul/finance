"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Params = { weights: Record<string, number>; period: number; tv_base_days: number; min_members: number; min_coverage: number; [k: string]: unknown };
type Version = { id: number; version: string; params: Params; active: boolean; note: string | null; created_by: string | null; created_at: string | null };
type Brief = { id: number; slug: string; name: string; score: number | null; rank: number | null; coverage: number | null; delta: number | null; lifecycle: string | null; lifecycle_label: string | null; return_pct: number | null; up_ratio: number | null; member_count: number | null };
type Overview = { trade_date: string; hot: Brief[]; rising: Brief[]; declining: Brief[]; new: Brief[]; lifecycle_changes: { slug: string; name: string; from_label: string | null; to_label: string | null; score: number | null }[]; datasets: string[]; total_scored: number };
type Resp = { overview: Overview | null; versions: Version[]; labels: { components: Record<string, string>; lifecycle: Record<string, string>; unavailable: Record<string, string> } };

const num = "w-20 rounded border border-line bg-white px-2 py-1 text-right";

export default function ThemeScoresAdmin() {
  const [data, setData] = useState<Resp | null>(null);
  const [draft, setDraft] = useState<Params | null>(null);
  const [date, setDate] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api<Resp>("/api/admin/themes/scores").then((r) => {
      setData(r);
      setDraft((d) => d ?? structuredClone(r.versions.find((v) => v.active)?.params ?? null));
    }).catch((e) => setError(e.message));
  }, []);
  useEffect(load, [load]);

  async function run(fn: () => Promise<string>) {
    setError(null); setNotice(null);
    try { setNotice(await fn()); load(); } catch (e) { setError(e instanceof Error ? e.message : String(e)); }
  }
  const active = data?.versions.find((v) => v.active);
  const ov = data?.overview;

  return (
    <div>
      <PageHeader title="테마 온도" desc="테마 관심도(온도)와 생애주기 계산. 뉴스·웹 관심도처럼 확보되지 않은 지표는 빼고 재정규화하며, 점수는 투자 추천이 아닙니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}

      <Section title="지금 계산" aside={ov ? `최근 계산 ${ov.trade_date}` : "계산 결과 없음"}>
        <div className="flex flex-wrap items-end gap-2 text-sm">
          <label className="flex flex-col text-xs text-muted">기준일(비우면 최신 시세일)
            <input type="date" className="rounded border border-line bg-white px-2 py-1 text-sm text-ink" value={date} onChange={(e) => setDate(e.target.value)} />
          </label>
          <Button variant="primary" onClick={() => run(async () => {
            const r = await api<{ trade_date: string; version: string; themes: number; scored: number; skipped_small: number; no_members: number; lifecycle_changes: number }>(
              "/api/admin/themes/scores/compute", { method: "POST", body: JSON.stringify({ trade_date: date || null }) });
            return `${r.trade_date} 계산 완료(${r.version}): ${r.themes}개 테마 중 ${r.scored}개 점수 · 구성 종목 3개 미만 ${r.skipped_small}개 제외(종목 없는 테마 ${r.no_members}개) · 생애주기 변화 ${r.lifecycle_changes}건`;
          })}>계산</Button>
          <span className="text-xs text-muted">생애주기 판단에는 이력이 필요합니다. 「수집 작업」에서 themes.scores 에 {`{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}`} 로 과거 기간을 일괄 계산하세요.</span>
        </div>
      </Section>

      {draft && data && active && (
        <Section title="가중치·기준" aside={<>현재 활성 <b>{active.version}</b></>}>
          <div className="grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-3">
            {Object.keys(data.labels.components).map((k) => (
              <label key={k} className="flex items-center justify-between gap-2 text-sm">
                <span>{data.labels.components[k]}{data.labels.unavailable[k] && <span className="ml-1 text-xs text-muted">(미확보)</span>}</span>
                <input type="number" min={0} max={100} className={num} value={draft.weights[k]}
                  onChange={(e) => setDraft({ ...draft, weights: { ...draft.weights, [k]: Number(e.target.value) } })} />
              </label>
            ))}
          </div>
          <div className="mt-4 grid gap-x-6 gap-y-2 text-sm sm:grid-cols-2 lg:grid-cols-4">
            {([["period", "기간(거래일)"], ["tv_base_days", "거래대금 비교 기간"], ["min_members", "최소 구성 종목"], ["min_coverage", "최소 확보율(%)"]] as const).map(([k, label]) => (
              <label key={k} className="flex items-center justify-between gap-2">{label}
                <input type="number" className={num} value={draft[k]} onChange={(e) => setDraft({ ...draft, [k]: Number(e.target.value) })} /></label>
            ))}
          </div>
          <div className="mt-4 flex flex-wrap items-center gap-2">
            <input className="min-w-[16rem] flex-1 rounded border border-line bg-white px-2 py-1 text-sm" placeholder="변경 사유(기록됨)" value={note} onChange={(e) => setNote(e.target.value)} />
            <Button variant="primary" onClick={() => run(async () => {
              const v = await api<{ version: string }>("/api/admin/themes/scores/versions", { method: "POST", body: JSON.stringify({ params: draft, note: note || null, activate: true }) });
              setNote("");
              return `${v.version} 저장·활성화. 다음 계산부터 적용됩니다(과거 결과는 보존).`;
            })}>새 버전으로 저장·활성화</Button>
            <Button variant="ghost" onClick={() => setDraft(structuredClone(active.params))}>되돌리기</Button>
          </div>
          <p className="mt-3 text-xs text-muted">버전: {data.versions.map((v) => `${v.version}${v.active ? "(활성)" : ""} ${v.note ?? ""} ${v.created_at ? fmtDate(v.created_at) : ""}`).join(" · ")}</p>
        </Section>
      )}

      <Section title="계산 결과" aside={ov ? `${ov.total_scored}개 테마 · ${ov.datasets.join(", ")}` : undefined}>
        {!ov ? <p className="text-sm text-muted">계산 결과가 없습니다.</p> : (
          <>
            <Table head={["순위", "테마", "온도", "5회 전 대비", "시장 대비", "상승 비율", "종목", "확보", "생애주기"]}>
              {ov.hot.map((t) => (
                <tr key={t.id}>
                  <td>{t.rank}</td>
                  <td><Link href={`/themes/${t.slug}`} className="underline" target="_blank">{t.name}</Link></td>
                  <td className="font-medium">{t.score}</td>
                  <td>{t.delta == null ? "—" : t.delta > 0 ? `▲${t.delta}` : t.delta < 0 ? `▼${-t.delta}` : "―"}</td>
                  <td>{t.return_pct}%p</td>
                  <td>{t.up_ratio == null ? "—" : `${Math.round(t.up_ratio * 100)}%`}</td>
                  <td>{t.member_count}</td>
                  <td>{t.coverage}%</td>
                  <td>{t.lifecycle_label ? <Badge>{t.lifecycle_label}</Badge> : "—"}</td>
                </tr>
              ))}
            </Table>
            {ov.lifecycle_changes.length > 0 && (
              <p className="mt-2 text-xs text-muted">생애주기 변화: {ov.lifecycle_changes.map((c) => `${c.name} ${c.from_label ?? "없음"}→${c.to_label ?? "없음"}`).join(" · ")}</p>
            )}
          </>
        )}
      </Section>
    </div>
  );
}
