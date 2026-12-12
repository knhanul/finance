"use client";

import { useCallback, useEffect, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section } from "@/components/ui";
import { api } from "@/lib/api";

type Ev = { report_id?: number; section_key?: string; quote: string; code?: string };
type Sug = {
  id: number; source: "rule" | "ai"; relation_type: string; match_score: number | null; ai_confidence: string | null;
  evidence: Ev[]; reason: string | null; rcept_no: string | null; status: string;
  theme: { id: number; name: string; level: number; slug: string }; stock: { code: string; name: string; market: string | null };
};
type Member = { code: string; name: string; market?: string; sector?: string | null; relative_pp?: number; return_pct?: number; tv_ratio?: number; in_themes?: number };
type Point = { text: string; evidence: ({ type: "business_report"; code: string; section_key: string; quote: string } | { type: "web"; url: string; title: string | null; published_at: string | null })[] };
type Cand = {
  id: number; source: string; detected_date: string; name: string | null; display_name: string; description: string | null;
  parent: { id: number; name: string } | null; keywords: string[]; members: Member[]; evidence: Ev[]; ai_job_id: number | null;
  stats: { period?: number; avg_corr?: number; avg_relative_pp?: number; avg_tv_ratio?: number; sectors?: [string, number][]; hints?: { theme: string; keyword: string; stocks: number; of: number }[] };
  ai_result: { is_theme_likely: string; proposed_name: string | null; common_points: Point[]; uncertainties: string[] } | null;
  status: string;
};
type Node = { id: number; name: string; level: number; children: Node[] };
type Labels = { relation_types: Record<string, string>; section_labels: Record<string, string> };

const SOURCE: Record<string, string> = { rule: "키워드 일치", ai: "AI 분류", market: "시장 동반 움직임", ai_report: "사업보고서(AI)", admin: "관리자" };
const LIKELY: Record<string, { tone: "ok" | "warn" | "muted"; label: string }> = {
  yes: { tone: "ok", label: "테마 가능성 있음" }, unclear: { tone: "warn", label: "불분명" }, no: { tone: "muted", label: "공통점 없음" },
};
const input = "rounded border border-line px-2 py-1 text-sm";

function flatten(nodes: Node[], out: Node[] = []): Node[] {
  for (const n of nodes) { out.push(n); flatten(n.children, out); }
  return out;
}

