#!/bin/sh
# 容器启动前要替客户处理两件事：
#   1. 数据目录可写（绑定挂载时宿主机目录可能不是 1000:1000）。
#   2. 决定用哪个嵌入模型：镜像里带了离线模型就用绝对路径，否则回落到模型名。
# 管理员初始密码不在这里打，由应用启动时输出到容器日志（docker compose logs）。
set -e

DATA_DIR="$(dirname "${RAG_DB_PATH:-/data/knowledge_desk.db}")"
mkdir -p "$DATA_DIR" 2>/dev/null || true

if [ ! -w "$DATA_DIR" ]; then
  echo "[knowledge-desk] 警告：$DATA_DIR 不可写，数据库将无法保存。" >&2
  echo "[knowledge-desk] 请把宿主机目录的所有者改为 UID 1000，或改用命名卷。" >&2
fi

if [ -z "$RAG_LOCAL_EMBEDDING" ]; then
  if [ -f /opt/models/bge-small-zh-v1.5/config.json ]; then
    export RAG_LOCAL_EMBEDDING=/opt/models/bge-small-zh-v1.5
    echo "[knowledge-desk] 使用镜像内置的离线模型：$RAG_LOCAL_EMBEDDING"
  else
    export RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5
    echo "[knowledge-desk] 使用模型名 BAAI/bge-small-zh-v1.5（从 /opt/hf 缓存加载）"
  fi
fi

exec "$@"
