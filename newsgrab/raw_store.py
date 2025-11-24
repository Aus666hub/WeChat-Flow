from __future__ import annotations

"""
Raw snapshot storage for Firecrawl responses.

- Append one JSON line for each successful Search/Scrape item
- Controlled by Settings.enable_raw_snapshot; fast-return when disabled
- Path structure: <RAW_SNAPSHOT_DIR>/<YYYY-MM-DD>/run_<run_id>_<kind>.jsonl
"""

from typing import Optional, Dict, Any
import os
import json
import logging
from datetime import datetime, timezone

from .config import load_settings, Settings


logger = logging.getLogger(__name__)

_CACHED: Optional[dict] = None


def _get_conf() -> dict:
    global _CACHED
    if _CACHED is None:
        s = load_settings()
        _CACHED = {
            "enabled": bool(getattr(s, "enable_raw_snapshot", False)),
            "root": str(getattr(s, "raw_snapshot_dir", "newsgrab/raw")),
        }
    return _CACHED


def save_raw_snapshot(
    run_id: str,
    kind: str,  # "search" | "scrape"
    url: str,
    source_domain: Optional[str],
    keyword: Optional[str],
    firecrawl_raw: Dict[str, Any],
    *,
    settings: Optional[Settings] = None,
) -> None:
    """Append one raw snapshot line.

    - No exception will be raised; failures are logged and ignored.
    - fetched_at is generated in UTC with Z suffix.
    """
    try:
        if settings is not None:
            conf = {
                "enabled": bool(getattr(settings, "enable_raw_snapshot", False)),
                "root": str(getattr(settings, "raw_snapshot_dir", "newsgrab/raw")),
            }
        else:
            conf = _get_conf()
        if not conf.get("enabled"):
            return
        root = conf.get("root") or "newsgrab/raw"
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        folder = os.path.join(root, day)
        os.makedirs(folder, exist_ok=True)
        fn = os.path.join(folder, f"run_{run_id}_{kind}.jsonl")
        record = {
            "run_id": run_id,
            "kind": kind,
            "url": url,
            "source_domain": source_domain,
            "keyword": keyword,
            "fetched_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "firecrawl_raw": firecrawl_raw,
        }
        with open(fn, "a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    except Exception as e:
        try:
            logger.warning("raw snapshot failed run_id=%s kind=%s url=%s err=%s", run_id, kind, url, e)
        except Exception:
            pass
