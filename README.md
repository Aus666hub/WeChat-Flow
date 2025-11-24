WeChat Flow（MVP）

概览
- 这是一个用 Python 实现的流水线：使用 SOP 提示词调用大模型（LLM）生成文章 → 渲染为微信公众号可用的 HTML →（可选）上传封面素材 → 创建微信公众号草稿 → 同步一份到 Notion 数据库，便于统一管理。
- 面向科技/金融/半导体内容场景，提供基础合规处理；仅停止在“草稿箱”（不自动发布）。

核心能力（MVP）
- LLM 生成：通过抽象的提供方接口，使用 SOP 提示词（可按行业/风格参数化）。
- 微信：支持图片上传（正文图片的内链 URL）、封面永久素材、草稿创建。
- Notion：向指定数据库创建页面（包含文章元数据与分块内容）。
- CLI 命令一键跑通：主题 → 生成草稿 → 微信草稿 + Notion 页面。

完成进度（已联调打通）
- DeepSeek 接入（OpenAI 兼容）：`.env` 中设置 `LLM_PROVIDER=deepseek`、`OPENAI_BASE_URL`、`OPENAI_MODEL`、`OPENAI_API_KEY` 即可使用。
- Notion 同步：动态识别中文属性名，优先使用 `文档名称`（标题）、`类别`（select/multi_select）、`状态`（含“草稿”选项则写入）。支持自动分类（AI/金融/科技）。
- 微信草稿：真实草稿创建成功；自动上传≥2K占位封面；`access_token` 缓存与错误提示完善。为避免 45004 摘要超长，本版默认将 `digest` 留空（可在后台补充）。
  - 标题/摘要长度控制：
    - 标题：字符≤64，并保守按字节≤128；若微信仍报 45003，会逐级收紧（96→64→48→32字节）并兜底“自动生成稿件”。
    - 摘要：字符≤120，并保守按字节≤240；若微信报 45004，将逐级收缩（200→160→120）后仍不通过则置空。
  - 正文图片：已支持自动上传并替换为微信内链URL；图片分辨率“建议≥1080P（1920×1080）”，不足仅提示警告，不会阻断。
  - 文末备注：自动追加“图源网络，侵删。”

阶段A（采集与抽取）
- 新增 RSS 连接器与正文抽取工具：支持抓取 36kr、爱范儿、英伟达 Newsroom、台积电 News、财联社等示例源（RSS）。
- 命令：
  - `python -m weflow.cli fetch-and-preview --hours 12 --limit 5`
  - 输出包含抓取总数与前5条的正文抽取预览（标题、前160字、部分图片URL）。
  - 说明：不同源的连通性可能受网络/反爬策略影响；遇到失败会跳过并记录日志。

阶段B（去重聚类与分类）
- 基于 SimHash 的相似度聚类，代表文分类为 AI/金融/半导体/科技；娱乐向内容默认过滤。
- 命令：
  - `python -m weflow.cli fetch-cluster --hours 12 --limit 5 --preview 5 --threshold 8`
  - 输出簇数量与前N个簇的代表文（标题、类别、来源集合、URL）。
  - 提示：当抽取失败或被源限速时，会回退到 RSS 摘要参与聚类，保证预览可用。

阶段C（热度评分与立项）
- 按 velocity / authority / brand_fit / recency / novelty − risk 计算热度分（0-100），筛选 Top50 立项。
- Notion 写入字段：文档名称（title）、类别（select/multi_select）、状态（status=已立项，若存在）、标签（multi_select：紧急/置顶）、热度分/风险分（number）、来源（rich_text），并在正文插入若干来源链接块。
- 命令：
  - 仅预览（不写入）：`python -m weflow.cli rank-and-plan --hours 12 --limit 60 --threshold 8 --topk 50 --dry-run`
  - 写入 Notion：`python -m weflow.cli rank-and-plan --hours 12 --limit 60 --threshold 8 --topk 50`

阶段D（从立项生成并同步）
- 从 Notion “已立项”中按热度/更新时间选 TopK，生成正文（SOP+长度提示），回写到 Notion 页面，并可同步到微信草稿箱。
- 命令：
  - 仅写 Notion：`python -m weflow.cli generate-from-notion --topk 10 --length 1200 --no-social`
  - 同步微信草稿：`python -m weflow.cli generate-from-notion --topk 10 --length 1200 --no-social --wechat --author 你的名字`
- 注意：
  - 微信侧如报 40164 invalid ip，需要在“开发 → 基本配置 → 服务器 IP 白名单”加入错误信息中显示的出口 IP（例如 111.196.120.117），保存并等待生效后重试。
  - 页面状态字段中若存在“已生成待审”，系统会自动更新该状态；正文块分批写入，标题使用人类可读的简中标题。

