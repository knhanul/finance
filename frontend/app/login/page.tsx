"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Button, ErrorNote } from "@/components/ui";
import { api, setToken } from "@/lib/api";

export default function LoginPage() {
  const router = useRouter();
  const [username, setUsername] = useState("admin");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ access_token: string }>("/api/auth/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
      });
      setToken(r.access_token);
      router.replace("/admin");
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="mx-auto w-full max-w-sm px-6 py-24">
      <p className="text-xs tracking-widest text-muted">NUNI FINANCE · ADMIN</p>
      <h1 className="mt-2 font-serif text-2xl font-semibold">관리자 로그인</h1>
      <form onSubmit={submit} className="mt-8 space-y-4">
        <label className="block text-sm">
          아이디
          <input
            className="mt-1 w-full rounded border border-line bg-white px-3 py-2"
            value={username}
            onChange={(e) => setUsername(e.target.value)}
            autoComplete="username"
          />
        </label>
        <label className="block text-sm">
          비밀번호
          <input
            type="password"
            className="mt-1 w-full rounded border border-line bg-white px-3 py-2"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </label>
        <ErrorNote error={error} />
        <Button variant="primary" type="submit" disabled={busy || !password} className="w-full py-2">
          {busy ? "확인 중…" : "로그인"}
        </Button>
      </form>
    </main>
  );
}
