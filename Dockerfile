# Knowledge Desk — 交付版镜像。
#
# 与 demo 镜像的区别：
#   1. 数据目录 /data 是显式卷，容器重建不会带走知识库。
#   2. 以非 root 用户运行；数据目录归该用户所有。
#   3. torch 走 CPU 轮子，避免把 2 GB 的 CUDA 运行时装进一个用不到 GPU 的镜像。
#   4. 模型在构建期下载好，冷启动只从本地磁盘加载。

# ---------- stage 1: React/TS UI ----------
FROM node:22-slim AS ui
WORKDIR /ui

COPY frontend/package.json frontend/package-lock.json* ./
RUN npm ci --no-audit --no-fund

COPY frontend/ ./
RUN npm run build

# ---------- stage 2: python runtime ----------
FROM python:3.12-slim
WORKDIR /app

# 模型缓存目录必须与构建期下载时的 cache_folder 一致：构建把模型写到
# /opt/hf/models--BAAI--bge-small-zh-v1.5，而 HF_HOME 会让库去 /opt/hf/hub
# 下找，两者差一层目录。不设这个默认值，裸 docker run 起来就找不到模型
# （用 compose 因为 compose 传了这个变量，所以没暴露）。
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8100 \
    RAG_DB_PATH=/data/knowledge_desk.db \
    HF_HOME=/opt/hf \
    RAG_EMBEDDING_CACHE=/opt/hf \
    HF_HUB_DISABLE_TELEMETRY=1

RUN useradd -m -u 1000 appuser && mkdir -p /data /opt/hf && chown -R appuser:appuser /data /opt/hf

COPY backend/requirements.txt ./backend/requirements.txt
# 版本全部钉死：这三个是本机实测跑通的那一组，不 pin 的话镜像内容会随
# 上游发版漂移，客户半年后重建出来的行为可能和验收时不一样。
RUN pip install --no-cache-dir -r backend/requirements.txt \
 && pip install --no-cache-dir "torch==2.15.0+cpu" --index-url https://download.pytorch.org/whl/cpu \
 && pip install --no-cache-dir "transformers==5.27.1" "sentence-transformers==6.3.0"

# 中文嵌入模型。两条路，按构建上下文自动选择：
#   1. 上下文里有 models/bge-small-zh-v1.5/（离线包，内网部署走这条）
#   2. 没有就联网下载到 HF 缓存（国内默认经 hf-mirror，直连官方在国内不通）
# 无论哪条，运行时都不再需要联网。
# 下载源可用 --build-arg HF_ENDPOINT=https://huggingface.co 覆盖。
ARG HF_ENDPOINT=https://hf-mirror.com
COPY models/ /opt/models/
# 镜像站会挂（2026-12-15 实测 hf-mirror.com 全站 502），所以不能只认一个源：
# 先用 HF_ENDPOINT 指定的，失败自动换另一个，两个都不通才报错。
RUN set -e; \
    if [ -f /opt/models/bge-small-zh-v1.5/config.json ]; then \
        echo "[model] 使用构建上下文中的离线模型，跳过下载"; \
        du -sh /opt/models/bge-small-zh-v1.5; \
    else \
        if [ "${HF_ENDPOINT}" = "https://huggingface.co" ]; then alt="https://hf-mirror.com"; else alt="https://huggingface.co"; fi; \
        fetch() { echo "[model] 从 $1 下载 BAAI/bge-small-zh-v1.5"; HF_ENDPOINT="$1" python -c "from sentence_transformers import SentenceTransformer as _S; _S('BAAI/bge-small-zh-v1.5', cache_folder='/opt/hf')"; }; \
        fetch "${HF_ENDPOINT}" || { echo "[model] 主源不通，换 ${alt}"; fetch "${alt}"; }; \
    fi

# 运行期不再访问 Hugging Face：模型已经在镜像里，联网校验毫无收益，却会让
# 内网/离线环境每次启动多等 40 秒（5 次退避重试 × 8 秒）后才回落缓存。
# 确实要从网上换模型时，docker run -e HF_HUB_OFFLINE=0 覆盖。
ENV HF_HUB_OFFLINE=1

COPY backend/ ./backend/
COPY --from=ui /ui/dist ./frontend/dist
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh && chown -R appuser:appuser /app

USER appuser
EXPOSE 8100

# start-period 按实测留余量：guard 关闭时冷启动约 30 秒，开启时要加载第二个
# 交叉编码器，约 2 分钟。给到 120 秒，慢一点的机器也不会被误判成不健康。
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
  CMD python -c "import os,urllib.request;port=os.environ.get('PORT','8100');urllib.request.urlopen('http://127.0.0.1:'+port+'/api/health',timeout=3)"

ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
CMD ["sh", "-c", "cd backend && uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8100}"]