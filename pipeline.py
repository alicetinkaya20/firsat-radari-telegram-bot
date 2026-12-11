"""Yakalanan her şeyi (kanal mesajı, manuel link, kupon/Migros taraması) karta çevirip
yayıncıya ileten ortak akış."""
from __future__ import annotations

import hashlib

from loguru import logger

import config

import formatters as fm
from coupon_tracker import CampaignHit, parse_offer_text
from database import db
from migros_tracker import MigrosHit
from publisher import Publisher
from url_processor import (detect_platform, find_prices, normalize, process_url, to_affiliate,
                           item_key_for, upgrade_image_url)


async def make_card_safe(post: dict, offer, title: str, platform: str, banner: str) -> str:
    """Kampanya için kart görseli üretir; olmazsa mevcut görseli döndürür."""
    import config

    if not config.MAKE_CARDS:
        return banner
    try:
        from card_maker import make_campaign_card

        path = await make_campaign_card(title=title, labels=offer.labels, coupons=offer.coupons,
                                        platform=platform, banner_url=banner,
                                        key=post.get("item_key", title))
        return path or banner
    except Exception as e:
        logger.warning(f"Kart görseli üretilemedi: {e}")
        return banner

def is_own_hb_link(url: str) -> bool:
    """Hepsiburada uygulamasının ürettiği Link Gelir kısa linki (takip bilgisi linkin içinde)."""
    from url_processor import host_of

    return host_of(url) in ("app.hb.biz", "hb.biz", "go.hb.biz")


COMMERCE_ORDER = ("amazon", "hepsiburada", "migros", "trendyol", "other")
OLD_PRICE_HINTS = ("eski", "önceki", "piyasa", "normal", "liste", "yerine", "idi")
NEW_PRICE_HINTS = ("yeni", "şimdi", "indirimli", "son fiyat", "sepette", "fiyat")


def _pick_prices(text: str, thresholds: list[float]) -> tuple[float | None, float | None]:
    """Mesaj metninden (yeni_fiyat, eski_fiyat) tahmini."""
    old = new = None
    for line in text.splitlines():
        low = line.lower()
        ps = [p for p in find_prices(line) if p not in thresholds]
        if not ps:
            continue
        if any(h in low for h in OLD_PRICE_HINTS) and old is None:
            old = max(ps)
            if len(ps) > 1 and new is None:
                new = min(ps)
        elif any(h in low for h in NEW_PRICE_HINTS) and new is None:
            new = min(ps)
    allp = [p for p in find_prices(text) if p not in thresholds]
    if new is None and allp:
        new = min(allp) if len(allp) > 1 else allp[0]
    if old is None and len(allp) > 1 and max(allp) > (new or 0):
        old = max(allp)
    return new, old


