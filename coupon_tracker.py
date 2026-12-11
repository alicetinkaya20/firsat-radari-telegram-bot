"""Kupon kodu ve kampanya (2 Al 1 Öde, 1000 TL'ye 300 TL indirim vb.) yakalayıcı.

1) parse_offer_text(): dinlenen kanal mesajlarını analiz eder.
2) CouponScanner: Amazon TR / Hepsiburada kampanya sayfalarını periyodik tarar.
"""
from __future__ import annotations

import asyncio
import hashlib
import re
from dataclasses import dataclass, field
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from loguru import logger

import config
from http_client import fetch, looks_blocked
from url_processor import URL_RE, fmt_price, parse_tr_price

NUM = r"\d{1,3}(?:[.\s]\d{3})+|\d+"
CUR = r"(?:TL|₺|TRY)"

RE_X_AL_Y_ODE = re.compile(r"\b(\d+)\s*(?:al|alana|alımda)\s*(\d+)\s*(?:öde|ode)\b", re.I)
RE_BEDAVA = re.compile(r"\b(\d+)\s*(?:alana|al)\s*(\d+)\s*(?:bedava|hediye)\b", re.I)
RE_SEPET_TL = re.compile(
    rf"({NUM})\s*{CUR}?\s*(?:['’`]?\s*(?:ye|ya|e|a|lik|lık|lık\s*alışverişe|lik\s*alışverişe))?\s*"
    rf"(?:ve\s*üzeri(?:ne|nde)?\s*)?(?:alışverişe\s*)?(?:sepette\s*)?(?:anında\s*)?({NUM})\s*{CUR}\s*"
    rf"(?:indirim|iskonto|kazanç|money|hediye)",
    re.I,
)
RE_SEPETTE_PCT = re.compile(r"sepette\s*(?:ekstra\s*|ek\s*)?%\s*(\d{1,2})", re.I)
RE_SEPETTE_TL = re.compile(rf"sepette\s*(?:ekstra\s*|ek\s*)?({NUM})\s*{CUR}\s*indirim", re.I)
RE_PCT = re.compile(r"%\s*(\d{1,2})\b|\b(\d{1,2})\s*%")
RE_NTH_ITEM = re.compile(r"\b(\d)\.\s*ürün(?:e|de|ü)?\s*%\s*(\d{1,3})", re.I)
RE_KUPON_KW = re.compile(
    r"(?:kupon(?:\s*kodu)?|indirim\s*kodu|promosyon\s*kodu|kampanya\s*kodu|kodu|kod|code)"
    r"\s*[:：\-=]?\s*[\"“'`«]?\s*([A-Za-z0-9][A-Za-z0-9_-]{3,24})",
    re.I,
)
RE_KUPON_STANDALONE = re.compile(r"(?<![A-Za-z0-9/])([A-ZÇĞİÖŞÜ]{3,15}\d{2,5})(?![A-Za-z0-9])")
RE_SELLER = re.compile(r"sat[ıi]c[ıi]\s*[:：]\s*([^\n|]{2,60})", re.I)
RE_SELLER_ALT = re.compile(r"\b(amazon\.com\.tr|amazon\s*depo|hepsiburada)\s*sat[ıi]c[ıi]l[ıi]", re.I)

CODE_STOPWORDS = {
    "KODU", "KUPON", "KUPONU", "INDIRIM", "İNDİRİM", "ILE", "İLE", "KOD", "CODE", "SEPET",
    "SEPETTE", "LINK", "LİNK", "FIRSAT", "AMAZON", "HEPSIBURADA", "PRIME", "MIGROS", "MONEY",
    "GECERLI", "GEÇERLİ", "YOK", "VAR", "UYGULA", "KULLAN",
}


@dataclass
class OfferInfo:
    coupons: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)       # okunabilir kampanya etiketleri
    discount_pct: int | None = None
    seller: str = ""
    threshold_amounts: list[float] = field(default_factory=list)  # fiyat sanılmaması için

    @property
    def has_anything(self) -> bool:
        return bool(self.coupons or self.labels or self.discount_pct)


def _valid_code(code: str) -> bool:
    c = code.strip("-_")
    if len(c) < 4 or c.upper() in CODE_STOPWORDS:
        return False
    if not re.search(r"[A-ZÇĞİÖŞÜ]", c):           # en az bir büyük harf
        return False
    if re.search(r"[a-zçğıöşü]", c):               # kupon kodları büyük harf olur
        return False
    if re.fullmatch(r"B0[A-Z0-9]{8}", c):           # Amazon ASIN
        return False
    if re.fullmatch(r"HB[A-Z0-9]{8,}", c):          # HB SKU
        return False
    return True


