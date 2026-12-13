"use client";

import type { ReactNode } from "react";

export function PageHeader({ title, desc, actions }: { title: string; desc?: string; actions?: ReactNode }) {
  return (
    <header className="mb-8 flex flex-wrap items-end justify-between gap-4 border-b border-line pb-5">
      <div>
        <h1 className="font-serif text-2xl font-semibold">{title}</h1>
        {desc && <p className="mt-1.5 max-w-2xl text-sm text-muted">{desc}</p>}
      </div>
      {actions}
    </header>
  );
}

const TONES: Record<string, string> = {
  ok: "text-ok border-ok/30 bg-ok/5",
  warn: "text-warn border-warn/30 bg-warn/5",
  error: "text-up border-up/30 bg-up/5",
  muted: "text-muted border-line bg-white",
  info: "text-accent border-accent/30 bg-accent/5",
};

export function Badge({ tone = "muted", children }: { tone?: keyof typeof TONES; children: ReactNode }) {
  return (
    <span className={`inline-flex items-center rounded border px-1.5 py-0.5 text-xs font-medium ${TONES[tone]}`}>
      {children}
    </span>
  );
}

export function statusTone(s: string | null | undefined): keyof typeof TONES {
  switch (s) {
    case "ok":
    case "succeeded":
    case "synced":
    case "allowed":
    case "verified":
    case "completed":
    case "published":
      return "ok";
    case "running":
    case "queued":
    case "pending":
    case "leased":
    case "draft":
      return "info";
    case "failed":
    case "error":
    case "auth_failed":
    case "denied":
    case "mismatch":
    case "held":
    case "rejected":
      return "error";
    case "not_configured":
    case "conditional":
    case "unverified":
    case "warning":
    case "paused":
    case "unconfirmed":
      return "warn";
    default:
      return "muted";
  }
}

export const STATUS_LABEL: Record<string, string> = {
  ok: "정상",
  not_configured: "키 미설정",
  auth_failed: "인증 실패",
  failed: "실패",
  error: "오류",
  unknown: "미확인",
  queued: "대기",
  running: "실행 중",
  succeeded: "완료",
  cancelled: "취소",
  allowed: "허용",
  conditional: "조건부",
  denied: "불가",
  unverified: "미확인",
  pending: "전송 대기",
  synced: "NAS 저장",
  disabled: "NAS 미설정",
  leased: "AI 처리 중",
  completed: "완료",
  draft: "검토 대기",
  held: "검증 보류",
  published: "게시됨",
  unpublished: "게시 중단",
  rejected: "반려",
  warning: "주의",
  external: "외부 수집",
  unconfirmed: "미확인 종목",
  paused: "일시정지",
};

export function Status({ value }: { value: string | null | undefined }) {
  const v = value ?? "unknown";
  return <Badge tone={statusTone(v)}>{STATUS_LABEL[v] ?? v}</Badge>;
}

export function Button({
  children,
  variant = "default",
  ...props
}: React.ButtonHTMLAttributes<HTMLButtonElement> & { variant?: "default" | "primary" | "ghost" }) {
  const styles = {
    default: "border border-line bg-white hover:border-ink",
    primary: "border border-ink bg-ink text-white hover:bg-black",
    ghost: "text-accent hover:underline",
  }[variant];
  return (
    <button
      {...props}
      className={`rounded px-3 py-1.5 text-sm transition disabled:cursor-not-allowed disabled:opacity-40 ${styles} ${props.className ?? ""}`}
    >
      {children}
    </button>
  );
}

export function ErrorNote({ error }: { error: string | null }) {
  if (!error) return null;
  return <p className="my-4 rounded border border-up/30 bg-up/5 px-3 py-2 text-sm text-up">{error}</p>;
}

export function Section({ title, children, aside }: { title: string; children: ReactNode; aside?: ReactNode }) {
  return (
    <section className="mb-10">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-base font-semibold">{title}</h2>
        {aside}
      </div>
      {children}
    </section>
  );
}

export function Table({ head, children }: { head: ReactNode[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto border-y border-line bg-white">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-line text-left text-xs text-muted">
            {head.map((h, i) => (
              <th key={i} className="whitespace-nowrap px-3 py-2 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody className="[&_td]:px-3 [&_td]:py-2 [&_tr]:border-b [&_tr]:border-line/70 [&_tr:last-child]:border-0">
          {children}
        </tbody>
      </table>
    </div>
  );
}
