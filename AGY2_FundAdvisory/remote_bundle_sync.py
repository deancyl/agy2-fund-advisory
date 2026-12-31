# -*- coding: utf-8 -*-
"""
AGY2 国内免代理多源公共数据包同步模块 (remote_bundle_sync.py)
=================================================================
核心设计原则（面向中国大陆无代理用户，零隐私外泄、零死等超时）：
  1. 严格白名单防火墙：仅允许解压 13 个纯公开市场与宏观/估值副表文件，严禁触碰任何用户账本/备份/审计日志；
  2. SHA256 完整性校验 + .tmp 原子替换，绝不损坏本地已有数据；
  3. 三级国内优先免代理回退链：
     - 优先级 1：国内加速镜像 / 用户自定义 AGY2_BUNDLE_URL（5s 短超时）；
     - 优先级 2：GitHub Public Release `data-latest` 直连（5s 短超时）；
     - 优先级 3：自动无缝回退至本机直连国内东方财富 FundMNFInfo 增量日更，确保无代理 100% 必通。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import tarfile
import tempfile
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import runtime_paths

logger = logging.getLogger("agy2.remote_bundle_sync")

PUBLIC_BUNDLE_WHITELIST: Tuple[str, ...] = (
    "processed/market_elite_nav_matrix.parquet",
    "processed/market_elite_meta.parquet",
    "processed/market_elite_sync_status.json",
    "processed/aligned_matrix_total_return.parquet",
    "processed/fund_fundamental_snapshot.json",
    "processed/public_paper_trading_nav.json",
    "macro/macro_credit_fx_snapshot.json",
    "macro/bond_zh_us_rate.parquet",
    "macro/interbank_rates.parquet",
    "mart/index_valuations.parquet",
    "master/fund_trading_rules.parquet",
    "master/fund_catalog.parquet",
    "cache/cn_trade_dates.json",
)

DEFAULT_GITHUB_RELEASE_BASE = (
    "https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest"
)
DEFAULT_BUNDLE_RELEASE_MIRRORS: Tuple[str, ...] = (
    "https://gh-proxy.com/https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest",
    "https://ghfast.top/https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest",
    "https://gh-proxy.org/https://github.com/deancyl/agy2-fund-advisory/releases/download/data-latest",
    DEFAULT_GITHUB_RELEASE_BASE,
)
DEFAULT_NEWS_RELEASE_MIRRORS: Tuple[Tuple[str, str], ...] = (
    (
        "gh-proxy",
        "https://gh-proxy.com/https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
    (
        "ghfast",
        "https://ghfast.top/https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
    (
        "gh-proxy-org",
        "https://gh-proxy.org/https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
    (
        "github-direct",
        "https://github.com/deancyl/agy2-fund-advisory/releases/download/news-latest/global_news_latest.json",
    ),
)
DEFAULT_BUNDLE_FILENAME = "agy2-market-bundle-latest.tar.gz"
DEFAULT_MANIFEST_FILENAME = "manifest.json"


def compute_file_sha256(file_path: Path) -> str:
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_sha256(file_path: Path, expected_hex: str) -> bool:
    clean_exp = str(expected_hex or "").strip().lower()
    if not clean_exp:
        return False
    return compute_file_sha256(file_path).lower() == clean_exp


def _default_http_fetch(url: str, timeout: float) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "AGY2-FundAdvisory/2.9.8 (+https://github.com/deancyl/agy2-fund-advisory)",
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=max(1.0, float(timeout))) as resp:
        return resp.read()


def _normalize_tar_relpath(raw_name: str) -> str:
    clean = str(raw_name or "").replace("\\", "/").strip()
    while clean.startswith("./"):
        clean = clean[2:]
    return clean.lstrip("/")


def extract_public_bundle_atomic(
    tar_path: Path,
    data_dir: Path,
    expected_sha256: Optional[str] = None,
    require_sha256: bool = False,
) -> Dict[str, Any]:
    """
    严格白名单 + SHA256 + 原子落盘解压公共数据包：
    发现任何非白名单成员、路径穿越、软硬链接或哈希不匹配立即抛 ValueError 拒绝落盘。
    """
    clean_sha = str(expected_sha256 or "").strip()
    if require_sha256 and not clean_sha:
        raise ValueError(f"Missing required SHA256 digest for bundle {tar_path.name}")
    if clean_sha and not verify_sha256(tar_path, clean_sha):
        raise ValueError(f"SHA256 mismatch for bundle {tar_path.name}")

    allowed = set(PUBLIC_BUNDLE_WHITELIST)
    data_root = Path(data_dir).resolve()
    data_root.mkdir(parents=True, exist_ok=True)

    staged: List[Tuple[Path, Path, str]] = []
    try:
        with tarfile.open(tar_path, "r:gz") as tf:
            members = tf.getmembers()
            if not members:
                raise ValueError("Empty bundle archive")
            for m in members:
                if m.isdir():
                    continue
                if m.issym() or m.islnk() or not m.isfile():
                    raise ValueError(f"Forbidden non-regular tar member: {m.name}")
                raw = str(m.name or "")
                if raw.startswith("/") or raw.startswith("\\") or ".." in Path(raw).parts:
                    raise ValueError(f"Path traversal blocked: {m.name}")
                rel = _normalize_tar_relpath(raw)
                if rel not in allowed:
                    raise ValueError(f"Unauthorized non-whitelist file in bundle: {rel}")

                dst = (data_root / rel).resolve()
                if data_root not in dst.parents:
                    raise ValueError(f"Resolved target escapes data_dir: {dst}")
                dst.parent.mkdir(parents=True, exist_ok=True)
                tmp_dst = dst.with_suffix(dst.suffix + ".tmp")

                src_f = tf.extractfile(m)
                if src_f is None:
                    raise ValueError(f"Failed to read archive member: {rel}")
                with open(tmp_dst, "wb") as out_f:
                    out_f.write(src_f.read())
                staged.append((tmp_dst, dst, rel))

        updated_files: List[str] = []
        for tmp_dst, dst, rel in staged:
            os.replace(tmp_dst, dst)
            updated_files.append(rel)

        return {"files_updated": sorted(updated_files), "count": len(updated_files)}
    except Exception:
        for tmp_dst, _, _ in staged:
            try:
                if tmp_dst.exists():
                    tmp_dst.unlink()
            except Exception:
                pass
        raise


def _read_local_latest_date(data_dir: Path) -> str:
    st_path = data_dir / "processed" / "market_elite_sync_status.json"
    if not st_path.exists():
        return ""
    try:
        obj = json.loads(st_path.read_text(encoding="utf-8"))
        return str(obj.get("latest_date") or "")[:10]
    except Exception:
        return ""


def _candidate_base_urls() -> List[str]:
    urls: List[str] = []
    for env_key in ("AGY2_BUNDLE_URL", "AGY2_MIRROR_BUNDLE_URL"):
        v = os.environ.get(env_key, "").strip().rstrip("/")
        if v and v not in urls:
            urls.append(v)
    for mirror_url in DEFAULT_BUNDLE_RELEASE_MIRRORS:
        clean_url = mirror_url.rstrip("/")
        if clean_url and clean_url not in urls:
            urls.append(clean_url)
    return urls


def get_bundle_release_bases() -> List[str]:
    """返回国内免代理镜像优先 + GitHub Release 兜底的公共数据包基址列表。"""
    return _candidate_base_urls()


PUBLIC_FUND_NAV_PUBLISH_HOUR_CST = 21


def _resolve_latest_completed_trade_date(now: Optional[datetime] = None) -> str:
    """返回截至当前 CST 时刻已完成公募官方收盘净值发布的最近交易日。

    公募基金官方收盘净值通常于交易日晚间 20:00-22:00 才完整公布；
    以 21:00 CST 作为切日点（与 daily-market-data.yml 22:15 主触发窗对齐），
    避免 15:00-21:00 指数已收盘但公募净值未发布导致的误判。
    """
    try:
        from trading_calendar import CalendarParser
        cp = CalendarParser()
        if now is None and hasattr(cp, "get_latest_completed_trade_date"):
            d = cp.get_latest_completed_trade_date()
            if d:
                return str(d)[:10]
        from datetime import timedelta as _td, timezone as _tz
        cst = _tz(_td(hours=8))
        if now is None:
            ref_now = datetime.now(cst)
        elif now.tzinfo is None:
            ref_now = now.replace(tzinfo=cst)
        else:
            ref_now = now.astimezone(cst)
        today_s = ref_now.strftime("%Y-%m-%d")
        tds = cp.get_trade_days("2024-01-01", today_s)
        if tds:
            iso_days = [f"{x[:4]}-{x[4:6]}-{x[6:8]}" for x in tds]
            if iso_days[-1] == today_s and (ref_now.hour < PUBLIC_FUND_NAV_PUBLISH_HOUR_CST):
                return iso_days[-2] if len(iso_days) >= 2 else iso_days[-1]
            return iso_days[-1]
    except Exception:
        pass
    return ""


def sync_public_bundle_with_fallback(
    data_dir: Optional[Path] = None,
    timeout_sec: float = 5.0,
    cooldown_minutes: int = 30,
    fetcher: Optional[Callable[[str, float], bytes]] = None,
    local_fallback_fn: Optional[Callable[[], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """
    三级免代理同步公共市场数据包：
      1. 国内加速镜像 / AGY2_BUNDLE_URL（<=5s 短超时）；
      2. GitHub Release `data-latest`（<=5s 短超时）；
      3. 若远端不可达或已落后本地交易日历 >=1 交易日（Actions 漂移/停更），自动标记 remote_stale=True
         并无缝回退至本机直连国内东方财富增量日更。
    """
    target_dir = Path(data_dir).resolve() if data_dir is not None else runtime_paths.get_data_dir()
    http_get = fetcher or _default_http_fetch
    eff_timeout = max(1.0, min(5.0, float(timeout_sec)))
    local_latest = _read_local_latest_date(target_dir)
    expected_trade_date = _resolve_latest_completed_trade_date()
    remote_stale_detected = False
    errors: List[str] = []

    for base_url in _candidate_base_urls():
        manifest_url = f"{base_url}/{DEFAULT_MANIFEST_FILENAME}"
        try:
            raw_manifest = http_get(manifest_url, eff_timeout)
            manifest = json.loads(raw_manifest.decode("utf-8"))
            remote_date = str(manifest.get("latest_trade_date") or "")[:10]
            remote_is_stale = bool(remote_date and expected_trade_date and remote_date < expected_trade_date)
            if remote_is_stale:
                remote_stale_detected = True

            if local_latest and remote_date and local_latest >= remote_date:
                # 若本地已追平最近已完成交易日（或无日历基准），直接返回 up_to_date；
                # 若云端与本地同时落后于最近已完成交易日，标记 remote_stale=True 并交由本机直连东财补齐！
                if (not expected_trade_date) or (local_latest >= expected_trade_date):
                    return {
                        "status": "up_to_date",
                        "sync_channel": "remote_bundle_manifest",
                        "source": base_url,
                        "latest_date": local_latest,
                        "remote_date": remote_date,
                        "expected_trade_date": expected_trade_date,
                        "remote_stale": remote_is_stale,
                        "updated_dates": 0,
                        "message": f"本地公共湖仓已是最新交易日（{local_latest}）",
                    }
                errors.append(f"{base_url}: remote_stale({remote_date} < {expected_trade_date})")
                logger.info("云端数据包落后最新已完成交易日 (%s < %s)，切换本地直连东财补齐", remote_date, expected_trade_date)
                break

            bundle_name = str(manifest.get("bundle_file") or DEFAULT_BUNDLE_FILENAME)
            bundle_url = f"{base_url}/{bundle_name}"
            expected_sha = str(manifest.get("sha256") or "").strip()
            if not expected_sha:
                raise ValueError("Manifest missing required sha256 digest")
            bundle_bytes = http_get(bundle_url, max(eff_timeout, 20.0))

            with tempfile.TemporaryDirectory(prefix="agy2_bundle_") as td:
                tmp_tar = Path(td) / bundle_name
                tmp_tar.write_bytes(bundle_bytes)
                ext = extract_public_bundle_atomic(
                    tar_path=tmp_tar,
                    data_dir=target_dir,
                    expected_sha256=expected_sha,
                    require_sha256=True,
                )

            try:
                import market_lakehouse
                with market_lakehouse._LAKEHOUSE_MEM_LOCK:
                    market_lakehouse._LAKEHOUSE_MEM_CACHE["mtime"] = 0.0
            except Exception:
                pass

            return {
                "status": "updated",
                "sync_channel": "remote_bundle",
                "source": base_url,
                "latest_date": remote_date or _read_local_latest_date(target_dir),
                "remote_date": remote_date,
                "expected_trade_date": expected_trade_date,
                "remote_stale": remote_is_stale,
                "updated_dates": 1,
                "requests_used": 2,
                "files_updated": ext["files_updated"],
                "message": f"已通过 GitHub 公共数据包同步至 {remote_date or '最新截面'}",
            }
        except Exception as exc:
            errors.append(f"{base_url}: {type(exc).__name__}({exc})")
            logger.info("公共数据包源不可达，自动切换下一源: %s (%s)", base_url, exc)

    # Priority 3：国内直连东财增量日更兜底（中国大陆无代理 100% 必通）
    if local_fallback_fn is not None:
        fb_res = dict(local_fallback_fn() or {})
    else:
        from market_lakehouse import incremental_daily_sync
        fb_res = dict(incremental_daily_sync(cooldown_minutes=max(0, min(1440, int(cooldown_minutes)))) or {})

    appended = int(fb_res.get("updated_dates", fb_res.get("appended_days", 0)) or 0)
    fb_res["updated_dates"] = appended
    if "requests_used" not in fb_res and "requests_sent" in fb_res:
        fb_res["requests_used"] = int(fb_res.get("requests_sent") or 0)
    if not fb_res.get("latest_date"):
        lk = fb_res.get("lakehouse") if isinstance(fb_res.get("lakehouse"), dict) else {}
        fb_res["latest_date"] = str(lk.get("latest_date") or _read_local_latest_date(target_dir))
    if fb_res.get("status") == "ok":
        fb_res["status"] = "updated" if appended > 0 else "up_to_date"
    fb_res["sync_channel"] = "direct_eastmoney_fallback"
    fb_res["remote_stale"] = bool(remote_stale_detected)
    fb_res["expected_trade_date"] = expected_trade_date
    fb_res["remote_errors"] = errors
    return fb_res
