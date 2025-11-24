Newsgrab (P0)

Overview
- Searches public news via Firecrawl Search with site:domain filters and keywords.
- Scrapes each URL using Firecrawl Scrape with markdown/json, smartWait enabled.
- Detects paywalls (heuristics) and stores ONLY metadata for restricted content.
- Cleans and normalizes fields, then upserts into a Notion database.

Compliance
- Only public content is scraped. For paywalled or restricted pages, FullText is not stored and Paywall=true.
- No bypassing of login/paywalls is attempted.

Setup
1) Create .env (see .env.example):
   - FIRECRAWL_API_KEY=...
   - NOTION_TOKEN=...
   - NOTION_DATABASE_ID=...
   - Optional: MAX_CONCURRENCY, QPS, TIMEOUT, RETRY_MAX, RETRY_BACKOFF_BASE, DEFAULT_SOURCES, DEFAULT_KEYWORDS
2) Install dependencies:
   - pip install -r newsgrab/requirements.txt

Notion Fields
- Title (title)
- Source (rich_text)
- URL (url)
- PublishTime (date)
- Section (select or rich_text)
- Category (select) — optional
- Tags (multi_select or rich_text)
- Summary (rich_text)
- FullText (rich_text) — omitted if paywalled
- Paywall (checkbox)
- Hash (rich_text) — used for idempotency

Defaults
- On create, if a Status/status property exists, it is set to 草稿 (falls back to Draft if needed).
- On create, if Category or Section exists and Section is not provided, it is set to 新闻 (falls back to News).

CLI
- Run once:
  python -m newsgrab.cli run --keywords "NVIDIA, AI chips" --sources "bloomberg.com" --limit 20
- With multiple sources:
  python -m newsgrab.cli run --keywords "TSMC" --sources "bloomberg.com,reuters.com" --limit 50

Report
- After run, a JSON report is saved to newsgrab/logs/run_report_*.json and also printed to stdout.

Troubleshooting
- 403/429 errors: the client retries with exponential backoff; consider lowering QPS or max concurrency.
- GDPR/consent pages may appear as restricted; such items will be marked paywall and only metadata stored.

Scheduling & 429 Replay
- Install APScheduler via requirements, then run:
  - python -m newsgrab.cli schedule
- Two daily batches by default:
  - Batch1: reuters.com, techcrunch.com, theverge.com, wired.com (QPS from sources.yaml group_qps.fast or 0.2)
  - Batch2: bloomberg.com, ft.com, news.google.com, 36kr.com, ifanr.com (QPS from group_qps.depth or 0.2)
- 429 replay:
  - In schedule mode: URLs that hit 429 are collected and, per domain, scheduled as delayed one-off jobs (APScheduler) at a lower QPS. Delay/QPS factor configurable via env (RETRY_429_DELAY_MINUTES, RETRY_429_QPS_FACTOR).
  - Manual: python -m newsgrab.cli retry-429 --report newsgrab/logs/run_report_YYYYMMDDTHHMMSSZ.json --max 50
  - Schedule scraping mode: default runs metadata-only. You can switch via env or CLI:
    - Env: SCHEDULE_METADATA_ONLY=0 to enable scraping in scheduled runs
    - CLI: python -m newsgrab.cli schedule --full-scrape (overrides env)
  - Schedule time window:
    - Default only grabs recent 7 days: SCHEDULE_SINCE_DAYS=7 (or CLI: --since-days 7)
    - Optional hard cap to avoid ancient items in schedule mode: MAX_ARTICLE_AGE_DAYS_FOR_SCHEDULE=365

Batch Outlines（第二阶段）
- 目的：将 LLM 大纲从主 run 中抽离，降低单次 run 的耗时与成本；按需批量为缺少大纲的页面补全“【大纲】”属性与“自动大纲（LLM）”块。
- 推荐工作流：
  1) 采集入库（不带 LLM）：
     - python -m newsgrab.cli run --sources "reuters.com,ft.com" --keywords "TSMC,NVIDIA" --limit 20 --metadata-only --since-days 7
  2) 单独批量补大纲（最近 N 天/指定来源）：
     - python -m newsgrab.cli enrich-outlines --limit 30 --since-days 7 --sources "reuters.com,ft.com"
  3) 若希望“一次跑完”：
     - python -m newsgrab.cli run ... --outline  # run 完成后仅对本次创建的页面批量生成大纲
