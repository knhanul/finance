import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "이야기가 있는 금융",
  description: "숫자 너머의 이야기를 읽다.",
  robots: { index: false, follow: false }, // 초기 비공개 서비스
};

export default function RootLayout({ children }: LayoutProps<"/">) {
  return (
    <html lang="ko" className="h-full antialiased">
      <body className="min-h-full flex flex-col">{children}</body>
    </html>
  );
}
