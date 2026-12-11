"""Reklamsız link kısaltma (is.gd / Kutt) ve tıklama istatistiği.

Kısaltma başarısız olursa paylaşım asla iptal edilmez; orijinal link kullanılır.
Not: Amazon Gelir Ortaklığı onayı alındığında .env'de SHORTEN_AMAZON=false yap
(Amazon affiliate linklerinin 3. parti kısaltıcıyla gizlenmesine izin vermiyor).
"""
from __future__ import annotations

import re

import httpx
from loguru import logger

import config
from database import db


def _platform_allowed(platform: str) -> bool:
    return {
        "amazon": config.SHORTEN_AMAZON,
        "hepsiburada": config.SHORTEN_HB,
        "migros": config.SHORTEN_MIGROS,
    }.get(platform, config.SHORTEN_OTHER)


async def _isgd(url: str) -> tuple[str, str] | None:
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.get("https://is.gd/create.php",
                        params={"format": "json", "url": url, "logstats": 1})
        data = r.json()
    if "shorturl" in data:
        short = data["shorturl"]
        return short, short.rstrip("/").rsplit("/", 1)[-1]
    logger.warning(f"is.gd hata: {data}")
    return None


async def _kutt(url: str) -> tuple[str, str] | None:
    if not config.KUTT_API_KEY:
        logger.warning("KUTT_API_KEY boş; kısaltma atlandı")
        return None
    async with httpx.AsyncClient(timeout=10) as c:
        r = await c.post(f"{config.KUTT_BASE_URL}/api/v2/links",
                         headers={"X-API-KEY": config.KUTT_API_KEY},
                         json={"target": url})
        data = r.json()
    if r.status_code < 300 and data.get("link"):
        return data["link"], str(data.get("id", ""))
    logger.warning(f"Kutt hata {r.status_code}: {data}")
    return None


async def shorten(url: str, platform: str, item_key: str = "", title: str = "") -> str:
    if not url or url.startswith("{"):
        return url
    if any(h in url for h in ("://app.hb.biz/", "://hb.biz/", "://go.hb.biz/")):
        return url  # Link Gelir kısa linkine dokunma
    if await db.get_setting("shortener_enabled") != "1":
        return url
    if config.SHORTENER_PROVIDER == "none" or not _platform_allowed(platform):
        return url
    try:
        if config.SHORTENER_PROVIDER == "kutt":
            res = await _kutt(url)
        else:
            res = await _isgd(url)
    except Exception as e:
        logger.warning(f"Kısaltma başarısız ({config.SHORTENER_PROVIDER}): {e}")
        res = None
    if not res:
        return url
    short, ext_id = res
    await db.add_short_link(item_key=item_key, platform=platform, title=title, original_url=url,
                            short_url=short, provider=config.SHORTENER_PROVIDER,
                            external_id=ext_id)
    return short


async def _isgd_clicks(code: str) -> int | None:
    async with httpx.AsyncClient(timeout=10, follow_redirects=True) as c:
        r = await c.get("https://is.gd/stats.php", params={"url": code})
    txt = re.sub(r"<[^>]+>", " ", r.text)
    txt = re.sub(r"\s+", " ", txt)
    for pat in (r"(\d[\d,]*)\s*(?:total\s*)?(?:clicks|hits|visits)",
                r"(?:clicks|hits|visits)[^0-9]{0,40}(\d[\d,]*)"):
        m = re.search(pat, txt, re.I)
        if m:
            return int(m.group(1).replace(",", ""))
    return None


async def _kutt_all_clicks() -> dict[str, int]:
    out: dict[str, int] = {}
    if not config.KUTT_API_KEY:
        return out
    async with httpx.AsyncClient(timeout=15) as c:
        r = await c.get(f"{config.KUTT_BASE_URL}/api/v2/links",
                        headers={"X-API-KEY": config.KUTT_API_KEY},
                        params={"limit": 200})
        for item in (r.json() or {}).get("data", []):
            out[str(item.get("id"))] = int(item.get("visit_count") or 0)
    return out


async def refresh_stats(hours: int = 24) -> list[dict]:
    links = await db.recent_short_links(hours)
    kutt_map = None
    for l in links:
        clicks = None
        try:
            if l["provider"] == "kutt":
                if kutt_map is None:
                    kutt_map = await _kutt_all_clicks()
                clicks = kutt_map.get(str(l["external_id"]))
            elif l["provider"] == "isgd":
                clicks = await _isgd_clicks(l["external_id"])
        except Exception as e:
            logger.warning(f"İstatistik alınamadı {l['short_url']}: {e}")
        if clicks is not None:
            l["clicks"] = clicks
            await db.update_clicks(l["id"], clicks)
    links.sort(key=lambda x: x.get("clicks") or 0, reverse=True)
    return links
