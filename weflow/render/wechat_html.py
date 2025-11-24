from __future__ import annotations

"""
微信 HTML 渲染模块：
- 将 Markdown 文本转换为微信支持的 HTML 子集（内联样式，避免外链 CSS/JS）。
- 提供一个包含基础样式、摘要引用、分割线、免责声明的模板。
"""

import html
from jinja2 import Environment, BaseLoader
from bs4 import BeautifulSoup


BASE_STYLE = """
<style>
  body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, 'PingFang SC', 'Hiragino Sans GB', 'Microsoft YaHei', Arial, sans-serif; color: #1f2328; }
  h2 { font-size: 20px; margin: 18px 0 10px; }
  h3 { font-size: 18px; margin: 16px 0 8px; }
  p { line-height: 1.75; margin: 10px 0; }
  ul { padding-left: 22px; }
  blockquote { margin: 12px 0; padding: 10px 12px; background: #fafafa; border-left: 3px solid #e0e0e0; }
  .divider { height: 1px; background: #e6e6e6; margin: 18px 0; }
  .disclaimer { font-size: 12px; color: #6e7781; margin-top: 16px; }
  img { max-width: 100%; height: auto; }
  .caption { font-size: 12px; color: #6e7781; text-align: center; }
</style>
"""

# 更贴近范文样式的主题（简洁、强调可读性与视觉层级）
SAMPLE_STYLE = """
<style>
  :root { --accent: #07c160; --text: #1f2328; --muted: #6e7781; }
  body { font-family: -apple-system, BlinkMacSystemFont,'PingFang SC','Hiragino Sans GB','Microsoft YaHei',Arial,sans-serif; color: var(--text); }
  h2.title { font-size: 26px; line-height: 1.35; font-weight: 700; margin: 12px 0 8px; }
  blockquote.summary { margin: 12px 0 14px; padding: 12px 14px; background: #f5f7f9; border-left: 4px solid var(--accent); color: #2f363d; }
  .lead { font-size: 17px; line-height: 1.9; color: #24292f; }
  h3 { font-size: 20px; margin: 22px 0 8px; padding-left: 12px; border-left: 3px solid var(--accent); }
  p { line-height: 1.9; margin: 12px 0; }
  ul { padding-left: 22px; margin: 10px 0; }
  .divider { height: 1px; background: #eaecef; margin: 20px 0; }
  .callout { margin: 14px 0; padding: 12px 14px; background: #f6fffb; border: 1px solid #d6f5e5; border-left: 4px solid var(--accent); border-radius: 4px; }
  .callout .label { font-weight: 600; color: var(--accent); margin-right: 6px; }
  .disclaimer { font-size: 12px; color: var(--muted); margin-top: 16px; }
  img { max-width: 100%; height: auto; border-radius: 4px; }
</style>
"""


HTML_TMPL = Environment(loader=BaseLoader(), autoescape=True).from_string(
    """
{{ base_style | safe }}
<article>
  {% if title %}<h2 class="title">{{ title }}</h2>{% endif %}
  {% if summary %}<blockquote class="summary">{{ summary }}</blockquote>{% endif %}
  <div class="divider"></div>
  {{ body_html | safe }}
  {% if disclaimer %}
    <div class="divider"></div>
    <div class="disclaimer">{{ disclaimer }}</div>
  {% endif %}
</article>
"""
)


def _normalize_markdown(md_text: str) -> str:
    """规范 Markdown 以便正确渲染：
    - 确保 `#/##/###` 等标题标记处于行首；
    - 标题行后自动补一空行；
    - 有序列表项如 `1.` 若不在行首则前置换行。
    """
    import re
    t = (md_text or "").replace("\r\n", "\n")
    # 在非行首出现的 # 标题前插入空行
    t = re.sub(r"(?<!\n)(\s*)(#{1,6})\s+", r"\n\n\2 ", t)
    # 标题后补空行
    t = re.sub(r"^(#{1,6} .+?)\n(?!\n)", r"\1\n\n", t, flags=re.M)
    # 有序列表项
    t = re.sub(r"(?<!\n)(\s*)([0-9]{1,2}[\.)])\s+", r"\n\2 ", t)
    return t


def markdown_to_wechat_html(md_text: str) -> str:
    """将 Markdown 转为 HTML（尽量贴合微信可接受的子集）。
    优先使用 markdown-it-py，失败时回退到极简段落转换，保证不中断。
    """
    try:
        # 使用 markdown-it-py 完成通用 Markdown 渲染
        from markdown_it import MarkdownIt  # type: ignore

        md = MarkdownIt(
            "commonmark",
            options_update={"linkify": True},
        )
        html_out = md.render(_normalize_markdown(md_text))
        return html_out
    except Exception:
        # 回退方案：仅把每行文本包裹为 <p>
        escaped = html.escape(md_text)
        return "".join(f"<p>{line}</p>" for line in escaped.splitlines() if line.strip())


def render_wechat_article(title: str, summary: str, body_md: str, disclaimer: str | None, footer_note: str | None = None) -> str:
    """渲染完整的微信文章 HTML：
    - 标题、摘要（引用块）、正文
    - 免责声明（可选）
    - 额外页脚备注（可选）：例如“图源网络，侵删。”
    """
    body_html = markdown_to_wechat_html(body_md)
    # 应用更贴近范文的样式与轻量级格式增强
    body_html = _apply_sample_formatting(body_html)
    html = HTML_TMPL.render(
        base_style=SAMPLE_STYLE,
        title=title,
        summary=summary,
        body_html=body_html,
        disclaimer=disclaimer or "",
    )
    if footer_note:
        # 在文章尾部追加一条备注
        insert = f"<div class=\"divider\"></div><div class=\"disclaimer\">{footer_note}</div>"
        html = html.replace("</article>", insert + "</article>")
    return html


def _apply_sample_formatting(body_html: str) -> str:
    """对渲染后的 HTML 做轻量格式增强：
    - 第一段落标记为 lead
    - 识别【提示】/【注意】语句，转换为 callout 盒子
    - 将由 --- 或 —— 组成的段落替换为分割线
    """
    try:
        soup = BeautifulSoup(body_html, "html.parser")
        # 第一段落 lead
        first_p = soup.find("p")
        if first_p and not first_p.find("img"):
            first_p["class"] = (first_p.get("class") or []) + ["lead"]
        # 分割线与提示框
        for p in soup.find_all("p"):
            text = (p.get_text() or "").strip()
            if text in ("---", "——", "--"):
                div = soup.new_tag("div")
                div["class"] = ["divider"]
                p.replace_with(div)
                continue
            if text.startswith("【提示】") or text.startswith("【注意】"):
                label = "提示" if text.startswith("【提示】") else "注意"
                content = text.replace(f"【{label}】", "", 1).strip()
                box = soup.new_tag("div")
                box["class"] = ["callout"]
                strong = soup.new_tag("span")
                strong["class"] = ["label"]
                strong.string = label
                box.append(strong)
                box.append(soup.new_string(content))
                p.replace_with(box)
        return str(soup)
    except Exception:
        return body_html
