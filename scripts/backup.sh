#!/bin/sh
# 备份：把正在跑的服务的数据目录打包成带时间戳的 tar.gz。
#
#   ./scripts/backup.sh                 # 输出到 ./backups/
#   ./scripts/backup.sh /mnt/nas/kd     # 输出到指定目录
#
# 用 SQLite 的在线备份接口而不是直接 cp：服务运行中直接复制可能拿到半页。
# 这里通过容器的 python 调 db.backup_to()，写完再打包，不需要停服务。
set -e

TARGET="${1:-./backups}"
mkdir -p "$TARGET"
STAMP="$(date +%Y%m%d-%H%M%S)"
TMP="kd-backup-$STAMP"
mkdir -p "/tmp/$TMP"

echo "==> 导出数据库"
docker compose exec -T knowledge-desk python - <<'PY'
import os, sys
sys.path.insert(0, "/app/backend")
from app.db import Database
db = Database(os.environ["RAG_DB_PATH"])
out = db.backup_to("/tmp/kd-snapshot.db")
print(f"    snapshot: {out} ({os.path.getsize(out)} bytes)")
PY

docker compose cp knowledge-desk:/tmp/kd-snapshot.db "/tmp/$TMP/knowledge_desk.db"
docker compose exec -T knowledge-desk rm -f /tmp/kd-snapshot.db

cat > "/tmp/$TMP/RESTORE.txt" <<'TXT'
恢复步骤：
1. docker compose down
2. docker run --rm -v knowledge-desk_kd-data:/data -v "$PWD":/backup alpine \
     sh -c "rm -f /data/knowledge_desk.db* && cp /backup/knowledge_desk.db /data/"
   （卷名以 docker volume ls 里实际的为准）
3. docker compose up -d
TXT

tar -czf "$TARGET/knowledge-desk-$STAMP.tar.gz" -C /tmp "$TMP"
rm -rf "/tmp/$TMP"

echo "==> 完成：$TARGET/knowledge-desk-$STAMP.tar.gz"
ls -lh "$TARGET/knowledge-desk-$STAMP.tar.gz"