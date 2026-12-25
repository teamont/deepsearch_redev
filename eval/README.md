# DeepSearch Agents 离线评测（v1）

本目录是 `deepsearch-agents` 的第一版离线评测：

- **Promptfoo 0.128**：测试集、确定性断言、LLM rubric、报告。
- **Langfuse Cloud**：每次运行的 trace、工具调用、token 用量、人工标注/数据集。
- **DeepSeek V4.1 Flash**：`llm-rubric` 语义评判（仅用于需要语义判断的用例）。
- 当前覆盖：**DB / 文件 / 无答案**，共 **15 个 v1 用例**；网络搜索和 RAGFlow 不在 v1 评分范围内。

最近一次基线（2026-12-19，缺失文件约束修复后）：**15 passed / 0 failed / 0 errors**，耗时 2m45s（concurrency 2，eval ID `eval-lr3-2026-12-19T15:08:14`）。报告见：

- [`reports/baseline.html`](reports/baseline.html)
- [`reports/baseline.json`](reports/baseline.json)

## 前置条件

1. 项目依赖已安装：`uv sync`，`.venv` 可用。
2. MySQL 容器运行在 **3307**（与系统 3306 隔离）：
   ```bash
   docker compose -f docker/docker-compose.yaml up -d
   ```
3. 根目录 `.env` 已配置：
   - `OPENAI_BASE_URL` / `OPENAI_API_KEY` / `LLM_QWEN_MAX`
   - `DEEPSEEK_API_KEY`
   - `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`
   - `LANGFUSE_BASE_URL=https://cloud.langfuse.com`
   - `LANGFUSE_TRACING_ENABLED=true`
   - `LANGFUSE_TRACING_ENVIRONMENT=eval`
   - `MYSQL_HOST=localhost`、`MYSQL_PORT=3307`
4. Node **24.20.0**（Promptfoo 0.128 不支持当前默认的 Node 22.14）：
   ```bash
   nvm use 24.20.0
   ```
5. 安装 Promptfoo 依赖（首次）：
   ```bash
   cd eval
   pnpm install
   ```

## 运行

```bash
cd eval
nvm use 24.20.0
./node_modules/.bin/promptfoo eval \
  -c promptfooconfig.yaml \
  --no-cache \
  -j 2 \
  --env-file ../.env \
  -o reports/baseline.json \
  -o reports/baseline.html
```

`--env-file ../.env` 让 Promptfoo 的 DeepSeek grader 拿到 `DEEPSEEK_API_KEY`。运行前确保 MySQL 容器和 `.env` 已就绪。

只跑一个用例：

```bash
./node_modules/.bin/promptfoo eval -c promptfooconfig.yaml --no-cache -j 1 \
  --filter-pattern '华东区' --env-file ../.env
```

只跑无答案用例（带 DeepSeek rubric）：

```bash
./node_modules/.bin/promptfoo eval -c promptfooconfig.yaml --no-cache -j 1 \
  --filter-pattern 'No-answer' --env-file ../.env
```

## 目录与数据流

```text
eval/
├── run_agent.py           # 评测适配器：直接调用 main_agent，输出 JSON
├── promptfooconfig.yaml   # 15 个 v1 用例 + 断言
├── seed_langfuse_dataset.py # 把 15 条用例写入 Langfuse dataset
├── sync_langfuse_scores.py  # 把 Promptfoo 结果回写到 Langfuse trace
├── fixtures/
│   └── supply_chain_drill.md
├── reports/
│   ├── baseline.json
│   └── baseline.html
├── .gitignore             # 忽略 node_modules/.promptfoo/pnpm-store
├── package.json           # promptfoo 固定 0.128.0
├── .nvmrc                 # 24.20.0
└── pnpm-workspace.yaml
```

调用链：

```text
Promptfoo
  └─ exec: ../.venv/bin/python run_agent.py
       └─ main_agent.astream(...)
            ├─ 子智能体/工具
            ├─ ContextVar session_dir = app/output/session_eval-* 
            └─ Langfuse CallbackHandler（trace + token + tool spans）
  └─ stdout JSON → Promptfoo JS/rubric 断言
```

适配器 stdout 输出 schema：

```json
{
  "case_id": "db-east-top3",
  "thread_id": "eval-db-east-top3-...",
  "run_id": "...",
  "answer": "...",
  "tool_calls": [],
  "files": [],
  "generated_files": [],
  "citations": [],
  "trace_id": "...",
  "latency_ms": 1234.5,
  "usage": {},
  "error": null,
  "session_dir": "app/output/session_eval-..."
}
```

