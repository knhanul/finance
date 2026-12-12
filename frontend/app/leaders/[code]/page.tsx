import { Suspense } from "react";
import { LeaderStockView } from "@/components/leader-stock-view";

export default function LeaderStockPage() {
  return (
    <Suspense fallback={null}>
      <LeaderStockView />
    </Suspense>
  );
}
