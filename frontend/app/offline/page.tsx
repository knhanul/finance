import Link from "next/link";

export const metadata = { title: "오프라인 · 이야기가 있는 금융" };

// 서비스 워커가 네트워크가 끊겼을 때 보여 주는 화면. 시세나 수치는 캐시해 보여 주지 않는다.
export default function OfflinePage() {
  return (
    <main className="mx-auto flex w-full max-w-md flex-1 flex-col justify-center gap-4 px-6 py-16">
      <h1 className="text-xl font-semibold">연결이 끊겼습니다</h1>
      <p className="text-sm leading-6 text-neutral-600">
        지금은 인터넷에 연결되어 있지 않습니다. 금융 수치는 오래된 값을 보여 주지 않도록 저장해 두지 않으므로,
        연결이 돌아오면 다시 열어 주세요.
      </p>
      <Link href="/" className="text-sm font-medium underline underline-offset-4">
        다시 시도
      </Link>
    </main>
  );
}
