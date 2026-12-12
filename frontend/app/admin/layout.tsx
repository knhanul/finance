import { Suspense } from "react";
import { AdminShell } from "@/components/admin-shell";

// 동적 경로(/admin/ai/[id] 등)의 클라이언트 URL 훅은 Suspense 경계가 필요하다(Next 16 cacheComponents).
export default function AdminLayout({ children }: LayoutProps<"/admin">) {
  return (
    <Suspense fallback={null}>
      <AdminShell>{children}</AdminShell>
    </Suspense>
  );
}
