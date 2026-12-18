#!/bin/sh
# 从交付说明书.md 重新生成 PDF，并验证关键内容真的在 PDF 里。
# 只检查页数不够：pandoc 可能悄悄失败，留下上一版 PDF。
set -e
cd "$(dirname "$0")/.."

pandoc 交付说明书.md -o 交付说明书.pdf \
  --pdf-engine=xelatex \
  -V geometry:margin=2cm -V papersize=a4 -V fontsize=9.5pt \
  -V colorlinks=true -V linkcolor=black -V urlcolor=blue \
  --no-highlight -H scripts/pdf-header.tex

python3 - <<'PY'
from pypdf import PdfReader
text = "\n".join(page.extract_text() or "" for page in PdfReader("交付说明书.pdf").pages)
required = [
    "并发实测",
    "自动对齐结构",
    "192 项",
    "每日配额",
    "指代",
    "幂等重放",
    "指标持久化",
    "导出 CSV",
    "领域词典",
    "回答反馈",
    "API 令牌",
    "自动备份",
    "备份校验",
    "批量上传",
    "首次登录时知识库是空的",
    "完全离线",
    "hf-mirror",
    "2.25 GB",
    "HF_HUB_OFFLINE",
    "RAG_EMBEDDING_CACHE",
    "不用 Docker",
    "2.9.1",
    "WSL2",
    "sleep infinity",
    "vmIdleTimeout",
    "502",
    "答偏",
    "5166",
]
missing = [phrase for phrase in required if phrase not in text]
if missing:
    raise SystemExit(f"PDF 里缺少本版内容：{missing}，多半是 pandoc 没真正写文件")
print(f"PDF 校验通过：{len(PdfReader('交付说明书.pdf').pages)} 页，关键段落齐全")
PY
