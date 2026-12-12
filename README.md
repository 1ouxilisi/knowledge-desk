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
   │  POST /api/chat   ── SSE ──▶  stage / retrieved / sources / token / done
   │  POST /api/agent  ── SSE ──▶  以上事件 + plan / tool
   ▼
FastAPI
   ├─ ingest.py    解析 (.md/.txt/.csv/.json/.pdf) → 结构优先切分 + 重叠
   ├─ store.py     文档存储 + 混合索引（稠密向量 0.6 + 词法 TF-IDF 0.4）
   ├─ rerank.py    二阶段重排（LLM 打分，失败退回启发式）
   ├─ rag/llm.py   任 OpenAI 兼容端点；无 key 时走离线抽取式
   └─ agent/       先规划，再调工具，最后生成
        ├─ tools.py    检索 / 统计 / 文档清单 / 算术，四个确定性工具
        ├─ planner.py  模型规划（JSON）或规则路由，二选一
        └─ loop.py     执行、去重、兜底
```

技术栈：FastAPI · Pydantic · React 18 · TypeScript · Vite · Tailwind。

---

## 关键设计决策

**1. 混合检索，而不是纯向量。**
向量擅长语义相近，但在专有名词、错误码、型号上会漏。两路各取 top-k，按 0.6/0.4 加权融合。权重是超参，在 `backend/data/eval_set.json` 上调——而且调出来的结论和直觉相反：**用哈希占位向量时，混合比纯词法更差**（Recall@3 0.850 vs 0.900），因为那一路根本不是语义信号，只是在稀释词法分数。换成真实 embedding 之后混合才有正收益（Recall@1 0.750 → 0.850）。数字见下节。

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

**7. 按结构切，而不是先拼再切。**
种子语料本身就是结构化的：每条是一个独立的问答对。早期版本把 20 条拼成一个大文档再按 450 字切，结果第 2 块的第一个字是「10% 到 20%。」——上一条的答案尾巴。切分的原则不是切得均匀，是保证**每一块单独拿出来仍然完整**；作者已经给好的结构（JSON 条目、标题、段落）比任何启发式都可靠。上传的文件没有这种结构，才回落到字符窗口 + overlap。

**8. Agent 的三条边界写在代码里，不写在提示词里。**
最多 3 次工具调用；同一组 `(工具, 参数)` 第二次出现就中断；如果所有步骤都失败，退回收敛到一次普通检索。这三条都不是 prompt 约束——prompt 在长上下文里会被稀释，`if` 不会。第三道尤其重要：Agent 失败时不能比它替代的 RAG 更差，所以兜底是「退回检索」，不是「返回空」。

---

## 检索评测

`backend/tools/eval_retrieval.py` 跑 20 条人工改写的提问（措辞刻意和语料原文不同，避免词法白送分），ground truth 是命中的条目编号。

```bash
cd backend
python tools/eval_retrieval.py --local        # 含本地 bge-small-zh
```

| 策略 | Recall@1 | Recall@3 | MRR@3 |
|---|---|---|---|
| 纯词法 (w=1.0) | 0.750 | 0.900 | 0.808 |
| 哈希稠密 (w=0.0) | 0.600 | 0.800 | 0.692 |
| 哈希混合 (w=0.4) | 0.700 | 0.850 | 0.775 |
| bge 纯语义 (w=0.0) | 0.750 | 0.950 | 0.850 |
| **bge 混合 (w=0.4)** | **0.850** | **0.950** | **0.892** |

三个能直接讲的结论：

1. **哈希「稠密」是负资产。** 它单跑只有 0.600，混进 0.4 权重后把纯词法从 0.900 拉到 0.850。看起来在做混合检索，实际是在稀释唯一有效的信号。
2. **真语义模型值得上。** 换 bge-small-zh（512 维、约 95 MB）后纯语义就追平词法的 Recall@1，并显著抬高 Recall@3 与 MRR——它能把「怎么压幻觉」这种用词完全不同的问法对上「减少 RAG 幻觉」。
3. **混合的价值要在真嵌入之后才成立。** 语义负责同义改写，词法负责专名和编号，两者互补才有 0.850 / 0.892。

第 11 条「把所有召回结果都塞进 prompt 会有副作用吗」是所有策略共同的漏项——语义模型把它分给了第 6、8、16 条（评估、重排、缓存），说明这题和邻近几条在语义空间里确实挤在一起，属于需要靠重排或更细语料解决的问题，不是换 embedding 能修的。

---

## Agent 一层

`/api/agent` 在生成之前多了一段：先规划，再调工具，最后才把工具结果交给模型。`/api/chat` 完全不变，两条链路并列。

**四个工具**（`backend/app/agent/tools.py`）

| 工具 | 参数 | 作用 |
|---|---|---|
| `search_knowledge` | `query`, `top_k` | 走同一套混合检索，返回片段与分数 |
| `doc_stats` | — | 文档数、片段数、字符数、当前向量方式 |
| `list_sources` | `limit` | 有哪些文档、各多少段、来源 |
| `calc` | `expression` | 只接受数字与 `+ - * / % **`，AST 求值，不走 `eval` |

**两条规划路径**

- 配了 `RAG_API_KEY`：让模型输出 JSON 计划（`{"steps":[{"tool","args","why"}]}`），最多 3 步，解析失败自动退回规则；
- 没配：关键词路由，只出 1 步。

规则路由是刻意做笨的。「20 条里有 6 条」剥掉中文只剩 `20  6`，这不是算式，所以它不会去调 `calc`——**宁可回答「我去查一下」，也不给一个自信的错数**。

**SSE 事件**（在原有五个之外）

| 事件 | 载荷 |
|---|---|
| `plan` | `planner`（llm/rule）、`steps[{tool,why,args}]`、`stopped` |
| `tool` | `index`、`tool`、`args`、`ok`、`summary`、`elapsed_ms` |

前端在「Agent 模式」下把这两个事件渲染成执行计划卡片：哪一步、调了什么、返回什么、几毫秒。`stopped` 会说明是正常完成（`completed`）、重复被拦（`repeat`）还是全部失败后退回检索（`fallback_search`）。

实测（本地语义模式，20 条种子语料）：统计类问题 `0.04s` 一次工具调用完成；语义检索类问题 `0.13s`，最高分 0.64。测试从 12 项增加到 22 项，新增覆盖重复调用中断、全失败兜底、未知工具不崩、事件顺序、来源意图的模式化匹配。

**规划评测**（`backend/tools/eval_agent.py`，20 条「问题 → 期望工具」）

| 指标 | 第一版 | 修词表后 |
|---|---|---|
| 工具选择准确率 | 0.750 | **0.850** |
| 工具执行成功 | 0.950 | 0.950 |

三条失败模式，只该修其中一条：

1. **词表覆盖（2 条）**——「都有什么资料」「从哪来的」按字面串匹配漏了。改成模式匹配「有什么 X」「从哪来」之后，sources 类从 2/4 到 4/4，且没有误伤含「文档」的检索类问题。
2. **语言边界（2 条）**——英文提问 0/2，全部落到默认检索。**没修**：硬编码英文关键词会让规则层变成长满 `if` 的墙，正确解法是接模型规划，不是堆词表。
3. **表达式不可算（1 条）**——「320 的 15%」路由是对的，但剥掉中文只剩 `320  15%`，不是合法算式。工具抛错，循环退回归检索。执行成功因此仍是 19/20。

**0.850 这个数是乐观的**：同一份 20 条集子既用来发现失败、又用来验证修复，第二次跑没有盲测意义。要当真，得另留一份没看过的集子。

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

想要真语义向量，二选一（不配就是哈希占位，评测里 0.600 那一档）：

```bash
# A. 本地模型，离线、免费，但要装 torch（约 1 GB）
pip install sentence-transformers
RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5 RAG_EMBEDDING_CACHE=~/.cache/hf \
  uvicorn app.main:app --port 8101

