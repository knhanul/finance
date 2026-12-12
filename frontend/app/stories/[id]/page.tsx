import { Suspense } from "react";
import { StoryView } from "@/components/story-view";

export default function StoryPage() {
  return (
    <Suspense fallback={null}>
      <StoryView />
    </Suspense>
  );
}
