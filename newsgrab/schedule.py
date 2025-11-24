from __future__ import annotations

import os
import json
import logging
from datetime import datetime, timedelta
from typing import Dict, Any, List, Optional

import yaml
from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger

from .pipeline import run_once, replay_urls
from .config import load_settings, Settings


logger = logging.getLogger(__name__)


def _load_sources_yaml(path: Optional[str] = None) -> Dict[str, Any]:
    path = path or os.getenv("NEWSGRAB_SOURCES_YAML") or "sources.yaml"
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            return yaml.safe_load(f) or {}
    return {}


def _latest_report_path() -> Optional[str]:
    try:
        files = [x for x in os.listdir("newsgrab/logs") if x.startswith("run_report_") and x.endswith(".json")]
        if not files:
            return None
        files.sort()
        return os.path.join("newsgrab/logs", files[-1])
    except Exception:
        return None


def _read_retry429_from_report(path: Optional[str]) -> List[str]:
    if not path:
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return list(dict.fromkeys(data.get("retry_429", []) or []))
    except Exception:
        return []


def _domain_from_url(u: str) -> str:
    try:
        from urllib.parse import urlparse
        return (urlparse(u).netloc or "").split(":")[0]
    except Exception:
        return ""


def _select_qps_for_domain(domain: str, base_qps: float, domain_qps: Dict[str, float], factor: float) -> float:
    dq = domain_qps.get(domain, base_qps)
    return max(0.05, float(dq) * float(factor))


def _group_by_domain(urls: List[str]) -> Dict[str, List[str]]:
    buckets: Dict[str, List[str]] = {}
    for u in urls:
        d = _domain_from_url(u)
        if not d:
            d = "unknown"
        buckets.setdefault(d, []).append(u)
    return buckets


def replay_429_for_domain(
    domain: str,
    urls: List[str],
    *,
    base_qps: float,
    domain_qps: Dict[str, float],
    qps_factor: float,
    metadata_only: bool,
    zh_title: bool,
    include_outline: bool,
    settings: Optional[Settings] = None,
) -> None:
    """Synchronously replay a batch of URLs for one domain at reduced QPS.

    - Computes per-domain QPS = max(0.05, domain_qps.get(domain, base_qps) * qps_factor)
    - Calls replay_urls to reuse scrape → clean → Notion pipeline
    - Logs a concise summary and does not raise on failure
    """
    qps = _select_qps_for_domain(domain, base_qps, domain_qps, qps_factor)
    try:
        st = replay_urls(urls=urls, config_path=None, metadata_only=metadata_only, zh_title=zh_title, include_outline=include_outline, settings=settings, qps_override=qps)
        logger.info("replay_429 domain=%s urls=%d created=%d still_429=%d qps=%.3f", domain, len(urls), len(st.created), len(st.retry_429), qps)
    except Exception as e:
        logger.warning("replay_429 failed domain=%s err=%s", domain, e)


