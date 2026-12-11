"""Amazon Depo (ikinci el / iade) fırsat tarayıcı.

Amazon Depo satıcısının en yeni ürünlerini listeler; her ürün için
  - Depo (ikinci el) fiyatı ve durumu (Yeni Gibi / Çok İyi / İyi / Kabul Edilebilir + yorum)
  - Sıfır (yeni) fiyatı
alınır, indirim oranı yeterliyse paylaşılır.
Amazon isteği engellerse (503/captcha) o tur sessizce atlanır.
"""
from __future__ import annotations

import asyncio
import random
import re
from dataclasses import dataclass
from datetime import datetime

from bs4 import BeautifulSoup
from loguru import logger

import config
from http_client import fetch, looks_blocked
from url_processor import find_prices, parse_tr_price, upgrade_image_url

BASE = "https://www.amazon.com.tr"

# Amazon'un durum tanımlarının kısa açıklaması
CONDITION_NOTES = {
    "yeni gibi": "Kusursuz çalışır, ambalajı hasarlı olabilir",
    "çok iyi": "Az kullanılmış, çalışır durumda; küçük kozmetik izler olabilir",
    "iyi": "Orta düzeyde kullanılmış, tamamen çalışır; küçük çizikler olabilir",
    "kabul edilebilir": "Belirgin kullanım izleri olabilir, çalışır durumda",
}


@dataclass
class DepoItem:
    asin: str
    title: str
    image: str
    used_price: float | None = None
    new_price: float | None = None
    condition: str = ""
    comment: str = ""

    @property
    def discount(self) -> int | None:
        if self.used_price and self.new_price and self.new_price > self.used_price:
            return round((self.new_price - self.used_price) / self.new_price * 100)
        return None

    @property
    def condition_note(self) -> str:
        low = self.condition.lower()
        for k, v in CONDITION_NOTES.items():
            if k in low:
                return v
        return ""


def _txt(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)) if el else ""


def parse_search(html: str) -> list[DepoItem]:
    soup = BeautifulSoup(html, "lxml")
    items = []
    for el in soup.select('[data-component-type="s-search-result"]'):
        asin = (el.get("data-asin") or "").strip()
        if not asin:
            continue
        title = _txt(el.select_one("h2"))
        img = el.select_one("img.s-image")
        items.append(DepoItem(asin=asin, title=title,
                              image=upgrade_image_url(img.get("src", "")) if img else ""))
    return items


def parse_depo_offer(html: str, item: DepoItem) -> None:
    """Depo satıcısına filtrelenmiş ürün sayfasından ikinci el fiyat ve durum."""
    soup = BeautifulSoup(html, "lxml")
    item.title = _txt(soup.select_one("#productTitle")) or item.title
    img = soup.select_one("#landingImage")
    if img is not None:
        item.image = upgrade_image_url(img.get("data-old-hires") or img.get("src") or item.image)
    for sel in ("#usedBuySection", "#usedAccordionRow", "#usedOnlyBuybox"):
        prices = find_prices(_txt(soup.select_one(sel)))
        if prices:
            item.used_price = prices[0]
            break
    for pop in soup.select('[id^="a-popover-usedItemConditionPopoverPreload"]'):
        t = _txt(pop)
        m = re.search(r"Durum:\s*(.+?)(?:\s*Yorum:\s*(.*))?$", t)
        if m:
            item.condition = m.group(1).strip()
            item.comment = (m.group(2) or "").strip()[:200]
            break


def parse_new_price(html: str) -> float | None:
    """Normal ürün sayfasından sıfır fiyatı (satıcı Amazon Depo değilse)."""
    soup = BeautifulSoup(html, "lxml")
    seller = _txt(soup.select_one("#sellerProfileTriggerId")) or \
        _txt(soup.select_one("#merchantInfoFeature_feature_div"))
    if soup.select_one("#usedOnlyBuybox") is None and "depo" not in seller.lower():
        el = soup.select_one("#corePrice_feature_div .a-offscreen, "
                             "#corePriceDisplay_desktop_feature_div .a-offscreen, "
                             "#newAccordionRow_0 .a-offscreen")
        if el:
            return parse_tr_price(_txt(el))
    el = soup.select_one(".basisPrice .a-offscreen")  # liste fiyatı (yedek)
    return parse_tr_price(_txt(el)) if el else None


class DepoScanner:
    def __init__(self, handler, is_seen):
        """handler: async callable(DepoItem) -> bool ; is_seen: async callable(key) -> bool"""
        self.handler = handler
        self.is_seen = is_seen
        self.last_run: datetime | None = None
        self.errors = 0

    async def scan_once(self) -> int:
        url = f"{BASE}/s?me={config.DEPO_SELLER_ID}&s=date-desc-rank"
        resp = await fetch(url)
        if looks_blocked(resp):
            self.errors += 1
            logger.info(f"Amazon Depo listesi erişilemedi (status={getattr(resp, 'status', None)})")
            return 0
        items = parse_search(resp.text)
        logger.info(f"Amazon Depo: {len(items)} ürün listelendi")
        shared = checked = 0
        for item in items:
            if checked >= config.DEPO_MAX_PER_SCAN:
                break
            if await self.is_seen(f"depo:{item.asin}"):
                continue
            checked += 1
            await asyncio.sleep(random.uniform(3, 7))
            r1 = await fetch(f"{BASE}/dp/{item.asin}?m={config.DEPO_SELLER_ID}&th=1&psc=1")
            if looks_blocked(r1):
                self.errors += 1
                logger.info("Amazon Depo ürün sayfası engellendi, tur bitiriliyor")
                break
            parse_depo_offer(r1.text, item)
            await asyncio.sleep(random.uniform(3, 7))
            r2 = await fetch(f"{BASE}/dp/{item.asin}")
            if not looks_blocked(r2):
                item.new_price = parse_new_price(r2.text)
            try:
                if await self.handler(item):
                    shared += 1
            except Exception as e:
                logger.exception(f"Depo ürünü işlenemedi {item.asin}: {e}")
        self.last_run = datetime.now()
        logger.info(f"Amazon Depo taraması bitti: {checked} ürün incelendi, {shared} paylaşıldı")
        return shared

    async def run_forever(self) -> None:
        await asyncio.sleep(60)
        while True:
            try:
                await self.scan_once()
            except Exception as e:
                logger.exception(f"Depo tarayıcı hatası: {e}")
            await asyncio.sleep(max(5, config.DEPO_SCAN_INTERVAL_MINUTES) * 60)
