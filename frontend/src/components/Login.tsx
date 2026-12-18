import { useState } from "react";
import { api, type SessionUser } from "../lib/api";
import type { Brand } from "../lib/types";

type Props = {
  brand: Brand;
  onSignedIn: (user: SessionUser) => void;
  notice?: string | null;
};

export default function Login({ brand, onSignedIn, notice }: Props) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const user = await api.login(email.trim(), password);
      onSignedIn(user);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-full items-center justify-center bg-slate-50 px-4">
      <form
        onSubmit={submit}
        className="w-full max-w-sm rounded-lg border border-slate-200 bg-white p-6 shadow-sm"
      >
        {brand.has_logo && brand.logo_url && (
          <img
            src={brand.logo_url}
            alt={`${brand.name} Logo`}
            className="mb-3 h-10 max-w-[180px] object-contain"
          />
        )}
        <h1 className="text-[15px] font-semibold text-ink-900">{brand.name}</h1>
        <p className="mt-1 text-[12px] text-ink-400">{brand.tagline}</p>

        {notice && (
          <p className="mt-4 rounded border border-amber-200 bg-amber-50 px-3 py-2 text-[11px] leading-relaxed text-amber-700">
            {notice}
          </p>
        )}

        <label className="mt-5 block text-[11px] font-medium text-ink-600">
          邮箱
          <input
            type="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            autoComplete="username"
            required
            className="mt-1 w-full rounded border border-slate-200 px-3 py-2 text-[13px] outline-none focus:border-accent-400"
          />
        </label>

        <label className="mt-3 block text-[11px] font-medium text-ink-600">
          密码
          <input
            type="password"
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            autoComplete="current-password"
            required
            className="mt-1 w-full rounded border border-slate-200 px-3 py-2 text-[13px] outline-none focus:border-accent-400"
          />
        </label>

        {error && <p className="mt-3 text-[11px] text-red-600">{error}</p>}

        <button
          type="submit"
          disabled={busy}
          className="mt-5 w-full rounded bg-ink-900 px-3 py-2 text-[13px] font-medium text-white disabled:opacity-50"
        >
          {busy ? "登录中…" : "登录"}
        </button>

        <p className="mt-4 text-[10px] leading-relaxed text-ink-300">
          首次安装的管理员账号与初始密码打印在服务启动日志里，登录后请立即修改。
        </p>
      </form>
    </div>
  );
}