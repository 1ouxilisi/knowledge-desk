export type Source = {
  id: string;
  title: string;
  score: number;
  preview: string;
};

export type Stage = "retrieve" | "rerank" | "generate";

export type Brand = {
  name: string;
  tagline: string;
  has_logo?: boolean;
  logo_url?: string;
};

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

export type ChatMode = "fast" | "agent" | "team" | "task";

export type TaskStatus =
  | "running"
  | "awaiting_approval"
  | "completed"
  | "cancelled"
  | "failed";

export type AgentTaskStep = {
  index: number;
  tool: string;
  args: Record<string, unknown>;
  why: string;
  status: string;
  attempts: number;
  approved: boolean | null;
  approver: string;
  approval_note: string;
  summary: string;
  elapsed_ms: number;
  error: string;
};

export type AgentTaskEvent = {
  at: number;
  event: string;
  detail: string;
  prev_hash?: string;
  hash?: string;
};

export type AgentAuditAnchor = {
  enabled: boolean;
  anchored: boolean;
  valid: boolean | null;
  reason: string;
};

export type AgentAuditChain = {
  valid: boolean;
  count: number;
  broken_at: number | null;
  reason: string;
  anchor?: AgentAuditAnchor;
};

export type AgentAuditIssue = {
  kind: "chain" | "anchor";
  task_id: string;
  question: string;
  status: TaskStatus;
  reason: string;
  broken_at: number | null;
};

export type AgentAuditOverview = {
  workspace: string;
  tasks: number;
  events: number;
  passed: number;
  broken: number;
  anchor: {
    enabled: boolean;
    anchored: number;
    missing: number;
    broken: number;
  };
  healthy: boolean;
  issues: AgentAuditIssue[];
  truncated: boolean;
  checked_at: number;
};

export type AgentTaskContext = {
  title?: string;
  text?: string;
  score?: number;
  [key: string]: unknown;
};

export type AgentTask = {
  task_id: string;
  workspace: string;
  request_id?: string;
  rerun_of?: string;
  rerun_children?: Array<{
    task_id: string;
    status: string;
    created_at: number;
    updated_at: number;
  }>;
  question: string;
  planner: string;
  status: TaskStatus;
  stopped: string;
  answer: string;
  refused: boolean;
  contexts: AgentTaskContext[];
  steps: AgentTaskStep[];
  pending: AgentTaskStep | null;
  events?: AgentTaskEvent[];
  audit_chain?: AgentAuditChain;
  error: string;
  created_at: number;
  updated_at: number;
};

export type AgentTaskSummary = {
  task_id: string;
  workspace: string;
  rerun_of?: string;
  question: string;
  planner: string;
  status: TaskStatus;
  stopped: string;
  answer: string;
  total_steps: number;
  done_steps: number;
  pending_tool: string;
  created_at: number;
  updated_at: number;
};

export type AgentNote = {
  id: string;
  content: string;
  task_id: string;
  created_at: number;
  updated_at?: number;
  source_question?: string | null;
  source_status?: string | null;
};

export type TaskAction = "approve" | "reject" | "cancel" | "resume" | "retry" | "rerun";

export type Message = {
  id: string;
  role: "user" | "assistant";
  content: string;
  question?: string;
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
  task?: AgentTask;
  taskBusy?: boolean;
};
