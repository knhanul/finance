"use client";

import { useEffect } from "react";

// 운영 빌드에서만 서비스 워커를 등록한다(개발 중 캐시로 인한 혼란 방지).
export function ServiceWorkerRegister() {
  useEffect(() => {
    if (process.env.NODE_ENV !== "production" || !("serviceWorker" in navigator)) return;
    navigator.serviceWorker.register("/sw.js", { scope: "/", updateViaCache: "none" }).catch(() => {
      // 등록 실패는 기능 저하일 뿐이므로 조용히 넘어간다.
    });
  }, []);
  return null;
}
