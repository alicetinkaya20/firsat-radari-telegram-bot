"""Link çıkarma, kısa link çözme, takip parametresi temizleme, affiliate ekleme
ve ürün sayfasından bilgi zenginleştirme."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, quote, urlencode, urlparse, urlunparse

from bs4 import BeautifulSoup
from loguru import logger

import config
from http_client import fetch, looks_blocked

URL_RE = re.compile(r"(?:https?://|www\.)[^\s<>\"'()\[\]]+", re.IGNORECASE)
# 'amzn.to/abc' gibi şemasız kısa linkler
BARE_SHORT_RE = re.compile(
    r"\b(?:amzn\.to|amzn\.eu|app\.hb\.biz|hb\.biz|bit\.ly|l24\.im|ty\.gl|tinyurl\.com|t\.co|cutt\.ly|is\.gd)/[^\s<>\"']+",
    re.IGNORECASE,
)

SHORT_HOSTS = {
    "amzn.to", "amzn.eu", "a.co", "app.hb.biz", "hb.biz", "bit.ly", "l24.im", "ty.gl",
    "t.co", "tinyurl.com", "cutt.ly", "is.gd", "v.gd", "shorturl.at", "rebrand.ly",
    "kutt.it", "s.id", "go.hb.biz", "link.hepsiburada.com", "tr.link", "tiny.cc",
}

TRACKING_EXACT = {
    "tag", "linkcode", "ref", "ref_", "linkid", "camp", "creative", "creativeasin",
    "ascsubtag", "hydadcr", "crid", "sprefix", "qid", "sr", "dib", "dib_tag",
    "content-id", "_encoding", "gclid", "fbclid", "yclid", "msclkid", "igshid",
    "wt_inf", "wt_af", "wt_mc", "wt_ref", "affiliate", "affiliateid", "aff", "affid",
    "partner", "partnerid", "source", "spm", "th", "psc", "language", "s",
    "adjust_t", "adjust_campaign", "adjust_adgroup", "adjust_creative",
}
TRACKING_PREFIXES = ("utm_", "aff_", "pd_rd_", "pf_rd_", "asc_", "wt_", "adjust_", "mc_", "_branch")

# "1.299,90 TL", "1299,90 TL" ve "1770.18 TL" (noktalı kuruş) biçimleri. Sayının ortasından
# eşleşmesin diye önünde rakam/ayraç olmamalı (eskiden "1770.18 TL" -> 18 TL okunuyordu).
PRICE_RE = re.compile(
    r"(?:₺\s*)?(?<![\d.,])(\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)\s*(?:TL|₺|TRY)\b"
    r"|₺\s*(\d{1,3}(?:[.\s]\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)",
    re.IGNORECASE,
)


@dataclass
class ProductInfo:
    url: str                      # temiz (affiliate'siz) hedef link
    platform: str                 # amazon | hepsiburada | migros | trendyol | other
    affiliate_url: str = ""
    affiliate_applied: bool = False
    item_key: str = ""
    title: str = ""
    price: float | None = None
    old_price: float | None = None
    stock: str = ""
    seller: str = ""
    image: str = ""
    extra: dict = field(default_factory=dict)


# ---------------------------------------------------------------- yardımcılar
HB_IMG_RE = re.compile(r"(https?://(?:product)?images\.hepsiburada\.net/s/\d+/)\d+(?:-\d+)?/")
AMZ_IMG_RE = re.compile(r"\._[^/]*?_\.(jpe?g|png|webp|gif)$", re.I)


def upgrade_image_url(url: str) -> str:
    """Küçük önizleme görsellerini yüksek çözünürlüklü sürüme çevirir."""
    if not url:
        return url
    if url.startswith("//"):
        url = "https:" + url
    if "hepsiburada.net" in url:
        url = url.replace("/format:webp", "")
        if "productimages." in url:
            url = HB_IMG_RE.sub(r"\g<1>1500/", url)
    elif "media-amazon.com" in url or "images-amazon.com" in url or "ssl-images-amazon" in url:
        url = AMZ_IMG_RE.sub(r".\1", url)
    return url


def parse_tr_price(s: str | None) -> float | None:
    """'1.299,90' -> 1299.9 ; '1299.90' -> 1299.9 ; '1 299' -> 1299"""
    if s is None:
        return None
    s = str(s).strip().replace("₺", "").replace("TL", "").replace("TRY", "").strip()
    s = s.replace("\xa0", " ").replace(" ", "")
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        s = s.replace(",", ".")
    elif s.count(".") >= 1:
        parts = s.split(".")
        if len(parts[-1]) == 3:  # binlik ayraç
            s = s.replace(".", "")
    try:
        return float(re.sub(r"[^\d.]", "", s))
    except ValueError:
        return None


def find_prices(text: str) -> list[float]:
    out = []
    for m in PRICE_RE.finditer(text or ""):
        v = parse_tr_price(m.group(1) or m.group(2))
        if v is not None and v > 0:
            out.append(v)
    return out


def fmt_price(v: float | None) -> str:
    if v is None:
        return ""
    s = f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if s.endswith(",00"):
        s = s[:-3]
    return s


def extract_urls(text: str, entity_urls: list[str] | None = None) -> list[str]:
    urls: list[str] = []
    for u in entity_urls or []:
        if u:
            urls.append(u)
    for m in URL_RE.finditer(text or ""):
        urls.append(m.group(0))
    for m in BARE_SHORT_RE.finditer(text or ""):
        urls.append(m.group(0))
    cleaned, seen = [], set()
    for u in urls:
        u = u.rstrip(".,;:!?)»”’'\"")
        if not u.lower().startswith("http"):
            u = "https://" + u
        if u not in seen:
            seen.add(u)
            cleaned.append(u)
    return cleaned


def host_of(url: str) -> str:
    try:
        h = urlparse(url).netloc.lower()
    except ValueError:
        return ""
    return h[4:] if h.startswith("www.") else h


def detect_platform(url: str) -> str:
    h = host_of(url)
    if h.endswith("amazon.com.tr") or h in ("amzn.to", "amzn.eu", "a.co"):
        return "amazon"
    if h.endswith("hepsiburada.com") or h.endswith("hb.biz"):
        return "hepsiburada"
    if h.endswith("migros.com.tr"):
        return "migros"
    if h.endswith("trendyol.com") or h == "ty.gl":
        return "trendyol"
    if h in ("t.me", "telegram.me"):
        return "telegram"
    return "other"


def is_short(url: str) -> bool:
    return host_of(url) in SHORT_HOSTS


def strip_tracking(url: str) -> str:
    p = urlparse(url)
    q = []
    for k, v in parse_qsl(p.query, keep_blank_values=True):
        kl = k.lower()
        if kl in TRACKING_EXACT or kl.startswith(TRACKING_PREFIXES):
            continue
        q.append((k, v))
    return urlunparse((p.scheme or "https", p.netloc, p.path, "", urlencode(q), ""))


ASIN_RE = re.compile(r"/(?:dp|gp/product|gp/aw/d|exec/obidos/asin|o/asin)/([A-Z0-9]{10})", re.I)


def amazon_asin(url: str) -> str | None:
    m = ASIN_RE.search(urlparse(url).path)
    return m.group(1).upper() if m else None


HB_SKU_RE = re.compile(r"-p[m]?-([A-Za-z0-9]+)(?:$|[/?#])")


def hb_sku(url: str) -> str | None:
    m = HB_SKU_RE.search(urlparse(url).path + "/")
    return m.group(1).upper() if m else None


def _add_query(url: str, key: str, value: str) -> str:
    p = urlparse(url)
    q = [(k, v) for k, v in parse_qsl(p.query, keep_blank_values=True) if k != key]
    q.append((key, value))
    return urlunparse((p.scheme, p.netloc, p.path, "", urlencode(q), ""))


def normalize(url: str) -> tuple[str, str]:
    """Temiz URL + platform döndürür (affiliate eklemez)."""
    platform = detect_platform(url)
    if platform == "amazon":
        asin = amazon_asin(url)
        if asin:
            # m=<satıcı> korunmalı: Amazon Depo (A215JX4S9CANSO) teklifine götürür;
            # silinirse kullanıcı ürünün sıfır fiyatlı sayfasına düşer.
            m = dict(parse_qsl(urlparse(url).query)).get("m", "")
            clean = f"https://www.amazon.com.tr/dp/{asin}"
            return (f"{clean}?m={m}" if re.fullmatch(r"[A-Z0-9]{10,16}", m) else clean), platform
        return strip_tracking(url.replace("://amazon.com.tr", "://www.amazon.com.tr")), platform
    if platform == "hepsiburada":
        p = urlparse(url)
        return urlunparse(("https", "www.hepsiburada.com", p.path, "", "", "")) if hb_sku(url) \
            else strip_tracking(url), platform
    return strip_tracking(url), platform


def to_affiliate(clean_url: str, platform: str) -> tuple[str, bool]:
    if platform == "amazon" and config.AMAZON_AFFILIATE_TAG:
        return _add_query(clean_url, "tag", config.AMAZON_AFFILIATE_TAG), True
    if platform == "hepsiburada" and config.HB_AFFILIATE_PARAMS:
        sep = "&" if "?" in clean_url else "?"
        return clean_url + sep + config.HB_AFFILIATE_PARAMS.lstrip("?&"), True
    if platform == "hepsiburada" and config.HB_AFFILIATE_TEMPLATE:
        tpl = config.HB_AFFILIATE_TEMPLATE
        enc = quote(clean_url, safe="")
        if "{encoded_url}" in tpl:
            return tpl.replace("{encoded_url}", enc), True
        if "{url}" in tpl:
            return tpl.replace("{url}", enc), True
        return tpl + enc, True
    return clean_url, False


def item_key_for(clean_url: str, platform: str) -> str:
    if platform == "amazon":
        asin = amazon_asin(clean_url)
        if asin:
            return f"amz:{asin}"
    if platform == "hepsiburada":
        sku = hb_sku(clean_url)
        if sku:
            return f"hb:{sku}"
    return "url:" + hashlib.sha1(clean_url.encode()).hexdigest()[:16]


async def resolve_url(url: str) -> str:
    """Kısa/yönlendirmeli linkleri gerçek hedefe çözer."""
    if not is_short(url):
        return url
    resp = await fetch(url, allow_redirects=True)
    if resp is None:
        return url
    final = resp.url or url
    # bazı aracı sayfalar meta-refresh / JS ile yönlendirir
    if is_short(final) or detect_platform(final) == "other":
        m = re.search(r"""(?:url=|location(?:\.href)?\s*=\s*["'])(https?://[^"'\s>]+)""",
                      resp.text[:20000], re.I)
        if m:
            final = m.group(1)
    return final


# ---------------------------------------------------------------- zenginleştirme
def _jsonld_products(soup: BeautifulSoup) -> list[dict]:
    out = []
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or tag.get_text() or "{}")
        except Exception:
            continue
        stack = data if isinstance(data, list) else [data]
        while stack:
            d = stack.pop()
            if isinstance(d, dict):
                t = d.get("@type")
                if t == "Product" or (isinstance(t, list) and "Product" in t):
                    out.append(d)
                for v in d.values():
                    if isinstance(v, (list, dict)):
                        stack.append(v)
            elif isinstance(d, list):
                stack.extend(d)
    return out


