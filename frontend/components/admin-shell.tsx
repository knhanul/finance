"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { getToken, setToken } from "@/lib/api";

const NAV = [
  { href: "/admin", label: "개요" },
  { href: "/admin/providers", label: "데이터 제공처" },
  { href: "/admin/jobs", label: "수집 작업" },
  { href: "/admin/stocks", label: "종목 마스터" },
  { href: "/admin/market", label: "시장 분석" },
  { href: "/admin/leaders", label: "주도주·수급" },
  { href: "/admin/business-reports", label: "사업보고서" },
  { href: "/admin/themes", label: "테마" },
  { href: "/admin/ai", label: "AI 작업" },
  { href: "/admin/stories", label: "콘텐츠 발행" },
  { href: "/admin/licenses", label: "데이터 이용 권한" },
  { href: "/admin/storage", label: "저장소" },
];

export function AdminShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const [ready, setReady] = useState(false);

  useEffect(() => {
    if (!getToken()) router.replace("/login");
    else setReady(true);
  }, [router]);

  if (!ready) return null;

  return (
    <div className="flex min-h-full flex-1 flex-col md:flex-row">
      <aside className="border-b border-line bg-white md:w-56 md:shrink-0 md:border-b-0 md:border-r">
        <div className="px-5 py-5">
          <Link href="/" className="font-serif text-lg font-semibold">
            이야기가 있는 금융
          </Link>
          <p className="text-xs text-muted">관리자 · v0.3</p>
        </div>
        <nav className="flex gap-1 overflow-x-auto px-3 pb-3 md:flex-col md:overflow-visible">
          {NAV.map((n) => {
            const active = n.href === "/admin" ? pathname === "/admin" : pathname.startsWith(n.href);
            return (
              <Link
                key={n.href}
                href={n.href}
                className={`whitespace-nowrap rounded px-3 py-2 text-sm ${
                  active ? "bg-paper font-semibold text-ink" : "text-muted hover:text-ink"
                }`}
              >
                {n.label}
              </Link>
            );
          })}
          <button
            className="whitespace-nowrap rounded px-3 py-2 text-left text-sm text-muted hover:text-ink md:mt-6"
            onClick={() => {
              setToken(null);
              router.replace("/login");
            }}
          >
            로그아웃
          </button>
        </nav>
      </aside>
      <main className="min-w-0 flex-1 px-5 py-8 md:px-10">{children}</main>
    </div>
  );
}
