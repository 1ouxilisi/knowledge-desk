import { useState } from "react";
import type { Source } from "../lib/types";

type Props = {
  items: Source[];
  method?: string;
};

export default function SourceList({ items, method }: Props) {
  const [open, setOpen] = useState(false);
  if (!items.length) return null;

  return (
    <div className="mt-3 border-t border-slate-100 pt-2">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex w-full items-center gap-2 text-left text-[11px] text-ink-500 transition-colors hover:text-ink-700"
      >
        <span className="font-medium">
          {items.length} 条引用
        </span>
        {method && (
          <span className="rounded bg-slate-100 px-1.5 py-0.5 font-mono text-[10px] text-ink-500">
            {method}
          </span>
        )}
        <span className="ml-auto text-ink-300">{open ? "收起" : "展开"}</span>
      </button>

      {open && (
        <ul className="mt-2 space-y-2">
          {items.map((item, index) => (
            <li
              key={item.id}
              className="rounded-lg border border-slate-100 bg-slate-50/60 p-2.5"
            >
              <div className="flex items-center gap-2 text-[11px] text-ink-500">
                <span className="flex h-4 w-4 items-center justify-center rounded bg-white font-mono text-[10px] text-accent-600 ring-1 ring-slate-200">
                  {index + 1}
                </span>
                <span className="truncate font-medium text-ink-700">{item.title}</span>
                <span className="ml-auto shrink-0 font-mono text-[10px] text-ink-300">
                  {item.score.toFixed(3)}
                </span>
              </div>
              <p className="mt-1.5 line-clamp-3 text-[11px] leading-relaxed text-ink-500">
                {item.preview}
              </p>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
