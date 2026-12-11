"""Kampanya kartı görseli üretici (Pillow).

Amazon/Hepsiburada kampanya sayfalarındaki küçük, şerit şeklindeki banner'lar Telegram'da
bulanık görünüyor. Bunun yerine 1280x720 net, markalı bir kart üretiyoruz:
büyük kampanya etiketi (ör. "4 AL 3 ÖDE"), kampanya başlığı, varsa kupon kodu
ve orijinal banner (küçültülmeden, kartın altına) yer alır.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import os

import httpx
from loguru import logger

import config

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # Pillow yoksa kart üretilmez, bot çalışmaya devam eder
    Image = None

W, H = 1280, 720
THEMES = {
    "amazon": ((35, 47, 62), (19, 25, 33), (255, 153, 0), "AMAZON"),
    "hepsiburada": ((255, 112, 32), (214, 70, 0), (255, 255, 255), "HEPSİBURADA"),
    "migros": ((255, 128, 0), (230, 80, 0), (255, 255, 255), "MİGROS"),
    "other": ((83, 52, 190), (40, 22, 105), (255, 210, 63), "FIRSAT"),
}
FONT_CANDIDATES_BOLD = [
    r"C:\Windows\Fonts\segoeuib.ttf", r"C:\Windows\Fonts\arialbd.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
FONT_CANDIDATES = [
    r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def tr_upper(s: str) -> str:
    return (s or "").replace("i", "İ").replace("ı", "I").upper()


def _font(size: int, bold: bool = True):
    for p in (FONT_CANDIDATES_BOLD if bold else FONT_CANDIDATES):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, size)
            except Exception:
                continue
    return ImageFont.load_default()


def _wrap(draw, text: str, font, max_w: int, max_lines: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        trial = (cur + " " + w).strip()
        if draw.textlength(trial, font=font) <= max_w:
            cur = trial
        else:
            if cur:
                lines.append(cur)
            cur = w
        if len(lines) == max_lines:
            break
    if cur and len(lines) < max_lines:
        lines.append(cur)
    if len(lines) == max_lines and " ".join(lines) != text.strip():
        while lines[-1] and draw.textlength(lines[-1] + "…", font=font) > max_w:
            lines[-1] = lines[-1][:-1]
        lines[-1] = lines[-1].rstrip() + "…"
    return lines


def _fit_font(draw, text: str, max_w: int, start: int, minimum: int, bold=True):
    size = start
    while size > minimum:
        f = _font(size, bold)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 4
    return _font(minimum, bold)


def _gradient(top, bottom):
    img = Image.new("RGB", (W, H), top)
    px = ImageDraw.Draw(img)
    for y in range(H):
        t = y / (H - 1)
        c = tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3))
        px.line([(0, y), (W, y)], fill=c)
    return img


def render_card(title: str, labels: list[str], coupons: list[str], platform: str,
                banner_bytes: bytes | None = None) -> bytes:
    top, bottom, accent, pname = THEMES.get(platform, THEMES["other"])
    img = _gradient(top, bottom)
    d = ImageDraw.Draw(img)
    on_accent = (20, 20, 20) if sum(accent) > 500 else (255, 255, 255)
    text_col = (255, 255, 255)

    # Üst şerit: platform rozeti + marka
    f_badge = _font(30)
    bw = d.textlength(pname, font=f_badge) + 48
    d.rounded_rectangle([50, 40, 50 + bw, 92], radius=26, fill=accent)
    d.text((50 + 24, 46), pname, font=f_badge, fill=on_accent)
    brand = "FIRSAT RADARI"
    f_brand = _font(30)
    d.text((W - 50 - d.textlength(brand, font=f_brand), 48), brand, font=f_brand, fill=text_col)

    # Banner (varsa) alt bölümde, oranı korunarak
    banner_h = 0
    if banner_bytes:
        try:
            b = Image.open(io.BytesIO(banner_bytes)).convert("RGB")
            max_w, max_h = W - 100, 230
            scale = min(max_w / b.width, max_h / b.height, 2.5)
            nb = b.resize((max(1, int(b.width * scale)), max(1, int(b.height * scale))),
                          Image.LANCZOS)
            mask = Image.new("L", nb.size, 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, nb.width, nb.height], radius=18, fill=255)
            x = (W - nb.width) // 2
            y = H - 70 - nb.height
            img.paste(nb, (x, y), mask)
            banner_h = nb.height + 20
        except Exception as e:
            logger.debug(f"Banner eklenemedi: {e}")

    # Ana başlık: kampanya etiketi / kupon / başlık
    headline = labels[0] if labels else (f"KOD: {coupons[0]}" if coupons else "FIRSAT")
    headline = tr_upper(headline)
    f_head = _fit_font(d, headline, W - 100, 132, 56)
    f_title = _font(42, bold=False)
    max_lines = 2 if banner_h else 4
    title_lines = _wrap(d, title or "", f_title, W - 100, max_lines)
    block = f_head.size + 22 + (50 if len(labels) > 1 else 0) + 54 * len(title_lines) \
        + (92 if coupons and labels else 0)
    area_top, area_bottom = 110, H - 70 - banner_h
    y = max(area_top, area_top + (area_bottom - area_top - block) // 2)
    d.text((50, y), headline, font=f_head, fill=accent if platform != "hepsiburada" else text_col)
    y += f_head.size + 22

    # Diğer etiketler
    if len(labels) > 1:
        f_sub = _font(34)
        d.text((52, y), " • ".join(tr_upper(x) for x in labels[1:3]), font=f_sub, fill=text_col)
        y += 50

    # Kampanya başlığı
    for line in title_lines:
        d.text((52, y), line, font=f_title, fill=text_col)
        y += 54

    # Kupon kodu kutusu
    if coupons and labels:
        code = f"KOD: {coupons[0]}"
        f_code = _font(44)
        cw = d.textlength(code, font=f_code) + 60
        y += 10
        d.rounded_rectangle([50, y, 50 + cw, y + 72], radius=14, outline=accent, width=4)
        d.text((80, y + 10), code, font=f_code, fill=accent if platform != "hepsiburada" else text_col)

    # Alt bilgi
    f_foot = _font(28, bold=False)
    foot = config.CHANNEL_LINK
    d.text((W - 50 - d.textlength(foot, font=f_foot), H - 50), foot, font=f_foot,
           fill=(235, 235, 235))

    out = io.BytesIO()
    img.save(out, "JPEG", quality=92)
    return out.getvalue()


async def _download(url: str) -> bytes | None:
    if not url or not url.startswith("http"):
        return None
    try:
        async with httpx.AsyncClient(timeout=15, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0"}) as c:
            r = await c.get(url)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image"):
            return r.content
    except Exception as e:
        logger.debug(f"Banner indirilemedi {url}: {e}")
    return None


async def make_campaign_card(title: str, labels: list[str], coupons: list[str], platform: str,
                             banner_url: str = "", key: str = "") -> str | None:
    if Image is None:
        logger.warning("Pillow yüklü değil; kart görseli üretilemiyor (kurulum.bat'ı çalıştır)")
        return None
    banner = await _download(banner_url)
    data = await asyncio.to_thread(render_card, title, labels, coupons, platform, banner)
    name = "card_" + hashlib.sha1((key or title).encode()).hexdigest()[:12] + ".jpg"
    path = config.MEDIA_DIR / name
    path.write_bytes(data)
    return str(path)