- 配置参数（env 或 config.yaml）：
  - OUTLINE_BATCH_SIZE（默认 20）：并发处理的页面数（最大同时任务数）。
  - OUTLINE_RETRY_MAX（默认 2）：单页增强失败时的重试次数。
- 注意：
  - 大纲生成调用 LLM 和 Notion API，建议根据额度与限流适当调小 OUTLINE_BATCH_SIZE。
  - enrich-outlines 会跳过已存在“【大纲】”文本的页面。

配置集中与优先级说明
- 加载顺序（后者覆盖前者）：
  1) 代码内置默认值（例如 QPS=0.5、OUTLINE_BATCH_SIZE=20 等）
  2) .env 环境变量（Pydantic BaseSettings 自动读取）
  3) config.yaml（通过 `load_settings(config_path)` 载入并覆盖）
  4) CLI 临时覆盖参数（仅本次生效，例如 `enrich-outlines --batch-size/--retry`）
- 统一 Settings：
  - 项目通过 `newsgrab/config.py:Settings` 维护所有关键配置（Firecrawl、QPS/并发、429、Raw 快照、Notion、LLM/Outline 等）。
  - CLI 在入口只加载一次 Settings，并传入 pipeline/schedule/enrich 等模块使用；业务模块尽量不直接读取环境变量。
- sources.yaml：
  - 调度使用的 `group_qps` 与 `domain_qps` 仍来自 `sources.yaml`（若存在），并与 Settings 配置共同影响运行时行为。
- 示例：
  - 仅本次大纲批处理提高并发：`python -m newsgrab.cli enrich-outlines --limit 50 --batch-size 30 --retry 3`

sources.yaml Extensions
- Optional keys used by scheduler/QPS tuning:
  - group_qps: per-group QPS, e.g.
    group_qps:
      fast: 0.2
      depth: 0.2
  - domain_qps: per-domain QPS overrides (Bloomberg/FT slower), e.g.
    domain_qps:
      bloomberg.com: 0.1
      ft.com: 0.1
- Optional batches override:
  batches:
    - name: batch1
      sources: ["reuters.com", "techcrunch.com", "theverge.com", "wired.com"]
    - name: batch2
      sources: ["bloomberg.com", "ft.com", "news.google.com", "36kr.com", "ifanr.com"]

Hotspots (Topics)
- Overview
  - Topic dictionary is configured in newsgrab/topics.yaml and loaded into Settings.
  - Entities unify aliases (e.g., 英伟达/NVIDIA/NVDA -> key: nvidia) for hotspot analysis.
  - Watchlists group topic keys (e.g., semicon_core: [nvidia, tsmc]).
- Topics YAML (example)
  - File: newsgrab/topics.yaml
    - topics: list of entities (key/labels/aliases/type/sectors/priority/enabled/match/weights/sources)
    - watchlists: named lists of topic keys for filtering
- Overlays (env)
  - TOPIC_ENTITIES_JSON: JSON array to override/append by key
  - TOPIC_WATCHLISTS_JSON: JSON object to override/append watchlists

Source Weights (Hotspots)
- Settings fields (config.yaml or env JSON):
  - source_weights: { "reuters.com": 1.5, "www.ft.com": 1.3 }
  - source_weight_default: 1.0
- Env overlay (optional):
  - SOURCE_WEIGHTS_JSON='{"reuters.com":1.5,"www.ft.com":1.3}'
- Purpose: weights feed into hotspot score via source_priority.

Hotspots CLI
- Analyze recent topics from Notion and print a ranked list or JSON.
- Usage (text output):
  - python -m newsgrab.cli hotspots --since-days 7 --limit 5 --min-articles 2 --watchlist semicon_core --sources "reuters.com,www.ft.com"
- JSON output:
  - stdout: python -m newsgrab.cli hotspots --since-days 7 --limit 5 --json
  - to file: python -m newsgrab.cli hotspots --since-days 7 --limit 5 --json --output newsgrab/logs/hotspots_YYYYMMDD.json
 - Write to Notion (optional):
   - create leaderboard page: python -m newsgrab.cli hotspots --since-days 7 --limit 5 --write-notion
   - override DB per run: python -m newsgrab.cli hotspots --since-days 7 --limit 5 --write-notion --notion-db-id <db-id>
- Parameters
  - --since-days: window days (default 7)
  - --limit: number of topics (default 5)
  - --min-articles: minimal articles per topic (default 2; passed through to analysis)
  - --watchlist: restrict to a named watchlist (from topics.yaml)
  - --sources: comma-separated source_name filters (e.g., reuters.com,www.ft.com)
  - --json / --as-json: output structured JSON instead of text
  - --output: when --json is set, write JSON to file path
  - --write-notion: also write a leaderboard page into a Notion database
  - --notion-db-id: override hotspots database id for this run