export default function ThemeReview() {
  const [tab, setTab] = useState<"sug" | "cand">("sug");
  const [sugs, setSugs] = useState<{ total: number; pending_by_source: Record<string, number>; items: Sug[] } | null>(null);
  const [cands, setCands] = useState<Cand[]>([]);
  const [flat, setFlat] = useState<Node[]>([]);
  const [labels, setLabels] = useState<Labels | null>(null);
  const [source, setSource] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const load = useCallback(() => {
    api<typeof sugs>(`/api/admin/themes/suggestions?limit=100${source ? `&source=${source}` : ""}`).then(setSugs).catch((e) => setError(e.message));
    api<{ items: Cand[] }>("/api/admin/themes/candidates").then((r) => setCands(r.items)).catch((e) => setError(e.message));
  }, [source]);
  useEffect(load, [load]);
  useEffect(() => {
    api<{ tree: Node[]; labels: Labels }>("/api/admin/themes").then((r) => { setFlat(flatten(r.tree)); setLabels(r.labels); }).catch(() => undefined);
  }, []);

  async function run(fn: () => Promise<unknown>, msg: (r: unknown) => string) {
    setError(null); setNotice(null);
    try { const r = await fn(); setNotice(msg(r)); load(); return true; }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); return false; }
  }
  const post = (path: string, body: unknown = {}) => api(path, { method: "POST", body: JSON.stringify(body) });
  const rel = (k: string) => labels?.relation_types[k] ?? k;
  const sec = (k?: string) => (k && labels?.section_labels[k]) || k || "";

  return (
    <>
      <PageHeader title="테마 검토" desc="자동 분류 제안과 신규 테마 후보를 검토합니다. 승인하기 전에는 아무것도 연결되지 않습니다. 가격이 함께 움직였다는 것만으로는 테마가 아니므로, 사업 근거를 확인한 뒤 승인하세요." />
      <ErrorNote error={error} />
      {notice && <p className="my-4 rounded border border-ok/30 bg-ok/5 px-3 py-2 text-sm text-ok">{notice}</p>}

      <div className="mb-6 flex flex-wrap gap-2">
        <Button onClick={() => run(() => post("/api/admin/themes/run", { action: "rule_classify" }), (r) => { const x = r as { created: number; updated: number }; return `키워드 제안: 새로 ${x.created}건, 갱신 ${x.updated}건`; })}>키워드로 제안 만들기</Button>
        <Button onClick={() => run(() => post("/api/admin/themes/run", { action: "ai_classify", limit: 20 }), (r) => { const x = r as { created: number; blocked?: string }; return x.blocked ? `AI 분류 차단: ${x.blocked}` : `AI 분류 작업 ${x.created}건 등록`; })}>AI 분류 20개 기업</Button>
        <Button onClick={() => run(() => post("/api/admin/themes/run", { action: "discover" }), (r) => { const x = r as { movers: number; created: number[]; explained: number; duplicate: number; note?: string }; return x.note ?? `움직임 종목 ${x.movers}개 · 새 후보 ${x.created.length}개 · 기존 테마로 설명 ${x.explained} · 중복 ${x.duplicate}`; })}>동반 움직임 탐지</Button>
      </div>

      <div className="mb-4 flex gap-1 border-b border-line" role="tablist">
        {([["sug", `연결 제안 ${sugs?.total ?? ""}`], ["cand", `신규 테마 후보 ${cands.length}`]] as const).map(([k, l]) => (
          <button key={k} role="tab" aria-selected={tab === k} onClick={() => setTab(k)}
            className={`-mb-px border-b-2 px-3 py-2 text-sm ${tab === k ? "border-ink font-semibold" : "border-transparent text-muted"}`}>{l}</button>
        ))}
      </div>

      {tab === "sug" && (
        <Section title="연결 제안" aside={
          <select value={source} onChange={(e) => setSource(e.target.value)} className={input} aria-label="출처">
            <option value="">전체 ({Object.values(sugs?.pending_by_source ?? {}).reduce((a, b) => a + b, 0)})</option>
            <option value="rule">키워드 일치 ({sugs?.pending_by_source.rule ?? 0})</option>
            <option value="ai">AI 분류 ({sugs?.pending_by_source.ai ?? 0})</option>
          </select>}>
          {sugs?.items.length === 0 && <p className="text-sm text-muted">검토할 제안이 없습니다.</p>}
          <ul className="space-y-4">
            {sugs?.items.map((s) => (
              <SugCard key={s.id} s={s} labels={labels} rel={rel} sec={sec}
                onAccept={(b) => run(() => post(`/api/admin/themes/suggestions/${s.id}/accept`, b), (r) => `연결했습니다(근거 ${(r as { evidence_added: number }).evidence_added}건 등록)`)}
                onReject={(note) => run(() => post(`/api/admin/themes/suggestions/${s.id}/reject`, { note }), () => "거절했습니다")} />
            ))}
          </ul>
        </Section>
      )}

      {tab === "cand" && (
        <Section title="신규 테마 후보">
          {cands.length === 0 && <p className="text-sm text-muted">검토할 후보가 없습니다.</p>}
          <ul className="space-y-6">
            {cands.map((c) => (
              <CandCard key={c.id} c={c} flat={flat} labels={labels} sec={sec}
                onApprove={(b) => run(() => post(`/api/admin/themes/candidates/${c.id}/approve`, b), () => "테마로 승인했습니다")}
                onReject={(note) => run(() => post(`/api/admin/themes/candidates/${c.id}/reject`, { note }), () => "후보를 거절했습니다")}
                onResearch={() => run(() => post(`/api/admin/themes/candidates/${c.id}/research`), (r) => { const x = r as { ai_job_id: number | null; reason?: string }; return x.ai_job_id ? `공통점 조사 작업 #${x.ai_job_id} 등록` : `조사 불가: ${x.reason}`; })} />
            ))}
          </ul>
        </Section>
      )}
    </>
  );
}

