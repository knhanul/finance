"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Row = { id: number; label: string; title: string; status: string; validation_passed: boolean; data_as_of: string | null; created_at: string; published_at: string | null };

export default function StoriesAdmin() {
  const [rows, setRows] = useState<Row[]>([]);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    api<Row[]>(`/api/admin/stories${filter ? `?status=${filter}` : ""}`).then(setRows).catch((e) => setError(e.message));
  }, [filter, tick]);

  async function revalidateHeld() {
    setError(null);
    setNotice(null);
    setBusy(true);
    try {
      const r = await api<{ checked: number; now_draft: number }>("/api/admin/stories/revalidate-held", { method: "POST", body: "{}" });
      setNotice(`보류 ${r.checked}건을 다시 검증해 ${r.now_draft}건이 게시 대기로 바뀌었습니다. 게시는 각 콘텐츠에서 직접 하세요.`);
      setTick((t) => t + 1);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }
  return (
    <div>
      <PageHeader title="콘텐츠 발행" desc="AI 해설은 자동 검증을 거쳐 검토 대기(통과) 또는 검증 보류(실패)로 들어옵니다. 공개 권한이 확인된 데이터만 게시할 수 있습니다."
        actions={
          <div className="flex items-center gap-2">
          <Button disabled={busy} onClick={revalidateHeld}>보류 콘텐츠 재검증</Button>
          <select className="rounded border border-line bg-white px-2 py-1 text-sm" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">전체</option>
            {["draft", "held", "published", "unpublished", "rejected"].map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
          </div>
        } />
      <ErrorNote error={error} />
      {notice && <p className="my-3 text-sm text-ok">{notice}</p>}
      <Table head={["#", "유형", "제목", "상태", "검증", "기준", "생성", "게시"]}>
        {rows.map((r) => (
          <tr key={r.id}>
            <td>{r.id}</td>
            <td className="whitespace-nowrap">{r.label}</td>
            <td><Link href={`/admin/stories/${r.id}`} className="underline">{r.title}</Link></td>
            <td><Status value={r.status} /></td>
            <td>{r.validation_passed ? <span className="text-ok">통과</span> : <span className="text-up">실패</span>}</td>
            <td className="whitespace-nowrap text-xs">{r.data_as_of?.slice(0, 10)}</td>
            <td className="whitespace-nowrap text-xs">{fmtDate(r.created_at)}</td>
            <td className="whitespace-nowrap text-xs">{fmtDate(r.published_at)}</td>
          </tr>
        ))}
        {rows.length === 0 && <tr><td colSpan={8} className="text-center text-muted">콘텐츠가 없습니다</td></tr>}
      </Table>
    </div>
  );
}