# B. 任意 OpenAI 兼容的 /embeddings 端点，生产推荐（不占本地内存）
RAG_API_KEY=sk-xxx RAG_BASE_URL=https://api.siliconflow.cn/v1 \
  RAG_EMBEDDING_MODEL=BAAI/bge-m3 uvicorn app.main:app --port 8101
```

启动后看 `/api/status` 的 `embedding` 字段：`hash` 是占位，`local` 或 `api` 才是真语义。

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
| `RAG_LOCAL_EMBEDDING` | 空 | 本地模型名，如 `BAAI/bge-small-zh-v1.5`；需自行装 `sentence-transformers`，优先级低于 API 配置 |
| `RAG_EMBEDDING_CACHE` | 空 | 本地模型的缓存目录 |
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
- `POST /api/agent` — SSE 流式问答，生成前先规划并调用工具

`/api/chat` 事件：`stage`（检索/重排/生成）→ `retrieved`（召回数、耗时）→ `sources`（含重排方法）→ `token`（逐块增量）→ `done`（总耗时、模式、引用 id）。

`/api/agent` 在 `stage` 之后多两个事件：`plan`（规划器与步骤）和每个工具一条 `tool`（是否成功、摘要、耗时），其余事件相同。

**幂等**：请求体可带 `request_id`（客户端生成，≤64 字符）。同一个 id 第二次到达时不会重新跑管线，而是**逐字节重放**第一次的事件流，响应头带 `X-Idempotent-Replay: true`；如果第一次还在跑，第二个请求会等它结束再重放。这对上「用户重复点击 / 网关超时重试」这类场景——AI 接口贵且慢，重复计费比重复查询严重得多。缓存是进程内 LRU，128 条，重启即清。

## 测试

```bash
cd backend && python -m pytest tests -q     # 22 passed
```

覆盖：切分边界、超长段硬切、短文本整段、索引进出、空文档报错、健康与状态、种子块与条目一一对齐、SSE 事件顺序、同名 `request_id` 的流重放、无 `request_id` 时不缓存、上传删除、非法类型 415；Agent 侧：`calc` 拒绝非算式输入、意图路由不瞎猜算术、重复调用被中断、全部工具失败退回收敛、未知工具不抛异常、来源意图的模式化匹配、`/api/agent` 事件顺序。

## 已知限制

- 索引在进程内存里，重启后需要重新上传（demo 定位；生产应换成 pgvector 或 Qdrant 并持久化）
- 部署在 Render 免费实例上时，文件系统是临时的：重新部署、重启或从休眠唤醒，**你上传的文档会消失**，服务会重新从 `backend/data/kb.json` 的 20 条种子语料建索引。预置内容不受影响
- 单进程内锁，多实例部署需要外置存储与分布式锁
- 幂等缓存同样是进程内、128 条、重启即丢；多副本之间不共享，跨实例幂等需要 Redis
- 没有鉴权和限流，公网部署前必须加
- 中文分词按字符切，没有引入 jieba；在中文语料上词法那一路的精度还可以，但专有名词仍建议加自定义词典
- 评测集只有 20 条，且由我自己编写——它足以暴露方案之间的相对差异，不足以代表真实流量分布
- Agent 的工具集是固定的四个，没有开放注册；要加工具得改 `build_registry`，这是有意的收敛
- 规则规划的中文意图覆盖靠模式而非词表穷举，实测 20 条上 0.850；英文提问 0/2 全部落到检索，这是设计边界，修法是接模型规划而不是加英文关键词
- 规划评测集只有 20 条，且修复用的就是它，0.850 有乐观偏差
- `/api/agent` 不支持 `request_id` 幂等重放（`/api/chat` 支持），因为带工具调用的重放语义还没想清楚

## 换成你自己的语料

把 `backend/data/kb.json` 换成你的 `[{ "id", "question", "answer", "explanation" }]`，或者直接在页面左侧拖入 Markdown / TXT / PDF，索引即时重建。
