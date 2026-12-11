"""Telegram HTML mesaj şablonları.

Linkler metne {LINK0}, {LINK1}... yer tutucularıyla yazılır; publisher.py
paylaşımdan hemen önce (gerekirse kısaltıp) gerçek linkle değiştirir.
"""
from __future__ import annotations

import html
import re

import config
from coupon_tracker import OfferInfo
from url_processor import ProductInfo, fmt_price

NOTE_KEYWORDS = ("prime", "üye", "kargo", "sepette", "geçerli", "son gün", "sınırlı", "stok",
                 "saat", "kupon", "kod", "taksit", "hediye", "money", "gel al", "otomatik",
                 "durum:")   # Amazon Depo: "Durum: Yeni Gibi / İyi"


def e(s) -> str:
    return html.escape(str(s or ""), quote=False)


def signature() -> str:
    t = config.TARGET_CHANNEL_ID
    return f"📢 {t}" if t.startswith("@") else ""


def clean_source_text(text: str, source_username: str = "") -> str:
    """Kaynak kanalın imzası, @etiketleri ve t.me linklerini temizler."""
    t = text or ""
    t = re.sub(r"https?://(?:t|telegram)\.me/\S+", "", t, flags=re.I)
    t = re.sub(r"\b(?:t|telegram)\.me/\S+", "", t, flags=re.I)
    t = re.sub(r"(?<!\w)@[A-Za-z0-9_]{4,}", "", t)
    if source_username:
        t = re.sub(re.escape(source_username), "", t, flags=re.I)
    t = re.sub(r"#\w+", "", t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


LISTING_JUNK = [
    r"En çok (?:ziyaret edilen|satılan|favorilenen)\s*#\s*\d+",
    r"Ürün puanı\s*[\d.,]+",
    r"[\d.,]+\s*\(?\s*\d*\s*değerlendirme\)?",
    r"\(\s*\d+\s*\)",
    r"Sepete ekle", r"Kargo bedava", r"Hızlı teslimat", r"Süper fiyat", r"Kuponlu ürün",
    r"Ücretsiz kargo", r"Yarın kapında", r"Adet indirim",
]


def clean_listing_title(t: str) -> str:
    """Kampanya/ürün listesi kartlarındaki 'En çok ziyaret edilen # 13', 'Ürün puanı 4,9' gibi
    gürültüleri temizler ve tekrar eden ifadeyi tekilleştirir."""
    t = t or ""
    for pat in LISTING_JUNK:
        t = re.sub(pat, " ", t, flags=re.I)
    t = re.sub(r"\s+\d+[.,]\d\s*\(?\s*$", "", t)      # sondaki "4,9 (" puan artığı
    t = re.sub(r"\s*Kampanyalı ürünleri keşfet.*$", "", t, flags=re.I)  # HB kart alt yazısı
    t = re.sub(r"\s+", " ", t).strip(" -|•,(")
    # "A: X X" gibi art arda tekrar eden ifadeyi teke indir
    t = re.sub(r"(\b.{8,}?)\s+\1(?=\s|$)", r"\1", t)
    words = t.split(" ")
    half = len(words) // 2
    if half > 2 and words[:half] == words[half:2 * half]:   # "X X" tekrarı
        t = " ".join(words[:half])
    return t[:180]


# Kaynak kanalların ürün adı yerine kullandığı başlık satırları ("📦 Yeni Depo Ürünü!" vb.)
GENERIC_HEADER_RE = re.compile(
    r"(yeni\s+)?(depo\s+)?(ürünü?|fırsat(ı|lar)?|indirim(i|ler)?|kampanya(sı|lar)?)\s*!*|"
    r"çoklu\s+fırsatlar|günün\s+fırsatı|kaçırma(yın)?|son\s+dakika!*", re.I)


def guess_title(text: str) -> str:
    for line in (text or "").splitlines():
        s = re.sub(r"https?://\S+", "", line).strip(" -–•*|:")
        s = re.sub(r"^\d️?⃣\s*", "", s)            # "1️⃣ " liste numarası
        s = re.sub(r"^[^\wÇĞİÖŞÜçğıöşü]+", "", s).strip()
        if GENERIC_HEADER_RE.fullmatch(s.rstrip("!🔥 ")):
            continue
        if len(s) >= 8 and not re.fullmatch(r"[\d\s.,%₺TLtl:+-]+", s):
            return s[:180]
    return ""


def extract_notes(text: str, title: str, limit: int = 3) -> list[str]:
    notes = []
    for line in (text or "").splitlines():
        s = re.sub(r"https?://\S+", "", line).strip(" -–•*|")
        if not s or s == title or len(s) > 160:
            continue
        low = s.lower()
        if any(k in low for k in NOTE_KEYWORDS):
            notes.append(s)
        if len(notes) >= limit:
            break
    return notes


def build_product_post(info: ProductInfo, offer: OfferInfo, title: str, price=None,
                       old_price=None, extra_links: list[tuple[str, str]] | None = None,
                       notes: list[str] | None = None, image: str = "") -> dict:
    price = info.price if info.price is not None else price
    old_price = old_price if old_price is not None else info.old_price
    if old_price is not None and price is not None and old_price <= price:
        old_price = None
    pct = offer.discount_pct
    if pct is None and old_price and price:
        pct = round((old_price - price) / old_price * 100)

    lines = [f"<b>{e(title or info.title or 'Yeni Fırsat')}</b>", ""]
    if price is not None:
        if old_price:
            lines.append(f"💰 <b>Fiyat:</b> <s>{fmt_price(old_price)} TL</s> ➜ <b>{fmt_price(price)} TL</b>")
        else:
            lines.append(f"💰 <b>Fiyat:</b> {fmt_price(price)} TL")
    camp = []
    if pct and not any(f"%{pct}" in lbl for lbl in offer.labels):
        camp.append(f"%{pct}")
    camp += offer.labels
    if camp:
        lines.append(f"🔥 <b>İndirim / Kampanya:</b> {e(' • '.join(camp))}")
    for c in offer.coupons[:3]:
        lines.append(f"🏷️ <b>Kupon Kodu:</b> <code>{e(c)}</code> (kopyalamak için dokun)")
    if info.stock:
        lines.append(f"📦 <b>Stok:</b> {e(info.stock)}")
    seller = info.seller or offer.seller
    if seller:
        lines.append(f"🏪 <b>Satıcı:</b> {e(seller)}")
    for n in notes or []:
        lines.append(f"📝 {e(n)}")
    lines.append("")
    lines.append('👉 <a href="{LINK0}">FIRSATA GİT</a>')
    links = [("main", info.affiliate_url or info.url)]
    for i, (label, url) in enumerate(extra_links or [], start=1):
        lines.append(f'🔗 <a href="{{LINK{i}}}">{e(label)}</a>')
        links.append((label, url))
    tail = []
    if info.affiliate_applied:
        tail.append("#reklam")
    sig = signature()
    if sig:
        tail.append(sig)
    if tail:
        lines += ["", " ".join(tail)]
    return {
        "kind": "coupon" if offer.coupons else "deal",
        "platform": info.platform,
        "item_key": info.item_key + (f":{offer.coupons[0]}" if offer.coupons else ""),
        "title": title or info.title,
        "text": "\n".join(lines),
        "image": image or info.image,
        "button_text": "🛒 Fırsata Git",
        "button_url": "{LINK0}",
        "meta": {"links": links, "affiliate": info.affiliate_applied},
    }


def build_coupon_post(title: str, offer: OfferInfo, url: str, platform: str, item_key: str,
                      affiliate: bool, image: str = "", notes: list[str] | None = None) -> dict:
    lines = ["🎟️ <b>İNDİRİM KODU / KAMPANYA YAKALANDI!</b>", ""]
    lines.append(f"<b>Kampanya:</b> {e(title)}")
    for c in offer.coupons[:3]:
        lines.append(f"🏷️ <b>Kupon Kodu:</b> <code>{e(c)}</code> (kopyalamak için dokun)")
    adv = list(offer.labels)
    if offer.discount_pct and not any("%" in a for a in adv):
        adv.insert(0, f"%{offer.discount_pct} İndirim")
    if adv:
        lines.append(f"💸 <b>Avantaj:</b> {e(' • '.join(adv))}")
    seller = offer.seller or {"amazon": "Amazon.com.tr", "hepsiburada": "Hepsiburada"}.get(platform, "")
    if seller:
        lines.append(f"🏪 <b>Geçerli Satıcı:</b> {e(seller)}")
    for n in notes or []:
        lines.append(f"📝 {e(n)}")
    lines += ["", '👉 <a href="{LINK0}">GEÇERLİ ÜRÜNLERE GİT</a>']
    tail = []
    if affiliate:
        tail.append("#reklam")
    if signature():
        tail.append(signature())
    if tail:
        lines += ["", " ".join(tail)]
    return {
        "kind": "coupon",
        "platform": platform,
        "item_key": item_key,
        "title": title,
        "text": "\n".join(lines),
        "image": image,
        "button_text": "🛒 Geçerli Ürünlere Git",
        "button_url": "{LINK0}",
        "meta": {"links": [("main", url)], "affiliate": affiliate},
    }


def build_migros_post(title: str, detail: str, offer: OfferInfo, url: str, item_key: str,
                      image: str = "", deadline: str = "") -> dict:
    lines = ["🛒 <b>MİGROS FIRSATI</b>", "", f"<b>{e(title)}</b>"]
    if offer.labels:
        lines.append(f"🎯 <b>Kampanya:</b> {e(' • '.join(offer.labels))}")
    if detail and detail != title:
        lines.append(f"📝 {e(detail)}")
    if deadline:
        lines.append(f"⏳ <b>Son gün:</b> {e(deadline)}")
    lines += ["", '👉 <a href="{LINK0}">KAMPANYAYA GİT</a>', "", "#migros #gelal #fırsat"]
    if signature():
        lines[-1] += " " + signature()
    return {
        "kind": "migros",
        "platform": "migros",
        "item_key": item_key,
        "title": title,
        "text": "\n".join(lines),
        "image": image,
        "button_text": "🛒 Kampanyaya Git",
        "button_url": "{LINK0}",
        "meta": {"links": [("main", url)], "affiliate": False},
    }


def build_depo_post(item, url: str, affiliate: bool) -> dict:
    """Amazon Depo (ikinci el) kartı: sıfır fiyatı, depo fiyatı, durum ve açıklama."""
    lines = ["♻️ <b>AMAZON DEPO FIRSATI</b>", "", f"<b>{e(item.title)}</b>", ""]
    if item.new_price:
        lines.append(f"🆕 <b>Sıfır fiyatı:</b> <s>{fmt_price(item.new_price)} TL</s>")
    if item.used_price:
        extra = f" (sıfırından %{item.discount} ucuz)" if item.discount else ""
        lines.append(f"💰 <b>Depo fiyatı:</b> <b>{fmt_price(item.used_price)} TL</b>{extra}")
    if item.new_price and item.used_price and item.new_price > item.used_price:
        lines.append(f"💸 <b>Tasarruf:</b> {fmt_price(item.new_price - item.used_price)} TL")
    if item.condition:
        lines.append(f"📦 <b>Durum:</b> {e(item.condition)}")
    if item.condition_note:
        lines.append(f"🔎 <b>Ne demek:</b> {e(item.condition_note)}")
    if item.comment:
        lines.append(f"📝 <b>Amazon notu:</b> {e(item.comment)}")
    lines.append("🏪 <b>Satıcı:</b> Amazon Depo")
    lines += ["", '👉 <a href="{LINK0}">DEPO ÜRÜNÜNE GİT</a>']
    tail = ["#amazondepo"]
    if affiliate:
        tail.insert(0, "#reklam")
    if signature():
        tail.append(signature())
    lines += ["", " ".join(tail)]
    return {
        "kind": "depo",
        "platform": "amazon",
        "item_key": f"depo:{item.asin}",
        "title": item.title,
        "text": "\n".join(lines),
        "image": item.image,
        "button_text": "🛒 Depo Ürününe Git",
        "button_url": "{LINK0}",
        "meta": {"links": [("main", url)], "affiliate": affiliate},
    }
