"""Kaynak indirim kanallarını Telethon (kullanıcı hesabı) ile gerçek zamanlı dinler."""
from __future__ import annotations

import asyncio
import re
import time

from loguru import logger
from telethon import TelegramClient, events
from telethon.errors import FloodWaitError
from telethon.tl.functions.channels import JoinChannelRequest

import config
from database import db
from pipeline import Pipeline

URL_IN_TEXT = re.compile(r"https?://|\b[a-z0-9-]+\.(com|tr|ly|gd|link|me)/", re.I)


class ChannelListener:
    def __init__(self, pipeline: Pipeline):
        self.pipeline = pipeline
        self.client = TelegramClient(str(config.BASE_DIR / config.SESSION_NAME),
                                     config.API_ID, config.API_HASH)
        self.sources: set[str] = set()
        self.processed = 0

    async def start(self) -> None:
        logger.info("Telethon oturumu açılıyor (ilk seferde telefon numarası ve kod istenir)...")
        await self.client.start()
        me = await self.client.get_me()
        logger.success(f"Telethon bağlandı: {me.first_name} (id={me.id})")
        await self.reload_sources(join=True)
        self.client.add_event_handler(self._on_message, events.NewMessage())

    async def stop(self) -> None:
        await self.client.disconnect()

    async def reload_sources(self, join: bool = False) -> None:
        self.sources = set(await db.active_sources())
        if join:
            for s in list(self.sources):
                await self.join(s)
        logger.info(f"Dinlenen kaynaklar: {', '.join(sorted(self.sources)) or '-'}")

    async def join(self, username: str) -> bool:
        target = username if username.lstrip("-").isdigit() else username.lstrip("@")
        try:
            entity = await self.client.get_entity(int(target) if target.lstrip("-").isdigit() else target)
            await self.client(JoinChannelRequest(entity))
            return True
        except FloodWaitError as e:
            logger.warning(f"Katılım için {e.seconds} sn beklemek gerekiyor: {username}")
        except Exception as e:
            logger.warning(f"Kanala katılınamadı ({username}): {e}")
        return False

    async def add_source(self, username: str) -> bool:
        username = username.strip().lstrip("@").lower()
        await db.add_source(username)
        self.sources.add(username)
        return await self.join(username)

    async def remove_source(self, username: str) -> bool:
        username = username.strip().lstrip("@").lower()
        self.sources.discard(username)
        return await db.remove_source(username)

    def _matches(self, chat) -> tuple[bool, str]:
        uname = (getattr(chat, "username", None) or "").lower()
        if uname and uname in self.sources:
            return True, uname
        cid = str(getattr(chat, "id", ""))
        for s in self.sources:
            if s.lstrip("-").isdigit() and (s == cid or s == f"-100{cid}"):
                return True, s
        return False, uname

    async def _on_message(self, event) -> None:
        try:
            chat = await event.get_chat()
            ok, uname = self._matches(chat)
            if not ok:
                return
            msg = event.message
            text, entity_urls = self._collect_urls(msg)
            if not entity_urls and not URL_IN_TEXT.search(text):
                # Bazı kanallar mesajı önce linksiz atıp "Fırsata Git" butonunu birkaç saniye
                # sonra düzenlemeyle ekliyor. Biraz bekleyip mesajı yeniden çekiyoruz.
                for delay in (6, 15):
                    await asyncio.sleep(delay)
                    fresh = await self.client.get_messages(chat, ids=msg.id)
                    if fresh is None:
                        break
                    text, entity_urls = self._collect_urls(fresh)
                    if entity_urls:
                        msg = fresh
                        logger.info(f"[{uname}] mesaj {msg.id}: link {delay} sn sonra bulundu")
                        break
                else:
                    logger.info(f"[{uname}] mesaj {msg.id}: link yok "
                                f"(markup={type(getattr(fresh, 'reply_markup', None)).__name__}, "
                                f"buttons={[type(getattr(b, 'type', b)).__name__ for r in (getattr(getattr(fresh, 'reply_markup', None), 'rows', None) or []) for b in r.buttons]})")

            image = ""
            if getattr(msg, "photo", None) is not None:
                path = config.MEDIA_DIR / f"{uname}_{msg.id}_{int(time.time())}.jpg"
                try:
                    image = await msg.download_media(file=str(path)) or ""
                except Exception as e:
                    logger.warning(f"Görsel indirilemedi: {e}")

            result = await self.pipeline.handle_text(text, entity_urls, image=image,
                                                     source=uname)
            self.processed += 1
            logger.info(f"[{uname}] mesaj {msg.id} -> {result}")
        except Exception as e:
            logger.exception(f"Mesaj işlenemedi: {e}")

    @staticmethod
    def _collect_urls(msg) -> tuple[str, list[str]]:
        """Mesaj metni + gizli metin linkleri + URL butonlarındaki linkler."""
        text = msg.message or ""
        urls: list[str] = []
        # Telethon sürümünden bağımsız: sınıf adları yerine özniteliklere bakıyoruz
        for ent in msg.entities or []:
            if getattr(ent, "url", None):                      # gizli metin linki
                urls.append(ent.url)
            elif type(ent).__name__ == "MessageEntityUrl":     # düz link
                urls.append(text[ent.offset: ent.offset + ent.length])
        for row in getattr(msg.reply_markup, "rows", None) or []:
            for b in getattr(row, "buttons", []) or []:
                # Eski tip: KeyboardButtonUrl.url — yeni tip (Telegram 2026): KeyboardInlineButton.type.url
                u = getattr(b, "url", None) or getattr(getattr(b, "type", None), "url", None)
                if isinstance(u, str) and u.startswith("http"):
                    urls.append(u)
        return text, urls

    async def run_until_disconnected(self):
        await self.client.run_until_disconnected()
