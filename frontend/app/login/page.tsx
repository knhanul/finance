"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { KakaoLoginButton } from "@/components/kakao-button";
import { loginUrl } from "@/lib/auth";

// 로그인 화면 — 아이디/비밀번호 입력은 없다. 카카오(누니 ID) 로그인만 있다.
const ERRORS: Record<string, string> = {
  access_denied: "카카오 로그인을 취소했습니다.",
  not_configured: "로그인 설정이 아직 끝나지 않았습니다. 관리자에게 알려 주세요.",
  nuni_unavailable: "누니 ID 서버에 연결하지 못했습니다. 잠시 후 다시 시도하세요.",
  state: "로그인 확인 시간이 지났거나 요청이 올바르지 않습니다. 다시 로그인해 주세요.",
  token: "로그인 확인에 실패했습니다. 다시 시도해 주세요.",
  nuni_error: "로그인 중 오류가 발생했습니다. 다시 시도해 주세요.",
};

export default function LoginPage() {
  const [next, setNext] = useState("/");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    // useSearchParams 대신 window.location 을 읽는다(정적 렌더링 유지).
    const q = new URLSearchParams(window.location.search);
    const n = q.get("next") || "/";
    setNext(n.startsWith("/") && !n.startsWith("//") ? n : "/");
    const e = q.get("error");
    if (e) setError(ERRORS[e] ?? ERRORS.nuni_error);
  }, []);

  return (
    <main className="mx-auto w-full max-w-sm px-6 py-24">
      <p className="text-xs tracking-widest text-muted">NUNI FINANCE</p>
      <h1 className="mt-2 font-serif text-2xl font-semibold">로그인</h1>
      <p className="mt-3 text-sm leading-6 text-muted">누니 ID(카카오 계정)로 로그인합니다. 별도 회원가입이나 비밀번호는 필요 없습니다.</p>
      {error && <p className="mt-6 rounded border border-line bg-white px-3 py-2 text-sm text-up">{error}</p>}
      <KakaoLoginButton href={loginUrl(next)} className="mt-8 w-full" />
      <p className="mt-6 text-center text-xs">
        <Link href="/" className="text-muted hover:text-ink">
          첫 화면으로
        </Link>
      </p>
    </main>
  );
}
