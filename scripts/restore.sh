#!/bin/sh
# 恢复：从 backup.sh 产出的 tar.gz 还原到一个全新的数据卷。
#
#   ./scripts/restore.sh backups/knowledge-desk-20261214-153000.tar.gz
#
# 会先停服务，覆盖数据库文件，再启动。旧库会被改名保留一份，不会直接删。
set -e

if [ ! -f docker-compose.yml ]; then
  echo "请在包含 docker-compose.yml 的项目根目录运行本脚本" >&2
  exit 1
fi

ARCHIVE="$1"
if [ -z "$ARCHIVE" ] || [ ! -f "$ARCHIVE" ]; then
  echo "用法：$0 <备份文件.tar.gz>" >&2
  exit 1
fi

WORK="$(mktemp -d)"
tar -xzf "$ARCHIVE" -C "$WORK"
DB="$(find "$WORK" -name knowledge_desk.db -type f | head -1)"
if [ -z "$DB" ]; then
  echo "压缩包里没有 knowledge_desk.db" >&2
  exit 1
fi

echo "==> 停止服务"
docker compose down

VOLUME="$(docker volume ls --format '{{.Name}}' | grep '_kd-data$' | head -1 || true)"
if [ -z "$VOLUME" ]; then
  # 卷还不存在（这台机器从没跑过 docker compose up），按 compose 的命名规则推。
  # compose 用目录名做项目名，转小写并去掉非法字符。
  PROJ="$(basename "$(pwd)" | tr '[:upper:]' '[:lower:]' | sed 's/[^a-z0-9_-]//g')"
  VOLUME="${PROJ}_kd-data"
  echo "==> 未找到现成数据卷，按目录名推断为 $VOLUME（首次启动会自动创建）"
fi

echo "==> 覆盖数据（卷：$VOLUME）"
docker run --rm \
  -v "${VOLUME}:/data" \
  -v "$(cd "$(dirname "$DB")" && pwd):/backup:ro" \
  alpine sh -c '
    set -e
    if [ -f /data/knowledge_desk.db ]; then
      mv /data/knowledge_desk.db "/data/knowledge_desk.db.before-$(date +%Y%m%d-%H%M%S)"
    fi
    rm -f /data/knowledge_desk.db-wal /data/knowledge_desk.db-shm
    cp /backup/knowledge_desk.db /data/knowledge_desk.db
    chown 1000:1000 /data/knowledge_desk.db
  '

rm -rf "$WORK"

echo "==> 启动"
docker compose up -d
echo "==> 完成。健康检查：curl http://127.0.0.1:${KD_PORT:-8100}/api/health"