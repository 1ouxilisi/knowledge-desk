import { useRef, useState } from "react";
import type { Doc, Status } from "../lib/types";

type Props = {
  docs: Doc[];
  status: Status | null;
  onUpload: (file: File) => Promise<void>;
  onDelete: (id: string) => Promise<void>;
};

const ACCEPT = ".md,.markdown,.txt,.pdf,.docx,.csv,.json,.yaml,.yml,.log";

export default function Docs({ docs, status, onUpload, onDelete }: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [note, setNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  async function handleFiles(files: FileList | null) {
    const file = files?.[0];
    if (!file) return;
    setBusy(true);
    setNote(null);
    try {
      await onUpload(file);
      setNote({ kind: "ok", text: `已索引 ${file.name}` });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-slate-200/70 px-4 py-3">
        <div className="flex items-baseline justify-between">
          <h2 className="text-[12px] font-semibold tracking-wide text-ink-700">知识库</h2>
          {status && (
            <span className="font-mono text-[10px] text-ink-300">
              {status.documents} 篇 · {status.chunks} 段
            </span>
          )}
        </div>
        {status && (
          <p className="mt-1 font-mono text-[10px] text-ink-300">
            embed {status.embedding} · llm {status.live_llm ? status.llm : "offline"} · top{status.top_k}→rerank
            {status.rerank_k}
          </p>
        )}
      </div>

      <div className="px-4 pt-3">
        <div
          onDragOver={(event) => {
            event.preventDefault();
            setDragging(true);
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={(event) => {
            event.preventDefault();
            setDragging(false);
            void handleFiles(event.dataTransfer.files);
          }}
          onClick={() => inputRef.current?.click()}
          className={[
            "cursor-pointer rounded-xl border border-dashed px-3 py-5 text-center transition-colors",
            dragging
              ? "border-accent-500 bg-accent-50"
              : "border-slate-300 bg-slate-50/60 hover:border-accent-500 hover:bg-accent-50/50",
          ].join(" ")}
        >
          <p className="text-[12px] font-medium text-ink-700">
            {busy ? "解析并索引中…" : "拖入文件，或点击上传"}
          </p>
          <p className="mt-1 text-[10px] text-ink-300">Markdown / TXT / CSV / JSON / PDF</p>
        </div>
        <input
          ref={inputRef}
          type="file"
          accept={ACCEPT}
          className="hidden"
          onChange={(event) => void handleFiles(event.target.files)}
        />
        {note && (
          <p
            className={[
              "mt-2 text-[11px]",
              note.kind === "ok" ? "text-emerald-600" : "text-red-600",
            ].join(" ")}
          >
            {note.text}
          </p>
        )}
      </div>

      <ul className="mt-3 flex-1 space-y-1 overflow-y-auto px-3 pb-4">
        {docs.map((doc) => (
          <li
            key={doc.id}
            className="group flex items-start gap-2 rounded-lg px-2 py-2 hover:bg-slate-50"
          >
            <div className="min-w-0 flex-1">
              <p className="truncate text-[12px] font-medium text-ink-700">{doc.title}</p>
              <p className="mt-0.5 font-mono text-[10px] text-ink-300">
                {doc.chunks} 段 · {doc.chars.toLocaleString()} 字符
              </p>
            </div>
            <button
              type="button"
              onClick={() => void onDelete(doc.id)}
              className="mt-0.5 shrink-0 rounded px-1 text-[11px] text-ink-300 opacity-0 transition-opacity hover:text-red-600 group-hover:opacity-100"
              aria-label={`删除 ${doc.title}`}
            >
              ✕
            </button>
          </li>
        ))}
        {docs.length === 0 && (
          <li className="px-2 py-4 text-center text-[11px] text-ink-300">
            还没有文档。上传一份开始。
          </li>
        )}
      </ul>

      {status && (
        <div className="border-t border-slate-200/70 px-4 py-3">
          <p className="text-[10px] font-medium text-ink-500">索引参数</p>
          <div className="mt-1.5 grid grid-cols-2 gap-x-2 gap-y-1 font-mono text-[10px] text-ink-300">
            <span>chunk {status.chunk_size}</span>
            <span>overlap {status.chunk_overlap}</span>
            <span>recall {status.top_k}</span>
            <span>rerank {status.rerank_k}</span>
          </div>
        </div>
      )}
    </div>
  );
}
