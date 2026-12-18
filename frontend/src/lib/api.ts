/** One place for every admin call, so error handling cannot drift per screen. */

import type { AgentAuditChain, AgentAuditOverview, AgentNote, AgentTask, AgentTaskSummary, Brand } from "./types";

export type QuotaSnapshot = {
  day: string;
  limit: number;
  used: number;
  remaining: number | null;
};

export type QuotaItem = {
  user_id: string;
  email: string;
  role: string;
  daily_quota: number | null;
  limit: number;
  used: number;
  remaining: number | null;
};

export type SessionUser = {
  id: string;
  email: string;
  role: "admin" | "member";
  quota?: QuotaSnapshot;
};

export type Workspace = {
  id: string;
  name: string;
  description: string;
  created_at: number;
  documents: number;
  chunks: number;
  characters: number;
};

export type BatchUploadItem = {
  filename: string;
  ok: boolean;
  id?: string;
  title?: string;
  chars?: number;
  chunks?: number;
  error?: string;
};

export type BatchUploadResult = {
  items: BatchUploadItem[];
  succeeded: number;
  failed: number;
  total: number;
};

export type Member = { id: string; email: string; role: string; created_at: number; daily_quota: number | null; last_login_at: number | null };

export type WorkspaceMember = { user_id: string; email: string; created_at: number };

export type LlmSettings = {
  base_url: string;
  model: string;
  configured: boolean;
  has_api_key: boolean;
  api_key_masked: string;
  key_source: "database" | "env" | "none";
  customized: boolean;
  default_base_url: string;
  default_model: string;
  default_has_api_key: boolean;
  embedding_model: string;
  live_embedding: boolean;
  max_base_url: number;
  max_model: number;
};

export type LlmTestResult = {
  ok: boolean;
  configured: boolean;
  latency_ms: number;
  model: string;
  base_url: string;
  reply_preview: string;
  error: string;
};

export type BrandSettings = Brand & {
  has_logo: boolean;
  logo_url: string;
  default_name: string;
  default_tagline: string;
  max_name: number;
  max_tagline: number;
  max_logo_kb: number;
};


export type AcceptanceCheck = {
  key: string;
  label: string;
  status: "pass" | "warn" | "fail";
  detail: string;
};

export type AcceptanceReport = {
  generated_at_text: string;
  overall: "pass" | "pass_with_warnings" | "fail";
  ok: boolean;
  brand: { name: string; tagline: string };
  system: {
    schema_version: number;
    expected_schema_version: number;
    db_size_bytes: number;
    model: string;
    llm_configured: boolean;
  };
  counts: {
    workspaces: number;
    documents: number;
    chunks: number;
    characters: number;
    users: number;
    admins: number;
    members: number;
  };
  workspaces: Array<{ id: string; name: string; documents: number; chunks: number; characters: number }>;
  backup: {
    directory: string;
    count: number;
    latest: { name: string; size: number; modified_at: number } | null;
    verified: boolean | null;
  };
  checks: AcceptanceCheck[];
};

export type BackupItem = {
  name: string;
  size: number;
  modified_at: number;
  pruned?: string[];
};

export type BackupVerifyResult = {
  ok: boolean;
  errors: string[];
  warnings: string[];
  manifest_version?: number;
  manifest?: Record<string, unknown> | null;
  actual?: {
    sha256?: string;
    bytes?: number;
    integrity?: string;
    schema_version?: number;
    foreign_key_errors?: number;
    counts?: Record<string, number>;
  } | null;
  name?: string;
};

export type RetrievalCheckItem = {
  question: string;
  expected: string;
  passed: boolean;
  rank: number | null;
  top_title: string;
  top_preview: string;
  elapsed_ms: number;
  error: string;
};

export type RetrievalCheckResult = {
  id?: number;
  created_at?: number;
  created_at_text?: string;
  workspace_id: string;
  workspace_name: string;
  total: number;
  passed: number;
  failed: number;
  elapsed_ms: number;
  items: RetrievalCheckItem[];
};

export type DocumentChunks = {
  document: {
    id: string;
    title: string;
    source: string;
    chars: number;
    chunk_count: number;
    created_at: string;
  };
  items: { index: number; chars: number; text: string }[];
  truncated: boolean;
};

export type DemoSeedResult = {
  workspace_id: string;
  workspace_name: string;
  workspace_description: string;
  created_workspace: boolean;
  added: { id: string; title: string; chars: number; chunks: number }[];
  skipped: string[];
  documents: { id: string; title: string; chunks: number }[];
  sample_questions: string[];
};

export type ApiToken = {
  id: string;
  name: string;
  prefix: string;
  created_at: number;
  expires_at: number;
  last_used_at: number;
  active: boolean;
};

