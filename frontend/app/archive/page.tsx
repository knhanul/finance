import Link from "next/link";
import { PublicShell } from "@/components/public";

const ITEMS = [
  { href: "/similar", title: "과거 유사 시장", desc: "지금과 최근 수익률·상승 종목 비율·변동성·고점 대비 하락폭이 비슷했던 과거 날짜를 찾고, 그 뒤 시장의 흐름을 보여줍니다. 예측이 아닙니다." },
  { href: "/timemachine", title: "금융 타임머신", desc: "날짜를 고르면 그날의 시장·주도주·테마·경제 지표·해설을 당시 저장된 결과로 다시 보여주고, 그 뒤에 일어난 일을 따로 보여줍니다." },
  { href: "/history", title: "주도주·테마 변화 역사", desc: "달마다·주마다 저장된 주도주 순위와 테마 온도로 시장의 관심이 어디서 어디로 옮겨 갔는지, 오래 머문 종목과 테마는 무엇인지 봅니다." },
  { href: "/longterm", title: "장기 데이터 분석", desc: "해마다·달마다 시장 수익률과 최대 낙폭, 경제 지표와 함께 움직인 정도(상관관계)를 봅니다." },
  { href: "/graph", title: "금융 지식 그래프", desc: "종목·테마·업종과 승인된 기업 관계(계열회사·출자 등)를 한 장의 관계도로 잇습니다. 노드를 누르면 그 중심으로 다시 그립니다." },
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