def _og(soup: BeautifulSoup, prop: str) -> str:
    t = soup.find("meta", attrs={"property": prop}) or soup.find("meta", attrs={"name": prop})
    return (t.get("content") or "").strip() if t else ""


def _enrich_amazon(html: str, info: ProductInfo) -> None:
    soup = BeautifulSoup(html, "lxml")
    t = soup.select_one("#productTitle")
    if t:
        info.title = info.title or t.get_text(" ", strip=True)
    price_el = soup.select_one(
        "#corePrice_feature_div .a-offscreen, #corePriceDisplay_desktop_feature_div .a-offscreen,"
        " #apex_desktop .a-offscreen, .a-price .a-offscreen, #priceblock_ourprice, #priceblock_dealprice"
    )
    if price_el and info.price is None:
        info.price = parse_tr_price(price_el.get_text(strip=True))
    old_el = soup.select_one(".basisPrice .a-offscreen, .a-price.a-text-price .a-offscreen")
    if old_el and info.old_price is None:
        info.old_price = parse_tr_price(old_el.get_text(strip=True))
    img = soup.select_one("#landingImage, #imgBlkFront")
    if img and not info.image:
        info.image = img.get("data-old-hires") or ""
        if not info.image and img.get("data-a-dynamic-image"):
            try:
                info.image = next(iter(json.loads(img["data-a-dynamic-image"]).keys()))
            except Exception:
                pass
        info.image = info.image or img.get("src") or ""
    av = soup.select_one("#availability")
    if av and not info.stock:
        info.stock = av.get_text(" ", strip=True)[:80]
    seller = soup.select_one("#sellerProfileTriggerId, #merchantInfoFeature_feature_div .offer-display-feature-text-message, #merchant-info a")
    if seller and not info.seller:
        info.seller = seller.get_text(" ", strip=True)[:60]
    if not info.seller:
        mi = soup.select_one("#merchant-info, #tabular-buybox")
        if mi and "amazon" in mi.get_text().lower():
            info.seller = "Amazon.com.tr"
    if not info.title:
        info.title = _og(soup, "og:title")
    if not info.image:
        info.image = _og(soup, "og:image")


