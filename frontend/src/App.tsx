import { useCallback, useEffect, useRef, useState } from "react";
import Chat from "./components/Chat";
import Docs from "./components/Docs";
import Login from "./components/Login";
import Settings from "./components/Settings";
import WorkspacePanel from "./components/WorkspacePanel";
import { api, type SessionUser, type Workspace } from "./lib/api";
import { streamChat } from "./lib/sse";
import { fetchTeam } from "./lib/team";
import type {
  AgentAuditOverview,
  AgentNote,
  AgentTask,
  AgentTaskSummary,
  Brand,
  ChatMode,
  Doc,
  Message,
  Source,
  Status,
  TaskAction,
} from "./lib/types";

let sequence = 0;
const nextId = () => `${Date.now().toString(36)}-${sequence++}`;
const nextRequestId = () =>
  typeof crypto !== "undefined" && "randomUUID" in crypto
    ? `task-${crypto.randomUUID()}`
    : `task-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

function taskSources(task: AgentTask): Source[] {
  return task.contexts.map((context, index) => ({
    id: `${task.task_id}-${index}`,
    title: typeof context.title === "string" ? context.title : "工具结果",
    score: typeof context.score === "number" ? context.score : 0,
    preview: typeof context.text === "string" ? context.text : "",
  }));
}

function taskMessageFields(task: AgentTask): Partial<Message> {
  let answer = task.answer;
  if (!answer && task.status === "cancelled") {
    answer =
      task.stopped === "approval_rejected"
        ? "已拒绝写入，任务已取消。"
        : "任务已取消。";
  }
  return {
    question: task.question,
    content: answer,
    task,
    planner: task.planner,
    retrieved: task.contexts.length,
    sources: taskSources(task),
    refused: task.refused,
    elapsed: Math.max(0, Math.round((task.updated_at - task.created_at) * 1000)),
    mode: "task",
    error: task.status === "failed" ? task.error || "任务执行失败" : undefined,
  };
}

/**
 * The same bundle serves two very different installs: a customer deployment
 * with accounts, and the public demo Space where there is nobody to log in as.
 * ``demo`` is decided by the server's answer, not by a build flag, so one image
 * covers both.
 */
type AuthMode = "checking" | "login" | "ready" | "demo";

export default function App() {
  const [authMode, setAuthMode] = useState<AuthMode>("checking");
  const [user, setUser] = useState<SessionUser | null>(null);
  const [brand, setBrand] = useState<Brand>({
    name: "Knowledge Desk",
    tagline: "企业知识库 · 登录后使用",
  });

  const [messages, setMessages] = useState<Message[]>([]);
  const [docs, setDocs] = useState<Doc[]>([]);
  const [status, setStatus] = useState<Status | null>(null);
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [workspaceId, setWorkspaceId] = useState<string | null>(null);
  const [settingsOpen, setSettingsOpen] = useState(false);

  const [streaming, setStreaming] = useState(false);
  const [taskHistory, setTaskHistory] = useState<AgentTaskSummary[]>([]);
  const [notes, setNotes] = useState<AgentNote[]>([]);
  const [taskTotal, setTaskTotal] = useState(0);
  const [taskCounts, setTaskCounts] = useState<Record<string, number>>({ all: 0 });
  const [auditOverview, setAuditOverview] = useState<AgentAuditOverview | null>(null);
  const [auditLoading, setAuditLoading] = useState(false);
  const [auditError, setAuditError] = useState(false);
  const [taskLoadingMore, setTaskLoadingMore] = useState(false);
  const [taskQuery, setTaskQuery] = useState("");
  const [taskStatus, setTaskStatus] = useState("all");
  const [noteQuery, setNoteQuery] = useState("");
  const [noteTotal, setNoteTotal] = useState(0);
  const [noteLoadingMore, setNoteLoadingMore] = useState(false);
  const [mode, setMode] = useState<ChatMode>("fast");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const abortRef = useRef<(() => void) | null>(null);

  // ------------------------------------------------------------- bootstrap

  useEffect(() => {
    let cancelled = false;
    api
      .brand()
      .then((value) => {
        if (!cancelled) setBrand(value);
      })
      .catch(() => {
        /* defaults keep the page usable if the endpoint is absent */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  useEffect(() => {
    document.title = `${brand.name} · 企业知识库`;
  }, [brand.name]);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const me = await api.me();
        if (cancelled) return;
        setUser(me);
        setAuthMode("ready");
      } catch (error) {
        if (cancelled) return;
        const status = (error as { status?: number }).status;
        // 404 means the admin API is not mounted at all: this is the ephemeral
        // demo build, which has no accounts by design.
        setAuthMode(status === 404 ? "demo" : "login");
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const refresh = useCallback(async () => {
    if (authMode === "demo" || authMode === "checking") {
      try {
        const [statusRes, docsRes] = await Promise.all([
          fetch("/api/status"),
          fetch("/api/documents"),
        ]);
        setStatus(await statusRes.json());
        const payload = await docsRes.json();
        setDocs(payload.items ?? []);
      } catch {
        /* header badge stays empty until the backend is up */
      }
      return;
    }
    if (!workspaceId) return;
    try {
      const [statusRes, docsRes] = await Promise.all([
        fetch("/api/status"),
        api.documents(workspaceId),
      ]);
      // /api/status 报的是整个服务的合计；切换到某个库之后顶栏必须跟着变，
      // 否则侧栏写「1 段」、顶栏写「20 chunks」，客户第一眼就以为数据串了。
      const global = await statusRes.json();
      setStatus({
        ...global,
        documents: docsRes.items.length,
        chunks: docsRes.items.reduce((n, item) => n + item.chunk_count, 0),
      });
      setDocs(
        docsRes.items.map((item) => ({
          id: item.id,
          title: item.title,
          source: item.source,
          chars: item.chars,
          chunks: item.chunk_count,
          created_at: item.created_at,
        }))
      );
    } catch {
      /* keep the last known state rather than blanking the panel */
    }
  }, [authMode, workspaceId]);

  const loadWorkspaces = useCallback(async () => {
    try {
      const payload = await api.workspaces();
      setWorkspaces(payload.items);
      setWorkspaceId((current) =>
        current && payload.items.some((ws) => ws.id === current)
          ? current
          : payload.items[0]?.id ?? null
      );
    } catch {
      /* the login screen will surface a real failure */
    }
  }, []);

  const taskFilters = useCallback(() => ({
    status: taskStatus === "all" ? undefined : taskStatus,
    q: taskQuery.trim() || undefined,
  }), [taskQuery, taskStatus]);

  const refreshTasks = useCallback(async () => {
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      const taskPayload = await api.listAgentTasks(workspace, 20, 0, taskFilters());
      setTaskHistory(taskPayload.items);
      setTaskTotal(taskPayload.total ?? taskPayload.items.length);
      setTaskCounts(taskPayload.counts ?? { all: taskPayload.total ?? taskPayload.items.length });
      setAuditOverview(null);
      setAuditError(false);
    } catch {
      /* task history is auxiliary; keep the chat usable if it fails */
    }
  }, [authMode, workspaceId, taskFilters]);

  const refreshNotes = useCallback(async () => {
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      const notePayload = await api.listAgentNotes(
        workspace,
        50,
        0,
        noteQuery.trim() || undefined
      );
      setNotes(notePayload.items);
      setNoteTotal(notePayload.total ?? notePayload.items.length);
    } catch {
      /* saved notes are auxiliary; keep the chat usable if it fails */
    }
  }, [authMode, workspaceId, noteQuery]);

  const refreshPanel = useCallback(() => {
    void refreshTasks();
    void refreshNotes();
  }, [refreshTasks, refreshNotes]);

  const loadMoreTasks = useCallback(async () => {
    if (taskLoadingMore || taskHistory.length >= taskTotal) return;
    setTaskLoadingMore(true);
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      const payload = await api.listAgentTasks(
        workspace,
        20,
        taskHistory.length,
        taskFilters()
      );
      setTaskHistory((prev) => {
        const seen = new Set(prev.map((item) => item.task_id));
        return [...prev, ...payload.items.filter((item) => !seen.has(item.task_id))];
      });
      setTaskTotal(payload.total ?? taskTotal);
      setTaskCounts(payload.counts ?? taskCounts);
    } catch {
      /* keep the currently loaded page */
    } finally {
      setTaskLoadingMore(false);
    }
  }, [authMode, workspaceId, taskHistory.length, taskTotal, taskCounts, taskLoadingMore, taskFilters]);

  const loadMoreNotes = useCallback(async () => {
    if (noteLoadingMore || notes.length >= noteTotal) return;
    setNoteLoadingMore(true);
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      const payload = await api.listAgentNotes(
        workspace,
        50,
        notes.length,
        noteQuery.trim() || undefined
      );
      setNotes((prev) => {
        const seen = new Set(prev.map((item) => item.id));
        return [...prev, ...payload.items.filter((item) => !seen.has(item.id))];
      });
      setNoteTotal(payload.total ?? noteTotal);
    } catch {
      /* keep the currently loaded note page */
    } finally {
      setNoteLoadingMore(false);
    }
  }, [authMode, workspaceId, notes.length, noteTotal, noteLoadingMore, noteQuery]);

  useEffect(() => {
    if (authMode === "ready") void loadWorkspaces();
    if (authMode === "demo") void refresh();
  }, [authMode, loadWorkspaces, refresh]);

  useEffect(() => {
    if (mode !== "task") return;
    const timer = window.setTimeout(() => {
      void refreshTasks();
    }, taskQuery.trim() ? 250 : 0);
    return () => window.clearTimeout(timer);
  }, [mode, refreshTasks, taskQuery]);

  useEffect(() => {
    if (mode !== "task") return;
    const timer = window.setTimeout(() => {
      void refreshNotes();
    }, noteQuery.trim() ? 250 : 0);
    return () => window.clearTimeout(timer);
  }, [mode, refreshNotes, noteQuery]);

  useEffect(() => {
    if (authMode === "ready" && workspaceId) void refresh();
  }, [authMode, workspaceId, refresh]);

  // ------------------------------------------------------------------ chat

  const patch = useCallback((id: string, updater: (message: Message) => Message) => {
    setMessages((prev) => prev.map((item) => (item.id === id ? updater(item) : item)));
  }, []);

  const actOnTask = useCallback(
    async (messageId: string, taskId: string, action: TaskAction, comment = "", approver = "") => {
      patch(messageId, (item) => ({ ...item, taskBusy: true, error: undefined }));
      try {
        const task =
          action === "approve"
            ? await api.approveAgentTask(taskId, true, comment, approver)
            : action === "reject"
            ? await api.approveAgentTask(taskId, false, comment, approver)
            : action === "cancel"
            ? await api.cancelAgentTask(taskId)
            : action === "retry"
            ? await api.retryAgentTask(taskId)
            : action === "rerun"
            ? await api.rerunAgentTask(taskId)
            : await api.resumeAgentTask(taskId);
        patch(messageId, (item) => ({
          ...item,
          ...taskMessageFields(task),
          taskBusy: false,
        }));
        refreshPanel();
      } catch (error) {
        patch(messageId, (item) => ({
          ...item,
          taskBusy: false,
          error: error instanceof Error ? error.message : "任务操作失败",
        }));
      }
    },
    [patch, refreshPanel]
  );

  const verifyTaskAudit = useCallback(
    async (messageId: string, taskId: string) => {
      const chain = await api.verifyAgentTaskAudit(taskId);
      patch(messageId, (item) =>
        item.task ? { ...item, task: { ...item.task, audit_chain: chain } } : item
      );
    },
    [patch]
  );

  const openTask = useCallback(
    async (taskId: string) => {
      try {
        const task = await api.getAgentTask(taskId);
        const existing = messages.find((item) => item.task?.task_id === taskId);
        if (existing) {
          patch(existing.id, (item) => ({ ...item, ...taskMessageFields(task) }));
          return;
        }
        const fields = taskMessageFields(task);
        setMessages((prev) => {
          if (prev.some((item) => item.task?.task_id === taskId)) return prev;
          return [
            ...prev,
            { id: nextId(), role: "user", content: task.question },
            { id: nextId(), role: "assistant", ...fields, content: fields.content ?? "" },
          ];
        });
      } catch {
        /* keep the previous view if the task disappeared */
      }
    },
    [messages, patch]
  );

  const editNote = useCallback(async (noteId: string, content: string) => {
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      const updated = await api.updateAgentNote(noteId, content, workspace);
      setNotes((prev) =>
        prev.map((note) => (note.id === noteId ? updated : note))
      );
      void refreshNotes();
    } catch {
      /* stale note or validation race: refresh restores the saved state */
      refreshPanel();
    }
  }, [authMode, workspaceId, refreshNotes, refreshPanel]);

  const deleteNote = useCallback(async (noteId: string) => {
    if (!window.confirm("删除这条笔记？此操作不可恢复。")) return;
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      await api.deleteAgentNote(noteId, workspace);
      setNotes((prev) => prev.filter((note) => note.id !== noteId));
      setNoteTotal((current) => Math.max(0, current - 1));
      void refreshNotes();
    } catch {
      /* stale or already deleted: refresh will reconcile */
      refreshPanel();
    }
  }, [authMode, workspaceId, refreshNotes, refreshPanel]);

  const cleanupFinishedTasks = useCallback(async () => {
    const terminal = ["completed", "cancelled", "failed"];
    const status = terminal.includes(taskStatus) ? taskStatus : undefined;
    const count = status
      ? taskTotal
      : terminal.reduce((sum, key) => sum + (taskCounts[key] ?? 0), 0);
    if (count <= 0) return;
    const label = status ? `${count} 个已结束任务` : `${count} 个已结束任务`;
    if (!window.confirm(`清理当前筛选下的${label}？已保存笔记会保留，操作不可恢复。`)) return;
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      await api.cleanupAgentTasks(workspace, {
        status,
        q: taskQuery.trim() || undefined,
      });
      refreshPanel();
    } catch {
      /* keep the panel as-is; refresh reconciles after transient errors */
    }
  }, [authMode, workspaceId, taskStatus, taskQuery, taskTotal, taskCounts, refreshPanel]);

  const checkAudit = useCallback(async () => {
    setAuditLoading(true);
    setAuditError(false);
    try {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      setAuditOverview(await api.auditOverview(workspace));
    } catch {
      setAuditError(true);
    } finally {
      setAuditLoading(false);
    }
  }, [authMode, workspaceId]);

  const deleteTask = useCallback(async (taskId: string) => {
    if (!window.confirm("删除这条任务记录？已保存的笔记会保留。")) return;
    try {
      await api.deleteAgentTask(taskId);
      setTaskHistory((prev) => prev.filter((item) => item.task_id !== taskId));
      setTaskTotal((current) => Math.max(0, current - 1));
      setTaskCounts((prev) => ({
        ...prev,
        all: Math.max(0, (prev.all ?? 1) - 1),
      }));
      setMessages((prev) => {
        const index = prev.findIndex((item) => item.task?.task_id === taskId);
        if (index < 0) return prev;
        const next = [...prev];
        const removed = next.splice(index, 1)[0];
        if (
          index > 0 &&
          next[index - 1]?.role === "user" &&
          next[index - 1].content === removed.task?.question
        ) {
          next.splice(index - 1, 1);
        }
        return next;
      });
      void refreshTasks();
    } catch {
      /* stale or already deleted: refresh will reconcile */
    }
  }, [refreshTasks]);

  const send = useCallback(
    (text: string) => {
      const assistantId = nextId();
      const history = messages
        .slice(-4)
        .filter((item) => item.content.trim().length > 0)
        .map((item) => ({ role: item.role, content: item.content }));

      setMessages((prev) => [
        ...prev,
        { id: nextId(), role: "user", content: text },
        {
          id: assistantId,
          role: "assistant",
          content: "",
          question: text,
          stage:
            mode === "agent" || mode === "team" || mode === "task" ? null : "retrieve",
          streaming: true,
          agent: mode === "agent",
          team: mode === "team",
        },
      ]);
      setStreaming(true);

      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;

      // /api/team returns JSON, not SSE: the verifier has to finish before any
      // text is released, so there is nothing to stream and nothing to abort
      // mid-answer. One request, one finished verdict.
      if (mode === "team") {
        const controller = new AbortController();
        abortRef.current = () => controller.abort();
        fetchTeam({ message: text, history, workspace }, controller.signal)
          .then((result) => {
            patch(assistantId, (item) => ({
              ...item,
              content: result.answer,
              streaming: false,
              elapsed: result.elapsed_ms,
              retrieved: result.contexts,
              roles: result.roles,
              guard: result.guard,
              verifier: result.verifier,
              refused: result.refused,
              mode: "team",
            }));
          })
          .catch((error: unknown) => {
            patch(assistantId, (item) => ({
              ...item,
              streaming: false,
              error: error instanceof Error ? error.message : "请求失败",
            }));
          })
          .finally(() => setStreaming(false));
        return;
      }

      if (mode === "task") {
        api
          .createAgentTask({
            message: text,
            history,
            workspace,
            request_id: nextRequestId(),
          })
          .then((task) => {
            patch(assistantId, (item) => ({
              ...item,
              ...taskMessageFields(task),
              streaming: false,
            }));
            void refreshTasks();
          })
          .catch((error: unknown) => {
            patch(assistantId, (item) => ({
              ...item,
              streaming: false,
              error: error instanceof Error ? error.message : "任务创建失败",
            }));
          })
          .finally(() => setStreaming(false));
        return;
      }

      abortRef.current = streamChat({ message: text, history, workspace }, {
        onStage: (stage) =>
          patch(assistantId, (item) => (item.agent ? item : { ...item, stage })),
        onPlan: (planner, steps) =>
          patch(assistantId, (item) => ({ ...item, planner, steps })),
        onTool: (trace) =>
          patch(assistantId, (item) => ({
            ...item,
            tools: [...(item.tools ?? []), trace],
          })),
        onRetrieved: (count) => patch(assistantId, (item) => ({ ...item, retrieved: count })),
        onSources: (sources, method) =>
          patch(assistantId, (item) => ({ ...item, sources, method })),
        onToken: (delta) =>
          patch(assistantId, (item) => ({ ...item, content: item.content + delta })),
        onDone: ({ elapsed_ms, mode: modelName }) => {
          patch(assistantId, (item) => ({
            ...item,
            streaming: false,
            stage: null,
            elapsed: elapsed_ms,
            mode: modelName,
          }));
          setStreaming(false);
        },
        onError: (message) => {
          patch(assistantId, (item) => ({
            ...item,
            streaming: false,
            stage: null,
            error: message,
          }));
          setStreaming(false);
        },
      }, mode);
    },
    [messages, patch, mode, authMode, workspaceId, refreshTasks]
  );

  const submitFeedback = useCallback(
    async (message: Message, verdict: "up" | "down", note: string) => {
      const workspace = authMode === "ready" ? workspaceId ?? undefined : undefined;
      await api.feedback({
        question: message.question ?? "",
        answer: message.content,
        verdict,
        note,
        mode: message.mode ?? "",
        workspace,
      });
    },
    [authMode, workspaceId]
  );

  const stop = useCallback(() => {
    abortRef.current?.();
    abortRef.current = null;
    setStreaming(false);
    setMessages((prev) =>
      prev.map((item) => (item.streaming ? { ...item, streaming: false, stage: null } : item))
    );
  }, []);

  const upload = useCallback(
    async (file: File) => {
      const form = new FormData();
      form.append("file", file);
      const response = await fetch("/api/documents", { method: "POST", body: form });
      if (!response.ok) {
        const detail = await response.json().catch(() => ({}));
        throw new Error(detail.detail || `上传失败 HTTP ${response.status}`);
      }
      await refresh();
    },
    [refresh]
  );

  const removeDoc = useCallback(
    async (id: string) => {
      await fetch(`/api/documents/${id}`, { method: "DELETE" });
      await refresh();
    },
    [refresh]
  );

  const refreshDocs = useCallback(async () => {
    await refresh();
    await loadWorkspaces();
  }, [refresh, loadWorkspaces]);

  // ------------------------------------------------------------------ views

  if (authMode === "checking") {
    return (
      <div className="flex h-full items-center justify-center">
        <p className="font-mono text-[11px] text-ink-300">connecting…</p>
      </div>
    );
  }

  if (authMode === "login") {
    return (
      <Login
        brand={brand}
        onSignedIn={(signed) => {
          setUser(signed);
          setAuthMode("ready");
        }}
      />
    );
  }

  return (
    <div className="flex h-full flex-col">
      <header className="flex h-11 shrink-0 items-center gap-3 border-b border-slate-200/70 bg-white px-4">
        <button
          type="button"
          onClick={() => setSidebarOpen((value) => !value)}
          className="rounded border border-slate-200 px-2 py-0.5 text-[11px] text-ink-500 md:hidden"
        >
          知识库
        </button>
        {brand.has_logo && brand.logo_url && (
          <img
            src={brand.logo_url}
            alt=""
            className="h-5 w-5 shrink-0 object-contain"
          />
        )}
        <span className="text-[12px] font-semibold text-ink-900">{brand.name}</span>
        <span className="rounded bg-accent-50 px-1.5 py-0.5 font-mono text-[10px] text-accent-600">
          {mode === "agent"
            ? "AGENT · SSE"
            : mode === "team"
            ? "TEAM · JSON"
            : mode === "task"
            ? "TASK · SQLite"
            : "RAG · SSE"}
        </span>
        {authMode === "demo" && (
          <span className="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-ink-400">
            演示模式
          </span>
        )}
        <span className="ml-auto hidden font-mono text-[10px] text-ink-300 sm:block">
          {status
            ? `${status.documents} 篇 · ${status.chunks} 段 · ${status.embedding}`
            : "connecting…"}
        </span>
        {authMode === "ready" && user && (
          <button
            type="button"
            onClick={() => setSettingsOpen(true)}
            className="rounded border border-slate-200 px-2 py-0.5 text-[11px] text-ink-500 hover:bg-slate-50"
          >
            设置
          </button>
        )}
      </header>

      <div className="relative flex min-h-0 flex-1">
        <aside
          className={[
            "absolute inset-y-0 left-0 z-10 w-[300px] shrink-0 border-r border-slate-200/70 bg-white md:static md:z-auto md:flex",
            sidebarOpen ? "flex" : "hidden",
          ].join(" ")}
        >
          {authMode === "demo" ? (
            <Docs docs={docs} status={status} onUpload={upload} onDelete={removeDoc} />
          ) : (
            <WorkspacePanel
              workspaces={workspaces}
              currentId={workspaceId}
              docs={docs}
              isAdmin={user?.role === "admin"}
              onSelect={setWorkspaceId}
              onRefresh={refreshDocs}
            />
          )}
        </aside>

        <main className="min-w-0 flex-1">
          <Chat
            brandName={brand.name}
            messages={messages}
            streaming={streaming}
            liveLlm={Boolean(status?.live_llm)}
            mode={mode}
            onModeChange={setMode}
            onSend={send}
            onStop={stop}
            onTaskAction={actOnTask}
            onVerifyTaskAudit={verifyTaskAudit}
            onFeedback={submitFeedback}
            taskHistory={taskHistory}
            taskTotal={taskTotal}
            taskCounts={taskCounts}
            taskLoadingMore={taskLoadingMore}
            taskQuery={taskQuery}
            taskStatus={taskStatus}
            onTaskQueryChange={setTaskQuery}
            onTaskStatusChange={setTaskStatus}
            noteQuery={noteQuery}
            noteTotal={noteTotal}
            noteLoadingMore={noteLoadingMore}
            onNoteQueryChange={setNoteQuery}
            onNoteLoadMore={loadMoreNotes}
            notes={notes}
            onOpenTask={openTask}
            onDeleteTask={deleteTask}
            onEditNote={editNote}
            onDeleteNote={deleteNote}
            exportHref={(() => {
              const params = new URLSearchParams();
              if (authMode === "ready" && workspaceId) params.set("workspace", workspaceId);
              if (taskStatus !== "all") params.set("status", taskStatus);
              if (taskQuery.trim()) params.set("q", taskQuery.trim());
              const query = params.toString();
              return `/api/agent/tasks/export.csv${query ? `?${query}` : ""}`;
            })()}
            noteExportHref={(() => {
              const params = new URLSearchParams();
              if (authMode === "ready" && workspaceId) params.set("workspace", workspaceId);
              if (noteQuery.trim()) params.set("q", noteQuery.trim());
              const query = params.toString();
              return `/api/agent/notes/export.csv${query ? `?${query}` : ""}`;
            })()}
            onRefreshTasks={refreshPanel}
            onCleanupFinished={cleanupFinishedTasks}
            onAuditCheck={checkAudit}
            auditOverview={auditOverview}
            auditLoading={auditLoading}
            auditError={auditError}
            auditReportHref={(() => {
              if (authMode === "ready" && workspaceId) {
                return `/api/agent/audit/overview/report?workspace=${encodeURIComponent(workspaceId)}`;
              }
              return "/api/agent/audit/overview/report";
            })()}
            onLoadMoreTasks={loadMoreTasks}
            hasDocuments={authMode === "ready" ? docs.length > 0 : undefined}
          />
        </main>
      </div>

      {settingsOpen && user && (
        <Settings
          user={user}
          onClose={() => setSettingsOpen(false)}
          onBrandUpdated={(next) => setBrand(next)}
          onWorkspacesChanged={() => void loadWorkspaces()}
          onRuntimeChanged={() => void refresh()}
          onSignedOut={() => {
            setSettingsOpen(false);
            setUser(null);
            setAuthMode("login");
            setMessages([]);
          }}
        />
      )}
    </div>
  );
}