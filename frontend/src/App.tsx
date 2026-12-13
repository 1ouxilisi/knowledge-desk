import { useCallback, useEffect, useRef, useState } from "react";
import Chat from "./components/Chat";
import Docs from "./components/Docs";
import { streamChat } from "./lib/sse";
import { fetchTeam } from "./lib/team";
import type { ChatMode, Doc, Message, Status } from "./lib/types";

let sequence = 0;
const nextId = () => `${Date.now().toString(36)}-${sequence++}`;

export default function App() {
  const [messages, setMessages] = useState<Message[]>([]);
  const [docs, setDocs] = useState<Doc[]>([]);
  const [status, setStatus] = useState<Status | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [mode, setMode] = useState<ChatMode>("fast");
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const abortRef = useRef<(() => void) | null>(null);

  const refresh = useCallback(async () => {
    try {
      const [statusRes, docsRes] = await Promise.all([
        fetch("/api/status"),
        fetch("/api/documents"),
      ]);
      setStatus(await statusRes.json());
      const payload = await docsRes.json();
      setDocs(payload.items ?? []);
    } catch {
      // The header badge stays empty when the backend is not up yet.
    }
  }, []);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  const patch = useCallback((id: string, updater: (message: Message) => Message) => {
    setMessages((prev) => prev.map((item) => (item.id === id ? updater(item) : item)));
  }, []);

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
          stage: mode === "agent" || mode === "team" ? null : "retrieve",
          streaming: true,
          agent: mode === "agent",
          team: mode === "team",
        },
      ]);
      setStreaming(true);

      // /api/team returns JSON, not SSE: the verifier has to finish before any
      // text is released, so there is nothing to stream and nothing to abort
      // mid-answer. One request, one finished verdict.
      if (mode === "team") {
        const controller = new AbortController();
        abortRef.current = () => controller.abort();
        fetchTeam({ message: text, history }, controller.signal)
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

      abortRef.current = streamChat({ message: text, history }, {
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
    [messages, patch, mode]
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

  const remove = useCallback(
    async (id: string) => {
      await fetch(`/api/documents/${id}`, { method: "DELETE" });
      await refresh();
    },
    [refresh]
  );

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
        <span className="text-[12px] font-semibold text-ink-900">Knowledge Desk</span>
        <span className="rounded bg-accent-50 px-1.5 py-0.5 font-mono text-[10px] text-accent-600">
          {mode === "agent" ? "AGENT · SSE" : mode === "team" ? "TEAM · JSON" : "RAG · SSE"}
        </span>
        <span className="ml-auto font-mono text-[10px] text-ink-300">
          {status
            ? `${status.documents} docs · ${status.chunks} chunks · ${status.embedding}`
            : "connecting…"}
        </span>
      </header>

      <div className="relative flex min-h-0 flex-1">
        <aside
          className={[
            "absolute inset-y-0 left-0 z-10 w-[300px] shrink-0 border-r border-slate-200/70 bg-white md:static md:z-auto md:flex",
            sidebarOpen ? "flex" : "hidden",
          ].join(" ")}
        >
          <Docs docs={docs} status={status} onUpload={upload} onDelete={remove} />
        </aside>

        <main className="min-w-0 flex-1">
          <Chat
            messages={messages}
            streaming={streaming}
            liveLlm={Boolean(status?.live_llm)}
            mode={mode}
            onModeChange={setMode}
            onSend={send}
            onStop={stop}
          />
        </main>
      </div>
    </div>
  );
}
