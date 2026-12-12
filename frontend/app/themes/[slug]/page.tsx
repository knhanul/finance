import { Suspense } from "react";
import { ThemeView } from "@/components/theme-view";

export default function ThemePage() {
  return (
    <Suspense fallback={null}>
      <ThemeView />
    </Suspense>
  );
}