def parse_offer_text(text: str) -> OfferInfo:
    text = URL_RE.sub(" ", text or "")  # linklerin içindeki parametreler kod sanılmasın
    o = OfferInfo()

    for m in RE_X_AL_Y_ODE.finditer(text):
        o.labels.append(f"{m.group(1)} Al {m.group(2)} Öde")
    for m in RE_BEDAVA.finditer(text):
        o.labels.append(f"{m.group(1)} Alana {m.group(2)} Bedava")
    for m in RE_SEPET_TL.finditer(text):
        a, b = parse_tr_price(m.group(1)), parse_tr_price(m.group(2))
        if a and b and a > b:
            o.labels.append(f"{fmt_price(a)} TL'ye {fmt_price(b)} TL İndirim")
            o.threshold_amounts += [a, b]
    for m in RE_SEPETTE_PCT.finditer(text):
        o.labels.append(f"Sepette %{m.group(1)} İndirim")
    for m in RE_SEPETTE_TL.finditer(text):
        v = parse_tr_price(m.group(1))
        if v:
            o.labels.append(f"Sepette {fmt_price(v)} TL İndirim")
            o.threshold_amounts.append(v)
    for m in RE_NTH_ITEM.finditer(text):
        o.labels.append(f"{m.group(1)}. Ürüne %{m.group(2)} İndirim")
    low = text.lower()
    if "money" in low and ("migros" in low or "money club" in low or "money'li" in low):
        o.labels.append("Money Kampanyası")
    if "gel al" in low:
        o.labels.append("Tıkla Gel Al'a Özel")

    pcts = [int(a or b) for a, b in RE_PCT.findall(text) if (a or b)]
    pcts = [p for p in pcts if 1 <= p <= 95]
    if pcts:
        o.discount_pct = max(pcts)

    codes: list[str] = []
    for m in RE_KUPON_KW.finditer(text):
        c = m.group(1).upper() if m.group(1).isupper() or any(ch.isdigit() for ch in m.group(1)) else m.group(1)
        if _valid_code(c):
            codes.append(c)
    if re.search(r"\b(kod|kupon|code)", low):
        for m in RE_KUPON_STANDALONE.finditer(text):
            if _valid_code(m.group(1)):
                codes.append(m.group(1))
    o.coupons = list(dict.fromkeys(codes))
    o.labels = list(dict.fromkeys(o.labels))

    m = RE_SELLER.search(text)
    if m:
        o.seller = m.group(1).strip(" .,-")
    else:
        m = RE_SELLER_ALT.search(text)
        if m:
            o.seller = m.group(1).strip()
    return o


# ---------------------------------------------------------------- periyodik tarayıcı
@dataclass
class CampaignHit:
    key: str
    platform: str
    title: str
    url: str
    offer: OfferInfo
    image: str = ""


def _platform_for(url: str) -> str:
    return "amazon" if "amazon." in url else ("hepsiburada" if "hepsiburada" in url else "other")


def _hits_from_html(page_url: str, html: str, limit: int = 15) -> list[CampaignHit]:
    soup = BeautifulSoup(html, "lxml")
    hits: list[CampaignHit] = []
    seen = set()
    for a in soup.find_all("a", href=True):
        txt = " ".join(filter(None, [a.get_text(" ", strip=True), a.get("title"), a.get("aria-label")]))
        img = a.find("img")
        if img is not None:
            txt += " " + (img.get("alt") or "")
        txt = re.sub(r"\s+", " ", txt).strip()
        if len(txt) < 6:
            continue
        offer = parse_offer_text(txt)
        if not (offer.coupons or offer.labels or re.search(r"kupon|indirim kodu", txt, re.I)):
            continue
        url = urljoin(page_url, a["href"])
        if url in seen or url.startswith("javascript"):
            continue
        seen.add(url)
        if offer.coupons:
            key = "cpn:" + offer.coupons[0]
        else:
            # Linkler her seferinde değişen takip parametreleri içerir; başlığa göre tekilleştir
            norm = re.sub(r"[^a-z0-9çğıöşü]+", " ", txt.lower()).strip()
            key = "camp:" + hashlib.sha1((_platform_for(page_url) + "|" + norm).encode()).hexdigest()[:16]
        image = ""
        if img is not None:
            image = img.get("src") or img.get("data-src") or ""
            if image.startswith("//"):
                image = "https:" + image
            if image.startswith("data:"):
                image = ""
        hits.append(CampaignHit(key=key, platform=_platform_for(page_url), title=txt[:200],
                                url=url, offer=offer, image=image))
        if len(hits) >= limit:
            break
    return hits


class CouponScanner:
    def __init__(self, handler):
        """handler: async callable(CampaignHit) -> None"""
        self.handler = handler
        self.last_run = None
        self.errors = 0

    async def scan_once(self) -> int:
        found = 0
        for url in config.AMAZON_COUPON_URLS + config.HB_CAMPAIGN_URLS:
            resp = await fetch(url, jitter=True)
            if looks_blocked(resp):
                self.errors += 1
                logger.info(f"Kupon taraması: {url} engellendi/erişilemedi "
                            f"(status={getattr(resp, 'status', None)})")
                continue
            hits = _hits_from_html(resp.url, resp.text)
            logger.info(f"Kupon taraması: {url} -> {len(hits)} aday")
            for h in hits:
                try:
                    if await self.handler(h):
                        found += 1
                        await asyncio.sleep(2)  # Telegram hız sınırı
                except Exception as e:
                    logger.exception(f"Kupon işleme hatası: {e}")
        from datetime import datetime

        self.last_run = datetime.now()
        return found

    async def run_forever(self) -> None:
        await asyncio.sleep(20)
        while True:
            try:
                await self.scan_once()
            except Exception as e:
                logger.exception(f"Kupon tarayıcı hatası: {e}")
            await asyncio.sleep(max(5, config.COUPON_SCAN_INTERVAL_MINUTES) * 60)
