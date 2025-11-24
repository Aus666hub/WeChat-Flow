from __future__ import annotations

"""
微信公众号客户端：
- 负责获取并缓存 access_token。
- 提供图片上传（正文内链 URL）、永久素材上传（封面）、草稿创建等能力。
"""

import os
import time
from dataclasses import dataclass
from typing import Dict, Optional

import requests

from weflow.config import WeChatSettings
import json as pyjson


@dataclass
class TokenCache:
    access_token: Optional[str] = None
    expires_at: float = 0.0


class WeChatClient:
    def __init__(self, cfg: WeChatSettings) -> None:
        self.cfg = cfg
        self._token = TokenCache()
        # 使用独立会话，默认不走系统代理
        self.session = requests.Session()
        trust_env = os.getenv("WECHAT_TRUST_ENV", "false").lower() not in ("false", "0", "no", "off")
        self.session.trust_env = trust_env

    def _ensure_token(self) -> str:
        """确保本地有可用的 access_token；若失效则向微信服务器申请新的。"""
        now = time.time()
        if self._token.access_token and now < self._token.expires_at - 60:
            return self._token.access_token

        url = f"{self.cfg.api_base}/cgi-bin/token"
        params = {
            "grant_type": "client_credential",
            "appid": self.cfg.appid,
            "secret": self.cfg.appsecret,
        }
        resp = self.session.get(url, params=params, timeout=30)
        payload = resp.json()
        if "access_token" not in payload:
            raise RuntimeError(f"WeChat token error: {payload}")
        self._token.access_token = payload["access_token"]
        self._token.expires_at = time.time() + int(payload.get("expires_in", 7000))
        return self._token.access_token or ""

    def _auth_url(self, path: str) -> str:
        """拼接带 access_token 的请求地址。"""
        token = self._ensure_token()
        if path.startswith("/"):
            path = path[1:]
        return f"{self.cfg.api_base}/{path}?access_token={token}"

    def upload_image_for_content(self, file_path: str) -> str:
        """上传图片以获取可用于正文的微信内链 URL（非永久素材）。"""
        url = self._auth_url("cgi-bin/media/uploadimg")
        with open(file_path, "rb") as f:
            files = {"media": (os.path.basename(file_path), f, "application/octet-stream")}
            resp = self.session.post(url, files=files, timeout=60)
        payload = resp.json()
        if "url" not in payload:
            raise RuntimeError(f"uploadimg failed: {payload}")
        return payload["url"]

    def add_permanent_material_image(self, file_path: str) -> str:
        """上传永久素材（例如封面图），返回 media_id，可用于草稿/图文封面。"""
        url = self._auth_url("cgi-bin/material/add_material") + "&type=image"
        with open(file_path, "rb") as f:
            files = {"media": (os.path.basename(file_path), f, "application/octet-stream")}
            resp = self.session.post(url, files=files, timeout=60)
        payload = resp.json()
        if "media_id" not in payload:
            raise RuntimeError(f"add_material failed: {payload}")
        return payload["media_id"]

    def create_draft(self, *, title: str, author: str, digest: str, content_html: str, thumb_media_id: Optional[str] = None,
                     content_source_url: Optional[str] = None, need_open_comment: int = 0, only_fans_can_comment: int = 0) -> Dict:
        """创建草稿：将渲染好的 HTML 与可选封面素材提交到微信草稿箱。"""
        url = self._auth_url("cgi-bin/draft/add")
        article = {
            "title": title,
            "digest": digest,
            "content": content_html,
            "content_source_url": content_source_url or "",
            "thumb_media_id": thumb_media_id or "",
            "need_open_comment": need_open_comment,
            "only_fans_can_comment": only_fans_can_comment,
        }
        # author 字段在微信侧不是必填；若为空则不传，避免触发 45110
        if author:
            article["author"] = author
        payload = {"articles": [article]}
        # 使用 ensure_ascii=False，避免中文被编码成 \uXXXX 而在微信侧显示为转义字符
        data = pyjson.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        resp = self.session.post(url, data=data, headers=headers, timeout=60)
        data = resp.json()
        if "media_id" not in data:
            raise RuntimeError(f"draft/add failed: {data}")
        return data

    def list_drafts(self, offset: int = 0, count: int = 20, no_content: int = 1) -> Dict:
        """批量获取草稿列表（仅返回标题等元信息，避免拉取全文）。"""
        url = self._auth_url("cgi-bin/draft/batchget")
        payload = {"offset": offset, "count": count, "no_content": no_content}
        resp = self.session.post(url, json=payload, timeout=60)
        resp.raise_for_status()
        return resp.json()

    def get_draft(self, media_id: str) -> Dict:
        """获取单篇草稿详情。"""
        url = self._auth_url("cgi-bin/draft/get")
        resp = self.session.post(url, json={"media_id": media_id}, timeout=60)
        resp.raise_for_status()
        return resp.json()
