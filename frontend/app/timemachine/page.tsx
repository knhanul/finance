import { Suspense } from "react";
import { TimeMachineView } from "@/components/timemachine-view";

export default function TimeMachinePage() {
  return (
    <Suspense fallback={null}>
      <TimeMachineView />
    </Suspense>
  );
}
