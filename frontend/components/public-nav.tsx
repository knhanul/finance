"use client";

import Link from "next/link";
import { useEffect, useRef } from "react";

// 모바일: 한 줄 가로 스크롤(현재 메뉴가 보이도록 자동 이동). md 이상: 줄바꿈 메뉴.
export function PublicNav({ items, active }: { items: { href: string; label: string }[]; active: string }) {
  const ref = useRef<HTMLAnchorElement>(null);
  useEffect(() => {
    ref.current?.scrollIntoView({ block: "nearest", inline: "center" });
  }, [active]);
  return (
    <nav aria-label="주요 메뉴" className="relative -mx-5 md:mx-0">
      <div className="no-scrollbar flex gap-x-1 overflow-x-auto px-3 text-sm md:flex-wrap md:gap-x-4 md:gap-y-1 md:overflow-visible md:px-0">
        {items.map((n) => {
          const on = active === n.href;
          return (
            <Link
              key={n.href}
              href={n.href}
              ref={on ? ref : undefined}
              aria-current={on ? "page" : undefined}
              className={`shrink-0 whitespace-nowrap px-2 py-2 md:px-0 md:py-0 md:pb-1 ${on ? "border-b-2 border-ink font-semibold" : "text-muted hover:text-ink"}`}
            >
              {n.label}
            </Link>
          );
        })}
      </div>
      <span aria-hidden className="pointer-events-none absolute inset-y-0 right-0 w-8 bg-gradient-to-l from-paper to-transparent md:hidden" />
    </nav>
  );
}
