"use client";

import { useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Status, Table } from "@/components/ui";
import { api, fmtBytes } from "@/lib/api";

type Storage = {
  data_root: string;
  local_disk: { total: number; used: number; free: number } | null;
  postgres_bytes: number;
  nas: { configured: boolean };
  sync_status: Record<string, number>;
  datasets: { provider: string; dataset: string; objects: number; raw_bytes: number; stored_bytes: number }[];
};

export default function StoragePage() {
  const [s, setS] = useState<Storage | null>(null);
  const [nas, setNas] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Storage>("/api/admin/storage").then(setS).catch((e) => setError(e.message));
  }, []);

  async function check() {
    const r = await api<{ ok: boolean; status: string | number }>("/api/admin/storage/nas/check", { method: "POST" });
    setNas(r.ok ? "NAS 연결 정상" : `NAS 연결 실패 (${r.status})`);
  }

  return (
    <>
      <PageHeader title="저장소" desc="원본 데이터는 서버 로컬 스풀에 먼저 저장되고, NAS(WebDAV)로 동기화됩니다." />
      <ErrorNote error={error} />
      {s && (
        <>
          <Section title="상태">
            <Table head={["항목", "값"]}>
              <tr><td>로컬 스풀 경로</td><td className="font-mono text-xs">{s.data_root}</td></tr>
              <tr><td>로컬 디스크</td><td>{s.local_disk ? `${fmtBytes(s.local_disk.used)} / ${fmtBytes(s.local_disk.total)} (여유 ${fmtBytes(s.local_disk.free)})` : "—"}</td></tr>
              <tr><td>PostgreSQL</td><td>{fmtBytes(s.postgres_bytes)}</td></tr>
              <tr>
                <td>NAS</td>
                <td className="flex items-center gap-3">
                  {s.nas.configured ? "설정됨" : <Status value="not_configured" />}
                  <Button onClick={check}>연결 확인</Button>
                  {nas && <span className="text-sm">{nas}</span>}
                </td>
              </tr>
              <tr>
                <td>NAS 동기화</td>
                <td className="flex flex-wrap gap-2">
                  {Object.entries(s.sync_status).map(([k, v]) => (
                    <span key={k}><Status value={k} /> {v.toLocaleString()}</span>
                  ))}
                </td>
              </tr>
            </Table>
          </Section>
          <Section title="데이터셋별 원본 보관량">
            <Table head={["제공처", "데이터셋", "파일 수", "원본 크기", "저장 크기"]}>
              {s.datasets.map((d) => (
                <tr key={`${d.provider}-${d.dataset}`}>
                  <td>{d.provider}</td>
                  <td>{d.dataset}</td>
                  <td className="tabular-nums">{d.objects.toLocaleString()}</td>
                  <td className="tabular-nums">{fmtBytes(d.raw_bytes)}</td>
                  <td className="tabular-nums">{fmtBytes(d.stored_bytes)}</td>
                </tr>
              ))}
            </Table>
          </Section>
        </>
      )}
    </>
  );
}
