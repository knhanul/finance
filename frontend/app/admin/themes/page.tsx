"use client";

import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge, Button, ErrorNote, PageHeader, Section, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Node = { id: number; slug: string; name: string; level: number; status: string; origin: string; parent_id: number | null; stock_count: number; keywords: string[]; children: Node[] };
type Labels = {
  levels: Record<string, string>; statuses: Record<string, string>; relation_types: Record<string, string>;
  theme_relations: Record<string, string>; evidence_types: Record<string, string>; section_labels: Record<string, string>; default_valid_days: number;
};
type Brief = { id: number; slug: string; name: string; level: number; status: string };
type Link = {
  stock_id: number; code: string; name: string; market: string | null; relation_type: string; relevance_score: number | null;
  rationale: string | null; origin: string; first_linked_at: string; last_verified_at: string | null; valid_until: string | null;
  expired: boolean; evidence_count: number;
};
type Detail = {
  theme: Brief & { description: string | null; keywords: string[]; aliases: string[]; origin: string; parent_id: number | null; merged_into: Brief | null };
  path: Brief[]; children: (Brief & { stock_count: number })[]; stocks: Link[];
  relations: { id: number; relation_type: string; note: string | null; theme: Brief }[];
  history: { id: number; action: string; stock: [string, string] | null; reason: string | null; actor: string | null; created_at: string; after: Record<string, unknown> | null }[];
  evidence: { id: number; stock_id: number | null; source_type: string; source_ref: { section_key?: string; report_name?: string }; excerpt: string; url: string | null; source_date: string | null; created_at: string }[];
};
type Lookup = { stock_id: number; code: string; name: string; market: string | null; business_report: { id: number; report_name: string; rcept_date: string; status: string } | null; themes: { theme: Brief; relation_type: string }[] };
type Report = { sections: { key: string; label: string; text: string }[] };

const ACTIONS: Record<string, string> = {
  added: "연결", updated: "수정", verified: "검증", removed: "해제", merged_in: "병합 유입", merged_out: "병합 이동",
  split_in: "분리 유입", split_out: "분리 이동",
};
const input = "rounded border border-line px-2 py-1 text-sm";

function flatten(nodes: Node[], out: Node[] = []): Node[] {
  for (const n of nodes) { out.push(n); flatten(n.children, out); }
  return out;
}

