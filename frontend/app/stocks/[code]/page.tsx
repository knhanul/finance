import { Suspense } from "react";
import { StockView } from "@/components/stock-view";

export default function StockPage() {
  return (
    <Suspense fallback={null}>
      <StockView />
    </Suspense>
  );
}