export type FeedbackEntry = {
  id: number;
  at: number;
  user_id: string;
  workspace_id: string;
  question: string;
  answer_excerpt: string;
  verdict: "up" | "down";
  note: string;
  mode: string;
};

export type AuditEntry = { at: number; user_id?: string; action: string; target: string; detail: string };

export class ApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    let detail = `HTTP ${response.status}`;
    try {
      const payload = await response.json();
      detail = payload.detail || detail;
    } catch {
      /* a non-JSON error body is still an error */
    }
    throw new ApiError(detail, response.status);
  }
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export const api = {
  brand: () => request<Brand>("/api/brand"),
  llmSettings: () => request<LlmSettings>("/api/admin/llm"),
  updateLlm: (base_url: string, model: string, api_key: string) =>
    request<LlmSettings>("/api/admin/llm", {
      method: "PUT",
      body: JSON.stringify({ base_url, model, api_key }),
    }),
  resetLlm: () => request<LlmSettings>("/api/admin/llm", { method: "DELETE" }),
  testLlm: (payload: { base_url?: string; model?: string; api_key?: string }) =>
    request<LlmTestResult>("/api/admin/llm/test", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  brandSettings: () => request<BrandSettings>("/api/admin/brand"),
  updateBrand: (name: string, tagline: string) =>
    request<BrandSettings>("/api/admin/brand", {
      method: "PUT",
      body: JSON.stringify({ name, tagline }),
    }),
  resetBrand: () =>
    request<BrandSettings>("/api/admin/brand", { method: "DELETE" }),
  uploadBrandLogo: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<BrandSettings>("/api/admin/brand/logo", { method: "POST", body: form });
  },
  resetBrandLogo: () =>
    request<BrandSettings>("/api/admin/brand/logo", { method: "DELETE" }),
  acceptance: () => request<AcceptanceReport>("/api/admin/acceptance"),
  demoWorkspace: () =>
    request<DemoSeedResult>("/api/admin/demo-workspace", { method: "POST" }),
  retrievalCheck: (workspace_id: string, cases: string) =>
    request<RetrievalCheckResult>("/api/admin/retrieval-check", {
      method: "POST",
      body: JSON.stringify({ workspace_id, cases }),
    }),
  retrievalChecks: (workspace_id?: string, limit = 10) => {
    const query = new URLSearchParams({ limit: String(limit) });
    if (workspace_id) query.set("workspace_id", workspace_id);
    return request<{ items: RetrievalCheckResult[] }>(`/api/admin/retrieval-checks?${query}`);
  },
  me: () => request<SessionUser>("/api/admin/me"),
  login: (email: string, password: string) =>
    request<SessionUser & { token: string }>("/api/admin/login", {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }),
  logout: () => request<{ ok: boolean }>("/api/admin/logout", { method: "POST" }),
  quota: () =>
    request<{ day: string; limit: number; items: QuotaItem[] }>("/api/admin/quota"),
  lexicon: () => request<{ terms: string[]; max_terms: number }>("/api/admin/lexicon"),
  updateLexicon: (terms: string[]) =>
    request<{ terms: string[]; max_terms: number; rebuilt_workspaces: number }>(
      "/api/admin/lexicon",
      { method: "PUT", body: JSON.stringify({ terms }) }
    ),

  workspaces: () => request<{ items: Workspace[] }>("/api/admin/workspaces"),
  createWorkspace: (name: string, description = "") =>
    request<Workspace>("/api/admin/workspaces", {
      method: "POST",
      body: JSON.stringify({ name, description }),
    }),
  renameWorkspace: (id: string, name: string, description?: string) =>
    request<{ ok: boolean }>(`/api/admin/workspaces/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ name, description }),
    }),
  deleteWorkspace: (id: string) =>
    request<{ deleted: string }>(`/api/admin/workspaces/${id}`, { method: "DELETE" }),

  workspaceMembers: (wsId: string) =>
    request<{ items: WorkspaceMember[] }>(`/api/admin/workspaces/${wsId}/members`),
  addWorkspaceMember: (wsId: string, userId: string) =>
    request<{ ok: boolean; added: boolean }>(`/api/admin/workspaces/${wsId}/members`, {
      method: "POST",
      body: JSON.stringify({ user_id: userId }),
    }),
  removeWorkspaceMember: (wsId: string, userId: string) =>
    request<{ ok: boolean; removed: boolean }>(`/api/admin/workspaces/${wsId}/members/${userId}`, {
      method: "DELETE",
    }),

  documents: (wsId: string) =>
    request<{ items: Array<{ id: string; title: string; source: string; chars: number; chunk_count: number; created_at: number }> }>(
      `/api/admin/workspaces/${wsId}/documents`
    ),
  upload: (wsId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<{ id: string; title: string; chars: number; chunks: number }>(
      `/api/admin/workspaces/${wsId}/documents`,
      { method: "POST", body: form }
    );
  },
  uploadMany: (wsId: string, files: File[]) => {
    const form = new FormData();
    files.forEach((file) => form.append("files", file));
    return request<BatchUploadResult>(`/api/admin/workspaces/${wsId}/documents/batch`, {
      method: "POST",
      body: form,
    });
  },
  documentChunks: (wsId: string, docId: string) =>
    request<DocumentChunks>(`/api/admin/workspaces/${wsId}/documents/${docId}/chunks`),
  deleteDocument: (docId: string) =>
    request<{ deleted: string }>(`/api/admin/documents/${docId}`, { method: "DELETE" }),

  members: () => request<{ items: Member[] }>("/api/admin/users"),
  addMember: (email: string, password: string, role: string) =>
    request<Member>("/api/admin/users", {
      method: "POST",
      body: JSON.stringify({ email, password, role }),
    }),
  removeMember: (id: string) =>
    request<{ deleted: string }>(`/api/admin/users/${id}`, { method: "DELETE" }),
  resetPassword: (id: string, password: string) =>
    request<{ ok: boolean }>(`/api/admin/users/${id}/password`, {
      method: "POST",
      body: JSON.stringify({ password }),
    }),
  setMemberQuota: (id: string, daily_quota: number | null) =>
    request<{ user_id: string; daily_quota: number | null }>(`/api/admin/users/${id}/quota`, {
      method: "PATCH",
      body: JSON.stringify({ daily_quota }),
    }),
  changeOwnPassword: (password: string) =>
    request<{ ok: boolean }>("/api/admin/me/password", {
      method: "POST",
      body: JSON.stringify({ password }),
    }),

  overview: () =>
    request<{
      workspaces: number;
      documents: number;
      characters: number;
      chunks: number;
      users: number;
      recent: AuditEntry[];
    }>("/api/admin/overview"),
  audit: (
    limit = 100,
    filters?: { q?: string; action?: string; offset?: number }
  ) => {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(filters?.offset ?? 0),
    });
    if (filters?.q?.trim()) params.set("q", filters.q.trim());
    if (filters?.action) params.set("action", filters.action);
    return request<{
      items: AuditEntry[];
      total: number;
      limit: number;
      offset: number;
      actions: string[];
    }>(`/api/admin/audit?${params.toString()}`);
  },
  backups: () =>
    request<{ items: BackupItem[]; interval_hours: number; keep: number }>(
      "/api/admin/backups"
    ),
  createBackup: () =>
    request<{ item: BackupItem }>("/api/admin/backups", { method: "POST" }),
  deleteBackup: (name: string) =>
    request<{ deleted: string }>(`/api/admin/backups/${encodeURIComponent(name)}`, {
      method: "DELETE",
    }),
  verifyBackupFile: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<BackupVerifyResult>("/api/admin/backups/verify", {
      method: "POST",
      body: form,
    });
  },
  verifyServerBackup: (name: string) =>
    request<BackupVerifyResult>(
      `/api/admin/backups/${encodeURIComponent(name)}/verify`,
      { method: "POST" }
    ),
  tokens: () => request<{ items: ApiToken[] }>("/api/admin/tokens"),
  createToken: (name: string, expires_in_days: number) =>
    request<{ token: string; item: ApiToken }>("/api/admin/tokens", {
      method: "POST",
      body: JSON.stringify({ name, expires_in_days }),
    }),
  revokeToken: (id: string) =>
    request<{ deleted: string }>(`/api/admin/tokens/${id}`, { method: "DELETE" }),
  feedback: (payload: {
    question: string;
    answer: string;
    verdict: "up" | "down";
    note?: string;
    mode?: string;
    workspace?: string;
  }) =>
    request<{ ok: boolean; id: number }>("/api/feedback", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  adminFeedback: (
    limit = 50,
    filters?: { q?: string; verdict?: string; offset?: number }
  ) => {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(filters?.offset ?? 0),
    });
    if (filters?.q?.trim()) params.set("q", filters.q.trim());
    if (filters?.verdict) params.set("verdict", filters.verdict);
    return request<{
      items: FeedbackEntry[];
      total: number;
      limit: number;
      offset: number;
      counts: { up: number; down: number };
    }>(`/api/admin/feedback?${params.toString()}`);
  },
  feedbackExportUrl: (filters?: { q?: string; verdict?: string }) => {
    const params = new URLSearchParams();
    if (filters?.q?.trim()) params.set("q", filters.q.trim());
    if (filters?.verdict) params.set("verdict", filters.verdict);
    const suffix = params.toString();
    return `/api/admin/feedback/export.csv${suffix ? `?${suffix}` : ""}`;
  },
  auditExportUrl: (filters?: { q?: string; action?: string }) => {
    const params = new URLSearchParams();
    if (filters?.q?.trim()) params.set("q", filters.q.trim());
    if (filters?.action) params.set("action", filters.action);
    const suffix = params.toString();
    return `/api/admin/audit/export.csv${suffix ? `?${suffix}` : ""}`;
  },

  // Durable agent tasks (Agent 3.0)
  listAgentTasks: (
    workspace?: string,
    limit = 20,
    offset = 0,
    filters?: { status?: string; q?: string }
  ) => {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    if (workspace) params.set("workspace", workspace);
    if (filters?.status) params.set("status", filters.status);
    if (filters?.q) params.set("q", filters.q);
    return request<{
      items: AgentTaskSummary[];
      total: number;
      counts: Record<string, number>;
      limit: number;
      offset: number;
    }>(`/api/agent/tasks?${params.toString()}`);
  },
  cleanupAgentTasks: (workspace?: string, filters?: { status?: string; q?: string }) => {
    const params = new URLSearchParams();
    if (workspace) params.set("workspace", workspace);
    if (filters?.status) params.set("status", filters.status);
    if (filters?.q) params.set("q", filters.q);
    const suffix = params.toString();
    return request<{ deleted: number; workspace: string }>(
      `/api/agent/tasks/cleanup${suffix ? `?${suffix}` : ""}`,
      { method: "POST" }
    );
  },
  auditOverview: (workspace?: string) => {
    const params = new URLSearchParams();
    if (workspace) params.set("workspace", workspace);
    const suffix = params.toString();
    return request<AgentAuditOverview>(
      `/api/agent/audit/overview${suffix ? `?${suffix}` : ""}`
    );
  },
  getAgentTask: (taskId: string) => request<AgentTask>(`/api/agent/tasks/${taskId}`),
  verifyAgentTaskAudit: (taskId: string) =>
    request<AgentAuditChain>(`/api/agent/tasks/${taskId}/audit/verify`),
  listAgentNotes: (workspace?: string, limit = 50, offset = 0, q?: string) => {
    const params = new URLSearchParams({
      limit: String(limit),
      offset: String(offset),
    });
    if (workspace) params.set("workspace", workspace);
    if (q) params.set("q", q);
    return request<{
      items: AgentNote[];
      total: number;
      limit: number;
      offset: number;
    }>(`/api/agent/notes?${params.toString()}`);
  },
  updateAgentNote: (noteId: string, content: string, workspace?: string) => {
    const params = new URLSearchParams();
    if (workspace) params.set("workspace", workspace);
    const suffix = params.toString();
    return request<AgentNote>(
      `/api/agent/notes/${noteId}${suffix ? `?${suffix}` : ""}`,
      { method: "PATCH", body: JSON.stringify({ content }) }
    );
  },
  deleteAgentNote: (noteId: string, workspace?: string) => {
    const params = new URLSearchParams();
    if (workspace) params.set("workspace", workspace);
    const suffix = params.toString();
    return request<{ deleted: string }>(
      `/api/agent/notes/${noteId}${suffix ? `?${suffix}` : ""}`,
      { method: "DELETE" }
    );
  },
  createAgentTask: (payload: {
    message: string;
    history?: Array<{ role: string; content: string }>;
    workspace?: string;
    request_id?: string;
  }) =>
    request<AgentTask>("/api/agent/tasks", {
      method: "POST",
      body: JSON.stringify(payload),
    }),
  approveAgentTask: (taskId: string, approved: boolean, comment = "", approver = "") =>
    request<AgentTask>(`/api/agent/tasks/${taskId}/approve`, {
      method: "POST",
      body: JSON.stringify({ approved, comment, approver }),
    }),
  resumeAgentTask: (taskId: string) =>
    request<AgentTask>(`/api/agent/tasks/${taskId}/resume`, { method: "POST" }),
  cancelAgentTask: (taskId: string) =>
    request<AgentTask>(`/api/agent/tasks/${taskId}/cancel`, { method: "POST" }),
  retryAgentTask: (taskId: string) =>
    request<AgentTask>(`/api/agent/tasks/${taskId}/retry`, { method: "POST" }),
  rerunAgentTask: (taskId: string) =>
    request<AgentTask>(`/api/agent/tasks/${taskId}/rerun`, { method: "POST" }),
  deleteAgentTask: (taskId: string) =>
    request<{ deleted: string }>(`/api/agent/tasks/${taskId}`, { method: "DELETE" }),
};