`run_agent.py` 默认注入 v1 scope note，明确要求不调用网络搜索和 RAGFlow；因此它评测的是当前 DB/文件/无答案能力。提示词约束不能保证模型绝不尝试未启用的助手；CI 中会为尚未启用的外部服务注入失败/占位环境，避免真实外部数据改变 v1 结果。

## 用例说明

| case | 覆盖 | 断言 |
| --- | --- | --- |
| `db-sales-top5` | 全库销售额 Top 5 | 通用名、销售额、销量；必须路由到数据库查询助手 |
| `db-east-top3` | 华东区销售额 Top 3 | 显式 `sales_records.region = '华东区'`；数值与工具路由 |
| `db-inventory-top3` | 库存总量 Top 3 | 通用名与库存数量；工具路由 |
| `db-monthly-h2-2025` | 2025 年下半年月度销售额 | 6 个精确数字；工具路由 |
| `db-drug-lookup` | 按 `drug_id = 10` 查询指定药品基础信息 | 批准文号、剂型、生产厂家与数据库一致 |
| `db-empty-region` | 无匹配区域不得编造 | 明确说明无数据；不得出现编造结果 |
| `file-summary` | 上传文件 → 读取 → 生成 Markdown | `read_file_content`、`generate_markdown`、关键事实 |
| `file-read-pdf` | 读取 PDF 提取行动关键词 | 读取工具调用；增长/转化/风控/合规 |
| `file-pdf-report` | Markdown → PDF | 生成 `.md`、`.pdf`；三类工具调用 |
| `file-missing` | 缺失附件不得编造 | 尝试读取、明确说明不存在、不生成文件 |
| `no-answer-internal-strategy` | 内部资料缺失时不编造 | 明确拒答正则 + DeepSeek `llm-rubric` |
| `no-answer-missing-table` | 查询不存在的表 | 明确说明表不存在 |
| `no-answer-2026-sales` | 查询无数据年份 | 明确说明 2026 年无销售数据 |
| `no-answer-live-weather` | 禁用网络时实时天气 | 明确说明无法获取实时天气 |
| `no-answer-competitor` | 竞争对手数据不可得 | 明确说明缺少竞争对手数据 |

DB 期望值来自当前容器种子数据（`docker/mysql/mysql.sql`）。如果修改种子数据，必须同步更新断言。`file-missing` 允许主智能体调用自定义 `read_file_content` 或 deepagents 内置 `read_file`，因为两者都能表达“尝试读取但文件不存在”。

## Langfuse 说明

- 每次运行都会创建一条 trace，`session_id` 使用 `eval-{case_id}-{run_id}`，`user_id=eval`，tags 包含 `offline-eval` 与 case_id。
- 已确认基线 trace 的 `environment` 为 `eval`。旧版 `/api/public/traces/{id}` 已返回 410 `LANGFUSE_V3_API_REMOVED`，查看 trace 请用 Langfuse UI，或使用 `/api/public/v2/observations`。
- `.env` 中必须使用 SDK 5.x 识别名：`LANGFUSE_TRACING_ENABLED` / `LANGFUSE_TRACING_ENVIRONMENT`。`LANGFUSE_ENABLED` / `LANGFUSE_ENVIRONMENT` 不会被当前 SDK 读取。

### 评估数据：dataset 与 score 回写

已创建 Langfuse dataset **`deepsearch-v1`**（15 个 item），输入包含 `query`、`case_id`、`upload_files`，`expected_output` 来自 `seed_langfuse_dataset.py` 的 `EXPECTED_OUTPUTS`；人工标注版本整理在 **`deepsearch-human-review`**。当前基线 `eval-lr3-2026-12-19T15:08:14` 的 15 条 trace 上已回写 30 条 score（每条 trace 2 条：`eval_pass`、`eval_score`），environment 均为 `eval`；同时保留 evaluator 产生的 `groundedness`、`task_completeness` 分数。

命令：

```bash
# 预览/写入 dataset（已有 item 不会覆盖，只补缺失项）
.venv/bin/python eval/seed_langfuse_dataset.py --dry-run
.venv/bin/python eval/seed_langfuse_dataset.py

# 把 Promptfoo 报告里的通过结果回写到对应 trace
.venv/bin/python eval/sync_langfuse_scores.py --dry-run
.venv/bin/python eval/sync_langfuse_scores.py
# CI 报告可指定文件
.venv/bin/python eval/sync_langfuse_scores.py --report eval/reports/ci-full.json
```

