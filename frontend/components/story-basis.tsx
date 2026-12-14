import type { StoryCard } from "@/lib/public";

/** 오늘의 금융 이야기의 기준·상태 표시. 장중·장 마감 이야기는 잠정 수치라 항상 함께 보여 준다. */
export function StoryBasis({ story }: { story: Pick<StoryCard, "state" | "basis_label"> }) {
  if (!story.basis_label) return null;
  const tone = story.state === "confirmed" ? "border-line text-muted" : "border-accent text-accent";
  return (
    <span className={`inline-block rounded border bg-white px-2 py-0.5 text-xs font-medium ${tone}`}>
      {story.basis_label}
    </span>
  );
}

export const LIVE_NOTE: Record<string, string> = {
  intraday: "장중 잠정 수치로 쓴 이야기입니다. 장 마감 뒤, 그리고 다음 영업일 확정 시세로 다시 정리됩니다.",
  close: "장 마감 직후 잠정 수치로 쓴 이야기입니다. 다음 영업일 확정 시세가 들어오면 확정 이야기로 바뀝니다.",
};
