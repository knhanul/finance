import type { MetadataRoute } from "next";

// 모바일 PWA: 홈 화면에 추가하면 앱처럼 열린다. 푸시 알림은 아직 제공하지 않는다.
export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "이야기가 있는 금융",
    short_name: "누니 금융",
    description: "숫자 너머의 이야기를 읽다.",
    lang: "ko",
    start_url: "/",
    scope: "/",
    display: "standalone",
    background_color: "#fbfaf7",
    theme_color: "#1c1c1a",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
