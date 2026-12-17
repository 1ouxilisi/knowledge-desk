import type { ChatMode, PlanStep, Source, Stage, ToolTrace } from "./types";

export type ChatHandlers = {
  onStage?: (stage: Stage, label: string) => void;
  onRetrieved?: (count: number, elapsed: number) => void;
  onSources?: (items: Source[], method: string) => void;
  onToken?: (delta: string) => void;
  onPlan?: (planner: string, steps: PlanStep[], stopped: string) => void;
  onTool?: (trace: ToolTrace) => void;
  onDone?: (payload: {
    elapsed_ms: number;
    mode: string;
    citations: string[];
    planner?: string;
  }) => void;
  onError?: (message: string) => void;
};

type SseFrame = { event: string; data: unknown };

/**
 * POST + SSE reader.
 *
 * `EventSource` cannot POST, so the stream is read off `fetch` by hand. The
 * frame parser is deliberately tolerant: it ignores comment lines, unknown
 * events, and a trailing partial frame left by a dropped connection.
 */
export function streamChat(
  body: { message: string; history: { role: string; content: string }[]; workspace?: string },
  handlers: ChatHandlers,
  mode: ChatMode = "fast"
): () => void {
  const controller = new AbortController();

  (async () => {
    try {
      const response = await fetch(mode === "agent" ? "/api/agent" : "/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: controller.signal,
      });

      if (!response.ok || !response.body) {
        handlers.onError?.(`请求失败：HTTP ${response.status}`);
        return;
      }

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });

        let boundary = buffer.indexOf("\n\n");
        while (boundary !== -1) {
          const raw = buffer.slice(0, boundary);
          buffer = buffer.slice(boundary + 2);
          const frame = parseFrame(raw);
          if (frame) dispatch(frame, handlers);
          boundary = buffer.indexOf("\n\n");
        }
      }
    } catch (error) {
      if ((error as Error).name !== "AbortError") {
        handlers.onError?.((error as Error).message || "连接中断");
      }
    }
  })();

  return () => controller.abort();
}

function parseFrame(raw: string): SseFrame | null {
  let event = "message";
  const data: string[] = [];

  for (const line of raw.split("\n")) {
    if (line.startsWith(":")) continue;
    if (line.startsWith("event:")) event = line.slice(6).trim();
    else if (line.startsWith("data:")) data.push(line.slice(5).trim());
  }

  if (!data.length) return null;
  try {
    return { event, data: JSON.parse(data.join("\n")) };
  } catch {
    return null;
  }
}

function dispatch(frame: SseFrame, handlers: ChatHandlers): void {
  const payload = frame.data as Record<string, unknown>;

  switch (frame.event) {
    case "stage":
      handlers.onStage?.(
        payload.stage as Stage,
        String(payload.label ?? "")
      );
      break;
    case "retrieved":
      handlers.onRetrieved?.(Number(payload.count ?? 0), Number(payload.elapsed_ms ?? 0));
      break;
    case "sources":
      handlers.onSources?.(
        (payload.items as Source[]) ?? [],
        String(payload.method ?? "")
      );
      break;
    case "token":
      handlers.onToken?.(String(payload.delta ?? ""));
      break;
    case "plan":
      handlers.onPlan?.(
        String(payload.planner ?? ""),
        (payload.steps as PlanStep[]) ?? [],
        String(payload.stopped ?? "")
      );
      break;
    case "tool":
      handlers.onTool?.(payload as unknown as ToolTrace);
      break;
    case "done":
      handlers.onDone?.({
        elapsed_ms: Number(payload.elapsed_ms ?? 0),
        mode: String(payload.mode ?? ""),
        citations: (payload.citations as string[]) ?? [],
        planner: payload.planner ? String(payload.planner) : undefined,
      });
      break;
    case "error":
      handlers.onError?.(String(payload.message ?? "未知错误"));
      break;
    default:
      break;
  }
}
