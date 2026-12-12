"use client";

import Link from "next/link";
import { loginUrl, logout, useMe } from "@/lib/auth";

// 공개 화면 머리글 오른쪽의 로그인 상태 표시.
// 비로그인: 카카오 로그인 / 로그인: 닉네임·(관리자만) 관리자 링크·로그아웃
export function AuthMenu() {
  const me = useMe();
  if (!me) return <span className="text-xs text-muted">&nbsp;</span>;
  if (!me.logged_in) {
    return (
      <a href={loginUrl()} className="rounded bg-[#FEE500] px-2.5 py-1 text-xs font-semibold text-[#191919] hover:brightness-95">
        카카오 로그인
      </a>
    );
  }
  return (
    <div className="flex items-center gap-3 text-xs text-muted">
      <span className="text-ink">{me.nickname}님</span>
      {me.is_admin && (
        <Link href="/admin" className="font-semibold text-accent hover:underline">
          관리자
        </Link>
      )}
      <button type="button" className="hover:text-ink" onClick={() => void logout()}>
        로그아웃
      </button>
    </div>
  );
}
