"""Yayıncı: onay modu / tam otomatik mod, fotoğraflı kart gönderimi."""
from __future__ import annotations

import html
import os
import re

from loguru import logger
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions
from telegram.constants import ParseMode

import config
import shortener
from database import db

CAPTION_LIMIT = 1024
TEXT_LIMIT = 4096


def visible_len(text: str) -> int:
    return len(html.unescape(re.sub(r"<[^>]+>", "", text)))


def _fill_links(text: str, links: list[str]) -> str:
    for i, url in enumerate(links):
        text = text.replace(f"{{LINK{i}}}", html.escape(url, quote=True))
    return text


class Publisher:
    def __init__(self, bot: Bot):
        self.bot = bot

    async def submit(self, post: dict) -> None:
        """Yeni yakalanan fırsatı moda göre yayınlar ya da onaya gönderir."""
        if await db.get_setting("is_paused") == "1":
            logger.info(f"Duraklatıldı, atlandı: {post.get('title')}")
            await db.log_event(post.get("kind", "deal"), "paused")
            return
        mode = await db.get_setting("publish_mode")
        await db.log_event(post.get("kind", "deal"), "captured")
        if mode == "auto":
            await self.publish(post)
        else:
            pid = await db.add_pending(post)
            await self.send_preview(pid, post)

    # ---------------------------------------------------------------- gönderim
    async def _send(self, chat_id, text: str, image: str, markup) -> None:
        if image and visible_len(text) <= CAPTION_LIMIT:
            try:
                if os.path.isfile(image):
                    with open(image, "rb") as f:
                        await self.bot.send_photo(chat_id, photo=f, caption=text,
                                                  parse_mode=ParseMode.HTML, reply_markup=markup)
                else:
                    await self.bot.send_photo(chat_id, photo=image, caption=text,
                                              parse_mode=ParseMode.HTML, reply_markup=markup)
                return
            except Exception as e:
                logger.warning(f"Fotoğraf gönderilemedi, metin olarak gönderiliyor: {e}")
        preview = LinkPreviewOptions(is_disabled=True)
        if image and image.startswith("http"):
            preview = LinkPreviewOptions(url=image, prefer_large_media=True, show_above_text=True)
        if visible_len(text) > TEXT_LIMIT:
            text = text[: TEXT_LIMIT - 20]
        await self.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML,
                                    reply_markup=markup, link_preview_options=preview)

    async def publish(self, post: dict) -> bool:
        meta = post.get("meta") or {}
        raw_links = [u for _, u in meta.get("links", [])]
        final_links = []
        for i, url in enumerate(raw_links):
            final_links.append(await shortener.shorten(
                url, post.get("platform", "other"),
                item_key=post.get("item_key", "") + ("" if i == 0 else f"#{i}"),
                title=post.get("title", "")))
        text = _fill_links(post["text"], final_links)
        btn_url = final_links[0] if final_links else None
        markup = None
        if btn_url and btn_url.startswith("http"):
            markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton(post.get("button_text") or "🛒 Fırsata Git", url=btn_url)]])
        try:
            await self._send(config.TARGET_CHANNEL_ID, text, post.get("image") or "", markup)
            await db.log_event(post.get("kind", "deal"), "published")
            logger.success(f"Kanala gönderildi: {post.get('title')}")
            return True
        except Exception as e:
            logger.exception(f"Kanala gönderim hatası: {e}")
            await db.log_event(post.get("kind", "deal"), "error")
            return False

    async def send_preview(self, pid: int, post: dict) -> None:
        meta = post.get("meta") or {}
        raw_links = [u for _, u in meta.get("links", [])]
        text = _fill_links(post["text"], raw_links)
        text = f"🕵️ <b>ONAY BEKLİYOR #{pid}</b>\n\n" + text
        kb = [[InlineKeyboardButton("✅ Kanala Yayınla", callback_data=f"pub:{pid}"),
               InlineKeyboardButton("❌ Reddet", callback_data=f"rej:{pid}")]]
        if raw_links and raw_links[0].startswith("http"):
            kb.insert(0, [InlineKeyboardButton(post.get("button_text") or "🛒 Fırsata Git",
                                               url=raw_links[0])])
        for admin in config.ADMIN_IDS:
            try:
                await self._send(admin, text, post.get("image") or "", InlineKeyboardMarkup(kb))
            except Exception as e:
                logger.warning(f"Önizleme gönderilemedi ({admin}): {e}")

    async def handle_decision(self, pid: int, approve: bool) -> str:
        p = await db.get_pending(pid)
        if not p:
            return "Kayıt bulunamadı."
        if p["status"] != "pending":
            return f"Bu gönderi zaten işlenmiş ({p['status']})."
        if not approve:
            await db.set_pending_status(pid, "rejected")
            await db.log_event(p.get("kind") or "deal", "rejected")
            return "❌ Reddedildi."
        ok = await self.publish(p)
        await db.set_pending_status(pid, "published" if ok else "error")
        return "✅ Kanala yayınlandı." if ok else "⚠️ Gönderim hatası, logu kontrol et."