def _run_batch(*, scheduler: BlockingScheduler, sources: List[str], keywords: Optional[List[str]], qps: float, metadata_only: bool, zh_title: bool, since_days: int, include_outline: bool, domain_qps: Dict[str, float], settings: Optional[Settings] = None) -> None:
    try:
        stats = run_once(keywords=keywords, sources=sources, limit=50, config_path=None, metadata_only=metadata_only, zh_title=zh_title, since_days=since_days, include_outline=include_outline, settings=settings, qps_override=qps, is_schedule=True)
        # persist a report like CLI does
        try:
            report = stats.model_dump()
        except Exception:
            report = stats.__dict__
        os.makedirs("newsgrab/logs", exist_ok=True)
        ts = datetime.utcnow().strftime("%Y%m%dT%H%M%SZ")
        with open(f"newsgrab/logs/run_report_{ts}.json", "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        retry_urls = list(dict.fromkeys(report.get("retry_429", []) or []))
        if retry_urls:
            s = settings or load_settings()
            buckets = _group_by_domain(retry_urls)
            # config
            mx = int(getattr(s, "retry_429_max_per_domain", 0) or 0)
            delay = int(getattr(s, "retry_429_delay_minutes", 20) or 20)
            factor = float(getattr(s, "retry_429_qps_factor", 0.5) or 0.5)
            for domain, urls in buckets.items():
                if mx > 0:
                    urls = urls[:mx]
                if not urls:
                    continue
                run_date = datetime.utcnow() + timedelta(minutes=delay)
                dqps = _select_qps_for_domain(domain, qps, domain_qps, factor)

                def _job(dom=domain, _urls=urls, _base=qps, _domain_qps=domain_qps, _factor=factor, _settings=settings):
                    replay_429_for_domain(dom, _urls, base_qps=_base, domain_qps=_domain_qps, qps_factor=_factor, metadata_only=metadata_only, zh_title=zh_title, include_outline=include_outline, settings=_settings)

                job_id = f"retry429_{domain}_{ts}"
                scheduler.add_job(_job, trigger=DateTrigger(run_date=run_date), id=job_id, replace_existing=True)
                logger.info("scheduled retry429 domain=%s count=%d at=%s qps=%.3f", domain, len(urls), run_date.isoformat() + "Z", dqps)
    finally:
        pass


def start(default_batch1: Optional[List[str]] = None, default_batch2: Optional[List[str]] = None, settings: Optional[Settings] = None, metadata_only: Optional[bool] = None, since_days: Optional[int] = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
    cfg = _load_sources_yaml()
    group_qps: Dict[str, float] = (cfg.get("group_qps") or {})
    domain_qps: Dict[str, float] = (cfg.get("domain_qps") or {"bloomberg.com": 0.1, "ft.com": 0.1})
    authority_by_domain: Dict[str, float] = (cfg.get("authority_by_domain") or {})

    # Defaults per spec
    b1_sources = default_batch1 or ["reuters.com", "techcrunch.com", "theverge.com", "wired.com"]
    b2_sources = default_batch2 or ["bloomberg.com", "ft.com", "news.google.com", "36kr.com", "ifanr.com"]
    # Allow override via YAML batches
    batches_cfg = cfg.get("batches") or []
    if batches_cfg:
        if len(batches_cfg) >= 1 and batches_cfg[0].get("sources"):
            b1_sources = batches_cfg[0]["sources"]
        if len(batches_cfg) >= 2 and batches_cfg[1].get("sources"):
            b2_sources = batches_cfg[1]["sources"]

    # choose QPS
    b1_qps = float(group_qps.get("fast", 0.2))
    b2_qps = float(group_qps.get("depth", 0.2))

    # runtime flags
    if metadata_only is None:
        # prefer settings; fallback True
        _s = settings or load_settings()
        metadata_only = bool(getattr(_s, "schedule_metadata_only", True))
    zh_title = True
    since_days = 7
    include_outline = True

    scheduler = BlockingScheduler(timezone=os.getenv("TZ") or None)

    if since_days is None:
        since_days = int((settings or load_settings()).schedule_since_days)

    def job_batch1():
        logger.info("running batch1 with sources=%s qps=%.3f", ",".join(b1_sources), b1_qps)
        _run_batch(scheduler=scheduler, sources=b1_sources, keywords=None, qps=b1_qps, metadata_only=metadata_only, zh_title=zh_title, since_days=since_days or 7, include_outline=include_outline, domain_qps=domain_qps, settings=settings)

    def job_batch2():
        logger.info("running batch2 with sources=%s qps=%.3f", ",".join(b2_sources), b2_qps)
        _run_batch(scheduler=scheduler, sources=b2_sources, keywords=None, qps=b2_qps, metadata_only=metadata_only, zh_title=zh_title, since_days=since_days or 7, include_outline=include_outline, domain_qps=domain_qps, settings=settings)

    # cron schedule: default twice per day local time
    # Allow override via env: BATCH1_CRON, BATCH2_CRON (format: "min hour * * *")
    b1_cron = os.getenv("BATCH1_CRON") or "0 9 * * *"
    b2_cron = os.getenv("BATCH2_CRON") or "30 9 * * *"
    scheduler.add_job(job_batch1, CronTrigger.from_crontab(b1_cron), id="newsgrab_batch1", replace_existing=True)
    scheduler.add_job(job_batch2, CronTrigger.from_crontab(b2_cron), id="newsgrab_batch2", replace_existing=True)

    logger.info("scheduler started: batch1=%s batch2=%s", b1_cron, b2_cron)
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("scheduler stopped")
