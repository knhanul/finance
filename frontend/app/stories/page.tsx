"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { Empty, PublicShell } from "@/components/public";
import { fmtAsOf, publicApi, type StoryCard } from "@/lib/public";

export default function StoriesPage() {
  const [items, setItems] = useState<StoryCard[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    publicApi<StoryCard[]>("/api/public/stories?limit=50").then(setItems).catch((e) => setError(e.message));
  }, []);
  return (
    <PublicShell active="/stories">
      <h1 className="font-serif text-3xl font-semibold">지난 이야기</h1>
      <div className="mt-6">
        {error && <Empty>{error}</Empty>}
        {items?.length === 0 && <Empty>아직 게시된 이야기가 없습니다.</Empty>}
        <ul className="divide-y divide-line">
          {items?.map((s) => (
            <li key={s.id} className="py-4">
              <p className="text-xs text-muted">{s.label} · 데이터 기준 {fmtAsOf(s.data_as_of)}</p>
              <Link href={`/stories/${s.id}`} className="font-serif text-xl font-semibold hover:underline">{s.title}</Link>
              {s.summary && <p className="mt-1 text-sm leading-6 text-muted">{s.summary}</p>}
            </li>
          ))}
        </ul>
      </div>
    </PublicShell>
  );
}
