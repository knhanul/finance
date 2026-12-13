"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { loginUrl, logout, useMe } from "@/lib/auth";
import { meApi } from "@/lib/me";

// 공개 화면 머리글 오른쪽의 로그인 상태 표시.
// 비로그인: 카카오 로그인 / 로그인: 닉네임·(관리자만) 관리자 링크·로그아웃
export function AuthMenu() {
  const me = useMe();
  const [unread, setUnread] = useState(0);
  useEffect(() => {
    if (!me?.logged_in) return;
    meApi<{ unread: number }>("/api/me/summary").then((r) => setUnread(r.unread)).catch(() => undefined);
  }, [me]);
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
      <span className="hidden text-ink sm:inline">{me.nickname}님</span>
      <Link href="/me" className="font-semibold text-ink hover:underline">
        내 금융{unread > 0 && <span className="ml-1 rounded-full bg-up px-1.5 text-[10px] font-semibold text-white" aria-label={`읽지 않은 알림 ${unread}개`}>{unread > 99 ? "99+" : unread}</span>}
      </Link>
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
