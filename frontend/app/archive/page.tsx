import Link from "next/link";
import { PublicShell } from "@/components/public";

const ITEMS = [
  { href: "/timemachine", title: "금융 타임머신", desc: "날짜를 고르면 그날의 시장·주도주·테마·경제 지표·해설을 당시 저장된 결과로 다시 보여주고, 그 뒤에 일어난 일을 따로 보여줍니다." },
];

export default function ArchivePage() {
  return (
    <PublicShell active="/archive">
      <h1 className="font-serif text-3xl font-semibold">금융 아카이브</h1>
      <p className="mt-2 max-w-3xl text-sm leading-6 text-muted">매일 계산해 저장한 시장 기록입니다. 지난 기록을 그때 기준으로 다시 보고, 지금과 비슷했던 때를 찾아봅니다.</p>
      <ul className="mt-8 grid gap-4 md:grid-cols-2">
        {ITEMS.map((i) => (
          <li key={i.href}>
            <Link href={i.href} className="block h-full rounded border border-line p-5 hover:border-ink">
              <p className="font-serif text-xl font-semibold">{i.title}</p>
              <p className="mt-2 text-sm leading-6 text-muted">{i.desc}</p>
            </Link>
          </li>
        ))}
      </ul>
    </PublicShell>
  );
}