export default function ThemesAdmin() {
  const [tree, setTree] = useState<Node[]>([]);
  const [labels, setLabels] = useState<Labels | null>(null);
  const [sel, setSel] = useState<number | null>(null);
  const [d, setD] = useState<Detail | null>(null);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const loadTree = useCallback(() => {
    api<{ tree: Node[]; labels: Labels }>("/api/admin/themes").then((r) => { setTree(r.tree); setLabels(r.labels); }).catch((e) => setError(e.message));
  }, []);
  const loadDetail = useCallback(() => {
    if (sel == null) { setD(null); return; }
    api<Detail>(`/api/admin/themes/${sel}`).then(setD).catch((e) => setError(e.message));
  }, [sel]);
  useEffect(loadTree, [loadTree]);
  useEffect(loadDetail, [loadDetail]);

  const flat = useMemo(() => flatten(tree), [tree]);

  async function run(fn: () => Promise<unknown>, msg: string) {
    setError(null); setNotice(null);
    try { await fn(); setNotice(msg); loadTree(); loadDetail(); return true; }
    catch (e) { setError(e instanceof Error ? e.message : String(e)); return false; }
  }
  const post = (path: string, body: unknown, method = "POST") => api(path, { method, body: JSON.stringify(body) });

  return (
    <>
      <PageHeader title="테마" desc="대·중·세부 테마와 종목 연결, 연결 근거, 병합·분리, 구성 변경 이력을 관리합니다. 관련성 점수는 근거가 있을 때만 입력하고, 사업보고서 근거는 저장된 원문에 있는 문장만 등록됩니다." />
      <ErrorNote error={error} />
      {notice && <p className="my-4 rounded border border-ok/30 bg-ok/5 px-3 py-2 text-sm text-ok">{notice}</p>}

      <div className="grid gap-8 lg:grid-cols-[18rem_1fr]">
        <aside>
          <input value={filter} onChange={(e) => setFilter(e.target.value)} placeholder="테마 찾기" className={`${input} mb-3 w-full`} aria-label="테마 찾기" />
          <nav className="max-h-[70vh] overflow-auto border-y border-line bg-white py-2 text-sm" aria-label="테마 목록">
            <TreeList nodes={tree} sel={sel} onSel={setSel} filter={filter.trim()} />
          </nav>
          {labels && <CreateTheme flat={flat} labels={labels} onCreate={(body) => run(() => post("/api/admin/themes", body), "테마를 만들었습니다")} />}
        </aside>

        <div className="min-w-0">
          {!d && <p className="text-sm text-muted">왼쪽에서 테마를 고르세요. 초기 분류 틀은 종목 연결 없이 만들어져 있습니다.</p>}
          {d && labels && (
            <>
              <p className="text-xs text-muted">{d.path.map((p) => p.name).join(" › ") || "최상위"}</p>
              <h2 className="mt-1 flex flex-wrap items-center gap-2 font-serif text-2xl font-semibold">
                {d.theme.name}
                <Badge>{labels.levels[d.theme.level]}</Badge>
                <Badge tone={d.theme.status === "active" ? "ok" : d.theme.status === "candidate" ? "warn" : "muted"}>{labels.statuses[d.theme.status]}</Badge>
                {d.theme.origin === "seed" && <Badge tone="info">초기 분류 틀</Badge>}
              </h2>
              {d.theme.merged_into && <p className="mt-2 text-sm text-warn">「{d.theme.merged_into.name}」(으)로 병합됨 — 수정할 수 없습니다.</p>}

              {d.theme.status !== "merged" && (
                <EditTheme key={d.theme.id} d={d} labels={labels} onSave={(body) => run(() => post(`/api/admin/themes/${d.theme.id}`, body, "PATCH"), "저장했습니다")} />
              )}

              <Section title="연결 종목" aside={`${d.stocks.length}개`}>
                {d.stocks.length === 0 ? <p className="text-sm text-muted">연결된 종목이 없습니다.</p> : (
                  <Table head={["종목", "관계", "관련성", "근거", "검증 → 유효", ""]}>
                    {d.stocks.map((s) => (
                      <tr key={s.stock_id} className="border-b border-line/60 align-top">
                        <td className="whitespace-nowrap py-2 pr-3">{s.name} <span className="text-xs tabular-nums text-muted">{s.code}</span></td>
                        <td className="min-w-[6rem] pr-3">{labels.relation_types[s.relation_type]}</td>
                        <td className="pr-3 tabular-nums">{s.relevance_score ?? <span className="text-muted">미평가</span>}</td>
                        <td className="min-w-[8rem] pr-3 text-xs">{s.rationale}<span className="ml-1 text-muted">근거 {s.evidence_count}건</span></td>
                        <td className="whitespace-nowrap pr-3 text-xs tabular-nums">{s.last_verified_at?.slice(0, 10) ?? "—"}<br />→ {s.valid_until}{s.expired && <> <Badge tone="warn">만료</Badge></>}</td>
                        <td className="whitespace-nowrap">
                          <Button variant="ghost" onClick={() => run(() => post(`/api/admin/themes/${d.theme.id}/stocks/${s.code}/verify`, {}), "검증일을 갱신했습니다")}>검증</Button>
                          <Button variant="ghost" onClick={() => {
                            const reason = window.prompt(`${s.name} 연결 해제 사유`);
                            if (reason !== null) run(() => api(`/api/admin/themes/${d.theme.id}/stocks/${s.code}?reason=${encodeURIComponent(reason)}`, { method: "DELETE" }), "연결을 해제했습니다");
                          }}>해제</Button>
                        </td>
                      </tr>
                    ))}
                  </Table>
                )}
                {d.theme.status !== "merged" && (
                  <LinkForm key={`l${d.theme.id}`} labels={labels}
                    onLink={(body) => run(() => post(`/api/admin/themes/${d.theme.id}/stocks`, body), "종목을 연결했습니다")}
                    onEvidence={(body) => run(() => post(`/api/admin/themes/${d.theme.id}/evidence`, body), "근거를 등록했습니다")} />
                )}
              </Section>

              <Section title="연결 근거" aside={`${d.evidence.length}건`}>
                {d.evidence.length === 0 ? <p className="text-sm text-muted">등록된 근거가 없습니다.</p> : (
                  <ul className="space-y-3">
                    {d.evidence.map((e) => {
                      const st = d.stocks.find((s) => s.stock_id === e.stock_id);
                      return (
                        <li key={e.id} className="border-l-2 border-line pl-3 text-sm">
                          <p className="text-xs text-muted">
                            {labels.evidence_types[e.source_type] ?? e.source_type}{st && ` · ${st.name}`}{e.source_ref.report_name && ` · ${e.source_ref.report_name}`}{e.source_ref.section_key && ` · ${labels.section_labels[e.source_ref.section_key] ?? e.source_ref.section_key}`}{e.source_date && ` · ${e.source_date}`}
                            {e.url && <> · <a href={e.url} target="_blank" rel="noreferrer" className="text-accent underline">원문</a></>}
                          </p>
                          <p className="mt-0.5">“{e.excerpt}”</p>
                        </li>
                      );
                    })}
                  </ul>
                )}
              </Section>

              {d.theme.status !== "merged" && (
                <Section title="관계·병합·분리">
                  <Relations key={`r${d.theme.id}`} d={d} flat={flat} labels={labels}
                    onAdd={(body) => run(() => post(`/api/admin/themes/${d.theme.id}/relations`, body), "관계를 추가했습니다")}
                    onRemove={(id) => run(() => api(`/api/admin/themes/${d.theme.id}/relations/${id}`, { method: "DELETE" }), "관계를 지웠습니다")}
                    onMerge={(body) => run(() => post(`/api/admin/themes/${d.theme.id}/merge`, body), "병합했습니다")}
                    onSplit={(body) => run(() => post(`/api/admin/themes/${d.theme.id}/split`, body), "분리했습니다")} />
                </Section>
              )}

              <Section title="구성 변경 이력" aside="최근 100건">
                {d.history.length === 0 ? <p className="text-sm text-muted">이력이 없습니다.</p> : (
                  <Table head={["시각", "변경", "종목", "사유", "작업자"]}>
                    {d.history.map((h) => (
                      <tr key={h.id} className="border-b border-line/60">
                        <td className="whitespace-nowrap py-1.5 pr-3 text-xs">{fmtDate(h.created_at)}</td>
                        <td className="whitespace-nowrap pr-3">{ACTIONS[h.action] ?? h.action}</td>
                        <td className="whitespace-nowrap pr-3">{h.stock ? `${h.stock[1]} ${h.stock[0]}` : "—"}</td>
                        <td className="pr-3 text-xs">{h.reason}</td>
                        <td className="pr-3 text-xs text-muted">{h.actor}</td>
                      </tr>
                    ))}
                  </Table>
                )}
              </Section>
            </>
          )}
        </div>
      </div>
    </>
  );
}