阶段E（图片内链化）
- 扫描渲染后的 HTML 中 `<img src>`，下载到本地临时文件，调用微信 `uploadimg` 接口获取内链 URL，并替换回 HTML。
- 分辨率为建议值（≥1080P），低于阈值仅打印警告，不阻断草稿创建。
- 文末自动追加“图源网络，侵删。”

项目结构
- `weflow/` 核心包
  - `config.py` 配置与环境变量读取
  - `llm/` LLM 提供方接口与 OpenAI 实现
  - `generator/` 基于 SOP 的生成编排
  - `render/` 微信安全 HTML 渲染与合规辅助
  - `platforms/wechat/` 微信 API 客户端（Token、图片、素材、草稿）
  - `platforms/notion/` Notion API 客户端与 Markdown → Notion Block 转换
  - `sync/` 端到端同步服务（生成→合规→渲染→微信/Notion）
  - `cli.py` 命令行入口

快速开始
1) 配置环境变量（复制 `.env.example` → `.env` 并填写真实值）：
   - 微信：`WECHAT_APPID`、`WECHAT_APPSECRET`
   - Notion：`NOTION_TOKEN`、`NOTION_DATABASE_ID`
   - 大模型：
     - OpenAI：`LLM_PROVIDER=openai`、`OPENAI_API_KEY`、`OPENAI_MODEL=gpt-4o-mini`
     - DeepSeek（OpenAI 兼容）：`LLM_PROVIDER=deepseek`、`OPENAI_API_KEY=你的DeepSeekKey`、`OPENAI_MODEL=deepseek-chat`、`OPENAI_BASE_URL=https://api.deepseek.com/v1`
2) 安装依赖：`pip install -r requirements.txt`
3) 运行示例命令：
   - `python -m weflow.cli generate --topic "RISC-V 在数据中心的机会" --industry semiconductor --wechat --notion`
   - SOP 多行更方便：将你的 SOP 保存为 `sop.txt`，再执行：
     - `python -m weflow.cli generate --topic "苹果自研AI芯片进展" --industry tech --wechat --notion --sop-file sop.txt`

常用命令（验证到位）
- 仅写 Notion（快速）：
  - `python -m weflow.cli generate --topic "连通性测试" --industry tech --notion --fast --quiet --sop "输出一段不超过80字的测试段落即可"`
- 仅写微信草稿（快速，自动封面）：
  - `python -m weflow.cli generate --topic "联通性测试：微信草稿" --industry tech --wechat --fast --quiet --sop "输出不超过120字的正文，无需引用"`
- 标准模式，同步到微信草稿 + Notion（关闭社交改写，指定期望长度）：
  - `python -m weflow.cli generate --topic "台积电先进封装与HBM产能扩张" --industry semiconductor --wechat --notion --sop-file sop.txt --no-social --length 1200 --quiet`

快速测试命令（不经 LLM，专测图片内链化与草稿创建）
- `python -m weflow.cli quick-draft --title "测试标题" --images "https://picsum.photos/1920/1080,https://picsum.photos/1920/1081"`
  - 返回 `media_id` 与 `replaced`（替换图片数量）。

阶段路线（微信+Notion 先行）
1) 采集与抽取（已开始）：RSS 抓取与正文抽取预览
2) 去重聚类与分类：SimHash 去重，聚类与行业打标
3) 热度评分与立项：Top50 写入 Notion“选题中心”（含状态/标签）
4) 生成并同步：从已立项 Top10 生成长文 → Notion 页面 + 微信草稿
5) 正文图片内链化：扫描 <img>，调用微信 uploadimg 替换为内链 URL
6) 调度与幂等：APScheduler 定时跑全链路；任务重试与快照

参数总览（generate）
- `--topic`、`--industry` 基础信息；`--sop`/`--sop-file` 提供 SOP 提示词
- `--wechat`、`--notion` 选择同步目标；`--cover` 指定封面（不传则自动 2048×1152 占位图）
- `--fast` 快速模式；`--no-social` 跳过小红书/微博改写；`--length` 期望字数提示
- `--sources` 参考网址（逗号分隔）；`--quiet` 仅输出 Notion/WeChat 的关键 ID/URL

说明
- 当前仅创建“微信草稿”，请在微信后台人工审核与发布。
- Notion 同步会在目标数据库创建页面，包含：标题、行业、状态（Drafted）与正文分块。若你的 Notion 数据库属性名不同，请在 `weflow/sync/service.py` 与 `weflow/platforms/notion/client.py` 中调整映射。
- SOP 提示词与渲染模板可按需在 `weflow/llm`、`weflow/generator/prompts.py`、`weflow/render/wechat_html.py` 中修改。
 - 额外产出：会同时生成“小红书文案”和“微博文案”，并附带到 Notion 页面中，便于分发。