class Pipeline:
    def __init__(self, publisher: Publisher):
        self.publisher = publisher

    async def handle_text(self, text: str, entity_urls: list[str] | None = None,
                          image: str = "", source: str = "", force: bool = False) -> str:
        """Kaynak kanal mesajı veya /ekle ile gelen içerik."""
        from url_processor import extract_urls

        low = (text or "").lower()
        hit = next((w for w in config.SPAM_WORDS if w in low), None)
        if hit:
            return f"skip:spam({hit})"
        urls = [u for u in extract_urls(text, entity_urls) if detect_platform(u) != "telegram"]
        cleaned = fm.clean_source_text(text, source)
        offer = parse_offer_text(cleaned)

        if not urls and not offer.has_anything:
            return "skip:no-content"

        if not urls:
            # Linksiz kupon/kampanya duyurusu
            key = ("cpn:" + offer.coupons[0]) if offer.coupons else \
                "txt:" + hashlib.sha1(cleaned[:200].encode()).hexdigest()[:16]
            if not force and await db.is_seen(key):
                return "skip:dup"
            title = fm.guess_title(cleaned) or "Yeni Kampanya"
            post = fm.build_coupon_post(title, offer, "", "other", key, False, image,
                                        fm.extract_notes(cleaned, title))
            post["meta"]["links"] = []
            post["text"] = post["text"].replace('\n👉 <a href="{LINK0}">GEÇERLİ ÜRÜNLERE GİT</a>', "")
            if not image:
                post["image"] = await make_card_safe(post, offer, title, "other", "")
            await db.mark_seen(key, "other", title)
            await self.publisher.submit(post)
            return "ok:coupon-nolink"

        # Ana link: öncelik e-ticaret platformları
        urls.sort(key=lambda u: COMMERCE_ORDER.index(detect_platform(u))
                  if detect_platform(u) in COMMERCE_ORDER else 99)
        main = await process_url(urls[0], do_enrich=True)
        if force and is_own_hb_link(urls[0]):
            # /ekle ile verilen kendi Link Gelir linkin: hiç dokunmadan kullan
            main.affiliate_url = urls[0]
            main.affiliate_applied = True
        extra = []
        for i, u in enumerate(urls[1:5], start=2):
            from url_processor import resolve_url

            if force and is_own_hb_link(u):
                extra.append((f"Diğer Fırsat {i}", u))
                continue
            final = await resolve_url(u)
            clean, plat = normalize(final)
            if plat == "telegram":
                continue
            aff, _ = to_affiliate(clean, plat)
            if aff != main.affiliate_url:
                extra.append((f"Diğer Fırsat {i}", aff))

        key = main.item_key + (f":{offer.coupons[0]}" if offer.coupons else "")
        if not force and await db.is_seen(key):
            return "skip:dup"

        title = main.title or fm.guess_title(cleaned)
        new_p, old_p = _pick_prices(cleaned, offer.threshold_amounts)
        notes = fm.extract_notes(cleaned, title)

        if offer.coupons and main.price is None and new_p is None:
            post = fm.build_coupon_post(title or "Kupon Kampanyası", offer,
                                        main.affiliate_url or main.url, main.platform, key,
                                        main.affiliate_applied, image or main.image, notes)
        else:
            post = fm.build_product_post(main, offer, title, price=new_p, old_price=old_p,
                                         extra_links=extra, notes=notes, image=image)
            post["item_key"] = key
        await db.mark_seen(key, main.platform, title, main.price or new_p)
        await self.publisher.submit(post)
        return "ok:" + post["kind"]

    async def handle_campaign(self, hit: CampaignHit) -> bool:
        if await db.is_seen(hit.key):
            return False
        clean, plat = normalize(hit.url)
        title = fm.clean_listing_title(hit.title)
        key = item_key_for(clean, plat)
        if key.startswith(("amz:", "hb:")):
            # Kampanya sayfasındaki tek bir ürün: ürün sayfasından başlık/fiyat/büyük görsel al
            if await db.is_seen(key):
                return False
            info = await process_url(clean, do_enrich=True)
            post = fm.build_product_post(info, hit.offer, info.title or title,
                                         image=info.image or upgrade_image_url(hit.image))
            post["item_key"] = key
            await db.mark_seen(hit.key, plat, title)
            await db.mark_seen(key, plat, info.title or title, info.price)
        else:
            aff, applied = to_affiliate(clean, plat)
            post = fm.build_coupon_post(title, hit.offer, aff, plat, hit.key, applied,
                                        upgrade_image_url(hit.image))
            post["image"] = await make_card_safe(post, hit.offer, title, plat,
                                                 upgrade_image_url(hit.image))
            await db.mark_seen(hit.key, plat, title)
        await self.publisher.submit(post)
        return True

    async def handle_migros(self, hit: MigrosHit) -> bool:
        if await db.is_seen(hit.key):
            return False
        post = fm.build_migros_post(hit.title, hit.detail, hit.offer, hit.url, hit.key, hit.image,
                                    deadline=hit.deadline)
        await db.mark_seen(hit.key, "migros", hit.title)
        await self.publisher.submit(post)
        logger.info(f"Migros kampanyası işlendi: {hit.title}")
        return True


__all__ = ["Pipeline", "item_key_for"]


async def _depo_handler(self, item) -> bool:
    """Amazon Depo ürününü (yeterince ucuzsa) paylaşır."""
    import config
    from url_processor import _add_query

    key = f"depo:{item.asin}"
    await db.mark_seen(key, "amazon", item.title, item.used_price)
    if not item.used_price:
        return False
    if config.DEPO_MIN_DISCOUNT_PERCENT > 0:
        if not item.discount or item.discount < config.DEPO_MIN_DISCOUNT_PERCENT:
            logger.info(f"Depo atlandı (indirim %{item.discount}): {item.title[:60]}")
            return False
    url = f"https://www.amazon.com.tr/dp/{item.asin}?m={config.DEPO_SELLER_ID}"
    applied = bool(config.AMAZON_AFFILIATE_TAG)
    if applied:
        url = _add_query(url, "tag", config.AMAZON_AFFILIATE_TAG)
    post = fm.build_depo_post(item, url, applied)
    await self.publisher.submit(post)
    return True


Pipeline.handle_depo = _depo_handler
