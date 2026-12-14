"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { KakaoLoginButton } from "@/components/kakao-button";
import { loginUrl, logout, useMe } from "@/lib/auth";

const NAV = [
  { href: "/admin", label: "개요" },
  { href: "/admin/ops", label: "운영 상태" },
  { href: "/admin/providers", label: "데이터 제공처" },
  { href: "/admin/jobs", label: "수집 작업" },
  { href: "/admin/stocks", label: "종목 마스터" },
  { href: "/admin/market", label: "시장 분석" },
  { href: "/admin/leaders", label: "주도주·수급" },
  { href: "/admin/hidden", label: "숨은 상승주" },
  { href: "/admin/backtests", label: "백테스트" },
  { href: "/admin/prediction", label: "예측 연구·가중치" },
  { href: "/admin/business-reports", label: "사업보고서" },
  { href: "/admin/financials", label: "재무" },
  { href: "/admin/themes", label: "테마" },
  { href: "/admin/theme-review", label: "테마 검토" },
  { href: "/admin/theme-scores", label: "테마 온도" },
  { href: "/admin/relations", label: "기업 관계" },
  { href: "/admin/personal", label: "개인화·리포트" },
  { href: "/admin/accuracy", label: "데이터 정확성" },
  { href: "/admin/outlook-news", label: "전망 뉴스 등록" },
  { href: "/admin/ai", label: "AI 작업" },
  { href: "/admin/stories", label: "콘텐츠 발행" },
  { href: "/admin/licenses", label: "데이터 이용 권한" },
  { href: "/admin/license-review", label: "공개 권한 검토" },
  { href: "/admin/history", label: "과거 이력 구축" },
  { href: "/admin/storage", label: "저장소" },
];

export function AdminShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  // 관리자 화면은 누니 ID(카카오)로 로그인했고 서버가 관리자로 판정한 경우에만 연다.
  // (화면 가드는 편의일 뿐이고, 실제 차단은 서버 관리자 API 가 401/403 으로 한다.)
  const me = useMe();

  if (!me) return <p className="px-6 py-24 text-center text-sm text-muted">로그인 상태 확인 중…</p>;

  if (!me.logged_in) {
    return (
      <Gate title="관리자 로그인">
        <p>관리자 화면은 카카오(누니 ID)로 로그인한 관리자만 볼 수 있습니다.</p>
        <KakaoLoginButton href={loginUrl(pathname)} className="mt-6 w-full" />
      </Gate>
    );
  }

  if (!me.is_admin) {
    return (
      <Gate title="관리자 권한이 없습니다">
        <p>{me.nickname}님 계정에는 관리자 권한이 없습니다.</p>
        <p className="mt-2 text-xs">누니 회원 ID: <span className="font-mono">{me.sub}</span></p>
        <div className="mt-6 flex gap-4 text-sm">
          <Link href="/" className="text-accent hover:underline">첫 화면으로</Link>
          <button type="button" className="text-muted hover:text-ink" onClick={() => void logout()}>
            다른 계정으로 로그인
          </button>
        </div>
      </Gate>
    );
  }

  return (
    <div className="flex min-h-full flex-1 flex-col md:flex-row">
      <aside className="border-b border-line bg-white md:w-56 md:shrink-0 md:border-b-0 md:border-r">
        <div className="px-5 py-5">
          <Link href="/" className="font-serif text-lg font-semibold">
            이야기가 있는 금융
          </Link>
          <p className="text-xs text-muted">관리자 · {me.nickname}님</p>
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
            onClick={() => void logout()}
          >
            로그아웃
          </button>
        </nav>
      </aside>
      <main className="min-w-0 flex-1 px-5 py-8 md:px-10">{children}</main>
    </div>
  );
}

function Gate({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <main className="mx-auto w-full max-w-sm px-6 py-24 text-sm leading-6 text-muted">
      <p className="text-xs tracking-widest">NUNI FINANCE · ADMIN</p>
      <h1 className="mt-2 font-serif text-2xl font-semibold text-ink">{title}</h1>
      <div className="mt-4">{children}</div>
    </main>
  );
}