- Mapping (Notion -> Hotspot)
  - Reuses NotionSink alias detection for Title/URL/Source/PublishTime/Tags/Summary.
  - source_name: Source/来源 if present, else domain from URL.
  - publish_time: PublishTime date; fallback to URL parsing when possible.
  - source_priority: from Settings.source_weights or source_weight_default.

Config Examples
- .env example (minimum + common options):
  FIRECRAWL_API_KEY=xxxxx
  NOTION_TOKEN=secret_xxx
  NOTION_DATABASE_ID=2a38e23d662a80a2a7e5fb69195eb13b
  # Runtime tuning
  QPS=0.2
  MAX_CONCURRENCY=4
  TIMEOUT=30
  RETRY_MAX=3
  RETRY_BACKOFF_BASE=1.6
  DEFAULT_SOURCES=bloomberg.com,reuters.com,ft.com
  DEFAULT_KEYWORDS=TSMC, NVIDIA, AI chips
  # Raw snapshots
  ENABLE_RAW_SNAPSHOT=1
  RAW_SNAPSHOT_DIR=newsgrab/raw
  # 429 strategy
  RETRY_429_DELAY_MINUTES=20
  RETRY_429_MAX_PER_DOMAIN=0
  RETRY_429_QPS_FACTOR=0.5
  # LLM (DeepSeek via OpenAI-compatible)
  OPENAI_API_KEY=sk-xxxx
  OPENAI_MODEL=deepseek-chat
  OPENAI_BASE_URL=https://api.deepseek.com/v1
  # Hotspots writeback (optional)
  NOTION_HOTSPOTS_DATABASE_ID=2a38e23d662a80a2a7e5fb69195eb13b

RSS 源配置（rss_feeds）
- 你可以在 config.yaml 中为特定站点配置 RSS 列表，用于后续的 RssSearchProvider：

  rss_feeds:
    reuters.com:
      - "https://www.reuters.com/markets/rssFeed"
      - "https://www.reuters.com/technology/rssFeed"
    www.ft.com:
      - "https://www.ft.com/technology?format=rss"
    techcrunch.com:
      - "https://techcrunch.com/feed/"

- 也可以通过环境变量覆盖或追加：

  export RSS_FEEDS_JSON='{"reuters.com":["https://www.reuters.com/markets/rssFeed"]}'

- 加载优先级：先读取 YAML 中的 rss_feeds 作为基础配置，再用 RSS_FEEDS_JSON 进行“同名站点覆盖 + 新站点追加”。
  # Outline batch
  OUTLINE_BATCH_SIZE=20
  OUTLINE_RETRY_MAX=2

- config.yaml example (overrides .env selectively):
  default_sources: "bloomberg.com,reuters.com,ft.com"
  default_keywords: "TSMC, NVIDIA, AI chips"
  qps: 0.2
  max_concurrency: 4
  timeout: 30
  retry_max: 3
  retry_backoff_base: 1.6
  enable_raw_snapshot: true
  raw_snapshot_dir: newsgrab/raw
  retry_429_delay_minutes: 20
  retry_429_max_per_domain: 0
  retry_429_qps_factor: 0.5
  outline_batch_size: 20
  outline_retry_max: 2
  # Optional Notion defaults and per-DB overrides
  notion_defaults:
    status:
      field_candidates: ["状态", "Status"]
      value: "草稿"
      en_value: "Draft"
    category:
      field_candidates: ["分类", "栏目", "Section", "Category"]
      value: "新闻"
      en_value: "News"
  notion_databases:
    - id: "2a38e23d662a80a2a7e5fb69195eb13b"
      defaults:
        status:
          value: "初筛"
          en_value: "Pre-Screen"
        category:
          value: "科技"
          en_value: "Tech"

- sources.yaml (scheduler tuning):
  version: 1
  group_qps:
    fast: 0.2
    depth: 0.2
  domain_qps:
    bloomberg.com: 0.1
    ft.com: 0.1
  batches:
    - name: batch1
      sources: ["reuters.com", "techcrunch.com", "theverge.com", "wired.com"]
    - name: batch2
      sources: ["bloomberg.com", "ft.com", "news.google.com", "36kr.com", "ifanr.com"]
