"""Creators API ile Amazon fırsat + Amazon Depo taraması (resmi, engellenmeyen yol).

Her turda anahtar kelime listesinden sıradaki birkaç kategori taranır:
  - Yeni ürünlerde en az AMAZON_DEALS_MIN_SAVING % indirimli fırsatlar
  - İkinci el (Amazon Depo) teklifleri: depo fiyatı + durum + sıfır fiyatı
"""
from __future__ import annotations

import asyncio
from datetime import datetime

from loguru import logger

import amazon_api as A
import config
import formatters as fm
from amazon_depo import DepoItem
from database import db
from url_processor import ProductInfo, to_affiliate


class AmazonAPIScanner:
    def __init__(self, pipeline):
        self.pipeline = pipeline
        self.kw_index = 0
        self.last_run: datetime | None = None
        self.errors = 0

    def _next_keywords(self) -> list[str]:
        kws = config.AMAZON_API_KEYWORDS
        n = max(1, config.AMAZON_API_KEYWORDS_PER_SCAN)
        out = [kws[(self.kw_index + i) % len(kws)] for i in range(min(n, len(kws)))]
        self.kw_index = (self.kw_index + n) % len(kws)
        return out

    async def _deals(self, kw: str) -> int:
        shared = 0
        items = await A.api.search_items(kw, condition="New",
                                         min_saving=config.AMAZON_DEALS_MIN_SAVING)
        for it in items:
            asin = it.get("asin") or A.g(it, "asin")
            ls = [l for l in A.listings(it) if A.listing_price(l)]
            if not asin or not ls:
                continue
            key = f"amz:{asin}"
            if await db.is_seen(key):
                continue
            l = next((x for x in ls if A.g(x, "isBuyBoxWinner")), ls[0])
            clean = f"https://www.amazon.com.tr/dp/{asin}"
            aff, applied = to_affiliate(clean, "amazon")
            info = ProductInfo(url=clean, platform="amazon", affiliate_url=aff,
                               affiliate_applied=applied, item_key=key,
                               title=A.item_title(it), price=A.listing_price(l),
                               old_price=A.listing_basis(l), seller=A.listing_merchant(l),
                               image=A.item_image(it))
            from coupon_tracker import OfferInfo

            offer = OfferInfo(discount_pct=A.listing_saving_pct(l))
            deal = A.g(l, "dealDetails", "badge") or A.g(l, "dealDetails", "accessType")
            if deal:
                offer.labels.append(str(deal))
            post = fm.build_product_post(info, offer, info.title)
            post["item_key"] = key
            await db.mark_seen(key, "amazon", info.title, info.price)
            await self.pipeline.publisher.submit(post)
            shared += 1
            await asyncio.sleep(2)
        return shared

    async def _depo(self, kw: str) -> int:
        shared = 0
        items = await A.api.search_items(kw, condition="Used")
        cands = []
        for it in items:
            asin = it.get("asin") or A.g(it, "asin")
            for l in A.listings(it):
                value, sub, note = A.listing_condition(l)
                merchant = A.listing_merchant(l)
                if value.lower() == "used" or "depo" in merchant.lower():
                    cands.append((asin, it, l, value, sub, note))
                    break
        cands = [c for c in cands if c[0]]
        if not cands:
            return 0
        fresh = [c for c in cands if not await db.is_seen(f"depo:{c[0]}")]
        if not fresh:
            return 0
        # Sıfır fiyatı için yeni ürün tekliflerini al
        new_items = {x.get("asin") or A.g(x, "asin"): x
                     for x in await A.api.get_items([c[0] for c in fresh])}
        for asin, it, l, value, sub, note in fresh:
            new_price = None
            for nl in A.listings(new_items.get(asin, {})):
                if A.listing_condition(nl)[0].lower() == "new" and A.listing_price(nl):
                    new_price = A.listing_price(nl)
                    break
            item = DepoItem(asin=asin, title=A.item_title(it), image=A.item_image(it),
                            used_price=A.listing_price(l), new_price=new_price or A.listing_basis(l),
                            condition=A.condition_tr(value, sub), comment=note[:200])
            if await self.pipeline.handle_depo(item):
                shared += 1
                await asyncio.sleep(2)
        return shared

    async def scan_once(self) -> int:
        if not A.api.configured:
            return 0
        total = 0
        for kw in self._next_keywords():
            for job in (self._deals, self._depo):
                try:
                    total += await job(kw)
                except Exception as e:
                    self.errors += 1
                    logger.warning(f"Amazon API ({job.__name__}, '{kw}'): {str(e)[:200]}")
        self.last_run = datetime.now()
        logger.info(f"Amazon API taraması bitti: {total} paylaşım")
        return total

    async def run_forever(self) -> None:
        await asyncio.sleep(30)
        while True:
            await self.scan_once()
            await asyncio.sleep(max(5, config.AMAZON_API_INTERVAL_MINUTES) * 60)
