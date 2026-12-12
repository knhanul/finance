import Link from "next/link";
import type { ReactNode } from "react";
import { AuthMenu } from "@/components/auth-menu";
import { num } from "@/lib/public";

const NAV = [
  { href: "/", label: "오늘의 금융" },
  { href: "/market", label: "시장의 흐름" },
  { href: "/leaders", label: "시장 주도주" },
  { href: "/themes", label: "테마" },
  { href: "/hidden", label: "숨은 상승주" },
  { href: "/flows", label: "돈의 흐름" },
  { href: "/macro", label: "경제 이야기" },
  { href: "/archive", label: "금융 아카이브" },
  { href: "/reports", label: "리포트" },
  { href: "/stories", label: "지난 이야기" },
];

export function PublicShell({ active, children }: { active: string; children: ReactNode }) {
  return (
    <div className="flex min-h-full flex-1 flex-col">
      <header className="border-b border-line">
        <div className="mx-auto flex w-full max-w-5xl flex-wrap items-end justify-between gap-3 px-5 py-5">
          <Link href="/" className="block">
            <span className="block text-[11px] tracking-[0.2em] text-muted">NUNI FINANCE</span>
            <span className="font-serif text-2xl font-semibold">이야기가 있는 금융</span>
          </Link>
          <div className="flex flex-col items-end gap-2">
          <AuthMenu />
          <nav className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
            {NAV.map((n) => (
              <Link
                key={n.href}
                href={n.href}
                className={active === n.href ? "border-b-2 border-ink pb-1 font-semibold" : "pb-1 text-muted hover:text-ink"}
              >
                {n.label}
              </Link>
            ))}
          </nav>
          </div>
        </div>
      </header>
      <main className="mx-auto w-full max-w-5xl flex-1 px-5 py-8">{children}</main>
      <footer className="border-t border-line">
        <div className="mx-auto max-w-5xl space-y-1 px-5 py-6 text-xs leading-5 text-muted">
          <p>이 사이트의 내용은 정보 제공 목적이며 특정 종목의 매수·매도를 권유하지 않습니다. 투자 판단과 책임은 이용자에게 있습니다.</p>
          <p>AI 해설은 프로그램이 계산한 데이터를 바탕으로 작성되며, 자동 검증과 관리자 확인을 거쳐 게시됩니다. 원인 설명은 확인된 출처가 있는 경우에만 싣습니다.</p>
        </div>
      </footer>
    </div>
  );
}

/** 상승 빨강▲ / 하락 파랑▼ — 색상과 기호를 함께 쓴다. */
export function Change({ value, unit = "%", digits = 2 }: { value: number | null | undefined; unit?: string; digits?: number }) {
  if (value == null) return <span className="text-muted">—</span>;
  if (value > 0) return <span className="text-up">▲ {num(value, digits)}{unit}</span>;
  if (value < 0) return <span className="text-down">▼ {num(Math.abs(value), digits)}{unit}</span>;
  return <span className="text-muted">― 0{unit}</span>;
}

export function BlockedNote({ message, datasets }: { message: string; datasets?: string[] }) {
  return (
    <div className="rounded border border-dashed border-line px-4 py-5 text-sm text-muted">
      <p>{message}</p>
      {datasets && datasets.length > 0 && <p className="mt-1 text-xs">대상: {datasets.join(", ")}</p>}
    </div>
  );
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="rounded border border-dashed border-line px-4 py-5 text-sm text-muted">{children}</p>;
}

export function H2({ children, aside }: { children: ReactNode; aside?: ReactNode }) {
  return (
    <div className="mb-3 flex items-baseline justify-between gap-3 border-b border-line pb-2">
      <h2 className="font-serif text-xl font-semibold">{children}</h2>
      {aside && <div className="text-xs text-muted">{aside}</div>}
    </div>
  );
}
