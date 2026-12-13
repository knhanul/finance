"use client";

import { useEffect, useState } from "react";
import { Button, ErrorNote, PageHeader, Section, Status, Table } from "@/components/ui";
import { api, fmtBytes, fmtDate } from "@/lib/api";

type Storage = {
  data_root: string;
  local_disk: { total: number; used: number; free: number } | null;
  postgres_bytes: number;
  nas: { configured: boolean };
  sync_status: Record<string, number>;
  datasets: { provider: string; dataset: string; objects: number; raw_bytes: number; stored_bytes: number }[];
};

type Backups = {
  backup_dir: string;
  status: string;
  issues: string[];
  latest: { status: string; file: string; size_bytes: number; toc_entries: number; started_at: string; duration_s: number } | null;
  restore_check: { status: string; dump: string; started_at: string; duration_s: number; tables: number; rows: number; count_diffs: unknown[]; missing_tables: string[] } | null;
  dumps: { file: string; size_bytes: number; modified_at: string; has_sha256: boolean; nas_uploaded_at: string | null }[];
  count: number;
  total_bytes: number;
  nas_configured: boolean;
};

export default function StoragePage() {
  const [s, setS] = useState<Storage | null>(null);
  const [b, setB] = useState<Backups | null>(null);
  const [nas, setNas] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    api<Storage>("/api/admin/storage").then(setS).catch((e) => setError(e.message));
    api<Backups>("/api/admin/backups").then(setB).catch((e) => setError(e.message));
  }, []);

  async function check() {
    const r = await api<{ ok: boolean; status: string | number; auth?: string | null }>("/api/admin/storage/nas/check", { method: "POST" });
    const auth = r.auth ? ` · ${r.auth === "digest" ? "Digest" : "Basic"} 인증` : "";
    setNas(r.ok ? `NAS 연결 정상${auth}` : `NAS 연결 실패 (${r.status})${auth}`);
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
          {b && (
            <Section title="DB 백업·복구 테스트">
              <p className="mb-3 text-sm text-muted">
                backup 서비스가 매일 pg_dump 를 만들고(sha256·목록 검증), 매주 임시 DB 에 복원해 테이블·행 수를 대조합니다.
                NAS 복사는 매일 03:00 작업이 합니다. 복원 절차는 운영 매뉴얼을 참고하세요.
              </p>
              <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
                <Status value={b.status} />
                <span>덤프 {b.count}개 · {fmtBytes(b.total_bytes)}</span>
                <span className="font-mono text-xs break-all">{b.backup_dir}</span>
              </div>
              {b.issues.length > 0 && (
                <ul className="mb-3 list-disc pl-5 text-sm text-warn">
                  {b.issues.map((i) => <li key={i}>{i}</li>)}
                </ul>
              )}
              <Table head={["항목", "값"]}>
                <tr>
                  <td>최근 백업</td>
                  <td>
                    {b.latest ? (
                      <span className="flex flex-wrap items-center gap-2">
                        <Status value={b.latest.status} />
                        <span className="font-mono text-xs break-all">{b.latest.file || "—"}</span>
                        <span className="tabular-nums">{fmtBytes(b.latest.size_bytes)} · 목록 {b.latest.toc_entries} · {b.latest.duration_s}초</span>
                      </span>
                    ) : "—"}
                  </td>
                </tr>
                <tr>
                  <td>복구 테스트</td>
                  <td>
                    {b.restore_check ? (
                      <span className="flex flex-wrap items-center gap-2">
                        <Status value={b.restore_check.status} />
                        <span>{fmtDate(b.restore_check.started_at)}</span>
                        <span className="tabular-nums">테이블 {b.restore_check.tables} · 행 {b.restore_check.rows.toLocaleString()} · 차이 {b.restore_check.count_diffs.length} · 누락 {b.restore_check.missing_tables.length}</span>
                      </span>
                    ) : "기록 없음"}
                  </td>
                </tr>
              </Table>
              {b.dumps.length > 0 && (
                <div className="mt-3">
                  <Table head={["파일", "크기", "생성", "NAS"]}>
                    {b.dumps.slice(0, 14).map((d) => (
                      <tr key={d.file}>
                        <td className="font-mono text-xs break-all">{d.file}</td>
                        <td className="tabular-nums">{fmtBytes(d.size_bytes)}</td>
                        <td>{fmtDate(d.modified_at)}</td>
                        <td>{d.nas_uploaded_at ? "복사됨" : b.nas_configured ? "대기" : "—"}</td>
                      </tr>
                    ))}
                  </Table>
                </div>
              )}
            </Section>
          )}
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
