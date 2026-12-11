import Link from "next/link";

// v0.1 단계: 공개 화면은 준비 중. 실제 데이터가 아닌 샘플 수치를 보여주지 않는다.
export default function Home() {
  return (
    <main className="mx-auto w-full max-w-3xl px-6 py-24">
      <p className="text-sm tracking-widest text-muted">NUNI FINANCE</p>
      <h1 className="mt-3 font-serif text-4xl font-semibold">이야기가 있는 금융</h1>
      <p className="mt-4 text-lg text-muted">숫자 너머의 이야기를 읽다.</p>
      <div className="mt-12 border-t border-line pt-8 text-[15px] leading-7">
        <p>
          지금은 금융 데이터 기반(v0.1)을 구축하는 단계입니다. 수집과 검증이 끝난 데이터로
          &lsquo;오늘의 금융 이야기&rsquo;를 준비하고 있습니다.
        </p>
        <p className="mt-2 text-muted">초기에는 관리자 인증이 필요한 비공개 서비스로 운영합니다.</p>
      </div>
      <Link href="/admin" className="mt-10 inline-block border-b border-ink pb-0.5 text-sm">
        관리자 화면 →
      </Link>
    </main>
  );
}
