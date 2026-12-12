"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { ErrorNote, PageHeader, Status, Table } from "@/components/ui";
import { api, fmtDate } from "@/lib/api";

type Row = { id: number; label: string; title: string; status: string; validation_passed: boolean; data_as_of: string | null; created_at: string; published_at: string | null };

export default function StoriesAdmin() {
  const [rows, setRows] = useState<Row[]>([]);
  const [filter, setFilter] = useState("");
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Row[]>(`/api/admin/stories${filter ? `?status=${filter}` : ""}`).then(setRows).catch((e) => setError(e.message));
  }, [filter]);
  return (
    <div>
      <PageHeader title="콘텐츠 발행" desc="AI 해설은 자동 검증을 거쳐 검토 대기(통과) 또는 검증 보류(실패)로 들어옵니다. 공개 권한이 확인된 데이터만 게시할 수 있습니다."
        actions={
          <select className="rounded border border-line bg-white px-2 py-1 text-sm" value={filter} onChange={(e) => setFilter(e.target.value)}>
            <option value="">전체</option>
            {["draft", "held", "published", "unpublished", "rejected"].map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        } />
      <ErrorNote error={error} />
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
