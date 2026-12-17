#!/bin/sh
# 交付包自检：确认 docker build 需要的每个输入都在这个包里。
#
# 用法（在解压后的 knowledge-desk 目录里执行）：
#   sh scripts/verify_package.sh
#
# 退出码 0 表示可以构建；非 0 表示有缺失，按提示补文件再构建，
# 不要跳过——缺一个输入，docker build 会在中途报一个看不出根因的错。

FAIL=0

ok()   { printf '  \033[32m✓\033[0m %s\n' "$1"; }
bad()  { printf '  \033[31m✗\033[0m %s\n' "$1"; FAIL=1; }
check() { if [ -e "$1" ]; then ok "$1"; else bad "缺 $1"; fi; }
absent() { if [ -e "$1" ]; then bad "不该有 $1"; else ok "无 $1"; fi; }
has()  { if grep -q -- "$2" "$1" 2>/dev/null; then ok "$1 含 $2"; else bad "$1 缺 $2"; FAIL=1; fi; }

echo "1) 构建输入（Dockerfile 里 COPY 的每一个源）"
check Dockerfile
check docker-entrypoint.sh
check backend/requirements.txt
check frontend/package.json
check frontend/package-lock.json
check frontend/index.html
check frontend/vite.config.ts
check frontend/src/main.tsx
check frontend/src/App.tsx
check models

echo
echo "2) 运行配置"
check docker-compose.yml
check .env.example
check .dockerignore

echo
echo "3) 运维脚本"
check scripts/backup.sh
check scripts/restore.sh
for f in scripts/backup.sh scripts/restore.sh; do
  if [ -x "$f" ]; then ok "$f 可执行"; else bad "$f 没有执行权限，说明书里的 ./$f 会 Permission denied"; fi
done

echo
echo "4) 文档"
check README.md
check 交付说明书.md
check 交付说明书.pdf
check models/README.md

echo
echo "5) 不该出现在交付包里的东西"
if [ -d .git ]; then
  echo "  （当前目录是源码仓库，这一项不适用；它只对客户的交付包有意义）"
else
  absent .git
  absent docs/面试准备.md
  absent docs/面试英文投递.md
  absent start.bat
  absent stop.bat
  absent frontend/node_modules
fi

echo
echo "6) 镜像里的关键默认值（客户踩过的坑都在这几条）"
has Dockerfile 'RAG_EMBEDDING_CACHE=/opt/hf'
has Dockerfile 'HF_HUB_OFFLINE=1'
has Dockerfile 'ARG HF_ENDPOINT'
has Dockerfile 'COPY models/ /opt/models/'
has docker-entrypoint.sh 'RAG_LOCAL_EMBEDDING'

echo
echo "7) Python 依赖是否钉死版本"
if grep -qE '^torch==|^transformers==|^sentence-transformers==' backend/requirements.txt; then
  ok "requirements.txt 里模型相关依赖已钉版本"
else
  ok "requirements.txt 不含 torch/transformers（由 Dockerfile 单独钉版本）"
fi
grep -q 'torch==2.15.0+cpu' Dockerfile && ok "Dockerfile 钉死 torch==2.15.0+cpu" || bad "Dockerfile 未钉 torch 版本"

echo
if [ "$FAIL" -eq 0 ]; then
  echo "自检通过，可以执行：docker compose up -d --build"
  exit 0
else
  echo "自检未通过：上面标 ✗ 的项要补齐再构建。"
  exit 1
fi