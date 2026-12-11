"""Migros Sanal Market & Tıkla Gel Al kampanya takipçisi.

Migros sitesinin yapısı zaman zaman değişir. Bu modül esnek çalışır:
  1) Sayfadaki gömülü JSON verisini (ng-state / __NEXT_DATA__ / application/json) gezer,
  2) Bulamazsa sayfadaki kampanya bağlantılarını (a etiketleri) tarar.
Takip edilen sayfalar .env içindeki MIGROS_URLS ile değiştirilebilir.
Yeni bir JSON ucu bulunursa MIGROS_URLS listesine eklemek yeterli.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from loguru import logger

import config
from coupon_tracker import OfferInfo, parse_offer_text
from http_client import fetch, looks_blocked

BASE = "https://www.migros.com.tr/"
KEYWORDS = [
    "gel al", "tıkla gel al", "2 al 1 öde", "3 al 2 öde", "1 alana 1 bedava", "sepette",
    "günün fırsatı", "money", "indirim", "kampanya", "bedava", "hediye", "tl'ye", "fırsat",
    "% ", "%",
]
TITLE_KEYS = ("name", "title", "campaignName", "header", "headline", "label")
DESC_KEYS = ("description", "subTitle", "subtitle", "shortDescription", "detail", "badge",
             "badgeText", "campaignText", "promotionText", "condition", "text")
IMG_KEYS = ("image", "imageUrl", "imageURL", "mobileImageUrl", "webImageUrl", "img", "banner",
            "bannerUrl", "thumbnail", "src")
LINK_KEYS = ("url", "link", "href", "redirectUrl", "deeplink", "prettyName", "slug", "targetUrl")


@dataclass
class MigrosHit:
    key: str
    title: str
    detail: str
    url: str
    image: str
    offer: OfferInfo
    deadline: str = ""


BOILERPLATE = ("stok", "iade", "tedarik", "sınırlıdır", "değişiklik yapma hakkı", "tıklayın",
               "faydalanabilirsiniz", "yansıtılacak", "saklı tutar")
AYLAR = ["Ocak", "Şubat", "Mart", "Nisan", "Mayıs", "Haziran", "Temmuz", "Ağustos", "Eylül",
         "Ekim", "Kasım", "Aralık"]


def summarize(desc: str, limit: int = 320) -> str:
    """Uzun kampanya metninden önemli cümleleri seçer (stok/iade gibi standart metni atar)."""
    desc = re.sub(r"<[^>]+>", " ", desc or "")
    desc = re.sub(r"\s+", " ", desc).strip()
    out = []
    for sent in re.split(r"(?<=[.!])\s+", desc):
        low = sent.lower()
        if not sent or any(b in low for b in BOILERPLATE):
            continue
        if len(" ".join(out + [sent])) > limit:
            break
        out.append(sent)
    return " ".join(out)


def fmt_deadline(ms) -> str:
    try:
        from datetime import timezone, timedelta
        d = datetime.fromtimestamp(int(ms) / 1000, tz=timezone(timedelta(hours=3)))
        return f"{d.day} {AYLAR[d.month - 1]} {d.hour:02d}:{d.minute:02d}"
    except Exception:
        return ""


def parse_api(data) -> list[MigrosHit]:
    """Migros'un kampanya listesi API yanıtını (CAMPAIGN_LIST) işler."""
    items = data.get("data") if isinstance(data, dict) else data
    hits: list[MigrosHit] = []
    for it in items or []:
        if not isinstance(it, dict):
            continue
        name = (it.get("name") or "").strip()
        pretty = (it.get("prettyName") or "").strip()
        if not name or not pretty or pretty == "undefined":
            continue
        image = ""
        for iu in it.get("imageUrls") or []:
            urls = (iu or {}).get("urls") or {}
            image = urls.get("CAMPAIGN_LIST") or next(iter(urls.values()), "")
            if image:
                break
        detail = summarize(it.get("description") or "")
        hits.append(MigrosHit(
            key=f"migros:{it.get('id') or pretty}",
            title=name,
            detail=detail,
            url=BASE + pretty.lstrip("/"),
            image=_abs(image),
            offer=parse_offer_text(name + " " + detail),
            deadline=fmt_deadline(it.get("finishDate")) if it.get("finishDate") else "",
        ))
    return hits


JUNK_TITLES = ("migros sanal market", "kampanyalar", "tüm kampanyalar", "tıkla gel al")


def _is_junk(title: str) -> bool:
    """Sayfa başlıkları / menü öğeleri kampanya sayılmasın."""
    t = title.strip().lower()
    return " | " in t or t in JUNK_TITLES or len(t) < 6


def _looks_campaign(text: str) -> bool:
    low = text.lower()
    return any(k in low for k in KEYWORDS)


def _first(d: dict, keys) -> str:
    for k in keys:
        v = d.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, dict):
            for kk in ("url", "src", "value", "text"):
                if isinstance(v.get(kk), str) and v[kk].strip():
                    return v[kk].strip()
        if isinstance(v, list) and v and isinstance(v[0], str):
            return v[0].strip()
    return ""