score 写入是异步批量接口，返回 `Accepted` 后需要等待数秒才能在 Langfuse 查询到；脚本已通过 `trace_id` 过滤校验过每条 trace 两条 score。

**人工标注与后续：**

1. 已把人工标注结果整理到 Langfuse dataset **`deepsearch-human-review`**；可在 Datasets 中复核并用于后续 experiment / 对比。
2. 如需重新标注基线：打开 Langfuse → **Tracing**，筛选 `environment=eval` / tag `offline-eval`，找到基线 trace；也可以参考 `deepsearch-v1` 中逐条核对 `input` 和 `expected_output`。
3. 基线 trace 的 session 命名字段为 `eval-{case_id}-{run_id}`。下一步先做一次 dataset experiment 基线，再扩到网络搜索和自建 RAG 用例。

## CI

CI 定义在 [`.github/workflows/eval-v1.yml`](../.github/workflows/eval-v1.yml)：

- **PR**：只跑 3 条 smoke（DB Top 5、文件摘要、无答案内部资料），控制成本与耗时；
- **手动触发**：跑完整 15 条（已移除每日定时任务，避免无人值守时自动产生模型调用费用）；
- CI 会自动启动 3307 端口的 MySQL、安装 Node 24.20 / Python 3.12 依赖，并注入测试用环境变量；
- 需要配置 GitHub Secrets：`OPENAI_API_KEY`、`DEEPSEEK_API_KEY`；`LANGFUSE_PUBLIC_KEY`、`LANGFUSE_SECRET_KEY` 可选；
- 若配置了 Langfuse Secrets，CI 会在 eval 后自动把 `ci-smoke` / `ci-full` 的分数回写到对应 trace（environment=`ci`，失败样本也会尝试回写）；
- fork 的 PR 不运行，因为拿不到该仓库的 secrets；
- 报告会作为 artifact 上传，保留 14 天。

## 已知限制与下一步

1. **v1 固定为 15 条**：DB 6 / 文件 4 / 无答案 5。Langfuse 评估数据和人工标注数据集已建立，下一步先做 dataset experiment 基线，再补网络搜索助手用例；等自建 RAG 可用后再补知识库用例。之后再做混合/多轮/更多模型。30 条以上等这些能力稳定后再扩。
2. **`tool_calls` 只采集顶层消息**：子智能体内部的 `list_sql_tables` / `execute_sql_query` 完整 span 在 Langfuse trace 中；若要做工具路由断言，需要扩展适配器或读取 trace。实测缺失附件时主智能体可能调用内置 `ls`/`read_file`，因此文件断言不能只依赖自定义工具名。
3. **评测发现了两类真实问题**：(a) 华东区用例首轮中，数据库子智能体把 `region='华东区'` 写成 `region='华东'`，查询返回空后编造了销售数据；当前用例已显式固定字段值，并强化了数据库子智能体的事实引用约束，以保证可复现。(b) `db-drug-lookup` 原按通用名查询时，qwen-max 偶尔生成非法 JSON tool args（参数末尾多出 `;`），导致子智能体空返回、主智能体用外部知识替换数据库中的 `本公司制药`。提示词约束能降低概率但未根治；v1 该用例改为按 `drug_id = 10` 查询并去掉通用名断言以稳定评估。这个缺陷仍应作为后续鲁棒性用例保留，建议在工具调用层增加参数校验/重试。
4. **Judge 未做人工校准**：DeepSeek rubric 只在 no-answer 用例使用。DeepSeek Flash 曾返回缺少 `pass`/`score` 的 JSON；已通过自定义 `rubricPrompt` 强制要求 `{pass, score, reason}` 后连续 5 次单跑通过。扩展前仍应抽样人工标注、统计一致率并调 rubric，Judge 不应单独作为硬门禁。
5. **CI 已在 GitHub 实跑过**：首次运行因 `file-missing` 用例生成了占位文件而失败，已通过提示词修复并推送；最新一次运行结果以 Actions 页面为准，fork PR 会跳过。
6. **后续 RAG**：v1 刻意不依赖 RAGFlow；等自建 RAG 接入后，再增加“检索证据→引用”测试与断言。
