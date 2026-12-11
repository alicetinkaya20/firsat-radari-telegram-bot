"""Amazon Creators API istemcisi (PA-API 5'in resmi halefi).

Kurulum (Associates Central -> Araçlar -> Creators API -> Uygulama oluştur -> Kimlik bilgisi oluştur):
  ayarlar.txt içine:
    AMAZON_API_CLIENT_ID=...       (Credential ID)
    AMAZON_API_CLIENT_SECRET=...   (Credential Secret - sadece bir kez gösterilir)
    AMAZON_API_VERSION=3.2         (Credential Version; Türkiye EU bölgesindedir)

Kimlik doğrulama:
  - 3.x sürümleri: Login with Amazon, https://api.amazon.com/auth/o2/token (JSON gövde)
  - 2.x sürümleri: bölgesel Cognito uç noktası (form gövde), başlıkta "Version x.y"
API: https://creatorsapi.amazon/catalog/v1/{getItems|searchItems}, x-marketplace başlığı zorunlu.
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
from loguru import logger

import config

API_BASE = "https://creatorsapi.amazon/catalog/v1"
MARKETPLACE = "www.amazon.com.tr"
LWA_TOKEN_URL = "https://api.amazon.com/auth/o2/token"
COGNITO_TOKEN_URLS = {
    "2.1": "https://creatorsapi.auth.us-east-1.amazoncognito.com/oauth2/token",
    "2.2": "https://creatorsapi.auth.eu-south-2.amazoncognito.com/oauth2/token",
    "2.3": "https://creatorsapi.auth.us-west-2.amazoncognito.com/oauth2/token",
}

ITEM_RESOURCES = [
    "itemInfo.title",
    "images.primary.large",
    "offersV2.listings.price",
    "offersV2.listings.condition",
    "offersV2.listings.merchantInfo",
    "offersV2.listings.availability",
    "offersV2.listings.dealDetails",
    "offersV2.listings.isBuyBoxWinner",
]


def g(d: Any, *path: str, default=None):
    """Büyük/küçük harf duyarsız iç içe alan okuma (API alan adları camelCase/PascalCase)."""
    cur = d
    for p in path:
        if not isinstance(cur, dict):
            return default
        hit = None
        for k in cur:
            if k.lower() == p.lower():
                hit = k
                break
        if hit is None:
            return default
        cur = cur[hit]
    return cur


class CreatorsAPI:
    def __init__(self):
        self.client_id = config.AMAZON_API_CLIENT_ID
        self.secret = config.AMAZON_API_CLIENT_SECRET
        self.version = config.AMAZON_API_VERSION or "3.2"
        self.tag = config.AMAZON_AFFILIATE_TAG
        self._token: str | None = None
        self._token_exp = 0.0
        self._lock = asyncio.Lock()
        self._last_call = 0.0
        self.disabled_reason = ""

    @property
    def configured(self) -> bool:
        return bool(self.client_id and self.secret and self.tag)

    async def _get_token(self, c: httpx.AsyncClient) -> str:
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        if self.version.startswith("2."):
            url = COGNITO_TOKEN_URLS.get(self.version, COGNITO_TOKEN_URLS["2.2"])
            r = await c.post(url, data={"grant_type": "client_credentials",
                                        "client_id": self.client_id,
                                        "client_secret": self.secret,
                                        "scope": "creatorsapi/default"})
        else:
            r = await c.post(LWA_TOKEN_URL, json={"grant_type": "client_credentials",
                                                  "client_id": self.client_id,
                                                  "client_secret": self.secret,
                                                  "scope": "creatorsapi::default"})
        data = r.json()
        if r.status_code >= 300 or "access_token" not in data:
            raise RuntimeError(f"Token alınamadı ({r.status_code}): {str(data)[:200]}")
        self._token = data["access_token"]
        self._token_exp = time.time() + int(data.get("expires_in", 3600))
        return self._token

    async def _call(self, op: str, body: dict) -> dict:
        async with self._lock:  # 1 istek/sn sınırı
            wait = 1.1 - (time.time() - self._last_call)
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_call = time.time()
            async with httpx.AsyncClient(timeout=20) as c:
                token = await self._get_token(c)
                auth = f"Bearer {token}"
                if self.version.startswith("2."):
                    auth += f", Version {self.version}"
                body = {"marketplace": MARKETPLACE, "partnerTag": self.tag, **body}
                r = await c.post(f"{API_BASE}/{op}", json=body, headers={
                    "Authorization": auth, "Content-Type": "application/json",
                    "x-marketplace": MARKETPLACE})
        data = r.json() if r.content else {}
        if r.status_code >= 300:
            msg = str(data)[:300]
            if r.status_code in (401, 403) and ("eligib" in msg.lower() or "not" in msg.lower()):
                self.disabled_reason = msg
            raise RuntimeError(f"Creators API {op} hata {r.status_code}: {msg}")
        return data

    async def get_items(self, asins: list[str]) -> list[dict]:
        out = []
        for i in range(0, len(asins), 10):
            data = await self._call("getItems", {"itemIds": asins[i:i + 10],
                                                 "resources": ITEM_RESOURCES})
            out += g(data, "itemsResult", "items", default=[]) or []
        return out

    async def search_items(self, keywords: str, condition: str = "New",
                           min_saving: int | None = None, page: int = 1,
                           sort_by: str | None = None) -> list[dict]:
        body: dict = {"keywords": keywords, "resources": ITEM_RESOURCES,
                      "itemCount": 10, "itemPage": page, "condition": condition}
        if min_saving:
            body["minSavingPercent"] = min_saving
        if sort_by:
            body["sortBy"] = sort_by
        data = await self._call("searchItems", body)
        return g(data, "searchResult", "items", default=[]) or []


# ---------------------------------------------------------------- yanıt yardımcıları
def item_title(item: dict) -> str:
    return g(item, "itemInfo", "title", "displayValue", default="") or ""


def item_image(item: dict) -> str:
    return g(item, "images", "primary", "large", "url", default="") or ""


def listings(item: dict) -> list[dict]:
    return g(item, "offersV2", "listings", default=[]) or []


def listing_price(l: dict) -> float | None:
    v = g(l, "price", "money", "amount")
    return float(v) if v is not None else None


def listing_basis(l: dict) -> float | None:
    v = g(l, "price", "savingBasis", "money", "amount")
    return float(v) if v is not None else None


def listing_saving_pct(l: dict) -> int | None:
    v = g(l, "price", "savings", "percentage")
    return int(v) if v is not None else None


def listing_condition(l: dict) -> tuple[str, str, str]:
    return (g(l, "condition", "value", default="") or "",
            g(l, "condition", "subCondition", default="") or "",
            g(l, "condition", "conditionNote", default="") or "")


def listing_merchant(l: dict) -> str:
    return g(l, "merchantInfo", "name", default="") or ""


SUBCONDITION_TR = {
    "LikeNew": "Yeni Gibi", "Like_New": "Yeni Gibi", "VeryGood": "Çok İyi", "Very_Good": "Çok İyi",
    "Good": "İyi", "Acceptable": "Kabul Edilebilir", "New": "Yeni", "Refurbished": "Yenilenmiş",
}


def condition_tr(value: str, sub: str) -> str:
    if value.lower() == "used":
        return "İkinci El: " + SUBCONDITION_TR.get(sub, sub or "Belirtilmemiş")
    if value.lower() == "refurbished":
        return "Yenilenmiş"
    return SUBCONDITION_TR.get(value, value)


api = CreatorsAPI()
