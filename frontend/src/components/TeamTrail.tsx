import type { TeamRole } from "../lib/types";

const LABELS: Record<string, string> = {
  retriever: "检索",
  analyst: "分析",
  writer: "写作",
  verifier: "校验",
};

type Props = {
  roles?: TeamRole[];
  guard?: number | null;
  verifier?: { ok: boolean; reason?: string };
  refused?: boolean;
  running?: boolean;
};

/**
 * The four-role path, made visible. Same idea as AgentTrail, but the order is
 * fixed: retriever → analyst → writer → verifier, and nothing ships until the
 * verifier passes. The guard value is shown because it is the number that makes
 * this path agree with /api/chat.
 */
export default function TeamTrail({ roles, guard, verifier, refused, running }: Props) {
  if (running && (!roles || roles.length === 0)) {
    return (
      <div className="mb-2.5 flex items-center gap-2 rounded-xl border border-slate-200/80 bg-slate-50/60 px-3 py-2 text-[10px] text-ink-400">
        <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-accent-500" />
        四个角色依次执行：检索 → 分析 → 写作 → 校验
      </div>
    );
  }
  if (!roles || roles.length === 0) return null;

  return (
    <div className="mb-2.5 rounded-xl border border-slate-200/80 bg-slate-50/60 px-3 py-2">
      <div className="flex flex-wrap items-center gap-2 text-[10px] text-ink-400">
        <span className="font-medium tracking-wide text-ink-600">四角色编排</span>
        <span className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-400 ring-1 ring-slate-200">
          {roles.length} 步
        </span>
        {typeof guard === "number" && (
          <span className="rounded bg-white px-1.5 py-px font-mono text-[9px] text-ink-500 ring-1 ring-slate-200">
            覆盖 {guard.toFixed(3)}
          </span>
        )}
        {refused && (
          <span className="rounded bg-amber-50 px-1.5 py-px text-[9px] text-amber-700 ring-1 ring-amber-200">
            整条拒答
          </span>
        )}
        {verifier && !verifier.ok && (
          <span className="rounded bg-red-50 px-1.5 py-px text-[9px] text-red-600 ring-1 ring-red-200">
            校验未过
          </span>
        )}
      </div>

      <div className="mt-1.5 flex flex-col gap-1">
        {roles.map((item, index) => (
          <div key={`${item.role}-${index}`} className="flex items-start gap-2">
            <span
              className={[
                "mt-px flex h-3.5 w-3.5 shrink-0 items-center justify-center rounded-full border text-[8px] font-semibold",
                item.ok
                  ? "border-accent-500 bg-accent-500 text-white"
                  : "border-red-400 bg-red-50 text-red-500",
              ].join(" ")}
            >
              {item.ok ? "✓" : "!"}
            </span>
            <div className="min-w-0 flex-1">
              <div className="flex flex-wrap items-baseline gap-x-2">
                <span className="text-[11px] text-ink-800">
                  {LABELS[item.role] ?? item.role}
                </span>
                <span className="font-mono text-[10px] text-ink-300">{item.elapsed_ms} ms</span>
              </div>
              <p className="mt-0.5 truncate text-[10px] text-ink-400">{item.summary}</p>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
