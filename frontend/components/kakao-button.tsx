// 카카오 로그인 버튼(누니 ID 로 이동). 카카오 디자인 가이드의 노란색을 쓴다.
export function KakaoLoginButton({ href, className = "" }: { href: string; className?: string }) {
  return (
    <a
      href={href}
      className={`inline-flex items-center justify-center gap-2 rounded-md bg-[#FEE500] px-4 py-2.5 text-sm font-semibold text-[#191919] hover:brightness-95 ${className}`}
    >
      <svg aria-hidden="true" width="18" height="18" viewBox="0 0 24 24" fill="#191919">
        <path d="M12 3C6.48 3 2 6.58 2 11c0 2.85 1.86 5.35 4.66 6.77l-.95 3.48c-.08.3.26.54.52.37l4.15-2.75c.53.06 1.07.1 1.62.1 5.52 0 10-3.58 10-8S17.52 3 12 3z" />
      </svg>
      카카오로 로그인
    </a>
  );
}