function matches(n: Node, f: string): boolean {
  return !f || n.name.includes(f) || n.keywords.some((k) => k.includes(f)) || n.children.some((c) => matches(c, f));
}

function TreeList({ nodes, sel, onSel, filter, depth = 0 }: { nodes: Node[]; sel: number | null; onSel: (id: number) => void; filter: string; depth?: number }) {
  return (
    <ul>
      {nodes.filter((n) => matches(n, filter)).map((n) => (
        <li key={n.id}>
          <button onClick={() => onSel(n.id)} style={{ paddingLeft: `${0.75 + depth * 1}rem` }}
            className={`flex w-full items-baseline justify-between gap-2 py-1 pr-3 text-left hover:bg-accent/5 ${sel === n.id ? "bg-accent/10 font-semibold" : ""} ${n.status !== "active" ? "text-muted" : ""}`}>
            <span className="truncate">{n.name}{n.status === "candidate" && " (후보)"}{n.status === "historical" && " (과거)"}</span>
            <span className="text-xs tabular-nums text-muted">{n.stock_count}</span>
          </button>
          {n.children.length > 0 && <TreeList nodes={n.children} sel={sel} onSel={onSel} filter={filter} depth={depth + 1} />}
        </li>
      ))}
    </ul>
  );
}

const splitList = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);