def _enrich_hb(html: str, info: ProductInfo) -> None:
    soup = BeautifulSoup(html, "lxml")
    for p in _jsonld_products(soup):
        info.title = info.title or (p.get("name") or "").strip()
        img = p.get("image")
        if isinstance(img, list):
            img = img[0] if img else ""
        if isinstance(img, dict):
            img = img.get("url", "")
        info.image = info.image or (img or "")
        offers = p.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if info.price is None:
            info.price = parse_tr_price(str(offers.get("price") or offers.get("lowPrice") or ""))
        av = str(offers.get("availability") or "")
        if av and not info.stock:
            info.stock = "Stokta" if "InStock" in av else ("Tükendi" if "OutOfStock" in av else "")
        s = offers.get("seller") or {}
        if isinstance(s, dict) and not info.seller:
            info.seller = (s.get("name") or "").strip()
        break
    if not info.title:
        info.title = _og(soup, "og:title")
    if not info.image:
        info.image = _og(soup, "og:image")
    if info.price is None:
        v = _og(soup, "product:price:amount")
        info.price = parse_tr_price(v) if v else None
    if not info.seller:
        m = re.search(r'"merchantName"\s*:\s*"([^"]+)"', html)
        if m:
            info.seller = m.group(1)


def _enrich_generic(html: str, info: ProductInfo) -> None:
    soup = BeautifulSoup(html, "lxml")
    for p in _jsonld_products(soup):
        info.title = info.title or (p.get("name") or "").strip()
        img = p.get("image")
        if isinstance(img, list):
            img = img[0] if img else ""
        info.image = info.image or (img if isinstance(img, str) else "")
        offers = p.get("offers") or {}
        if isinstance(offers, list):
            offers = offers[0] if offers else {}
        if info.price is None and isinstance(offers, dict):
            info.price = parse_tr_price(str(offers.get("price") or ""))
        break
    info.title = info.title or _og(soup, "og:title")
    info.image = info.image or _og(soup, "og:image")


