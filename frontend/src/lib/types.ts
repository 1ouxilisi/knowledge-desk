export type Source = {
  id: string;
  title: string;
  score: number;
  preview: string;
};

export type Stage = "retrieve" | "rerank" | "generate";

export type Status = {
  documents: number;
  chunks: number;
  characters: number;
  embedding: string;
  version: number;
  llm: string;
  live_llm: boolean;
  model: string;
  top_k: number;
  rerank_k: number;
  chunk_size: number;
  chunk_overlap: number;
};

export type Doc = {
  id: string;
  title: string;
  source: string;
  chars: number;
  chunks: number;
  created_at: number;
};

export type PlanStep = {
  tool: string;
  why: string;
  args: Record<string, unknown>;
};

export type ToolTrace = {
  index: number;
  tool: string;
  args: Record<string, unknown>;
  ok: boolean;
  summary: string;
  elapsed_ms: number;
};

export type TeamRole = {
  role: string;
  ok: boolean;
  summary: string;
  elapsed_ms: number;
};

export type ChatMode = "fast" | "agent" | "team";

export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  stage?: Stage | null;
  retrieved?: number;
  sources?: Source[];
  method?: string;
  elapsed?: number;
  mode?: string;
  team?: boolean;
  roles?: TeamRole[];
  guard?: number | null;
  verifier?: { ok: boolean; reason?: string };
  refused?: boolean;
  error?: string;
  streaming?: boolean;
  steps?: PlanStep[];
  tools?: ToolTrace[];
  planner?: string;
  agent?: boolean;
};
