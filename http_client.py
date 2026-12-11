"""HTTP yardımcıları.

curl_cffi tarayıcı gibi TLS parmak izi gönderir. Windows'ta asyncio ile sorunsuz
çalışması için senkron oturumu ayrı thread'de (asyncio.to_thread) kullanıyoruz.
"""
from __future__ import annotations

import asyncio
import random
import threading

from loguru import logger

import config

try:
    from curl_cffi import requests as cffi_requests
except Exception:  # pragma: no cover
    cffi_requests = None

HEADERS = {
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.6,en;q=0.5",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.7",
}

_local = threading.local()

USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")


def _ascii_ca_bundle() -> str | bool:
    """curl, Windows'ta Türkçe karakterli yoldaki (Masaüstü) sertifika dosyasını açamıyor.
    certifi dosyasını ASCII bir yola kopyalayıp onu kullanıyoruz."""
    try:
        import certifi
        import os
        import shutil
        import tempfile

        src = certifi.where()
        if src.isascii():
            return src
        candidates = [os.environ.get("PROGRAMDATA", ""), tempfile.gettempdir(), "C:\\Temp"]
        for base in candidates:
            if not base or not base.isascii():
                continue
            try:
                d = os.path.join(base, "FirsatRadari")
                os.makedirs(d, exist_ok=True)
                dst = os.path.join(d, "cacert.pem")
                if not os.path.exists(dst) or os.path.getsize(dst) != os.path.getsize(src):
                    shutil.copyfile(src, dst)
                return dst
            except OSError:
                continue
    except Exception as e:  # pragma: no cover
        logger.warning(f"CA sertifika kopyalanamadı: {e}")
    return True


CA_BUNDLE = _ascii_ca_bundle()


def _session():
    s = getattr(_local, "s", None)
    if s is None:
        opts = {}
        try:  # IPv6 sorunlu ağlarda takılmamak için yalnızca IPv4 kullan
            from curl_cffi import CurlOpt
            opts = {CurlOpt.IPRESOLVE: 1}  # CURL_IPRESOLVE_V4
        except Exception:
            pass
        try:
            s = cffi_requests.Session(impersonate=config.HTTP_IMPERSONATE, verify=CA_BUNDLE,
                                      curl_options=opts)
        except TypeError:
            s = cffi_requests.Session(impersonate=config.HTTP_IMPERSONATE, verify=CA_BUNDLE)
        _local.s = s
    return s


class Resp:
    def __init__(self, status: int, url: str, text: str, headers: dict):
        self.status = status
        self.url = url
        self.text = text
        self.headers = headers

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300

    def json(self):
        import json

        return json.loads(self.text)


def _get_sync(url: str, headers: dict | None, allow_redirects: bool) -> Resp:
    h = dict(HEADERS)
    if headers:
        h.update(headers)
    r = _session().get(
        url, headers=h, timeout=config.HTTP_TIMEOUT, allow_redirects=allow_redirects
    )
    return Resp(r.status_code, str(r.url), r.text, dict(r.headers))


_cffi_failures = 0
CFFI_MAX_FAILURES = 3  # art arda bu kadar bağlantı hatasında curl_cffi bu oturumda kapatılır


async def fetch(url: str, headers: dict | None = None, allow_redirects: bool = True,
                jitter: bool = False) -> Resp | None:
    """Sayfayı çeker; hata olursa None döner (botu asla çökertmez)."""
    if jitter:
        await asyncio.sleep(random.uniform(3, 7))
    global _cffi_failures
    if cffi_requests is not None and _cffi_failures < CFFI_MAX_FAILURES:
        try:
            r = await asyncio.to_thread(_get_sync, url, headers, allow_redirects)
            _cffi_failures = 0
            return r
        except Exception as e:
            _cffi_failures += 1
            logger.info(f"curl_cffi bağlantı hatası ({url[:80]}): {str(e)[:100]} -> httpx")
            if _cffi_failures >= CFFI_MAX_FAILURES:
                logger.warning("curl_cffi bu ağda bağlanamıyor; bu oturumda httpx kullanılacak")
    return await _fetch_httpx(url, headers, allow_redirects)


async def _fetch_httpx(url: str, headers: dict | None, allow_redirects: bool) -> Resp | None:
    """Yedek yöntem: Python'un kendi SSL'i ile (Türkçe yol sorunu yok)."""
    import httpx

    h = dict(HEADERS)
    h["User-Agent"] = USER_AGENT
    if headers:
        h.update(headers)
    try:
        async with httpx.AsyncClient(follow_redirects=allow_redirects, http2=False,
                                     timeout=config.HTTP_TIMEOUT, headers=h) as c:
            r = await c.get(url)
        return Resp(r.status_code, str(r.url), r.text, dict(r.headers))
    except Exception as e:
        logger.warning(f"HTTP hata {url[:120]}: {str(e)[:200]}")
        return None


def looks_blocked(resp: Resp | None) -> bool:
    if resp is None:
        return True
    if resp.status in (403, 429, 503):
        return True
    low = resp.text[:5000].lower()
    return "captcha" in low or "robot check" in low or "/errors/validatecaptcha" in low