async def _enrich_amazon_api(info: ProductInfo) -> bool:
    """Creators API yapılandırılmışsa Amazon ürün bilgisini resmi API'den alır."""
    try:
        import amazon_api as A
    except Exception:
        return False
    asin = amazon_asin(info.url)
    if not (A.api.configured and asin):
        return False
    try:
        items = await A.api.get_items([asin])
    except Exception as e:
        logger.info(f"Creators API getItems başarısız: {str(e)[:150]}")
        return False
    if not items:
        return False
    it = items[0]
    info.title = info.title or A.item_title(it)
    info.image = info.image or A.item_image(it)
    ls = A.listings(it)
    l = next((x for x in ls if A.g(x, "isBuyBoxWinner")), ls[0] if ls else None)
    if l:
        info.price = info.price if info.price is not None else A.listing_price(l)
        info.old_price = info.old_price or A.listing_basis(l)
        info.seller = info.seller or A.listing_merchant(l)
    return True


async def enrich(info: ProductInfo, fetch_page: bool = True) -> ProductInfo:
    if not fetch_page or info.platform in ("telegram",):
        return info
    if info.platform == "amazon" and await _enrich_amazon_api(info):
        return info
    resp = await fetch(info.url)
    if looks_blocked(resp):
        logger.info(f"Zenginleştirme atlandı (engel/captcha): {info.url}")
        return info
    try:
        if info.platform == "amazon":
            _enrich_amazon(resp.text, info)
        elif info.platform == "hepsiburada":
            _enrich_hb(resp.text, info)
        else:
            _enrich_generic(resp.text, info)
    except Exception as e:
        logger.warning(f"Zenginleştirme hatası {info.url}: {e}")
    info.image = upgrade_image_url(info.image)
    return info


async def process_url(raw_url: str, do_enrich: bool = True) -> ProductInfo:
    """Ham link -> çözülmüş, temizlenmiş, affiliate eklenmiş ve zenginleştirilmiş bilgi."""
    final = await resolve_url(raw_url)
    clean, platform = normalize(final)
    aff, applied = to_affiliate(clean, platform)
    info = ProductInfo(url=clean, platform=platform, affiliate_url=aff,
                       affiliate_applied=applied, item_key=item_key_for(clean, platform))
    if do_enrich and platform in ("amazon", "hepsiburada", "migros", "trendyol", "other"):
        await enrich(info)
    return info
