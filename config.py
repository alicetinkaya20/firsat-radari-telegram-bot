"""Fırsat Radarı - ayarlar (.env dosyasından okunur)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
# Ayarlar: ayarlar.txt (Not Defteri ile düzenlenir). Varsa .env de okunur.
for _f in ("ayarlar.txt", ".env"):
    if (BASE_DIR / _f).exists():
        load_dotenv(BASE_DIR / _f, encoding="utf-8")
        break
# Gizli bilgi içermeyen ek ayarlar (affiliate parametreleri vb.) - varsa üstüne yazar
if (BASE_DIR / "ek_ayarlar.txt").exists():
    load_dotenv(BASE_DIR / "ek_ayarlar.txt", encoding="utf-8", override=True)


def _str(key: str, default: str = "") -> str:
    return (os.getenv(key) or default).strip()


def _int(key: str, default: int) -> int:
    try:
        return int(_str(key, str(default)))
    except ValueError:
        return default


def _bool(key: str, default: bool) -> bool:
    val = _str(key, "true" if default else "false").lower()
    return val in ("1", "true", "yes", "evet", "on", "acik", "açık")


def _list(key: str) -> list[str]:
    raw = _str(key)
    return [x.strip().lstrip("@") for x in raw.split(",") if x.strip()]


# --- Telegram ---
BOT_TOKEN = _str("BOT_TOKEN")
TARGET_CHANNEL_ID = _str("TARGET_CHANNEL_ID", "@trfirsatradari")
ADMIN_IDS = [int(x) for x in _list("ADMIN_IDS") if x.lstrip("-").isdigit()]

API_ID = _int("API_ID", 0)
API_HASH = _str("API_HASH")
SESSION_NAME = _str("SESSION_NAME", "firsat_radari")

# --- Affiliate ---
AMAZON_AFFILIATE_TAG = _str("AMAZON_AFFILIATE_TAG")
HB_AFFILIATE_TEMPLATE = _str("HB_AFFILIATE_TEMPLATE")
# Link Gelir: HB uygulamasında paylaşılan linkin ?'den sonraki kısmı (ftid=...&utm_...&wt_inf=affiliate)
HB_AFFILIATE_PARAMS = _str("HB_AFFILIATE_PARAMS")
CHANNEL_LINK = _str("CHANNEL_LINK", "t.me/trfirsatradari")
MIGROS_API_URL = _str("MIGROS_API_URL",
                      "https://www.migros.com.tr/rest/shopping-lists/placeholder/CAMPAIGN_LIST")
MAKE_CARDS = _bool("MAKE_CARDS", True)
# Doluysa (auto/approval) bot her açılışta yayın modunu buna ayarlar
FORCE_PUBLISH_MODE = _str("FORCE_PUBLISH_MODE").lower()

# --- Kaynaklar ---
DEFAULT_SOURCE_CHANNELS = _list("DEFAULT_SOURCE_CHANNELS")

# --- Kumar/bahis reklamı filtresi (yasa dışı bahis reklamlarını kanala taşımamak için) ---
SPAM_WORDS = [w.strip().lower() for w in _str(
    "SPAM_WORDS",
    "casino,bahis,yatırımsız,deneme bonusu,freespin,free spin,slot,iddaa,bet10,betist,"
    "canlı bahis,rulet,jackpot,çevrimsiz,kayıt bonusu,hoşgeldin bonusu",
).split(",") if w.strip()]

# --- Yayın ---
PUBLISH_MODE = _str("PUBLISH_MODE", "approval").lower()
if PUBLISH_MODE not in ("approval", "auto"):
    PUBLISH_MODE = "approval"
DEDUP_HOURS = _int("DEDUP_HOURS", 12)
COUPON_SCAN_INTERVAL_MINUTES = _int("COUPON_SCAN_INTERVAL_MINUTES", 30)
MIGROS_SCAN_INTERVAL_MINUTES = _int("MIGROS_SCAN_INTERVAL_MINUTES", 45)
# 0 ise o tarayıcı kapalı
ENABLE_COUPON_SCANNER = _bool("ENABLE_COUPON_SCANNER", True)
ENABLE_MIGROS_SCANNER = _bool("ENABLE_MIGROS_SCANNER", True)

# --- Link kısaltma ---
SHORTENER_PROVIDER = _str("SHORTENER_PROVIDER", "isgd").lower()  # isgd | kutt | none
KUTT_API_KEY = _str("KUTT_API_KEY")
KUTT_BASE_URL = _str("KUTT_BASE_URL", "https://kutt.it").rstrip("/")
SHORTEN_AMAZON = _bool("SHORTEN_AMAZON", True)
SHORTEN_HB = _bool("SHORTEN_HB", True)
SHORTEN_MIGROS = _bool("SHORTEN_MIGROS", True)
SHORTEN_OTHER = _bool("SHORTEN_OTHER", True)

# --- Migros / kupon kaynak sayfaları (canlı yapı değişirse buradan güncellenir) ---
MIGROS_URLS = _list("MIGROS_URLS") or [
    "https://www.migros.com.tr/kampanyalar",
    "https://www.migros.com.tr/tikla-gel-al",
]
AMAZON_COUPON_URLS = _list("AMAZON_COUPON_URLS") or [
    "https://www.amazon.com.tr/coupons",
    "https://www.amazon.com.tr/deals",
]
HB_CAMPAIGN_URLS = _list("HB_CAMPAIGN_URLS") or [
    "https://www.hepsiburada.com/kampanyalar",
]

# --- Dosyalar ---
DB_PATH = BASE_DIR / "firsat_radari.db"
MEDIA_DIR = BASE_DIR / "media"
LOG_DIR = BASE_DIR / "logs"
MEDIA_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

HTTP_IMPERSONATE = _str("HTTP_IMPERSONATE", "chrome120")

# Amazon Creators API (resmi API) - kimlik bilgileri ayarlar.txt içine yazılır
AMAZON_API_CLIENT_ID = _str("AMAZON_API_CLIENT_ID")
AMAZON_API_CLIENT_SECRET = _str("AMAZON_API_CLIENT_SECRET")
AMAZON_API_VERSION = _str("AMAZON_API_VERSION", "3.2")
AMAZON_API_INTERVAL_MINUTES = _int("AMAZON_API_INTERVAL_MINUTES", 10)
AMAZON_DEALS_MIN_SAVING = _int("AMAZON_DEALS_MIN_SAVING", 20)
AMAZON_API_KEYWORDS_PER_SCAN = _int("AMAZON_API_KEYWORDS_PER_SCAN", 3)
AMAZON_API_KEYWORDS = [k.strip() for k in _str(
    "AMAZON_API_KEYWORDS",
    "kulaklık,laptop,telefon,akıllı saat,tablet,monitör,televizyon,ekran kartı,ssd,klavye,"
    "mouse,oyun konsolu,kahve makinesi,robot süpürge,airfryer,blender,mutfak,tencere,"
    "parfüm,cilt bakım,makyaj,tıraş makinesi,saç kurutma,spor ayakkabı,çanta,saat,"
    "oyuncak,lego,bebek bezi,deterjan,şampuan,kitap,kamp,bisiklet,matkap,aydınlatma",
).split(",") if k.strip()]

# Amazon Depo (ikinci el) tarayıcı
ENABLE_DEPO_SCANNER = _bool("ENABLE_DEPO_SCANNER", True)
DEPO_SCAN_INTERVAL_MINUTES = _int("DEPO_SCAN_INTERVAL_MINUTES", 10)
DEPO_SELLER_ID = _str("DEPO_SELLER_ID", "A215JX4S9CANSO")
DEPO_MIN_DISCOUNT_PERCENT = _int("DEPO_MIN_DISCOUNT_PERCENT", 10)
DEPO_MAX_PER_SCAN = _int("DEPO_MAX_PER_SCAN", 8)
HTTP_TIMEOUT = _int("HTTP_TIMEOUT", 20)


def validate() -> list[str]:
    """Eksik zorunlu ayarları döndürür."""
    problems = []
    if not BOT_TOKEN or ":" not in BOT_TOKEN:
        problems.append("BOT_TOKEN eksik/hatalı")
    if not ADMIN_IDS:
        problems.append("ADMIN_IDS eksik")
    if not API_ID:
        problems.append("API_ID eksik")
    if len(API_HASH) != 32:
        problems.append("API_HASH 32 karakter olmalı")
    return problems
