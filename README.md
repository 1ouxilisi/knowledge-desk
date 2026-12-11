# Knowledge Desk · RAG 知识台

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/1ouxilisi/knowledge-desk)

![首页](docs/home.png)

一个可直接部署的 RAG 问答服务：上传文档 → 切分索引 → 混合检索 → 重排序 → 流式回答，回答带可回查的引用。

前后端同仓，`docker build` 一条命令出镜像；不配置任何 API Key 也能跑（离线抽取式回答），配上任意 OpenAI 兼容端点即切换为真实模型生成。

---

## 它解决什么

企业内部文档问答最常见的失败不是「模型不够强」，而是三件事：

1. **检索不到** —— 只做向量检索，遇到错误码、产品型号、人名这类精确匹配就失灵。
2. **召回了但没用上** —— 十几条候选一股脑塞进上下文，模型被噪声带偏。
3. **答了但无法核对** —— 没有引用，用户不敢信，出错也追不到源头。

这个项目对每一条都给了工程解法：混合检索、两阶段重排、引用编号回查。

---

## 架构

```
浏览器 (React + TS)
   │  POST /api/chat  ── SSE ──▶  stage / retrieved / sources / token / done
   ▼
FastAPI
   ├─ ingest.py    解析 (.md/.txt/.csv/.json/.pdf) → 结构优先切分 + 重叠
   ├─ store.py     文档存储 + 混合索引（稠密向量 0.6 + 词法 TF-IDF 0.4）
   ├─ rerank.py    二阶段重排（LLM 打分，失败退回启发式）
   └─ rag/llm.py   任 OpenAI 兼容端点；无 key 时走离线抽取式
```

技术栈：FastAPI · Pydantic · React 18 · TypeScript · Vite · Tailwind。

---

## 关键设计决策

**1. 混合检索，而不是纯向量。**
向量擅长语义相近，但在专有名词、错误码、型号上会漏。两路各取 top-k，按 0.6/0.4 加权融合。权重是超参，应该在评测集上调，不是拍脑袋。

**2. 两阶段检索：召回 6 条，重排 3 条。**
第一阶段为了不漏而放宽，第二阶段用更贵的信号提精度。LLM 重排有完整兜底：解析失败、超时、没有 key，一律退回启发式排序，服务不会因为重排挂了而整体不可用。

**3. 阻塞调用一律丢线程池。**
embedding 和上游模型调用都是同步 I/O。直接在 `async def` 里调用会堵死事件循环，一个请求等模型时其他请求全部排队。这里的做法是 worker 线程跑完整管线，通过 `asyncio.Queue` 把增量回传给 SSE 生成器。

**4. 全量重建索引，而不是增量。**
个人 / 团队知识库通常在几百到几千个 chunk，全量重建是毫秒级，换来的是索引和文档永远一致。增量索引只在超大规模下才划算，代价是引入「残留向量、孤儿 id」这类很难排查的漂移问题。这个取舍写进了 `store.py` 的模块注释。

**5. 多轮对话里，检索只看当前问题。**
把完整对话历史拼进检索查询，会让上一个话题压过新问题——表面答得通顺，实际答错了题。这里的处理是：检索和重排只用当前问题，历史只在生成阶段传入，用来消解「那它呢」这类指代。

**6. 零配置可运行。**
没有 API Key 时用离线抽取式回答，没有向量库时用内存索引，没有 `pypdf` 时 PDF 上传给出明确报错而不是静默失败。目的是让任何人 clone 下来就能看到完整链路，而不是先填一堆配置。需要说清的是：离线模式的向量是哈希特征，语义泛化不如真实 embedding，同义改写的问题召回想对更依赖关键词那一路；配上 `RAG_API_KEY` 与 `RAG_EMBEDDING_MODEL` 后才会切到真实向量与模型生成。

---

## 本地运行

```bash
# 后端
cd backend
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8101

# 前端（开发模式，走 5173 代理到 8101）
cd frontend
npm install
npm run dev
```

生产模式：`cd frontend && npm run build`，后端会自动托管 `frontend/dist`，单端口 8101 直接访问。

## 部署

```bash
docker build -t knowledge-desk .
docker run -p 8100:8100 -e RAG_API_KEY=sk-xxx knowledge-desk
```

仓库内附 `railway.json` 与 `Procfile`，Railway / Render 选 Dockerfile 构建即可；健康检查路径 `/api/health`。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `RAG_API_KEY` | 空 | 留空则走离线抽取式模式 |
| `RAG_BASE_URL` | `https://api.openai.com/v1` | 任意 OpenAI 兼容端点 |
| `RAG_MODEL` | `gpt-4o-mini` | 生成模型 |
| `RAG_EMBEDDING_MODEL` | 空 | 留空则用哈希占位向量（非语义） |
| `RAG_TOP_K` | 6 | 第一阶段召回数 |
| `RAG_RERANK_K` | 3 | 重排后进入上下文的数量 |
| `RAG_CHUNK_SIZE` | 450 | 切分块长（字符） |
| `RAG_CHUNK_OVERLAP` | 80 | 块间重叠 |
| `RAG_MAX_UPLOAD_MB` | 5 | 单文件上限 |

## API

- `GET /api/health` — 存活探针
- `GET /api/status` — 文档数、chunk 数、索引版本、当前模型与检索参数
- `GET /api/documents` — 文档列表
- `POST /api/documents` — 上传并索引（multipart）
- `DELETE /api/documents/{id}` — 删除并重建索引
- `POST /api/chat` — SSE 流式问答

SSE 事件：`stage`（检索/重排/生成）→ `retrieved`（召回数、耗时）→ `sources`（含重排方法）→ `token`（逐块增量）→ `done`（总耗时、模式、引用 id）。

## 测试

```bash
cd backend && python -m pytest tests -q
```

覆盖切分边界、索引增删、混合检索排序、SSE 事件序列。

## 已知限制

- 索引在进程内存里，重启后需要重新上传（demo 定位；生产应换成 pgvector 或 Qdrant 并持久化）
- 部署在 Render 免费实例上时，文件系统是临时的：重新部署、重启或从休眠唤醒，**你上传的文档会消失**，服务会重新从 `backend/data/kb.json` 的 20 条种子语料建索引。预置内容不受影响
- 单进程内锁，多实例部署需要外置存储与分布式锁
- 没有鉴权和限流，公网部署前必须加
- 中文分词按字符切，没有引入 jieba；在中文语料上词法那一路的精度还可以，但专有名词仍建议加自定义词典

## 换成你自己的语料

把 `backend/data/kb.json` 换成你的 `[{ "id", "question", "answer", "explanation" }]`，或者直接在页面左侧拖入 Markdown / TXT / PDF，索引即时重建。
