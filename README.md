# Knowledge Desk · RAG 知识台

自托管的文档问答系统：上传内部文档 → 切分索引 → 混合检索 → 重排序 → 流式回答，**每条回答带可回查的引用，没依据时明确拒答**。前后端同仓，`docker compose up -d` 一条命令起服务。

当前版本 **3.0**，形态是「能直接交付给客户的产品」：多知识库隔离、账号与角色权限、SQLite 持久化、一致性备份与恢复、Docker 单机部署；Agent 侧新增**可恢复任务运行时**（步骤级 checkpoint、写操作人工审批、失败重试、幂等恢复）。

![知识库问答](docs/v2_chat.png)

> 面向采购方 IT 的安装、备份、升级、验收文档见 **[交付说明书.md](交付说明书.md)**；一页版定位、演示脚本与面试提纲见 **[docs/项目案例.md](docs/项目案例.md)**。本文档写给开发者，讲架构与设计取舍。

| 界面 | |
|---|---|
| 成员与角色 | ![成员](docs/v2_members.png) |
| 审计日志 | ![审计](docs/v2_audit.png) |
| 备份下载 | ![备份](docs/v2_backup.png) |
| 任务模式（审批通过后） | ![任务模式](docs/v3_task.png) |

线上试玩（demo 形态，哈希向量、无账号）：
[项目主页](https://1ouxilisi.github.io/knowledge-desk/) · [在线轻量版](https://knowledge-desk-production-59375a8a.up.railway.app) · [Windows 一键包](https://github.com/1ouxilisi/knowledge-desk/releases/tag/v1.0-demo)

```bash
cp .env.example .env      # 改两处：端口、管理员邮箱
docker compose up -d --build
docker compose logs -f    # 首次启动打印管理员初始密码，只打印一次
```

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
   ├─ ingest.py    解析 (.md/.txt/.csv/.json/.pdf/.docx) → 结构优先切分 + 重叠
   ├─ store.py     文档存储 + 混合索引（稠密向量 0.6 + 词法 TF-IDF 0.4）
   ├─ rerank.py    二阶段重排（LLM 打分，失败退回启发式）
   ├─ rag/llm.py   任 OpenAI 兼容端点；无 key 时走离线抽取式
   └─ agent/       先规划，再调工具，最后生成
        ├─ tools.py    检索 / 统计 / 文档清单 / 算术，四个只读工具
        ├─ planner.py  模型规划（JSON）或规则路由，二选一
        ├─ loop.py     单次 SSE 执行、去重、兜底
        └─ runtime.py  可恢复任务：SQLite checkpoint / 审批闸 / 重试 / 幂等写入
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

**5. 多轮对话只对「指代型短追问」补检索查询，其余仍只看当前问题。**
把完整对话历史拼进检索查询，会让上一个话题压过新问题——表面答得通顺，实际答错了题。现在的处理很克制：只有当前消息不超过 24 字，且含指代词（它/这个/上述/这样…）或属于裸追问（为什么/展开说说/那然后呢…）时，才把最近一条非追问的用户问题拼到当前问题前用于检索；助手回答永不进入检索，完整问题和新话题（如「那 Docker 怎么部署？」）原样检索，生成阶段仍看最近 4 轮历史。

**6. 零配置可运行。**
没有 API Key 时用离线抽取式回答，没有向量库时用内存索引，没有 `pypdf` 时 PDF 上传给出明确报错而不是静默失败。目的是让任何人 clone 下来就能看到完整链路，而不是先填一堆配置。需要说清的是：离线模式的向量是哈希特征，语义泛化不如真实 embedding，同义改写的问题召回想对更依赖关键词那一路；配上 `RAG_API_KEY` 与 `RAG_EMBEDDING_MODEL` 后才会切到真实向量与模型生成。

**7. 按结构切，而不是先拼再切。**
种子语料本身就是结构化的：每条是一个独立的问答对。早期版本把 20 条拼成一个大文档再按 450 字切，结果第 2 块的第一个字是「10% 到 20%。」——上一条的答案尾巴。切分的原则不是切得均匀，是保证**每一块单独拿出来仍然完整**；作者已经给好的结构（JSON 条目、标题、段落）比任何启发式都可靠。上传的文件没有这种结构，才回落到字符窗口 + overlap。

**8. Agent 的三条边界写在代码里，不写在提示词里。**
最多 3 次工具调用；同一组 `(工具, 参数)` 第二次出现就中断；如果所有步骤都失败，退回收敛到一次普通检索。这三条都不是 prompt 约束——prompt 在长上下文里会被稀释，`if` 不会。第三道尤其重要：Agent 失败时不能比它替代的 RAG 更差，所以兜底是「退回检索」，不是「返回空」。

**9. 权限落在知识库边界上，而不是只分管理员/成员。**
`workspace_members` 表记录每个成员被授权访问哪些知识库；管理员默认拥有全部，普通成员只能看到被勾选的库。产品模式下 `/api/*` 数据接口统一要求登录（`/api/health` 与登录接口除外），问答、团队、任务、笔记、审计体检和导出都会按目标知识库复核权限：未授权列表里不可见，直接拿库 ID 调用返回 403；上传与删除文档仍只允许管理员。旧库升级到 schema v11 时会保留已有成员对既有知识库的访问，升级后新建的库默认不自动授权。

---

## 检索评测

`backend/tools/eval_retrieval.py` 跑两份各 20 条的人工改写提问（措辞刻意和语料原文不同，避免词法白送分），ground truth 是命中的条目编号：

- `backend/data/eval_set.json`：主评测集，调参时用；
- `backend/data/eval_set_holdout.json`：独立留出集，调参结束后再写，用来对照主集是否把方案调成了「只记得那 20 题」。

```bash
cd backend
python tools/eval_retrieval.py --local --set all   # 同时输出主集与留出集
```

**主评测集（20 题）**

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

**独立留出集（20 题）**

| 策略 | Recall@1 | Recall@3 | MRR@3 |
|---|---|---|---|
| 纯词法 (w=1.0) | 0.850 | 1.000 | 0.925 |
| 哈希稠密 (w=0.0) | 0.650 | 0.850 | 0.742 |
| 哈希混合 (w=0.4) | 0.800 | 1.000 | 0.883 |
| bge 纯语义 (w=0.0) | 0.900 | 1.000 | 0.950 |
| **bge 混合 (w=0.4)** | **0.950** | **1.000** | **0.975** |

留出集没有掉分，bge 混合反而略高于主集（0.892 → 0.975），哈希稠密依旧垫底，说明主集调参的经验没有只在那 20 题上成立。**但这不等于消除乐观偏差**：留出集仍是同一作者编写、规模只有 20 条，且改写时不可避免带着自己的用词习惯，只能当稳定性参考，不能拿它宣称「泛化到真实流量」。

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

实测（本地语义模式，20 条种子语料）：统计类问题 `0.04s` 一次工具调用完成；语义检索类问题 `0.13s`，最高分 0.64。测试从 12 项增加到 49 项，新增覆盖重复调用中断、全失败兜底、未知工具不崩、事件顺序、来源意图的模式化匹配，覆盖率不足时的拒答、Agent 端点的幂等重放；另外补上了两条此前只有声称没有测试的行为：重排失败退回启发式并上报实际方法名（`llm` / `heuristic` / `heuristic-fallback` / `none` 四条路径各一测），以及 md / txt / csv / json 四种文本格式的正常解析（此前只测了未知类型被拒）；最后补了 MCP 的握手与一次真实工具调用、指标端点的字段与计数，以及三条出字路径（chat / agent / team）对同一题必须同判（守卫打 0.128 全拒、打 0.961 全答，两向都测）。

**规划评测**（`backend/tools/eval_agent.py`，20 条「问题 → 期望工具」）

| 指标 | 第一版 | 修词表后 |
|---|---|---|
| 工具选择准确率 | 0.750 | **0.850** |
| 工具执行成功 | 0.950 | 0.950 |

三条失败模式，只该修其中一条：

1. **词表覆盖（2 条）**——「都有什么资料」「从哪来的」按字面串匹配漏了。改成模式匹配「有什么 X」「从哪来」之后，sources 类从 2/4 到 4/4，且没有误伤含「文档」的检索类问题。
2. **语言边界（2 条）**——英文提问 0/2，全部落到默认检索。**没修**：硬编码英文关键词会让规则层变成长满 `if` 的墙，正确解法是接模型规划，不是堆词表。
3. **表达式不可算（1 条）**——「320 的 15%」路由是对的，但剥掉中文只剩 `320  15%`，不是合法算式。工具抛错，循环退回归检索。执行成功因此仍是 19/20。

**它到底改善了什么**（`backend/tools/compare_modes.py`）

十二道题，两条链路各跑一遍，按「答案里有没有那个事实」判分。

| 题型 | 普通问答 | Agent |
|---|---|---|
| 事实类（片段数 / 算术 / 文档清单 / 字符数） | 0/5 | **4/5** |
| 检索类·语料内 | 3/3 | 3/3 |
| 检索类·超纲 | 0/2 | 0/2 |
| 拒答·语料完全不覆盖 | 2/2 | 2/2 |

三个结论：

1. **事实类普通链路一道也答不了。** 它只会引用一段正文，而「有多少片段」「12×8+3」根本不在正文里。Agent 把这类问题的可用率从 0 提到 4/5——这也是这一层存在的唯一理由。
2. **语料内的检索题 3/3 对 3/3，完全打平。** 这是应该的：同一个召回、同一个生成器，加一层编排不会让检索变准。打平不是缺陷，是正确结果。
3. **超纲题 0/2 对 0/2——这两题是我出错了，不是系统错了。** 第一版对比里我把它们记成「真实缺陷」，回头查语料才发现：第 4 条只写了「用加权分数或 RRF 合并」，根本没写 0.6/0.4 怎么定；全库 20 条没有一句出现「多轮」「历史」「指代」。问题超出知识边界，答不上来是对的。**先怀疑自己的评测集，再怀疑系统。**

换句话说：Agent 扩大的是**能回答的问题类型**，不是**同类问题的质量**。

**顺带补上一个真缺陷：语料不覆盖时它会硬答。**

上面那两题暴露的不是检索不准，是**没有拒答**——问「权重怎么定」，它引用了「为什么加关键词检索」那段，读起来像答案，其实答非所问。

实测这批问题的一阶段分数：语料覆盖的落在 0.546–0.715，完全不覆盖的落在 0.248–0.444。取 0.35 做阈值后，「公司融资到第几轮」「Kubernetes 的 Pod 怎么调度」都会明确回「知识库里没有找到相关内容」。

边界要说清楚：这个阈值只挡得住**完全无关**，挡不住**话题相关但细节缺失**——那题 0.444 讲的还是检索，分数不低，照样硬答。所以代码注释里写了：单一分数无法区分「这段话就是答案」和「这段话在讲同一个话题」，这是抽取式模式的天花板，不是阈值没调好。

**这个天花板试过三种办法去顶，前两种没顶开，第三种顶开了一部分：**

| 信号 | 有答案 | 无答案 | 结果 |
| --- | --- | --- | --- |
| chunk 级 top1 分数（23 / 6） | 0.546 – 0.950 | 0.248 – 0.672 | 重叠，0.35 以上还压着 0.444 |
| 句级余弦取 max（23 / 6） | 0.572 – 0.950 | 0.304 – 0.672 | 重叠 0.10 |
| top1 与 top2 的分数间隔（23 / 6） | 0.005 – 0.263 | 0.005 – 0.049 | 重叠 |
| **交叉编码器 top3 取 max（22 / 14）** | **0.406 – 1.000** | **0.000 – 0.421** | **AUC 0.99，1 条边界案例越线**（2026-12 初次测量，复跑见下） |

前两个信号一开始在 8 条上看着可分（句级：有答案 0.725–0.950 / 无答案 0.488–0.672），扩到 29 条后重叠了。**这就是为什么没有动阈值**：任何能把「权重怎么定」挡掉的线，都会顺手把 0.572 那条真问题一起挡掉。

交叉编码器不一样：它把 query 和段落拼成一对打分，看的是两者的交互，不是两个独立向量的相似度。22 条有答案最低 0.406、14 条无答案最高 0.421，当时只有「数据库选型为什么不用 Postgres」一条压在线上没挡住（复测这题给 0.548，分数会随候选段落集合浮动，见下）。模型是 `bge-reranker-base`（约 1.1 GB），`RAG_CROSS_RERANK=1` 开启，默认开。

**它只做守卫，不做排序。** 第一版是拿它重排的，量出来更差：20 条集上 Recall@3 从 0.95 掉到 0.90——它打的是「这段是否直接回答」，一段间接相关但含答案的段落会被压下去。所以最终形态是排序仍用启发式，只用它的最高分决定「答还是拒」。

开启后单轮延迟从约 130 ms 涨到 530–630 ms（本机 CPU，3 段打分）。实测真正换回来的例子是「混合检索的权重怎么定」：首阶段 0.464 本来会硬答，守卫给 0.128，改成明确拒答。

**反过来也记一笔。** 2026-12-13 用同一套代码复测，「多轮对话里检索要注意什么」守卫给 0.458，仍然作答——它在语料边缘，守卫认为有段落算部分回答；同一个问题早前记为拒答。两次差异来自候选段落集合与语料切分的变化。结论是：单个问题的守卫分数不稳定，AUC 0.99 是那批 36 题上的一次测量，不是逐条保证。这也是为什么它只做守卫、默认关——开着它，答错的代价和答对的收益都需要继续盯。

守卫接在**三条出字路径**上，判定的是「要写进答案的那段证据」，不是端点本身：

- `/api/chat`：最优候选的分数被交叉编码器覆盖，低于 0.35 拒答。
- `/api/agent`：生成前同样打分，但**首段证据若是工具结果**（`doc_stats`、`calc` 这类）就跳过——求和、计数没有段落可判，套阈值会把「知识库有多少文档」也判成不覆盖。
- `/api/team`：Writer 之前打分，跟 `/api/chat` 同一条线。

后两条是补上的，起因是同一个题在三个端点给出两种答案（详见「多角色编排」一节）。

**可复现的版本（`backend/tools/eval_guard.py` + `backend/data/guard_uncovered.json`，2026-12-13 复跑）**

| 组 | n | 分数 |
| --- | --- | --- |
| 有答案（`eval_set.json` 全 20 条） | 20 | 0.406 – 0.999，中位 0.962 |
| 明确离题（14 条，选在 RAG/检索/Agent/部署主题之外） | 14 | 0.000 – 0.006 |

AUC 1.00；0.35 这条线上正例零误拒、负例零漏放，扫出来的最优点 0.406 也是零错判。**但这 14 条负例太干净，AUC 1.00 没有信息量**——真正难的是「话题相关、细节缺失」，那一档逐条不稳：同一天「混合检索的权重怎么定」0.128（挡住）、「多轮对话里检索要注意什么」0.458（漏放）。所以守卫的实际价值是「挡掉明显离题，偶尔救回一条本该硬答的」；它没有解决天花板，只是把它抬高了一截。

**0.850 这个数是乐观的**：同一份 20 条集子既用来发现失败、又用来验证修复，第二次跑没有盲测意义。后来补了独立留出集（20 条，在调参结束后编写），bge 混合在留出集上是 0.950 / 1.000 / 0.975，没有掉分；但两份集子都出自同一作者、规模有限，仍只能证明方案相对稳定，不能代替真实用户流量上的盲测。

**多角色编排（`/api/team`）**

单 Agent 的毛病是它自己写、自己判。所以另开一条：Retriever 走普通检索，Analyst 走规划加工具，两条证据线互不依赖；Writer 从并集里写；Verifier 在**出字之前**核对——引用编号必须落在证据范围内，拒答不许带引用，工具结果（求和、计数）不需要引用。校验不过就整条换成拒答，不做「标注存疑」的折中：一句错话加上免责声明还是错话。

因为校验必须在发布前完成，这个端点返回 JSON 而不是 SSE。流式等于先把没校验的句子交给用户，再回头道歉。

前端已有四个模式开关：快速问答、Agent、多角色、任务模式。「多角色」点一下就能看到四角色各步耗时、覆盖分和「整条拒答」标记，不用开终端敲 curl。

**历史默认不作为证据；只有明确的指代型短追问才借用上一条用户问题补检索，助手回答永不进入检索。** 多轮时把上一轮对话拼进检索查询，上一轮的回答就会变成新问题的 top hit：同一题「混合检索的权重怎么定」，带两轮历史时 team 的覆盖分从 0.128 被顶到 1.0，答了；chat 仍按当前问题检索，照拒。现在 `/api/team` 与 `/api/chat`、`/api/agent` 一致：完整问题和新话题不改写，只有短指代/裸追问把最近一条用户问题借给检索，历史仍交给 Writer 消解指代——上述带历史与不带历史仍同判。

![多角色](docs/team.png)

四角色编排的实测（本机、守卫关闭）：检索 23 ms → 分析 18 ms → 写作 0 ms → 校验通过，合计 0.04 s。参考 1.0 版本的完整实录（含拒答与 Agent 规划，界面是加登录之前的）：`docs/演示视频_Knowledge_Desk.mp4`。

**三条出字路径共用同一道覆盖下限**：Writer/生成之前，交叉编码器给最优候选打分，覆盖这一项就替换掉一阶段分数，低于 0.35 直接走拒答（工具结果豁免）。这条是被自己撞出来的——同题「混合检索的权重怎么定」，`/api/chat` 判 0.128 拒答，`/api/team` 补了证据照答，`/api/agent` 拿一阶段 0.464 照答。一个语料库对一个问句给出两种答案，面试官挨个点一遍就看见了。修完实测：该题三条路径全拒（team 判 0.128），正常题三条路径都答（0.998）。

实测（本地语义模式）：四角色合计 40 ms（retriever 24 / analyst 14 / writer 0 / verifier 0），拒答路径 31 ms；这一串是**守卫关闭**时的数。守卫打开后每次多约 500 ms（公网实测 team 536–690 ms，含交叉编码器加载后的稳定值）。它不是自治多 Agent：没有消息总线、没有角色间协商、没有回退重试，角色顺序写死在 `app/agent/team.py` 里。

**这条链路的评测**（`backend/tools/eval_team.py`，守卫开、本地 bge、离线抽取式写作，2026-12-13）：有答案的 20 条 **20 条作答、引用全部落在证据范围内**，中位 462 ms；离题的 14 条 **14 条拒答、零漏放**。口径要说明：这 20 条正是当时调 0.35 阈值用的那一批，不是盲测；它证明的是「这条链路没把已经调好的判定弄丢」，不是「守卫在没见过的题上也这么准」。

**并发**（`backend/tools/load_test.py`，本机单进程，本地 bge 向量 + 离线抽取式生成）

| 并发 | `/api/chat` P50 / P95 | `/api/agent` P50 / P95 | 成功 |
|---|---|---|---|
| 1 | 113 / 113 ms | 113 / 113 ms | 1/1 |
| 10 | 194 / 242 ms | 178 / 236 ms | 10/10 |
| 20 | 260 / 347 ms | 260 / 336 ms | 20/20 |
| 40 | 398 / 602 ms | 397 / 569 ms | 40/40 |

三点：

1. **40 并发零失败。** 「线程安全的内存 store」不是嘴上说的——store 的读写锁、worker 线程回传 `asyncio.Queue`，都在这组数里被压过。
2. **Agent 和 chat 吞吐几乎一样**（63.7 vs 60.3 req/s）。加一层编排没有变慢：规则规划是纯计算，工具调用复用同一条检索，不额外碰模型。
3. **延迟随并发线性涨**（113 → 260 → 398 ms），吞吐见顶在 60 req/s 附近。瓶颈是本地 bge 的 CPU 推理，在 GIL 下就是串行的。换远端 embedding 或上多进程会完全改变这条曲线——这组数只说明**当前这个配置**的容量。

---

## Agent 3.0：可恢复任务与人工审批

`/api/agent` 的 SSE 链路仍然是无状态的：连接断开，计划与工具证据就丢了。3.0 另加了一条**持久化任务 API**，把 Agent 从「一次聊天」升级为「可中断、可审计、可恢复的工作流」。前端相应新增第四个模式开关「任务模式」：创建任务后展示每一步的状态、尝试次数和耗时；遇到写操作会弹出「批准并继续 / 拒绝 / 取消任务」按钮。任务列表落库，刷新页面后顶部「最近任务」会列出历史任务，支持按关键词和状态筛选（服务端过滤，关键词同时匹配问题、答案与任务 ID，250ms 防抖，不再只筛当前已加载页；状态下拉框显示当前关键词下的各状态计数）、按 offset 分页加载更多（接口同时返回过滤后的 total 与 counts），点开即可查看、审批、恢复或删除；笔记卡片显示来源任务与状态并可点击打开，任务详情展示「重跑自」父任务与「后续重跑」子任务列表，均可点击跳转形成可追溯血缘；任务面板的「导出 CSV」按当前关键词/状态下载服务端筛选后的任务台账（UTF-8 BOM，可直接用 Excel 打开，并对以 `= + - @` 开头的单元格加前缀防止公式注入）；「清理已结束」按当前关键词与状态删除 `completed / cancelled / failed` 任务（绝不删运行中或待审批任务，已保存笔记保留）；失败任务可点击「重试任务」仅重跑失败步骤；旁边的「已保存笔记」直接展示已批准的写操作结果，支持服务端关键词搜索与分页加载更多（默认每页 50 条，显示已加载/总数，不再只截前 8 条），「导出 CSV」按当前搜索词下载笔记台账（含来源任务、问题与状态，UTF-8 BOM 且防公式注入），可内联编辑（≤1000 字，记录 `updated_at`）或逐条删除（按工作区隔离，编辑/删除笔记不影响任务记录和审计事件）；笔记列表联表返回 `source_question` / `source_status`，来源任务被删后降级显示「来源任务已删除」。每个任务还记录 `events` 生命周期审计（创建、待审批、批准/拒绝、取消、重试、恢复、完成/失败），界面可展开「执行审计」查看时间线，并可点「重新校验」现场调用 `/audit/verify` 重新计算事件哈希，不依赖任务列表缓存，事件被改写时立即显示断点位置；审批时可选填审批人（≤80 字）与意见（≤500 字），分别写入 `steps[].approver` / `steps[].approval_note` 并进入对应审计事件，界面在步骤下方展示；服务启动时 lifespan 会自动扫描 `running` 任务并逐个恢复（异常任务隔离并记录，不阻塞启动）；已完成或已取消的任务可点「再次运行」创建新任务（`rerun_of` 记录来源血缘，不回改原任务）；审计事件用 `prev_hash → hash` 串成每任务哈希链，任务详情返回 `audit_chain` 校验结果，`GET /api/agent/tasks/{id}/audit/verify` 可单独复核局部篡改；配置 `RAG_AUDIT_ANCHOR_KEY` 后每次追加事件还会用数据库外的密钥计算 HMAC 锚定（任务 ID + 事件数 + 链头），即使有人用数据库写权限重算整条哈希链，校验也会报 `anchor mismatch`，报告与界面显示「已锚定 / 未锚定 / 锚定异常」；任务面板顶部新增「审计体检」按钮，调用 `GET /api/agent/audit/overview` 一次性重算当前工作区全部任务的哈希链与 HMAC 锚定，汇总任务数、事件数、通过/异常与已锚定/未锚定数量，异常任务可点击直接打开定位，并可一键导出 Markdown 体检报告（含总体结论、锚定计数与异常明细表）；任务卡右上角「导出报告」可下载包含步骤、审批意见、证据、链校验结果与事件哈希的 Markdown 归档。任务内新增只读工具 `list_notes`，用户问「查看已保存的笔记」时，Agent 会把已批准的笔记作为上下文读回，形成「审批写入 → 后续任务读取」的记忆闭环。

```bash
# 1) 创建任务。只读工具直接执行；需要审批的写工具停在 awaiting_approval
curl -s -X POST localhost:8100/api/agent/tasks \
  -H 'Content-Type: application/json' \
  -d '{"message":"记一条笔记：保留证据优先"}'

# 2) 查看任务。steps 里能看到每个工具的参数、状态、尝试次数、耗时
curl -s localhost:8100/api/agent/tasks/<task_id>

# 2.5) 最近任务列表（界面顶部「最近任务」的数据来源）
curl -s "localhost:8100/api/agent/tasks?limit=10"

# 3) 批准或拒绝。批准后从 pending 步骤继续，已完成步骤不会重跑
curl -s -X POST localhost:8100/api/agent/tasks/<task_id>/approve \
  -H 'Content-Type: application/json' -d '{"approved":true}'

# 4) 进程重启后的 running 任务由服务启动钩子自动恢复（已完成步骤不重跑，写操作幂等）
#    也可手动调用恢复接口：
curl -s -X POST localhost:8100/api/agent/tasks/<task_id>/resume

# 5) 查看已保存笔记
curl -s localhost:8100/api/agent/notes
```

**状态机**：`running` → `completed` / `awaiting_approval` → `completed` / `cancelled` / `failed`。任务、步骤、审批结果、工具上下文和笔记全部落同一份 SQLite（`RAG_DB_PATH`），所以重启进程或重建容器后仍能查询和恢复。

**和 JD 的对应关系**（都能在代码和测试里指到具体位置）：

| JD 常见要求 | 本项目落地 |
|---|---|
| Function Calling / MCP | 4 个文档只读工具 + 只读 `list_notes` / `list_tasks` 走 MCP stdio；任务 API 另暴露 `save_note`（写操作，带审批闸），MCP 不暴露写工具，防止绕过审批 |
| 多步规划 / 多 Agent 编排 | `planner.py` LLM/规则双规划；`team.py` 检索/分析/写作/校验四角色；`runtime.py` 逐步 checkpoint 恢复 |
| 记忆 / 状态管理 / 断点续跑 | `agent_tasks` + `agent_steps` + `agent_notes` 表；步骤级状态、参数、尝试次数、上下文持久化；`approve` / `resume` 不重跑已完成步骤；启动时自动恢复 `running` 任务；已批准笔记可通过 `list_notes` 读回 |
| 工具安全 / 人工确认 | `Tool.requires_approval`；写操作在未获批前不执行；拒绝直接 `approval_rejected` 取消 |
| 容错 / 幂等 | 只读工具瞬时异常重试 1 次；`ToolError` 快速失败；写工具用 `workspace + task + content` 哈希做主键，崩溃恢复不重复写；任务创建按 `workspace + request_id` 幂等；`/api/chat` 与 `/api/agent` 另有 `request_id` 重放 |
| 评估与可观测 | `steps[]` 返回每次尝试状态/耗时；`/api/metrics` 的 `agent_tasks` 从 SQLite 实时聚合各状态数量（重启/审批后仍准确）；`tests/test_agent_tasks.py` 锁定审批、恢复、重试、幂等、取消竞态 |

**边界**：当前 runtime 是单进程 + SQLite 串行状态机，不是分布式任务队列；多副本仍需要外置数据库与分布式锁（与 v2 的已知限制一致）。它解决的是「单机交付里，人机协作和进程重启不丢任务」，不是「无限并行的多 Agent 自治」。

---

## 对外接口：MCP 与自报数字

**四个文档工具 + 只读 `list_notes` / `list_tasks` 同时以 MCP server 对外。** `cd backend && python3 -m app.mcp_server` 起一个 stdio 服务，协议面只有四条方法（`initialize` / `tools/list` / `tools/call` / `ping`），不依赖任何 SDK——客户端发什么、服务端回什么，都在 `app/mcp_server.py` 里看得见。

```json
{"mcpServers": {"knowledge-desk": {
  "command": "python3", "args": ["-m", "app.mcp_server"],
  "env": {
    "RAG_LOCAL_EMBEDDING": "BAAI/bge-small-zh-v1.5",
    "RAG_MCP_WORKSPACE": "可选：限定读取/筛选的已保存笔记与任务所在工作区"
  }
}}}
```

为什么单独做这件事：仓库里的工具体是给自带规划器用的，换一个运行时（Claude Desktop、Cursor、别人的 Agent 框架）就用不上。MCP 是借出工具的标准方式，也是 JD 里「Tool Calling / MCP 落地」通常指的那件事。服务只读：六个工具都不写库、不联网；`list_notes` 支持按内容关键词过滤，`list_tasks` 支持按状态与问题关键词过滤，均默认读取默认工作区，可用 `RAG_MCP_WORKSPACE` 指定工作区。

**`/api/metrics` 自报数字。** 请求数、错误数、答题与拒答计数、拒答率、P50/P95（chat 与 agent 分开统计），窗口 500 条。产品模式写入 SQLite `settings` 表（每 2 秒合并落盘，查询或正常退出时强制 flush），重启后恢复计数与窗口，`uptime_s` 仍按本次进程启动算；产品模式下仅管理员可读（成员 403）。流式端点的时长由处理函数在 `done` 时写入——中间件量到的 4 ms 只是响应头就绪的时间，拿它当用户等待是错的，这一点在第一次实测里就露馅了。

上线前这里全是 0，这正是它的用途：等真有流量，数字才是真的。本 README 其余地方的 P50/P95 来自合成压测，两者不能混为一谈。

**IP 限流和 Bearer token 默认关，登录锁定和逐用户配额默认开。** `RAG_API_TOKEN` 设了就要求 `Authorization: Bearer` 或 `X-API-Token`；`RAG_RATE_LIMIT` 按 IP 做 60 秒滑动窗口，`/api/health` 永不限流（平台的探针被限流等于自杀）。公网实例取 `X-Forwarded-For` 的第一跳做键，否则所有用户会共用一个桶；这个头可以伪造，所以它是爬虫刹车，不是安全边界。

产品模式另有两道默认开启的保护，按**真实登录用户**算，不依赖 IP：

- **登录失败锁定**：同一邮箱连续失败 5 次（默认 5 分钟窗口）后返回 429 + `Retry-After`，成功登录清零；失败计数在进程内存，重启清零，`RAG_LOGIN_MAX_FAILURES=0` 关闭。
- **每日请求配额**：默认每人每天 200 次，只计 `/api/chat`、`/api/agent`、`/api/team` 和 `POST /api/agent/tasks` 四个生成入口，答完或拒绝都算一次；超限返回 429 + `Retry-After`，正常响应带 `X-Quota-Limit / Used / Remaining`。计数落在 SQLite `user_daily_usage` 表（schema v12，备份随库走），按自然日重置；管理后台成员列表显示今日用量，`GET /api/admin/quota` 可查全部成员，`RAG_USER_DAILY_QUOTA=0` 关闭。管理员写操作、上传与查询不占配额。管理员可在「设置 → 成员」点「配额」为单个成员设置独立每日上限（0 表示不限，留空/「继承默认」恢复全局默认），接口 `PATCH /api/admin/users/{user_id}/quota`（body `{"daily_quota": 30}` / `0` / `null`），配置落 SQLite `users.daily_quota`（schema v17），修改写审计 `user.quota_set`。成员列表同时显示每位账号的上次登录时间；管理员可点「重置密码」为其他成员设新密码（至少 8 位），重置后该成员所有旧会话立即失效并写审计 `user.password_reset`。
- **回答反馈**：每条非流式的助手回答下方都有「有帮助 / 没帮助」按钮；选「没帮助」可补一句 500 字以内的备注。反馈写入 SQLite `answer_feedback` 表（schema v14，随备份走），只保存问题、最多 1200 字的回答摘录、判定、备注、模式与工作区。管理员在「设置 → 反馈」可按判定筛选、按关键词搜索、翻页并导出 CSV（UTF-8 BOM、公式注入中和、最多 5000 条）；普通成员看不到反馈列表；反馈目前不自动进入评测集或训练。
- **管理员 API 令牌**：在「设置 → 令牌」可创建带名称与有效期（30/90/365 天或永久）的自动化令牌；明文只在创建时显示一次，SQLite `api_tokens` 表（schema v15）只存 SHA-256 哈希。调用时放在 `Authorization: Bearer kd_…` 或 `X-API-Token: kd_…`，按管理员身份通过鉴权、不占每日问答配额；可随时撤销，撤销立即失效。`RAG_API_TOKEN` 仍保留为环境变量固定系统令牌。
- **服务器端自动轮转备份**：产品模式启动后会检查最近备份，按 `RAG_BACKUP_INTERVAL_HOURS`（默认 24 小时）在数据目录的 `backups/`（或 `RAG_BACKUP_DIR`）生成 `knowledge-desk-YYYYmmdd-HHMMSS.zip`，并按 `RAG_BACKUP_KEEP`（默认 7 份）淘汰最旧文件；设置 → 备份可立即创建、列出、下载、删除服务器端备份。备份 zip 的 `manifest.json` 升级为 v2：记录 schema 版本、各表行数、数据库 SHA-256 与字节数，供恢复前校验。设 `RAG_BACKUP_INTERVAL_HOURS=0` 关闭自动备份。
- **备份校验（恢复前预检）**：设置 → 备份可点「校验本地备份 zip」上传一个备份，或对服务器端备份点「校验」。校验器会核对 manifest v2 的 SHA-256、在只读 SQLite 上跑 `PRAGMA integrity_check` 与 `foreign_key_check`、比对 schema 版本（高于当前程序直接判失败）、并逐表核对清单里的行数；旧版清单没有 SHA-256 时给出警告并只校验完整性与计数。结果返回 `ok / errors / warnings / actual`，并写入审计 `backup.verify`。在线校验上限 200 MB。
- **工作区批量上传**：产品模式左侧上传区支持一次多选或拖入最多 20 个文件，前端提交到 `POST /api/admin/workspaces/{ws_id}/documents/batch`（multipart 字段 `files`）。后端逐文件解析、切分、入库，允许部分成功：好文件照常入库并刷新文档列表，坏文件按文件名逐条返回原因（类型不支持、有效文字太少、单文件超过 `RAG_MAX_UPLOAD_MB`、空文件等）；失败不影响已成功的文件，全部失败时前端显示失败明细。同名覆盖规则不变，每个成功文件仍记 `document.upload` / `document.replace`，每批另记一条 `document.upload_batch` 审计；仅管理员可调用，普通成员 403，单次超过 20 个文件返回 400。单文件仍走原单篇接口。
- **一键演示知识库**：管理员在「设置 → 演示」可一键创建内置「演示知识库」，自动入库三篇样例制度（员工手册、差旅报销、IT 安全）并给出 3 个可答问题 + 1 个应拒答问题，适合渠道伙伴给客户做 3 分钟演示。接口 `POST /api/admin/demo-workspace` 管理员专用、幂等（已存在则复用并只补齐缺失文档），不触碰客户知识库，审计记 `demo.seed`；普通成员 403。
- **验收自检报告**：管理员在「设置 → 验收」可运行交付前自检，检查 SQLite `quick_check`、schema 版本、管理员账号、知识库/文档数、模型配置和最新服务器备份校验；结果写入审计 `acceptance.report` 并下载 Markdown 报告（不含 API Key、密码或文档正文）。接口：`GET /api/admin/acceptance`、`GET /api/admin/acceptance/report`；普通成员 403。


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

### Windows：双击即用（本地演示）

仓库根目录带两个脚本，不要求全局 Python 环境：

- `start.bat`：首次运行用 `uv`（缺失时回退 `python -m venv`）建 `.venv`、装依赖、下载两个模型到 `.hf`；模型齐了以后自动切 `HF_HUB_OFFLINE=1`，跳过每次启动的联网 HEAD 校验；随后起服务并轮询 `/api/health`，健康后才打开浏览器。
- `stop.bat`：按 7860 端口的 LISTENING 进程结束服务。

实测（Windows 11，Python 3.12.14，`torch 2.6.0+cpu`）：冷启动约 40 s；`/api/team` 对「混合检索的权重怎么定」判 `0.128` 拒答，对「文档切分为什么要按结构切」判 `0.998` 作答，与云端一致。

> 模型缓存的目录布局要和 `HF_HOME` 对齐：`HF_HOME=.hf` 时读取 `.hf\hub\models--...`。若之前用 `cache_dir=.hf` 下过模型（文件在 `.hf\models--...`），需要把快照补进 `hub` 子目录，否则交叉编码器会静默加载失败、守卫退化成 `guard=null`。

想要真语义向量，二选一（不配就是哈希占位，评测里 0.600 那一档）：

```bash
# A. 本地模型，离线、免费，但要装 torch（约 1 GB）
#    版本按平台分：Linux/容器用 2.15.0+cpu；Windows 最高只到 2.9.1（官方 CPU 索引没有
#    win 版 2.15.0，从 PyPI 取会拿到损坏的轮子：Invalid Wheel-Version in WHEEL file: None）
pip install "torch==2.9.1+cpu" --index-url https://download.pytorch.org/whl/cpu
pip install "transformers==5.27.1" "sentence-transformers==6.3.0"
RAG_LOCAL_EMBEDDING=BAAI/bge-small-zh-v1.5 RAG_EMBEDDING_CACHE=~/.cache/hf \
  uvicorn app.main:app --port 8101

# B. 任意 OpenAI 兼容的 /embeddings 端点，生产推荐（不占本地内存）
RAG_API_KEY=sk-xxx RAG_BASE_URL=https://api.siliconflow.cn/v1 \
  RAG_EMBEDDING_MODEL=BAAI/bge-m3 uvicorn app.main:app --port 8101
```

启动后看 `/api/status` 的 `embedding` 字段：`hash` 是占位，`local` 或 `api` 才是真语义。

## 部署

交付形态是单机 compose，数据落在命名卷上：

```bash
sh scripts/verify_package.sh   # 先确认包里的构建输入齐全
cp .env.example .env           # 改端口与管理员邮箱
docker compose up -d --build
```

镜像内的 `/data` 是显式卷，重建容器不会带走知识库；以非 root 用户运行；模型在构建期下载好，运行期不联网。

**模型来源**：Dockerfile 默认从 `hf-mirror.com` 拉 `BAAI/bge-small-zh-v1.5`——国内直连 huggingface.co 通常不通，这是国内客户构建时必踩的坑。海外机器用 `--build-arg HF_ENDPOINT=https://huggingface.co` 覆盖；内网环境把模型放进 `models/bge-small-zh-v1.5/`，Dockerfile 检测到就跳过下载，见 `models/README.md`。

实测产物：镜像 `knowledge-desk:2.0` 2.25 GB，容器 45 秒内 `healthy`，容器内跑通登录 → 建库 → 上传 → 四问全过 → 跨库隔离 → `docker restart` 数据留存。

镜像里两个容易踩的默认值已经设好：`HF_HUB_OFFLINE=1`（运行期不去 Hugging Face 校验版本，内网环境不会再空等 40 秒重试）、`RAG_EMBEDDING_CACHE=/opt/hf`（与构建期下载目录对齐，否则裸 `docker run` 会找不到模型——`HF_HOME` 指的是 `/opt/hf/hub`，差一层）。

构建输入都已核验过：`python:3.12-slim` / `node:22-slim` 的 tag 在 registry 上存在，`BAAI/bge-small-zh-v1.5` 与 `BAAI/bge-reranker-base` 可拉取，五个 pip 包版本与 `torch==2.15.0+cpu` 均能从各自索引解析（torch 那条命令在干净环境 dry-run 能把全部依赖列全）。前端阶段 `npm ci && npm run build` 在干净目录实跑通过。Python 运行时三件套（torch 2.15.0+cpu / transformers 5.27.1 / sentence-transformers 6.3.0）钉死，是实测跑通的组合，不随上游发版漂移。

完整的安装、备份、升级、验收步骤见 **[交付说明书.md](交付说明书.md)**。

也可以只跑镜像（demo 用途）：

```bash
docker build -t knowledge-desk .
docker run -p 8100:8100 -e RAG_API_KEY=sk-xxx knowledge-desk
```

仓库内附 `railway.json` 与 `Procfile`，Railway / Render 选 Dockerfile 构建即可；健康检查路径 `/api/health`。

**启动时预热**（`warm_up()`，`main.py`）：进程起来后先跑一次检索，把本地向量模型和交叉编码器都加载好，再对外服务。不预热时每次重启后的第一个问题要等 **7.8 s**（模型从磁盘加载）；预热后同一台机器实测首个问题内部耗时 **0.72 s**，代价是启动时间多约 10 s。预热失败不影响启动——它只是优化，不是闸门。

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
| `RAG_CROSS_RERANK` | 开 | 加载交叉编码器当拒答守卫（不参与排序），首次拉约 1.1 GB 模型，单轮多约 400–500 ms。关掉会答偏，对比见 5.4 |
| `RAG_CROSS_MODEL` | `BAAI/bge-reranker-base` | 守卫用的交叉编码器 |
| `RAG_RATE_LIMIT` | 0（关） | 每 IP 每分钟 `/api/*` 上限；60 秒滑动窗口，`/api/health` 永不限流 |
| `RAG_API_KEY` | 空 | 对话模型 API Key；管理员可在「设置 → 模型」保存并落 SQLite，优先于环境变量、立即生效，保存后不再读环境变量的 Key |
| `RAG_BASE_URL` | `https://api.openai.com/v1` | OpenAI 兼容对话端点；可在「设置 → 模型」覆盖并落库 |
| `RAG_MODEL` | `gpt-4o-mini` | 对话模型名；可在「设置 → 模型」覆盖并落库 |
| `RAG_API_TOKEN` | 空 | 设了就要求 `Authorization: Bearer <token>` 或 `X-API-Token`；也可在「设置 → 令牌」创建可撤销的数据库令牌（`kd_…`），两者可并存 |
| `RAG_DB_PATH` | `data/knowledge_desk.db` | 产品模式的 SQLite 文件；容器里固定为 `/data/knowledge_desk.db` |
| `RAG_AUDIT_ANCHOR_KEY` | 空 | 可选：审计链 HMAC 锚定密钥，须与数据库分开保管；启用后新增事件自动锚定，已有未锚定任务保持原样 |
| `RAG_EPHEMERAL` | 空 | 设 `1` 退回纯内存模式（测试与公网 demo 用），**交付部署不要开** |
| `RAG_ADMIN_EMAIL` | `admin@localhost` | 空库首次启动创建的管理员邮箱 |
| `RAG_ADMIN_PASSWORD` | 空 | 留空则随机生成并只打印一次；设了就按设置的来（≥8 位） |
| `RAG_SESSION_TTL` | `604800` | 登录会话有效期（秒），默认 7 天 |
| `RAG_USER_DAILY_QUOTA` | 200 | 每个登录用户每日生成入口请求上限，落 SQLite；`0` 不限 |
| `RAG_LOGIN_MAX_FAILURES` | 5 | 同一邮箱连续登录失败达到次数后锁定；`0` 关闭 |
| `RAG_LOGIN_LOCK_SECONDS` | 300 | 登录失败锁定时长（秒） |
| `RAG_IDEMPOTENCY_LIMIT` | 256 | 流式问答幂等重放缓存保留条数（按最近写入淘汰） |
| `RAG_IDEMPOTENCY_TTL` | 86400 | 幂等重放缓存有效期（秒），默认 24 小时 |
| `RAG_BACKUP_INTERVAL_HOURS` | 24 | 服务器端自动备份检查间隔（小时），`0` 关闭（仍可手动创建） |
| `RAG_BACKUP_KEEP` | 7 | 服务器端备份保留份数，超出按时间淘汰最旧文件（至少 1） |
| `RAG_BACKUP_DIR` | 空 | 备份目录，留空用数据库同目录的 `backups/`；容器默认落在 `/data/backups`（同卷，重要数据仍需拷走） |
| `RAG_CUSTOM_TERMS` | 空 | 可选：领域词典（逗号/中文逗号/分号/换行分隔，2–30 字，最多 200 个）。词法检索在字符级切分之外额外注入整词 token；产品模式可在「设置 → 成员 → 领域词典」热更新并立即重建索引，管理员保存后以数据库配置为准 |
| `RAG_SEED_DEMO` | 空 | 设 `1` 时首次启动灌入内置的 20 条示例语料；产品交付保持关闭，装完是空库 |
| `RAG_BRAND_NAME` | `Knowledge Desk` | 可选白标：登录页、顶栏、空聊天页与浏览器标题显示的品牌名；管理员可在「设置 → 品牌」修改并落库，优先于环境变量 |
| `RAG_BRAND_TAGLINE` | `企业知识库 · 登录后使用` | 可选白标：登录页副标题；管理员可在「设置 → 品牌」修改并落库 |

## API

- `GET /api/health` — 存活探针
- `GET /api/brand` — 公开的品牌信息（`name` / `tagline` / `has_logo` / `logo_url`；优先读 SQLite 白标配置，否则读环境变量）
- `GET /api/brand/logo` — 公开的白标 Logo 字节（PNG / JPEG / WebP；未配置返回 404）
- `POST /api/admin/brand/logo` / `DELETE /api/admin/brand/logo` — 管理员上传（multipart `file`，≤512 KB）或移除 Logo；Logo 以 base64 存 SQLite `settings`，随备份走，SVG 明确拒绝
- `PATCH /api/admin/users/{user_id}/quota` — 管理员设置/清除成员每日生成配额覆盖（`{"daily_quota": 0}` 不限，`null` 继承全局默认），审计记 `user.quota_set`
- `GET /api/admin/acceptance` / `GET /api/admin/acceptance/report` — 管理员验收自检 JSON / Markdown 报告；报告包含外键完整性、文档/分块/向量数量一致性检查、最新一次检索命中自测的结论、未命中问题与最近 5 次汇总，以及运行指标与回答反馈摘要（无自测记录时给警告，有未命中或索引不一致时整体判未通过），不含文档正文
- `GET /api/admin/llm` / `PUT /api/admin/llm` / `DELETE /api/admin/llm` — 管理员读取 / 保存 / 重置在线对话模型配置；保存后热切换 provider，不返回 API Key 明文
- `POST /api/admin/llm/test` — 用已保存配置或请求里的草稿 Base URL / 模型 / API Key 发一次最小对话请求测试连通性（不保存配置，Key 留空复用已保存 Key），返回 `ok / latency_ms / reply_preview / error`
- `POST /api/admin/retrieval-check` — 管理员对指定知识库运行检索命中自测：请求体 `{workspace_id, cases}`，`cases` 每行 `问题 | 期望关键词`（最多 30 条），检查前 6 段是否包含关键词；只测检索、不调用大模型，结果写入 SQLite `retrieval_checks` 表（schema v16，每库保留最近 50 次），返回逐条命中名次与预览，审计记 `retrieval.check`
- `GET /api/admin/retrieval-checks?workspace_id=&limit=` — 管理员读取最近的检索自测记录（默认 10 条，最多 50 条）
- `GET /api/admin/handover` — 管理员下载交付归档 zip：`交付验收确认单.md`、`验收报告.md`、`系统信息.json`、`工作区清单.csv`、`审计记录_最近2000条.csv`、`检索自测记录.csv`、`交付说明.txt`；可使用查询参数 `customer / sku / contact / delivery_date`（各不超过 100 字）把客户名称、交付版本、对接人与日期写进确认单（未传则显示待填写/当天）；不含 API Key、密码或文档正文，审计记 `handover.download`
- `GET /api/status` — 文档数、chunk 数、索引版本、当前模型与检索参数
- `GET /api/documents` — 文档列表
- `POST /api/documents` — demo 模式上传并索引（multipart）
- `POST /api/admin/workspaces/{ws_id}/documents` — 产品模式上传单篇文档并索引（multipart `file`，仅管理员；同名按标题覆盖并记 `document.replace`）
- `POST /api/admin/workspaces/{ws_id}/documents/batch` — 产品模式批量上传（multipart 可重复字段 `files`，单次最多 20 个、单个文件不超过 `RAG_MAX_UPLOAD_MB`；返回 `{items:[{filename, ok, id?, title?, chars?, chunks?, error?}], succeeded, failed, total}`，允许部分成功）
- `DELETE /api/admin/workspaces/{ws_id}` — 管理员删除知识库（文档、分块、向量、成员授权级联清除，普通成员 403；删除后左侧栏自动切到剩余库；前端至少保留一个知识库，且需两步确认）
- `GET /api/admin/workspaces/{ws_id}/documents/{doc_id}/chunks` — 文档分块预览：管理员或已授权成员可读取指定文档实际入库的分块（最多返回前 200 段，超出时 `truncated=true`），用于核对切分效果；不修改数据
- `DELETE /api/documents/{id}` — 删除并重建索引
- `POST /api/chat` — SSE 流式问答
- `POST /api/agent` — SSE 流式问答，生成前先规划并调用工具（单次、无状态）
- `POST /api/agent/tasks` — 创建可恢复 Agent 任务；只读步骤直接执行，写操作停在 `awaiting_approval`；可选 `request_id` 做幂等创建
- `GET /api/agent/tasks?limit=20&offset=0&status=awaiting_approval&q=审批` — 最近任务分页列表，支持 `workspace`、`status`、关键词 `q` 过滤与 `offset` 翻页，返回 `{items, total, counts, limit, offset}`（counts 忽略状态过滤，供筛选下拉展示）
- `GET /api/agent/tasks/export.csv?status=&q=` — 按同样的过滤条件导出任务历史 CSV（UTF-8 BOM、附件下载，响应头带 `X-Task-Count` / `X-Task-Truncated`）
- `POST /api/agent/tasks/cleanup?workspace=&status=&q=` — 清理当前工作区/筛选下已结束的任务，返回 `{deleted, workspace}`；只接受 `completed / cancelled / failed` 状态，笔记保留
- `GET /api/agent/tasks/{id}` — 查询任务状态、计划、步骤、证据、答案与 `events` 审计时间线
- `GET /api/agent/audit/overview?workspace=` — 当前工作区任务审计体检：重算每个任务的哈希链与 HMAC 锚定，返回 `{tasks, events, passed, broken, anchor: {enabled, anchored, missing, broken}, healthy, issues, truncated, checked_at}`
- `GET /api/agent/audit/overview/report?workspace=` — 将当前工作区审计体检结果导出为 Markdown 报告（总体结论、哈希链与锚定统计、异常明细表，附件下载）
- `GET /api/agent/tasks/{id}/audit/verify` — 校验该任务审计事件的哈希链，返回 `valid` / `count` / `broken_at` / `reason`
- `GET /api/agent/tasks/{id}/report` — 下载该任务的 Markdown 审计报告（含元数据、结论、步骤与审批意见、召回证据、审计时间线与事件哈希）
- `POST /api/agent/tasks/{id}/approve` — 批准/拒绝待确认步骤并续跑（body `{"approved": true}`）
- `POST /api/agent/tasks/{id}/resume` — 进程重启后恢复处于 `running` 的任务（已完成步骤不重跑）
- `POST /api/agent/tasks/{id}/retry` — 仅重跑失败任务的失败步骤（已完成步骤不重跑）
- `POST /api/agent/tasks/{id}/rerun` — 对已结束任务创建同问题新任务，`rerun_of` 记录来源任务 ID；未结束任务返回 409
- `DELETE /api/agent/tasks/{id}` — 删除已结束任务；步骤级联删除，已保存笔记保留
- `POST /api/agent/tasks/{id}/cancel` — 取消未结束任务
- `GET /api/agent/notes?workspace=&limit=50&offset=0&q=` — 查看已批准保存的笔记，支持按关键词 `q` 搜索与 `offset` 分页，返回 `{items, total, limit, offset}`
- `GET /api/agent/notes/export.csv?workspace=&q=` — 按当前搜索词导出笔记台账 CSV（含来源任务字段、UTF-8 BOM、响应头 `X-Note-Count` / `X-Note-Truncated`）
- `PATCH /api/agent/notes/{id}` — 编辑当前工作区的一条笔记，请求体 `{"content": "≤1000 字"}`；保留任务与审计记录，返回更新后的笔记
- `DELETE /api/agent/notes/{id}` — 删除当前工作区的一条笔记（`workspace` 可选，跨工作区返回 404）；任务与审计记录保留
- `POST /api/team` — 四角色（检索 / 规划 / 写作 / 校验），JSON 返回，校验不过改拒答
- `GET /api/metrics` — 自报数字：请求数、错误数、答题/拒答、拒答率、P50/P95（窗口 500；产品模式落 SQLite 且仅管理员可读）
- `GET /api/admin/audit?limit=100&offset=0&q=&action=&since=&until=` — 管理员审计日志，支持关键词、动作、时间区间与分页，返回 `{items, total, limit, offset, actions}`
- `GET /api/admin/audit/export.csv?q=&action=&since=&until=` — 按同样条件导出审计日志 CSV（UTF-8 BOM、公式注入中和、最多 5000 条，响应头 `X-Audit-Count` / `X-Audit-Truncated`）
- `GET /api/admin/backup` — 下载当前备份 zip（数据库 + manifest v2，不落盘）
- `GET /api/admin/backups` — 管理员列出服务器端备份（`{items, interval_hours, keep}`）
- `POST /api/admin/backups` — 立即创建一份服务器端备份，并按 `keep` 淘汰最旧文件
- `GET /api/admin/backups/{name}` — 下载指定服务器端备份（文件名做白名单校验，路径穿越/非法名返回 404）
- `DELETE /api/admin/backups/{name}` — 删除指定服务器端备份
- `POST /api/admin/backups/verify` — 上传备份 zip 做恢复前校验（multipart `file`，≤200 MB；返回 `{ok, errors, warnings, manifest_version, manifest, actual}`，不会写入数据库）
- `POST /api/admin/backups/{name}/verify` — 校验服务器端指定备份文件
- `GET /api/admin/tokens` — 管理员查看 API 令牌列表（仅 id、名称、前缀、创建/过期/最近使用时间，不返回明文或哈希）
- `POST /api/admin/tokens` — 创建令牌（body `{"name": "日报脚本", "expires_in_days": 30}`，`0` 为永久、最多 365 天；响应只在这一次返回完整 `token`）
- `DELETE /api/admin/tokens/{id}` — 撤销令牌并立即删除，之后携带该令牌返回 401
- `POST /api/feedback` — 登录用户对一条回答提交反馈（`{"question","answer","verdict":"up|down","note","workspace","mode"}`；产品模式要求登录并按工作区校验权限，回答只落 1200 字摘录）
- `GET /api/admin/feedback?verdict=&q=&limit=50&offset=0` — 管理员查看回答反馈，返回 `{items, total, limit, offset, counts}`
- `GET /api/admin/feedback/export.csv?verdict=&q=` — 导出反馈 CSV（UTF-8 BOM、公式注入中和、最多 5000 条，响应头 `X-Feedback-Count` / `X-Feedback-Truncated`）
- `GET /api/admin/lexicon` — 管理员查看当前领域词典（词条列表与上限 200）
- `PUT /api/admin/lexicon` — 管理员保存领域词典（body `{"terms": ["混合检索", "FastAPI"]}`），校验 2–30 字、去重，写入 `settings` 表并立即重建全部知识库词法索引；成员返回 403

产品模式下所有 `/api/*` 数据接口（`/api/health` 除外）都要求登录；demo 模式（`RAG_EPHEMERAL=1`）保持开放。认证用两种方式，任选其一：session cookie `kd_session`（浏览器登录后自动带），或请求头 `Authorization: Bearer <token>`（`POST /api/admin/login` 返回的 `token` 字段）。两条路等价，脚本集成不需要模拟 cookie。配置了 `RAG_API_TOKEN` 时，`Authorization: Bearer <token>` 或 `X-API-Token` 也可以作为系统管理员令牌。管理员可在「设置 → 成员 → 知识库访问权限」逐库勾选普通成员，对应接口：`GET /api/admin/workspaces/{id}/members`、`POST /api/admin/workspaces/{id}/members`（body `{"user_id": "..."}`）、`DELETE /api/admin/workspaces/{id}/members/{user_id}`；普通成员访问未授权知识库的问答/任务/文档接口返回 403。

MCP 不是 HTTP 端点：`cd backend && python3 -m app.mcp_server` 起一个 stdio 服务，把四个文档工具、只读笔记列表与只读任务列表借给任意 MCP 客户端，见上文「对外接口」一节。

`/api/chat` 事件：`stage`（检索/重排/生成）→ `retrieved`（召回数、耗时）→ `sources`（含重排方法）→ `token`（逐块增量）→ `done`（总耗时、模式、引用 id）。

`/api/agent` 在 `stage` 之后多两个事件：`plan`（规划器与步骤）和每个工具一条 `tool`（是否成功、摘要、耗时），其余事件相同。

**幂等**：请求体可带 `request_id`（客户端生成，≤64 字符）。同一个 id 第二次到达时不会重新跑管线，而是**逐字节重放**第一次的事件流，响应头带 `X-Idempotent-Replay: true`；如果第一次还在跑，第二个请求会等它结束再重放。这对上「用户重复点击 / 网关超时重试」这类场景——AI 接口贵且慢，重复计费比重复查询严重得多。`/api/agent` 走同一套：重放的是包含 `plan` 和 `tool` 事件的完整流，所以重试不会让工具再跑一遍，也不会产生第二次工具调用的副作用。完成后的流同时写入进程内 LRU 与产品模式的 SQLite `stream_idempotency` 表（schema v13，默认 256 条 / 24 小时，`RAG_IDEMPOTENCY_LIMIT`、`RAG_IDEMPOTENCY_TTL` 可调）；**重启后同 `request_id` 仍会重放原事件流**，demo/测试模式不落库。

## 测试

```bash
cd backend && pip install -r requirements.txt pytest httpx && python -m pytest tests -q   # 206 passed
```

覆盖：切分边界、超长段硬切、短文本整段、索引进出、空文档报错、健康与状态、种子块与条目一一对齐、**可恢复任务**（46 条：只读任务完成并落库、写工具审批前不执行、批准后恢复且不重跑已完成步骤、拒绝不写入、瞬时异常重试一次、笔记写入幂等、API 审批/取消/404/409 全链路、崩溃恢复写工具幂等、任务列表接口、`request_id` 幂等创建、运行中取消不执行后续步骤、失败任务重试不重跑已完成步骤、重试/删除接口状态保护、笔记记忆读取闭环、生命周期事件审计、审批意见落库与接口校验、Markdown 审计报告渲染、报告下载接口与 404、笔记删除与工作区隔离、审计哈希链防篡改、旧事件回填、校验接口与报告链状态、启动自动恢复中断任务、恢复异常隔离、审批人身份留档与接口校验、再次运行血缘与冲突保护、重跑接口、笔记内联编辑与工作区隔离、任务列表 offset 分页与过滤总数、任务历史 CSV 导出与筛选/响应头、CSV 公式注入中和、笔记列表搜索分页与工作区隔离、笔记列表接口筛选/分页校验、笔记来源任务元数据与来源已删除降级、任务详情重跑子任务列表与报告、任务检索命中答案与 ID 及状态计数、笔记 CSV 导出与来源字段/筛选、笔记 CSV 公式注入与孤立来源降级、HMAC 审计锚定与整链重写检测、未锚定与密钥关闭状态、清理已结束任务的工作区隔离与笔记保留、清理接口按状态/关键词收窄与非法状态拦截、工作区审计体检汇总哈希链与锚定状态及异常定位、审计体检 API 工作区隔离、审计体检 Markdown 报告渲染健康/异常/锚定/截断状态、体检报告下载接口）、**持久化**（12 条：写入后重启仍在、零分块文档被 reconcile 清掉、向量 BLOB 往返精度、备份快照一致）、**升级迁移**（9 条：旧库自动补列且数据保留、结构版本写回、全新库与升级库结构一致、重复打开幂等、v11 升级保留既有成员访问且新库默认不授权、v12 旧库自动补建每日用量表、v13 旧库自动补建流式幂等表、v14 旧库自动补建回答反馈表、v15 旧库自动补建 API 令牌表）、**账号与权限**（11 条：登录/登出/会话过期、成员越权建库 403、不能删最后一个管理员、改密后旧会话失效、成员仅见被授权知识库且未授权文档/上传 403、授权/撤销/重复授权/管理员无需授权/用户或知识库不存在 404、连续登录失败返回 429 + Retry-After 且不影响其他账号、管理员查看成员今日配额与成员访问配额 403）、**每日配额**（2 条：原子扣减/超限拒绝/跨日重置、上限 0 不限且不计数）、**追问改写**（3 条：只识别短指代/裸追问、跳过助手回答与链式短追问、完整新问题/长句不改写，且 `/api/chat` 的检索实际收到改写后的查询）、**持久化幂等**（3 条：缓存跨数据库重开仍可逐字节重放、超上限淘汰与 TTL 过期清理、demo 模式仅内存）、**审计导出**（2 条：管理员按动作/关键词筛选、分页与 CSV 公式中和，成员访问审计与导出 403）、**领域词典**（4 条：整词注入并保留字符回退、精确短语词法得分提升、词条校验拒绝过短/空白/重复、管理员保存后持久化并重建所有工作区词法索引且成员 403）、**回答反馈**（4 条：字段校验与 CSV 公式中和、公开提交接口落库并截断 1200 字摘录及非法输入 400、管理员按判定/关键词筛选分页与导出公式中和、成员访问反馈接口与导出 403，含 v14 旧库补表）、**API 令牌**（3 条：只存哈希与有效期/撤销校验、管理员创建列表并用 Bearer 与 X-API-Token 调用、成员无权管理令牌且撤销后 401，含 v15 旧库补表）、**服务器备份**（4 条：manifest v2 含 schema 版本/计数/SHA-256 且可恢复、轮转只留最新并拒绝非法文件名与路径穿越、到期判断与自动审计、管理 API 创建/列表/下载/删除及成员 403）、**备份校验**（3 条：有效 v2 备份通过校验、篡改/计数不符被检出且旧版清单降级为警告、上传与服务器备份校验接口及成员 403）、**批量上传**（2 条：混合好坏文件部分成功并逐条给出原因、成功文件入库且写 `document.upload_batch` 审计、超过 20 个文件 400 与成员 403）、**条款级抽取**（10 条：覆盖率区分可答与不可答、双问题合并、句尾不重复加句号）、SSE 事件顺序、同名 `request_id` 的流重放、无 `request_id` 时不缓存、上传删除、非法类型 415；拒答：低覆盖率返回统一拒答、工具结果不带分数不误判、阈值本身锁定；Agent 侧：`calc` 拒绝非算式输入、意图路由不瞎猜算术、重复调用被中断、全部工具失败退回收敛、未知工具不抛异常、来源意图的模式化匹配、`/api/agent` 事件顺序；MCP 侧：`initialize` 协议版本、六个工具的 JSON Schema（可选参数标注）、`tools/call` 走通 `doc_stats` 与 `list_notes`、`list_notes` 关键词过滤、`list_tasks` 按状态/关键词过滤与非法状态拦截、未知方法返回 -32601；指标侧：字段齐全、P95 不小于 P50、一次对话只计一次答题或拒答、重启后计数/窗口/分位恢复、损坏的持久化状态安全降级为空；一致性与多角色侧：`/api/chat`、`/api/agent`、`/api/team` 对同一题同判（0.128 全拒 / 0.961 全答两向都测）、四角色顺序与校验通过、超纲题改拒答、伪造引用 [9] 被校验判失败并整条换拒答；限流侧：窗口内第 3 次 429 且带 Retry-After、`/api/health` 不被限流；鉴权侧：无 token 401、Bearer 与 X-API-Token 均放行。

### 任务可靠性评测

`tools/eval_tasks.py` 用临时 SQLite 和离线 `MockProvider` 跑 12 个确定性场景（不依赖外部模型或网络）：只读完成、审批闸、拒绝不写入、重启续跑、写工具崩溃幂等、瞬时错误重试、重复调用拦截、`request_id` 幂等、运行中取消、失败重试、笔记记忆闭环、任务删除后笔记保留。

```bash
cd backend && python3 tools/eval_tasks.py
# 通过率：12/12 = 1.000　P50 ~15ms　P95 ~55ms（本机实测）
```

## 已知限制

- **持久化只在产品模式下生效。** 默认（`RAG_DB_PATH=data/knowledge_desk.db`）落 SQLite，重启/重建容器都保留；设 `RAG_EPHEMERAL=1` 时退回纯内存，重启即丢——这是给测试和公网 demo 用的开关，交付部署不要开
- 部署在免费实例（HF Space 等）上时文件系统是临时的：重新部署、重启或从休眠唤醒，**你上传的文档会消失**，服务会重新从 `backend/data/kb.json` 的 20 条种子语料建索引。这条只适用于 demo 部署，正式交付用 compose 加卷就不会遇到
- 单进程内锁，多实例部署需要外置存储与分布式锁
- 流式幂等缓存已落 SQLite（默认 256 条 / 24 小时，`RAG_IDEMPOTENCY_LIMIT` / `RAG_IDEMPOTENCY_TTL` 可调），单实例重启后仍可重放；但多副本各用独立 SQLite 时不共享，跨实例幂等仍需要 Redis 或共享数据库；demo 模式（`RAG_EPHEMERAL=1`）仍只有进程内缓存
- 有可选的 Bearer token 与按 IP 的 60 秒窗口限流，默认都关、只挡爬虫不挡机器人网络；产品模式下 `/api/*` 数据接口都要求登录并按知识库成员表校验访问（demo 模式除外），并有默认开启的登录失败锁定（5 次/邮箱，进程内计数，重启清零）与逐用户每日配额（默认 200 次，SQLite 持久化，只计四个生成入口，按请求次数计不按 token）；仍没有 WAF、验证码或分布式共享限流；权限粒度到知识库级，没有章节级权限
- 服务器端自动备份保存在数据目录同卷的 `backups/`（或 `RAG_BACKUP_DIR`），磁盘或卷损坏时会与主库一起丢失，重要数据仍需 `scripts/backup.sh` 或手动下载后拷到另一台机器；自动备份线程只在单进程内运行，多副本部署每个实例各备各的；备份校验只做 SHA-256、SQLite integrity_check/外键、schema 与表行数核对（上传校验上限 200 MB），不等于真实恢复演练，恢复仍用 `scripts/restore.sh` 或手动替换数据库
- 管理员 API 令牌没有按知识库或角色细分权限：凡是令牌都是管理员身份、可访问全部知识库，只适合可信脚本；`last_used_at` 为避免每次请求写库最多延迟约 60 秒刷新；明文只在创建时返回一次，丢失只能撤销重发
- 批量上传在单次请求内串行解析，最多 20 个文件；整体请求体仍受部署层限制（compose 反代 `client_max_body_size`、uvicorn/网关上限），大批量或大文件建议分批上传；同批中已成功入库的文件不会因后续文件失败而回滚
- 回答反馈目前只保存问题、回答摘录与备注供管理员人工查看，不自动进入检索评测集或微调数据；反馈量的统计也只有 up/down 计数，没有做按知识库或时间窗口的趋势图
- 中文分词仍按字符切，没有引入 jieba；已支持领域词典（`RAG_CUSTOM_TERMS` 或「设置 → 成员 → 领域词典」，最多 200 个 2–30 字词条）：字符级分词保留，词典词额外作为整词 token 参与 TF-IDF 加权，保存后立即重建各知识库词法索引；词典需人工维护，不负责新词发现
- 检索评测是主集 20 条 + 独立留出集 20 条，仍全部由我自己编写——留出集能对照调参是否只在主集成立（本轮未掉分），但两份集子合计 40 条、规模有限，不足以代表真实流量分布；规划评测仍只有 20 条且是修复用集，乐观偏差未消除
- `/api/agent`、`/api/agent/tasks` 的文档工具固定为四个；任务 API 另有只读的 `list_notes` 和审批后才能执行的 `save_note`，MCP 额外暴露只读 `list_tasks`，仍没有开放注册——要加工具得改 `build_registry` / `runtime._tools`，这是有意的收敛
- Agent 任务运行时是单进程 SQLite 状态机，保证「重启不丢、审批不绕过、已完成不重跑」；不提供跨实例分布式调度，也不并行执行同任务的多个步骤
- 启动自动恢复在单进程内用一个后台线程扫描 `running` 任务，失败任务保持 `running` 并打印错误日志，进程重启会再次尝试；多副本部署仍需外置锁避免多个实例同时恢复同一任务
- 审计哈希链用于发现单条或局部事件被改动并固定事件顺序；配置 `RAG_AUDIT_ANCHOR_KEY` 后追加事件会同时写入基于独立密钥的 HMAC 锚定，数据库写权限者即使重算整条哈希链也会触发 `anchor mismatch`。但未配置密钥、清除锚定字段（会显示「未锚定」）或持有密钥与数据库的双重权限时仍不构成完整防篡改，正式合规场景需把链头/报告定期归档到外部不可变存储
- 规则规划的中文意图覆盖靠模式而非词表穷举，实测 20 条上 0.850；英文提问 0/2 全部落到检索，这是设计边界，修法是接模型规划而不是加英文关键词
- 规划评测集只有 20 条，且修复用的就是它，0.850 有乐观偏差
- 拒答阈值 0.35 是按这份 20 条种子语料的分数量出来的（覆盖 0.546–0.715 / 不覆盖 0.248–0.444），换语料必须重标；句级余弦与 top1-top2 间隔这两个候选信号在 23 + 6 条对照上均与有答案组重叠，所以没有换；交叉编码器在明确离题的 14 条上全挡（0.000–0.006）、有答案的 20 条零误拒（0.406–0.999），但「话题相关、细节缺失」这一档仍逐条不稳（「多轮对话里检索要注意什么」0.458 漏放），且它默认关闭，关着时系统只挡完全无关——详见「拒答」一节的实验表与 `tools/eval_guard.py`

- 指标窗口是 500 条；产品模式已持久化到 SQLite `settings` 表（每 2 秒合并落盘，进程被强杀可能丢最后一小段事件；`uptime_s` 按本次进程算），多副本仍不汇总；`/api/metrics` 产品模式仅管理员可读，demo 模式保持开放
- MCP 服务只读：六个工具不写库、不联网，但它继承进程的语料与默认工作区（或 `RAG_MCP_WORKSPACE`），不做租户鉴权，别把 stdio 服务当多租户网关

## 换成你自己的语料

把 `backend/data/kb.json` 换成你的 `[{ "id", "question", "answer", "explanation" }]`，或者直接在页面左侧拖入 Markdown / TXT / PDF，索引即时重建。