function CreateTheme({ flat, labels, onCreate }: { flat: Node[]; labels: Labels; onCreate: (b: object) => Promise<boolean> }) {
  const [name, setName] = useState("");
  const [level, setLevel] = useState(1);
  const [parent, setParent] = useState("");
  const [kw, setKw] = useState("");
  const [status, setStatus] = useState("active");
  const parents = flat.filter((n) => n.level < level);
  return (
    <form className="mt-6 space-y-2 text-sm" onSubmit={async (e) => {
      e.preventDefault();
      if (await onCreate({ name, level, parent_id: level > 1 ? Number(parent) || null : null, keywords: splitList(kw), status })) { setName(""); setKw(""); }
    }}>
      <h3 className="font-semibold">새 테마</h3>
      <input value={name} onChange={(e) => setName(e.target.value)} placeholder="이름" className={`${input} w-full`} aria-label="새 테마 이름" required />
      <div className="flex gap-2">
        <select value={level} onChange={(e) => setLevel(Number(e.target.value))} className={input} aria-label="단계">
          {Object.entries(labels.levels).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
        <select value={status} onChange={(e) => setStatus(e.target.value)} className={input} aria-label="상태">
          {Object.entries(labels.statuses).filter(([k]) => k !== "merged").map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </div>
      {level > 1 && (
        <select value={parent} onChange={(e) => setParent(e.target.value)} className={`${input} w-full`} aria-label="상위 테마" required>
          <option value="">상위 테마 선택</option>
          {parents.map((p) => <option key={p.id} value={p.id}>{"　".repeat(p.level - 1)}{p.name}</option>)}
        </select>
      )}
      <input value={kw} onChange={(e) => setKw(e.target.value)} placeholder="키워드(쉼표로 구분)" className={`${input} w-full`} aria-label="키워드" />
      <Button type="submit" variant="primary">만들기</Button>
    </form>
  );
}

function EditTheme({ d, labels, onSave }: { d: Detail; labels: Labels; onSave: (b: object) => Promise<boolean> }) {
  const [name, setName] = useState(d.theme.name);
  const [status, setStatus] = useState(d.theme.status);
  const [kw, setKw] = useState(d.theme.keywords.join(", "));
  const [aliases, setAliases] = useState(d.theme.aliases.join(", "));
  const [desc, setDesc] = useState(d.theme.description ?? "");
  return (
    <form className="mb-10 mt-5 grid gap-2 text-sm sm:grid-cols-2" onSubmit={(e) => { e.preventDefault(); onSave({ name, status, keywords: splitList(kw), aliases: splitList(aliases), description: desc }); }}>
      <label className="grid gap-1"><span className="text-xs text-muted">이름</span><input value={name} onChange={(e) => setName(e.target.value)} className={input} /></label>
      <label className="grid gap-1"><span className="text-xs text-muted">상태</span>
        <select value={status} onChange={(e) => setStatus(e.target.value)} className={input}>
          {Object.entries(labels.statuses).filter(([k]) => k !== "merged").map(([k, v]) => <option key={k} value={k}>{v}</option>)}
        </select>
      </label>
      <label className="grid gap-1"><span className="text-xs text-muted">키워드(자동 분류에 사용)</span><input value={kw} onChange={(e) => setKw(e.target.value)} className={input} /></label>
      <label className="grid gap-1"><span className="text-xs text-muted">다른 이름</span><input value={aliases} onChange={(e) => setAliases(e.target.value)} className={input} /></label>
      <label className="grid gap-1 sm:col-span-2"><span className="text-xs text-muted">설명</span><textarea value={desc} onChange={(e) => setDesc(e.target.value)} rows={2} className={input} /></label>
      <div><Button type="submit">저장</Button></div>
    </form>
  );
}

function LinkForm({ labels, onLink, onEvidence }: { labels: Labels; onLink: (b: object) => Promise<boolean>; onEvidence: (b: object) => Promise<boolean> }) {
  const [code, setCode] = useState("");
  const [look, setLook] = useState<Lookup | null>(null);
  const [lookErr, setLookErr] = useState<string | null>(null);
  const [rel, setRel] = useState("direct");
  const [score, setScore] = useState("");
  const [why, setWhy] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [sec, setSec] = useState("");
  const [excerpt, setExcerpt] = useState("");

  async function find() {
    setLook(null); setReport(null); setLookErr(null);
    try {
      const l = await api<Lookup>(`/api/admin/themes/stock-lookup?code=${encodeURIComponent(code.trim())}`);
      setLook(l);
      if (l.business_report) {
        const r = await api<Report>(`/api/admin/business-reports/${l.business_report.id}`);
        setReport(r);
        setSec(r.sections.find((s) => s.key === "overview")?.key ?? r.sections[0]?.key ?? "");
      }
    } catch (e) { setLookErr(e instanceof Error ? e.message : String(e)); }
  }
  const secText = report?.sections.find((s) => s.key === sec)?.text ?? "";

  return (
    <div className="mt-5 rounded border border-line bg-white p-4 text-sm">
      <h3 className="font-semibold">종목 연결</h3>
      <form className="mt-2 flex flex-wrap gap-2" onSubmit={(e) => { e.preventDefault(); find(); }}>
        <input value={code} onChange={(e) => setCode(e.target.value)} placeholder="종목코드" className={`${input} w-32`} aria-label="종목코드" required />
        <Button type="submit">찾기</Button>
        {lookErr && <span className="self-center text-xs text-up">{lookErr}</span>}
      </form>
      {look && (
        <>
          <p className="mt-2 text-xs text-muted">
            <b className="text-ink">{look.name}</b> {look.code} · {look.market} · 기존 테마 {look.themes.map((t) => t.theme.name).join(", ") || "없음"} ·
            사업보고서 {look.business_report ? `${look.business_report.report_name} (${look.business_report.rcept_date})` : "없음"}
          </p>
          <form className="mt-3 grid gap-2 sm:grid-cols-[auto_auto_1fr_auto]" onSubmit={(e) => {
            e.preventDefault();
            onLink({ code: look.code, relation_type: rel, relevance_score: score === "" ? null : Number(score), rationale: why });
          }}>
            <select value={rel} onChange={(e) => setRel(e.target.value)} className={input} aria-label="관계 유형">
              {Object.entries(labels.relation_types).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <input value={score} onChange={(e) => setScore(e.target.value)} type="number" min={0} max={100} placeholder="관련성(선택)" className={`${input} w-28`} aria-label="관련성 점수" />
            <input value={why} onChange={(e) => setWhy(e.target.value)} placeholder="연결 이유" className={input} aria-label="연결 이유" />
            <Button type="submit" variant="primary">연결</Button>
          </form>
          <p className="mt-1 text-xs text-muted">유효 기간은 오늘부터 {labels.default_valid_days}일. 점수를 비우면 ‘미평가’로 남습니다.</p>

          {report && report.sections.length > 0 && (
            <div className="mt-4 border-t border-line pt-3">
              <h4 className="text-xs font-semibold">사업보고서 근거 등록</h4>
              <select value={sec} onChange={(e) => setSec(e.target.value)} className={`${input} mt-2`} aria-label="보고서 항목">
                {report.sections.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
              </select>
              <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap rounded bg-paper p-2 font-sans text-xs leading-relaxed">{secText}</pre>
              <form className="mt-2 flex flex-wrap gap-2" onSubmit={async (e) => {
                e.preventDefault();
                if (await onEvidence({ code: look.code, source_type: "business_report", report_id: look.business_report?.id, section_key: sec, excerpt })) setExcerpt("");
              }}>
                <textarea value={excerpt} onChange={(e) => setExcerpt(e.target.value)} rows={2} placeholder="위 원문에서 근거 문장을 그대로 복사해 붙이세요" className={`${input} min-w-0 flex-1`} aria-label="근거 문장" required />
                <Button type="submit">근거 등록</Button>
              </form>
            </div>
          )}
        </>
      )}
    </div>
  );
}

function Relations({ d, flat, labels, onAdd, onRemove, onMerge, onSplit }: {
  d: Detail; flat: Node[]; labels: Labels;
  onAdd: (b: object) => Promise<boolean>; onRemove: (id: number) => Promise<boolean>;
  onMerge: (b: object) => Promise<boolean>; onSplit: (b: object) => Promise<boolean>;
}) {
  const others = flat.filter((n) => n.id !== d.theme.id);
  const [other, setOther] = useState("");
  const [rtype, setRtype] = useState("related");
  const [target, setTarget] = useState("");
  const [reason, setReason] = useState("");
  const [splitName, setSplitName] = useState("");
  const [picked, setPicked] = useState<string[]>([]);
  const opt = others.map((n) => <option key={n.id} value={n.id}>{"　".repeat(n.level - 1)}{n.name}</option>);
  return (
    <div className="grid gap-6 text-sm xl:grid-cols-3 [&>div]:min-w-0">
      <div>
        <h3 className="font-semibold">유사·연관 테마</h3>
        <ul className="mt-2 space-y-1">
          {d.relations.length === 0 && <li className="text-muted">없음</li>}
          {d.relations.map((r) => (
            <li key={r.id} className="flex items-center justify-between gap-2">
              <span>{r.theme.name} <span className="text-xs text-muted">{labels.theme_relations[r.relation_type]}</span></span>
              <Button variant="ghost" onClick={() => onRemove(r.id)}>삭제</Button>
            </li>
          ))}
        </ul>
        <form className="mt-2 grid gap-2" onSubmit={(e) => { e.preventDefault(); onAdd({ other_id: Number(other), relation_type: rtype }); }}>
          <select value={other} onChange={(e) => setOther(e.target.value)} className={`${input} w-full min-w-0`} aria-label="관계 테마" required><option value="">테마 선택</option>{opt}</select>
          <div className="flex gap-2">
            <select value={rtype} onChange={(e) => setRtype(e.target.value)} className={`${input} w-full min-w-0`} aria-label="관계 종류">
              {Object.entries(labels.theme_relations).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </select>
            <Button type="submit">추가</Button>
          </div>
        </form>
      </div>
      <div>
        <h3 className="font-semibold">다른 테마로 병합</h3>
        <p className="mt-1 text-xs text-muted">연결 종목·근거·하위 테마가 대상으로 옮겨지고, 이 테마는 ‘병합됨’으로 남습니다.</p>
        <form className="mt-2 grid gap-2" onSubmit={(e) => {
          e.preventDefault();
          const t = others.find((n) => String(n.id) === target);
          if (t && window.confirm(`「${d.theme.name}」을(를) 「${t.name}」(으)로 병합할까요?`)) onMerge({ target_id: Number(target), reason });
        }}>
          <select value={target} onChange={(e) => setTarget(e.target.value)} className={`${input} w-full min-w-0`} aria-label="병합 대상" required><option value="">대상 테마</option>{opt}</select>
          <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="사유" className={`${input} w-full min-w-0`} aria-label="병합 사유" />
          <div><Button type="submit">병합</Button></div>
        </form>
      </div>
      <div>
        <h3 className="font-semibold">일부 종목 분리</h3>
        {d.stocks.length === 0 ? <p className="mt-1 text-xs text-muted">연결 종목이 있어야 분리할 수 있습니다.</p> : (
          <form className="mt-2 grid gap-2" onSubmit={(e) => { e.preventDefault(); onSplit({ name: splitName, codes: picked }); }}>
            <input value={splitName} onChange={(e) => setSplitName(e.target.value)} placeholder="새 테마 이름" className={`${input} w-full min-w-0`} aria-label="새 테마 이름" required />
            <div className="max-h-32 overflow-auto">
              {d.stocks.map((s) => (
                <label key={s.code} className="flex items-center gap-2 text-xs">
                  <input type="checkbox" checked={picked.includes(s.code)} onChange={(e) => setPicked(e.target.checked ? [...picked, s.code] : picked.filter((c) => c !== s.code))} />
                  {s.name} {s.code}
                </label>
              ))}
            </div>
            <div><Button type="submit" disabled={picked.length === 0}>분리</Button></div>
          </form>
        )}
      </div>
    </div>
  );
}
