import { useRef, useState } from "react";
import { api, type DocumentChunks, type Workspace } from "../lib/api";
import type { Doc } from "../lib/types";

type Props = {
  workspaces: Workspace[];
  currentId: string | null;
  docs: Doc[];
  isAdmin: boolean;
  onSelect: (id: string) => void;
  onRefresh: () => Promise<void>;
};

const ACCEPT = ".md,.markdown,.txt,.pdf,.docx,.csv,.json,.yaml,.yml,.log";

export default function WorkspacePanel({
  workspaces,
  currentId,
  docs,
  isAdmin,
  onSelect,
  onRefresh,
}: Props) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [note, setNote] = useState<{ kind: "ok" | "err"; text: string } | null>(null);
  const [creating, setCreating] = useState(false);
  const [newName, setNewName] = useState("");
  const [preview, setPreview] = useState<DocumentChunks | null>(null);
  const [previewBusy, setPreviewBusy] = useState(false);
  const [previewError, setPreviewError] = useState("");
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [renaming, setRenaming] = useState(false);
  const [renameDraft, setRenameDraft] = useState("");
  const [renamingBusy, setRenamingBusy] = useState(false);

  async function openPreview(doc: Doc) {
    if (!currentId) return;
    setPreviewBusy(true);
    setPreviewError("");
    setPreview(null);
    try {
      const data = await api.documentChunks(currentId, doc.id);
      setPreview(data);
    } catch (error) {
      setPreviewError((error as Error).message);
    } finally {
      setPreviewBusy(false);
    }
  }

  const current = workspaces.find((ws) => ws.id === currentId) ?? null;

  async function upload(files: FileList | File[] | null) {
    const list = files ? Array.from(files) : [];
    if (list.length === 0 || !currentId) return;
    if (list.length > 20) {
      setNote({ kind: "err", text: "单次最多上传 20 个文件" });
      if (inputRef.current) inputRef.current.value = "";
      return;
    }
    setBusy(true);
    setNote(null);
    try {
      if (list.length === 1) {
        const result = await api.upload(currentId, list[0]);
        await onRefresh();
        setNote({ kind: "ok", text: `已索引 ${result.title}（${result.chunks} 段）` });
      } else {
        const result = await api.uploadMany(currentId, list);
        if (result.succeeded > 0) await onRefresh();
        if (result.failed === 0) {
          setNote({ kind: "ok", text: `已索引 ${result.succeeded} 份文档` });
        } else {
          const failed = result.items.filter((item) => !item.ok);
          const detail = failed
            .slice(0, 3)
            .map((item) => `${item.filename}（${item.error ?? "上传失败"}）`)
            .join("；");
          const more = failed.length > 3 ? ` 等 ${failed.length} 份` : "";
          setNote({
            kind: "err",
            text: `成功 ${result.succeeded} 份，失败 ${result.failed} 份：${detail}${more}`,
          });
        }
      }
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setBusy(false);
      if (inputRef.current) inputRef.current.value = "";
    }
  }

  async function remove(id: string) {
    if (!window.confirm("删除这份文档？其分块和向量会一并移除。")) return;
    try {
      await api.deleteDocument(id);
      if (preview?.document.id === id) setPreview(null);
      await onRefresh();
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function create() {
    const name = newName.trim();
    if (!name) return;
    try {
      const ws = await api.createWorkspace(name);
      setNewName("");
      setCreating(false);
      setConfirmingDelete(false);
      setRenaming(false);
      await onRefresh();
      onSelect(ws.id);
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    }
  }

  async function renameCurrent() {
    if (!currentId || !current) return;
    const name = renameDraft.trim();
    if (!name) {
      setNote({ kind: "err", text: "知识库名称不能为空" });
      return;
    }
    setRenamingBusy(true);
    setNote(null);
    try {
      await api.renameWorkspace(currentId, name, current.description);
      setRenaming(false);
      await onRefresh();
      setNote({ kind: "ok", text: `知识库已改名为「${name}」` });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setRenamingBusy(false);
    }
  }

  async function deleteCurrent() {
    if (!currentId || !current) return;
    if (workspaces.length <= 1) {
      setConfirmingDelete(false);
      setNote({ kind: "err", text: "至少保留一个知识库；先新建一个再删除当前库" });
      return;
    }
    setDeleting(true);
    setNote(null);
    try {
      const name = current.name;
      await api.deleteWorkspace(currentId);
      setConfirmingDelete(false);
      setRenaming(false);
      setPreview(null);
      setPreviewError("");
      await onRefresh();
      setNote({ kind: "ok", text: `已删除知识库「${name}」` });
    } catch (error) {
      setNote({ kind: "err", text: (error as Error).message });
    } finally {
      setDeleting(false);
    }
  }

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-slate-200/70 px-4 py-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-[12px] font-semibold tracking-wide text-ink-700">知识库</h2>
          {isAdmin && (
            <div className="flex items-center gap-1">
              <button
                type="button"
                onClick={() => setCreating((value) => !value)}
                className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-ink-500 hover:bg-slate-50"
              >
                {creating ? "取消" : "新建"}
              </button>
              {current && (
                <>
                  <button
                    type="button"
                    onClick={() => {
                      setRenaming((value) => !value);
                      setRenameDraft(current.name);
                      setConfirmingDelete(false);
                    }}
                    className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-ink-500 hover:bg-slate-50"
                  >
                    {renaming ? "取消" : "重命名"}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setConfirmingDelete((value) => !value);
                      setRenaming(false);
                    }}
                    className="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-ink-400 hover:border-red-200 hover:bg-red-50 hover:text-red-600"
                  >
                    {confirmingDelete ? "取消" : "删除"}
                  </button>
                </>
              )}
            </div>
          )}
        </div>

        {renaming && current && (
          <div className="mt-2 flex gap-1">
            <input
              value={renameDraft}
              onChange={(event) => setRenameDraft(event.target.value)}
              onKeyDown={(event) => event.key === "Enter" && void renameCurrent()}
              maxLength={120}
              placeholder="知识库新名称"
              className="min-w-0 flex-1 rounded border border-slate-200 px-2 py-1 text-[11px] outline-none focus:border-accent-400"
            />
            <button
              type="button"
              disabled={renamingBusy}
              onClick={() => void renameCurrent()}
              className="rounded bg-ink-900 px-2 py-1 text-[10px] text-white disabled:opacity-40"
            >
              {renamingBusy ? "保存中…" : "保存"}
            </button>
          </div>
        )}

        {confirmingDelete && current && (
          <div className="mt-2 rounded border border-red-200 bg-red-50/70 p-2">
            <p className="text-[10px] leading-relaxed text-red-700">
              删除「{current.name}」？库内 {current.documents} 篇文档、{current.chunks} 个片段和成员授权会一并清除，不可恢复。
            </p>
            <div className="mt-1.5 flex gap-1.5">
              <button
                type="button"
                disabled={deleting}
                onClick={() => void deleteCurrent()}
                className="rounded bg-red-600 px-2 py-1 text-[10px] text-white disabled:opacity-40"
              >
                {deleting ? "删除中…" : "确认删除"}
              </button>
              <button
                type="button"
                disabled={deleting}
                onClick={() => setConfirmingDelete(false)}
                className="rounded border border-slate-200 bg-white px-2 py-1 text-[10px] text-ink-500"
              >
                取消
              </button>
            </div>
          </div>
        )}

        {creating && (
          <div className="mt-2 flex gap-1">
            <input
              value={newName}
              onChange={(event) => setNewName(event.target.value)}
              onKeyDown={(event) => event.key === "Enter" && create()}
              placeholder="新知识库名称"
              className="min-w-0 flex-1 rounded border border-slate-200 px-2 py-1 text-[11px] outline-none focus:border-accent-400"
            />
            <button
              type="button"
              onClick={create}
              className="rounded bg-ink-900 px-2 py-1 text-[10px] text-white"
            >
              建
            </button>
          </div>
        )}

        <select
          value={currentId ?? ""}
          onChange={(event) => {
            setPreview(null);
            setPreviewError("");
            setConfirmingDelete(false);
            setRenaming(false);
            onSelect(event.target.value);
          }}
          className="mt-2 w-full rounded border border-slate-200 bg-white px-2 py-1.5 text-[12px] outline-none focus:border-accent-400"
        >
          {workspaces.map((ws) => (
            <option key={ws.id} value={ws.id}>
              {ws.name}（{ws.documents}）
            </option>
          ))}
        </select>

        {current && (
          <p className="mt-1.5 font-mono text-[10px] text-ink-300">
            {current.documents} 篇 · {current.chunks} 段 · {current.characters} 字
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
            void upload(event.dataTransfer.files);
          }}
          onClick={() => inputRef.current?.click()}
          className={[
            "cursor-pointer rounded border border-dashed px-3 py-4 text-center text-[11px] transition",
            dragging
              ? "border-accent-400 bg-accent-50 text-accent-600"
              : "border-slate-200 text-ink-400 hover:border-slate-300",
          ].join(" ")}
        >
          {busy ? "上传并建索引中…" : "拖入一个或多个文件，或点击上传"}
          <div className="mt-1 text-[10px] text-ink-300">Markdown / TXT / PDF / CSV / JSON · 最多 20 个</div>
        </div>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={ACCEPT}
          className="hidden"
          onChange={(event) => void upload(event.target.files)}
        />
        {note && (
          <p
            className={[
              "mt-2 break-words text-[10px]",
              note.kind === "ok" ? "text-emerald-600" : "text-red-600",
            ].join(" ")}
          >
            {note.text}
          </p>
        )}
      </div>

      <div className="mt-3 min-h-0 flex-1 overflow-y-auto px-4 pb-4">
        {docs.length === 0 && (
          <p className="mt-4 text-[11px] text-ink-300">暂无文档</p>
        )}
        <ul className="space-y-1.5">
          {docs.map((doc) => (
            <li
              key={doc.id}
              className="group flex items-start gap-2 rounded border border-transparent px-2 py-1.5 hover:border-slate-200 hover:bg-slate-50"
            >
              <div className="min-w-0 flex-1">
                <button
                  type="button"
                  onClick={() => void openPreview(doc)}
                  title="点击查看分块"
                  className="block max-w-full truncate text-left text-[11px] font-medium text-ink-700 hover:text-accent-600"
                >
                  {doc.title}
                </button>
                <p className="mt-0.5 font-mono text-[9px] text-ink-300">
                  {doc.chunks} 段 · {doc.chars} 字
                </p>
              </div>
              <button
                type="button"
                onClick={() => void openPreview(doc)}
                className="text-[10px] text-ink-300 hover:text-accent-600"
              >
                分段
              </button>
              <button
                type="button"
                onClick={() => void remove(doc.id)}
                className="text-[10px] text-ink-300 opacity-0 transition group-hover:opacity-100 hover:text-red-500"
              >
                删除
              </button>
            </li>
          ))}
        </ul>
      </div>

      {(preview || previewBusy || previewError) && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-ink-900/40 p-4"
          onClick={() => {
            if (!previewBusy) {
              setPreview(null);
              setPreviewError("");
            }
          }}
        >
          <div
            className="flex max-h-[82vh] w-full max-w-2xl flex-col overflow-hidden rounded-xl bg-white shadow-xl"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="flex items-start justify-between gap-3 border-b border-slate-200 px-5 py-3">
              <div className="min-w-0">
                <h3 className="truncate text-[13px] font-semibold text-ink-800">
                  {preview?.document.title ?? "读取分段中…"}
                </h3>
                {preview && (
                  <p className="mt-0.5 font-mono text-[10px] text-ink-400">
                    {preview.document.chunk_count} 段 · {preview.document.chars} 字
                    {preview.truncated ? " · 仅显示前 200 段" : ""}
                  </p>
                )}
              </div>
              <button
                type="button"
                onClick={() => {
                  setPreview(null);
                  setPreviewError("");
                }}
                className="rounded border border-slate-200 px-2 py-0.5 text-[11px] text-ink-500 hover:bg-slate-50"
              >
                关闭
              </button>
            </div>
            <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">
              {previewBusy && <p className="text-[12px] text-ink-400">读取分段中…</p>}
              {previewError && (
                <p className="text-[12px] text-red-600">读取失败：{previewError}</p>
              )}
              {preview && preview.items.length === 0 && (
                <p className="text-[12px] text-ink-400">这份文档没有可显示的分段。</p>
              )}
              {preview && (
                <ol className="space-y-3">
                  {preview.items.map((item) => (
                    <li key={item.index} className="rounded-lg border border-slate-200 bg-slate-50/60 p-3">
                      <p className="mb-1 font-mono text-[10px] text-ink-400">
                        第 {item.index + 1} 段 · {item.chars} 字
                      </p>
                      <p className="whitespace-pre-wrap break-words text-[12px] leading-relaxed text-ink-700">
                        {item.text}
                      </p>
                    </li>
                  ))}
                </ol>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}