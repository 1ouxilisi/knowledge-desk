import type { TeamRole } from "./types";

export type TeamResult = {
  answer: string;
  refused: boolean;
  elapsed_ms: number;
  contexts: number;
  guard: number | null;
  roles: TeamRole[];
  verifier: { ok: boolean; reason?: string };
};

/**
 * `/api/team` is JSON, not SSE — verification has to finish before any text is
 * released, so the client cannot stream it. One request, one finished answer.
 */
export async function fetchTeam(
  body: { message: string; history: { role: string; content: string }[]; workspace?: string },
  signal?: AbortSignal
): Promise<TeamResult> {
  const response = await fetch("/api/team", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.ok) {
    throw new Error(`请求失败：HTTP ${response.status}`);
  }
  return (await response.json()) as TeamResult;
}