function SugCard({ s, labels, rel, sec, onAccept, onReject }: {
  s: Sug; labels: Labels | null; rel: (k: string) => string; sec: (k?: string) => string;
  onAccept: (b: object) => Promise<boolean>; onReject: (note: string) => Promise<boolean>;
}) {
  const [r, setR] = useState(s.relation_type);
  const [score, setScore] = useState("");
  return (
    <li className="rounded border border-line bg-white p-4 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p><b>{s.stock.name}</b> <span className="text-xs tabular-nums text-muted">{s.stock.code}</span> → <b>{s.theme.name}</b></p>
        <p className="flex flex-wrap gap-1.5">
          <Badge tone={s.source === "ai" ? "info" : "muted"}>{SOURCE[s.source]}</Badge>
          <Badge>{rel(s.relation_type)}</Badge>
          {s.match_score != null && <Badge>일치 점수 {s.match_score}</Badge>}
          {s.ai_confidence && <Badge>확신 {s.ai_confidence}</Badge>}
        </p>
      </div>
      {s.reason && <p className="mt-1 text-xs text-muted">{s.reason}</p>}
      <ul className="mt-2 space-y-1">
        {s.evidence.map((e, i) => <li key={i} className="border-l-2 border-line pl-2 text-xs"><span className="text-muted">{sec(e.section_key)} · </span>“{e.quote}”</li>)}
        {s.evidence.length === 0 && <li className="text-xs text-muted">원문 근거 없음(시장 기대·미확인)</li>}
      </ul>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <select value={r} onChange={(e) => setR(e.target.value)} className={input} aria-label="관계 유형">
          {Object.entries(labels?.relation_types ?? {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <input value={score} onChange={(e) => setScore(e.target.value)} type="number" min={0} max={100} placeholder="관련성(선택)" className={`${input} w-28`} aria-label="관련성 점수" />
        <Button variant="primary" onClick={() => onAccept({ relation_type: r, relevance_score: score === "" ? null : Number(score) })}>승인·연결</Button>
        <Button variant="ghost" onClick={() => { const note = window.prompt("거절 사유(선택)") ; if (note !== null) onReject(note); }}>거절</Button>
      </div>
    </li>
  );
}

function CandCard({ c, flat, labels, sec, onApprove, onReject, onResearch }: {
  c: Cand; flat: Node[]; labels: Labels | null; sec: (k?: string) => string;
  onApprove: (b: object) => Promise<boolean>; onReject: (note: string) => Promise<boolean>; onResearch: () => Promise<boolean>;
}) {
  const [mode, setMode] = useState<"new" | "merge">("new");
  const [name, setName] = useState(c.name ?? "");
  const [parent, setParent] = useState(c.parent ? String(c.parent.id) : "");
  const [target, setTarget] = useState("");
  const [rel, setRel] = useState("unverified");
  const [codes, setCodes] = useState<string[]>(c.members.map((m) => m.code));
  const st = c.stats;
  return (
    <li className="rounded border border-line bg-white p-4 text-sm">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h3 className="text-base font-semibold">{c.display_name}</h3>
        <p className="flex flex-wrap gap-1.5 text-xs">
          <Badge tone="info">{SOURCE[c.source] ?? c.source}</Badge><Badge>{c.detected_date}</Badge>
          {c.ai_result && <Badge tone={LIKELY[c.ai_result.is_theme_likely]?.tone ?? "muted"}>AI: {LIKELY[c.ai_result.is_theme_likely]?.label}</Badge>}
        </p>
      </div>
      {c.description && <p className="mt-1 text-muted">{c.description}</p>}
      {c.source === "market" && st.avg_corr != null && (
        <p className="mt-1 text-xs text-muted">
          {st.period}일 시장 대비 평균 +{st.avg_relative_pp}%p · 거래대금 평균 {st.avg_tv_ratio}배 · 등락률 상관 평균 {st.avg_corr}
          {st.sectors && st.sectors.length > 0 && ` · 업종 ${st.sectors.map(([n, k]) => `${n} ${k}`).join(", ")}`}
        </p>
      )}
      <div className="mt-3 overflow-x-auto">
        <table className="w-full text-xs">
          <thead><tr className="border-b border-line text-left text-muted"><th className="py-1 pr-2 font-normal">포함</th><th className="pr-2 font-normal">종목</th><th className="pr-2 font-normal">업종</th><th className="pr-2 text-right font-normal">시장 대비</th><th className="pr-2 text-right font-normal">거래대금</th><th className="text-right font-normal">기존 테마</th></tr></thead>
          <tbody>
            {c.members.map((m) => (
              <tr key={m.code} className="border-b border-line/50">
                <td className="py-1 pr-2"><input type="checkbox" aria-label={`${m.name} 포함`} checked={codes.includes(m.code)} onChange={(e) => setCodes(e.target.checked ? [...codes, m.code] : codes.filter((x) => x !== m.code))} /></td>
                <td className="whitespace-nowrap pr-2">{m.name} <span className="tabular-nums text-muted">{m.code}</span></td>
                <td className="pr-2 text-muted">{m.sector ?? "—"}</td>
                <td className="pr-2 text-right tabular-nums">{m.relative_pp != null ? `${m.relative_pp > 0 ? "+" : ""}${m.relative_pp}%p` : "—"}</td>
                <td className="pr-2 text-right tabular-nums">{m.tv_ratio != null ? `${m.tv_ratio}배` : "—"}</td>
                <td className="text-right tabular-nums">{m.in_themes ?? "—"}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {st.hints && st.hints.length > 0 && <p className="mt-2 text-xs text-muted">사업보고서 공통 키워드(힌트): {st.hints.map((h) => `${h.keyword}(${h.stocks}/${h.of})`).join(", ")}</p>}
      {c.evidence.length > 0 && (
        <ul className="mt-2 space-y-1">{c.evidence.map((e, i) => <li key={i} className="border-l-2 border-line pl-2 text-xs"><span className="text-muted">{e.code} {sec(e.section_key)} · </span>“{e.quote}”</li>)}</ul>
      )}
      {c.ai_result && (
        <div className="mt-3 rounded bg-paper p-3 text-xs">
          <p className="font-semibold">AI 공통점 조사 {c.ai_result.proposed_name && `— 제안 이름 「${c.ai_result.proposed_name}」`}</p>
          {c.ai_result.common_points.length === 0 && <p className="mt-1 text-muted">근거가 확인된 공통점이 없습니다.</p>}
          <ul className="mt-1 space-y-2">
            {c.ai_result.common_points.map((p, i) => (
              <li key={i}>{p.text}
                <ul className="mt-0.5 text-muted">{p.evidence.map((e, j) => <li key={j}>{e.type === "web" ? <a href={e.url} target="_blank" rel="noreferrer" className="text-accent underline">{e.title ?? e.url}</a> : <>“{e.quote}” ({e.code} {sec(e.section_key)})</>}</li>)}</ul>
              </li>
            ))}
          </ul>
          {c.ai_result.uncertainties.length > 0 && <p className="mt-2 text-muted">확인 못 함: {c.ai_result.uncertainties.join(" · ")}</p>}
        </div>
      )}
      <div className="mt-4 grid gap-2 border-t border-line pt-3">
        <div className="flex flex-wrap gap-3 text-xs">
          <label className="flex items-center gap-1"><input type="radio" checked={mode === "new"} onChange={() => setMode("new")} />새 테마로</label>
          <label className="flex items-center gap-1"><input type="radio" checked={mode === "merge"} onChange={() => setMode("merge")} />기존 테마에 합치기</label>
        </div>
        <div className="flex flex-wrap gap-2">
          {mode === "new" ? (
            <>
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="테마 이름" className={input} aria-label="테마 이름" />
              <select value={parent} onChange={(e) => setParent(e.target.value)} className={input} aria-label="상위 테마">
                <option value="">대분류로(상위 없음)</option>
                {flat.filter((n) => n.level < 3).map((n) => <option key={n.id} value={n.id}>{"　".repeat(n.level - 1)}{n.name}</option>)}
              </select>
            </>
          ) : (
            <select value={target} onChange={(e) => setTarget(e.target.value)} className={input} aria-label="합칠 테마">
              <option value="">합칠 테마</option>
              {flat.map((n) => <option key={n.id} value={n.id}>{"　".repeat(n.level - 1)}{n.name}</option>)}
            </select>
          )}
          <select value={rel} onChange={(e) => setRel(e.target.value)} className={input} aria-label="연결 관계">
            {Object.entries(labels?.relation_types ?? {}).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="primary" disabled={codes.length === 0 || (mode === "new" ? !name.trim() : !target)} onClick={() => onApprove(mode === "new"
            ? { name, parent_id: parent ? Number(parent) : null, level: parent ? null : 1, codes, relation_type: rel }
            : { target_theme_id: Number(target), codes, relation_type: rel })}>승인({codes.length}종목)</Button>
          {c.source === "market" && <Button onClick={onResearch}>{c.ai_job_id ? "공통점 다시 조사" : "AI 공통점 조사"}</Button>}
          <Button variant="ghost" onClick={() => { const note = window.prompt("거절 사유(선택)"); if (note !== null) onReject(note); }}>거절</Button>
        </div>
      </div>
    </li>
  );
}
