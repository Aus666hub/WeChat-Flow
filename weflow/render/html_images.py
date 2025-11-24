from __future__ import annotations

"""
HTML 图片内链化（阶段E）：
- 扫描 HTML 中的 <img> 标签，下载其 src 指向的图片到本地临时文件，
  使用微信 `uploadimg` 接口上传，得到微信内链 URL，并回写到 HTML。
- 跳过 data: URI、无 http/https 的相对路径（可后续扩展为基于 content_source_url 的相对解析）。
"""

import os
import tempfile
import uuid
from typing import Tuple

import requests
import logging
from PIL import Image
from bs4 import BeautifulSoup


def _session() -> requests.Session:
    s = requests.Session()
    s.trust_env = False  # 默认不走系统代理，避免被企业代理拦截
    s.headers.update({
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36",
    })
    return s


def replace_images_with_wechat_urls(html: str, upload_image_func, *, min_width: int = 1920, min_height: int = 1080) -> Tuple[str, int]:
    """将 HTML 中的图片替换为微信内链 URL。

    参数：
    - html: 原始 HTML 文本
    - upload_image_func: 函数签名 `upload_image_func(file_path: str) -> str`，返回微信图片URL

    返回：
    - (新HTML, 替换数量)
    """
    soup = BeautifulSoup(html, "html.parser")
    imgs = soup.find_all("img")
    if not imgs:
        return html, 0

    sess = _session()
    replaced = 0
    for tag in imgs:
        src = (tag.get("src") or "").strip()
        if not src:
            continue
        if src.startswith("data:"):
            continue
        if not (src.startswith("http://") or src.startswith("https://")):
            # 相对路径暂不处理（可后续扩展）
            continue
        # 下载图片
        try:
            r = sess.get(src, timeout=20)
            r.raise_for_status()
            # 生成临时文件
            _, ext = os.path.splitext(src)
            if not ext or len(ext) > 6:
                ext = ".jpg"
            tmp_dir = tempfile.gettempdir()
            tmp_path = os.path.join(tmp_dir, f"weflow_{uuid.uuid4().hex}{ext}")
            with open(tmp_path, "wb") as f:
                f.write(r.content)
        except Exception:
            continue
        # 上传到微信换取内链URL
        try:
            # 分辨率检查（仅警告，不阻断）
            try:
                with Image.open(tmp_path) as im:
                    w, h = im.size
                    if w < min_width or h < min_height:
                        logging.warning("图片分辨率不足：%sx%s，建议≥%sx%s，src=%s", w, h, min_width, min_height, src)
            except Exception:
                pass
            new_url = upload_image_func(tmp_path)
            tag["src"] = new_url
            replaced += 1
        finally:
            try:
                os.remove(tmp_path)
            except Exception:
                pass

    return str(soup), replaced
