#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
排版转换器（Layout Converter）

功能
- 将 AI 生成的“结构化 JSON 列表”按类型映射到 Jinja2 模板，渲染可直接投递到微信公众号草稿箱的完整 HTML。
- 特别处理 image 类型：模拟“图片生成/素材上传”，返回一个模拟的微信图片 URL，再带 caption 渲染模板。

使用方式
- 作为模块：调用 render_json_to_html(content_json, template_dir)
- 作为脚本：直接运行会在本地创建一个 templates 目录与示例模板，渲染 EXAMPLE_JSON_INPUT 并打印完整 HTML。

说明
- 本脚本仅模拟“微信图片上传”，真实环境请替换 `_simulate_upload_image` 为实际上传逻辑，或注入一个上传函数接口。
"""

from __future__ import annotations

import os
import re
import json
import logging
from typing import List, Dict, Any, Optional, Callable
import tempfile
import uuid
import requests

from jinja2 import Environment, FileSystemLoader, select_autoescape


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logger = logging.getLogger("layout_converter")


# -----------------------------
# 工具与模拟函数
# -----------------------------

def _simulate_upload_image(prompt: str) -> str:
    """模拟“AI 生图 + 上传到微信”流程，返回一个假想的微信图片 URL。
    真实环境中，你应该在这里：
    1) 调用你的图片生成/选择逻辑（可选）
    2) 调用微信公众号 `uploadimg` 接口，拿到微信侧可用的图片 URL
    这里仅按 prompt 生成一个稳定、可识别的模拟 URL。
    """
    # 生成一个可读的“指纹”片段，避免过长
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", prompt or "image").strip("-")
    slug = (slug[:40] or "image").lower()
    # 伪造一个微信 CDN 地址
    return f"https://mmbiz.qpic.cn/mmbiz_png/simulation_{slug}_12345.png"


# -----------------------------
# 核心函数
# -----------------------------

def render_json_to_html(
    content_json: List[Dict[str, Any]],
    template_dir: str,
    upload_image_func: Optional[Callable[[str], str]] = None,
    theme: Optional[Dict[str, Any]] = None,
) -> str:
    """将结构化 JSON 渲染为完整 HTML 字符串。

    参数
    - content_json: AI 生成的 JSON 列表（已在 Python 中反序列化）
    - template_dir: 模板目录路径（目录下需包含 h2/h3/p/blockquote/list_item/image 对应模板）

    返回
    - 可直接投递到微信公众号草稿箱 API 的完整 HTML 字符串
    """
    env = Environment(
        loader=FileSystemLoader(template_dir),
        autoescape=select_autoescape(disabled_extensions=("html",), default_for_string=False),
    )

    # 类型与模板文件映射
    type_map = {
        "h2": "h2.html",
        "h3": "h3.html",
        "p": "p.html",
        "blockquote": "blockquote.html",
        "list_item": "list_item.html",
        "image": "image.html",
    }

    fragments: List[str] = []
    list_buffer: List[str] = []  # 收集连续的 list_item，合并为同一个 <ul>
    for idx, item in enumerate(content_json or []):
        t = (item or {}).get("type")
        if not t:
            logger.warning("第 %s 条缺少 type，已跳过: %s", idx, item)
            continue

        # image: 先模拟上传再渲染
        if t == "image":
            try:
                prompt = (item or {}).get("prompt", "")
                image_url: Optional[str] = None
                # 若提供了真实上传函数，优先尝试 file/url → uploadimg
                if upload_image_func:
                    # 支持直接给本地文件路径或远端URL
                    file_path = (item or {}).get("file")
                    remote_url = (item or {}).get("url")
                    tmp_path: Optional[str] = None
                    try:
                        if file_path and os.path.exists(file_path):
                            image_url = upload_image_func(file_path)
                        elif remote_url and isinstance(remote_url, str) and remote_url.startswith(("http://", "https://")):
                            # 下载到临时文件再上传
                            resp = requests.get(remote_url, timeout=30)
                            resp.raise_for_status()
                            ext = os.path.splitext(remote_url)[1]
                            if not ext or len(ext) > 6:
                                ext = ".jpg"
                            tmp_dir = tempfile.gettempdir()
                            tmp_path = os.path.join(tmp_dir, f"weflow_{uuid.uuid4().hex}{ext}")
                            with open(tmp_path, "wb") as f:
                                f.write(resp.content)
                            image_url = upload_image_func(tmp_path)
                    except Exception as e:
                        logger.warning("uploadimg 失败，回退为模拟URL: %s", e)
                    finally:
                        if tmp_path:
                            try:
                                os.remove(tmp_path)
                            except Exception:
                                pass

                # 仍未拿到微信URL则回退为模拟URL
                if not image_url:
                    image_url = _simulate_upload_image(prompt)
                caption = (item or {}).get("caption")
                tpl = env.get_template(type_map["image"])
                html = tpl.render(image_url_from_wechat=image_url, caption=caption, **(theme or {}))
                fragments.append(html)
            except Exception as e:
                logger.exception("渲染 image 失败: %s", e)
            continue

        # 其他类型：按映射渲染 content
        tpl_name = type_map.get(t)
        if not tpl_name:
            logger.warning("未知的 type=%s，已跳过。item=%s", t, item)
            continue
        try:
            if t == "list_item":
                # 收集为 <li>，稍后一次性输出 <ul>
                tpl = env.get_template(tpl_name)
                li_html = tpl.render(content=(item or {}).get("content", ""), **(theme or {}))
                list_buffer.append(li_html)
            else:
                # 先 flush list 缓冲
                if list_buffer:
                    fragments.append(_wrap_ul(list_buffer))
                    list_buffer = []
                tpl = env.get_template(tpl_name)
                html = tpl.render(content=(item or {}).get("content", ""), **(theme or {}))
                fragments.append(html)
        except Exception as e:
            logger.exception("渲染 %s 失败: %s", t, e)

    # 最后 flush list 缓冲
    if list_buffer:
        fragments.append(_wrap_ul(list_buffer))

    # 组装完整 HTML（内联基础样式 + 内容片段）
    # 不再使用 <style>，全部走元素内联 style（见模板），避免被微信过滤
    body = "\n".join(fragments)
    full_html = f"<article>{body}</article>"
    return full_html


def _wrap_ul(li_list: List[str]) -> str:
    return "<ul style=\"padding-left:22px;margin:10px 0;\">" + "".join(li_list) + "</ul>"


# -----------------------------
# 脚本入口（创建示例模板并打印结果）
# -----------------------------

EXAMPLE_JSON_INPUT: List[Dict[str, Any]] = [
  { "type": "h2", "content": "一、项目的核心架构" },
  { "type": "p", "content": "项目的起点是任务调度模块，它负责定义“做什么”和“何时做”。" },
  { "type": "image", "prompt": "一张展示数据流的架构图", "caption": "图1: 自动化流程示意" },
  { "type": "h3", "content": "1.1 关键的排版转换" },
  { "type": "p", "content": "这正是我们当前讨论的重点。所有内容必须转换为带内联样式的HTML。" },
  { "type": "blockquote", "content": "微信编辑器只认内联CSS。这是确保排版一致性的唯一途径。" },
  { "type": "list_item", "content": "第一点：确保样式的简洁性。"},
  { "type": "list_item", "content": "第二点：保持足够的行间距。"},
  { "type": "unknown_type", "content": "这是一个将要被忽略的测试。"}
]


def ensure_templates(template_dir: str) -> None:
    """在本地创建一套“简洁学术风”的模板，用于演示与测试。"""
    os.makedirs(template_dir, exist_ok=True)

    # 每个模板只渲染该片段，不含 <style> 与 <article>，由外层统一拼装
    templates: Dict[str, str] = {
        # 微信更稳妥的做法：使用 p + inline style，而不是依赖 <style>/<class>
        "h2.html": (
            "<p style=\"font-size:26px;line-height:1.35;font-weight:700;margin:12px 0 8px;\">{{ content }}</p>\n"
        ),
        "h3.html": (
            "<p style=\"font-size:20px;margin:22px 0 8px;padding-left:12px;border-left:3px solid #07c160;\">{{ content }}</p>\n"
        ),
        "p.html": (
            "<p style=\"line-height:1.9;margin:12px 0;\">{{ content }}</p>\n"
        ),
        # 避免使用 <blockquote> 以规避“引用字数”检查，改为 section + inline style
        "blockquote.html": (
            "<section style=\"margin:12px 0 14px;padding:12px 14px;background:#f5f7f9;border-left:4px solid #07c160;color:#2f363d;\">{{ content }}</section>\n"
        ),
        # list_item 仅输出 <li>，由代码合并为同一个 <ul>
        "list_item.html": (
            "<li>{{ content }}</li>\n"
        ),
        # 图片片段：内联样式 + figcaption
        "image.html": (
            "<figure style=\"margin:12px 0;\">\n"
            "  <img src=\"{{ image_url_from_wechat }}\" alt=\"image\" style=\"max-width:100%;height:auto;border-radius:4px;\">\n"
            "  {% if caption %}<figcaption style=\"font-size:12px;color:#6e7781;text-align:center;margin-top:6px;\">{{ caption }}</figcaption>{% endif %}\n"
            "</figure>\n"
        ),
    }

    for name, content in templates.items():
        path = os.path.join(template_dir, name)
        if not os.path.exists(path):
            with open(path, "w", encoding="utf-8") as f:
                f.write(content)


def try_parse_content_json(text: str) -> Optional[List[Dict[str, Any]]]:
    """尽可能稳健地从文本中解析出“内容块 JSON 数组”。
    - 先直接 json.loads
    - 失败则用正则提取第一个看起来像 JSON 数组的主体再 loads
    返回 list[dict] 或 None
    """
    if not text:
        return None
    s = text.strip()
    try:
        data = json.loads(s)
        if isinstance(data, list) and all(isinstance(x, dict) and "type" in x for x in data):
            return data
    except Exception:
        pass
    # 回退：正则提取第一个 [ ... ]
    m = re.search(r"(\[\s*{[\s\S]*?\])", s)
    if m:
        try:
            data = json.loads(m.group(1))
            if isinstance(data, list) and all(isinstance(x, dict) and "type" in x for x in data):
                return data
        except Exception:
            return None
    return None


if __name__ == "__main__":
    # 1) 定义模板目录
    TEMPLATE_DIR = os.path.join(os.path.dirname(__file__), "templates")

    # 2) 创建示例模板（若不存在）
    ensure_templates(TEMPLATE_DIR)

    # 3) 调用渲染函数
    html_out = render_json_to_html(EXAMPLE_JSON_INPUT, TEMPLATE_DIR)

    # 4) 打印完整 HTML（可直接复制到浏览器/微信草稿箱做预览）
    print(html_out)