安全
- 机密信息仅放在环境变量中，请勿将真实凭据提交到仓库。
- 日志不会打印完整 Token。

常见问题
- 微信接口需要认证且开通素材/图片/草稿权限；若返回错误码，请根据日志与微信官方文档核对。
- Notion 数据库需要至少有一个标题属性 `Name`；示例中还使用了 `Industry`（select）与 `Status`（status，含 Drafted）。

排障笔记（真实联调结论）
- `40164 invalid ip not in whitelist`：到公众号后台 → 开发 → 基本配置 → “服务器 IP 白名单”加入当前出口 IP。
- `45004 description size out of limit`：微信对摘要字节数限制严格；当前默认将 `digest` 留空，后续可改为“逐级缩短+失败回退”。
- Notion `400 validation_error`：字段类型不匹配。系统会自动识别 `select`/`multi_select` 并写入；如仍失败，请检查数据库属性类型。
- 代理/网络：HTTP 会话默认禁用系统代理（`trust_env=false`）。如需代理可设置环境变量 `OPENAI_TRUST_ENV/NOTION_TRUST_ENV/WECHAT_TRUST_ENV=true`。

下一步计划（建议优先级）
1) 正文图片自动上传与替换：扫描 HTML/Markdown → `uploadimg` → `<img src>` 替换为微信内链 URL（含 alt/版权）。
2) 摘要策略：按字节逐级收缩+失败回退，尽量自动填充 `digest` 且不触发 45004。
3) 引用/参考文献结构化：将文末参考文献解析为结构化块，Notion 中以块/表格呈现；微信尾注规范化。
4) RAG 检索接入：接入你的资料源，提高事实可靠性；保留来源与时间戳。
5) 合规与术语：扩展敏感词与术语库，增加评分与强审策略。
6) 多账号与队列：多公众号接入、限流与优先级队列、任务幂等与重放。
7) 轻量人审台：Web UI 审核、批注、差异对比与一键修订再发。

模板二次开发指南（WeChat 模板）
- 目录：`weflow/templates`，所有模板均为可复用的 Jinja 片段，含内联样式，符合微信过滤规则。
- 可参数化样式：已支持通过模板变量覆盖品牌主色、字号、行高、边距等。例如：
  - `brand_primary_color`、`h2_font_size`、`h3_font_size`、`p_font_size`、`p_line_height`、`li_font_size`、`image_radius`、`caption_color` 等。
- 在代码侧传参：如果你直接调用 `layout_converter.render_json_to_html(blocks, templates_dir, upload_image_func=..., theme={"brand_primary_color": "#07c160"})`，即可套用主题。
- 注意：CLI 目前未暴露 `--theme` 参数，若需全局主题，可在调用处注入 `theme` 字典或直接调整模板（默认样式已较稳健）。

JSON 块样例库
- 基础文本块：
  - `{ "type": "h2", "content": "一、项目的核心架构" }`
  - `{ "type": "p",  "content": "这是一段正文内容。" }`
  - `{ "type": "blockquote", "content": "这是引用内容（会以段落样式渲染）。" }`
  - `{ "type": "list_item", "content": "一个要点" }`
- 图片块（三种可选字段，按优先级 file > url > prompt）：
  - 本地文件上传：`{ "type": "image", "file": "/path/to/local.jpg", "caption": "图注" }`
  - 远端直链上传：`{ "type": "image", "url": "https://example.com/pic.jpg", "caption": "图注" }`
  - 仅提示词（默认模拟URL）：`{ "type": "image", "prompt": "AI生成一张架构图", "caption": "图1：流程示意" }`
- 说明：当 CLI 以 `--wechat` 运行时，JSON 路径会优先调用微信 `uploadimg`（file/url），拿到内链 URL 后再渲染模板；若无法上传则回退为模拟URL，保证渲染不中断。

Notion 同步（JSON → 块）
- 已支持将 JSON 内容块直接转换为 Notion 块并分批追加（≤100/次，默认每批80）：
  - h2/h3 → `heading_2/heading_3`
  - p/blockquote → `paragraph`
  - list_item → `bulleted_list_item`
  - image/未知类型 → 降级为 `paragraph`（以“图片：{caption}”占位）
- CLI 路径：`generate-from-notion` 在检测到正文为 JSON 时，会使用上述映射；否则退回 Markdown → Notion 块转换。