def _abs(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http"):
        return url
    return urljoin(BASE, url.lstrip("/"))


def _walk_json(data, out: list[MigrosHit], limit: int) -> None:
    stack = [data]
    while stack and len(out) < limit:
        d = stack.pop()
        if isinstance(d, list):
            stack.extend(reversed(d))
            continue
        if not isinstance(d, dict):
            continue
        title = _first(d, TITLE_KEYS)
        if title and len(title) < 300 and not _is_junk(title):
            detail = _first(d, DESC_KEYS)
            blob = f"{title} {detail}"
            keyhint = any("campaign" in k.lower() or "promotion" in k.lower() or "badge" in k.lower()
                          for k in d.keys())
            if _looks_campaign(blob) or keyhint:
                link = _first(d, LINK_KEYS)
                img = _first(d, IMG_KEYS)
                cid = str(d.get("id") or d.get("campaignId") or d.get("sku") or "")
                key_src = cid or (title + link)
                out.append(MigrosHit(
                    key="migros:" + hashlib.sha1(key_src.encode()).hexdigest()[:16],
                    title=re.sub(r"<[^>]+>", "", title),
                    detail=re.sub(r"<[^>]+>", "", detail)[:300],
                    url=_abs(link) if link and not link.startswith("{") else BASE + "kampanyalar",
                    image=_abs(img) if img and re.search(r"\.(jpe?g|png|webp)", img, re.I) else "",
                    offer=parse_offer_text(blob),
                ))
        for v in d.values():
            if isinstance(v, (dict, list)):
                stack.append(v)


def parse_page(page_url: str, html: str, limit: int = 12) -> list[MigrosHit]:
    hits: list[MigrosHit] = []
    # Doğrudan JSON yanıtı
    stripped = html.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            _walk_json(json.loads(stripped), hits, limit)
            return hits
        except Exception:
            pass
    soup = BeautifulSoup(html, "lxml")
    for s in soup.find_all("script"):
        sid = (s.get("id") or "").lower()
        stype = (s.get("type") or "").lower()
        if sid in ("ng-state", "__next_data__", "serverapp-state") or stype == "application/json":
            raw = s.string or s.get_text() or ""
            raw = raw.replace("&q;", '"').replace("&a;", "&").replace("&l;", "<").replace("&g;", ">")
            try:
                _walk_json(json.loads(raw), hits, limit)
            except Exception:
                continue
    if hits:
        return hits[:limit]
    # Yedek: kampanya bağlantıları
    seen = set()
    for a in soup.find_all("a", href=True):
        txt = " ".join(filter(None, [a.get_text(" ", strip=True), a.get("title")]))
        img = a.find("img")
        if img is not None:
            txt += " " + (img.get("alt") or "")
        txt = re.sub(r"\s+", " ", txt).strip()
        if len(txt) < 5 or _is_junk(txt) or not _looks_campaign(txt):
            continue
        url = urljoin(page_url, a["href"])
        if url in seen or "migros.com.tr" not in url:
            continue
        seen.add(url)
        image = ""
        if img is not None:
            image = _abs(img.get("src") or img.get("data-src") or "")
            if image.startswith("data:"):
                image = ""
        hits.append(MigrosHit(
            key="migros:" + hashlib.sha1((url + txt).encode()).hexdigest()[:16],
            title=txt[:200], detail="", url=url, image=image, offer=parse_offer_text(txt),
        ))
        if len(hits) >= limit:
            break
    return hits


class MigrosTracker:
    def __init__(self, handler):
        """handler: async callable(MigrosHit) -> None"""
        self.handler = handler
        self.last_run: datetime | None = None
        self.errors = 0

    async def scan_once(self) -> int:
        found = 0
        # 1) Resmi kampanya listesi API'si (görsel + açıklama + bitiş tarihi)
        resp = await fetch(config.MIGROS_API_URL, headers={"Accept": "application/json",
                                                           "Referer": BASE + "kampanyalar"})
        if resp is not None and resp.ok:
            try:
                hits = parse_api(resp.json())
                logger.info(f"Migros API -> {len(hits)} kampanya")
                for h in hits:
                    try:
                        if await self.handler(h):
                            found += 1
                            await asyncio.sleep(2)  # Telegram hız sınırı
                    except Exception as e:
                        logger.exception(f"Migros işleme hatası: {e}")
                self.last_run = datetime.now()
                return found
            except Exception as e:
                logger.warning(f"Migros API yanıtı çözülemedi: {e}")
        else:
            self.errors += 1
            logger.info(f"Migros API erişilemedi (status={getattr(resp, 'status', None)}), "
                        "sayfa taramasına geçiliyor")
        # 2) Yedek: sayfa taraması
        for url in config.MIGROS_URLS:
            resp = await fetch(url, jitter=True)
            if looks_blocked(resp):
                self.errors += 1
                logger.info(f"Migros: {url} erişilemedi (status={getattr(resp, 'status', None)})")
                continue
            hits = parse_page(resp.url, resp.text)
            logger.info(f"Migros: {url} -> {len(hits)} kampanya adayı")
            for h in hits:
                try:
                    await self.handler(h)
                    found += 1
                except Exception as e:
                    logger.exception(f"Migros işleme hatası: {e}")
        self.last_run = datetime.now()
        return found

    async def run_forever(self) -> None:
        await asyncio.sleep(40)
        while True:
            try:
                await self.scan_once()
            except Exception as e:
                logger.exception(f"Migros tarayıcı hatası: {e}")
            await asyncio.sleep(max(5, config.MIGROS_SCAN_INTERVAL_MINUTES) * 60)
