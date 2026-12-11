"""Yalnızca ADMIN_IDS kullanıcılarının kullanabildiği gerçek zamanlı yönetim komutları."""
from __future__ import annotations

import asyncio
from datetime import datetime
import html
import time

from loguru import logger
from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, LinkPreviewOptions, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes

import config
import shortener
from database import db

HELP = """<b>📟 Fırsat Radarı – Canlı Komutlar</b>

/panel veya /durum – <b>Canlı kontrol paneli</b> (butonlu, anlık yenilemeli)
/son – Son yakalanan ve paylaşılan ürünler
/mod oto | /mod onay – Yayın modu
/duraklat | /devam – Paylaşımı durdur / sürdür
/ekle &lt;link&gt; – Manuel ürün/kampanya paylaş
/depo_tara – Amazon Depo taramasını canlı çalıştır
/kupon_tara – Amazon/HB kupon taramasını canlı çalıştır
/migros_tara – Migros taramasını canlı çalıştır
/kaynaklar – Dinlenen kanallar
/kaynak_ekle @kanal | /kaynak_sil @kanal
/kisaltma ac | kapat – Link kısaltma
/istatistik – Son 24 saatin tıklama sayıları"""

BOT_COMMANDS = [
    BotCommand("panel", "Canlı kontrol paneli ve anlık durum"),
    BotCommand("son", "Son yakalanan fırsatları göster"),
    BotCommand("durum", "Detaylı sayaçlar ve tarayıcı durumu"),
    BotCommand("depo_tara", "Amazon Depo taramasını şimdi başlat"),
    BotCommand("kupon_tara", "Kupon taramasını şimdi başlat"),
    BotCommand("migros_tara", "Migros taramasını şimdi başlat"),
    BotCommand("ekle", "Manuel ürün linki paylaş"),
    BotCommand("kaynaklar", "Dinlenen kanalları listele"),
    BotCommand("duraklat", "Paylaşımı geçici durdur"),
    BotCommand("devam", "Paylaşımı devam ettir"),
    BotCommand("istatistik", "Son 24 saat link tıklamaları"),
    BotCommand("yardim", "Tüm komutları göster"),
]


def admin_only(func):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        user = update.effective_user
        if not user or user.id not in config.ADMIN_IDS:
            if update.effective_message:
                await update.effective_message.reply_text("⛔ Bu bot yalnızca yöneticiye açık.")
            return
        return await func(update, context)

    wrapper.__name__ = func.__name__
    return wrapper


class AdminBot:
    def __init__(self, app: Application, services: dict):
        """services: publisher, pipeline, listener, coupon_scanner, migros_tracker, depo_scanner, api_scanner"""
        self.app = app
        self.s = services
        self._scan_locks: dict[str, bool] = {}
        h = app.add_handler
        h(CommandHandler(["start", "yardim", "help"], admin_only(self.help)))
        h(CommandHandler(["panel", "durum", "canli"], admin_only(self.status)))
        h(CommandHandler("son", admin_only(self.recent_items)))
        h(CommandHandler("mod", admin_only(self.mode)))
        h(CommandHandler("kaynak_ekle", admin_only(self.add_source)))
        h(CommandHandler("kaynak_sil", admin_only(self.remove_source)))
        h(CommandHandler("kaynaklar", admin_only(self.sources)))
        h(CommandHandler("ekle", admin_only(self.add_link)))
        h(CommandHandler("migros_tara", admin_only(self.migros_scan)))
        h(CommandHandler("kupon_tara", admin_only(self.coupon_scan)))
        h(CommandHandler("depo_tara", admin_only(self.depo_scan)))
        h(CommandHandler("duraklat", admin_only(self.pause)))
        h(CommandHandler("devam", admin_only(self.resume)))
        h(CommandHandler("kisaltma", admin_only(self.shortener_toggle)))
        h(CommandHandler("istatistik", admin_only(self.stats)))
        h(CallbackQueryHandler(self.on_decision, pattern=r"^(pub|rej):\d+$"))
        h(CallbackQueryHandler(self.on_panel_action, pattern=r"^ctl:"))

    async def register_commands(self) -> None:
        try:
            await self.app.bot.set_my_commands(BOT_COMMANDS)
        except Exception as e:
            logger.warning(f"Komut menüsü kaydedilemedi: {e}")

    async def _recent_seen(self, limit: int = 5) -> list[dict]:
        if not db.conn:
            return []
        async with db.conn.execute(
            "SELECT platform, title, price, created_at FROM seen_items ORDER BY id DESC LIMIT ?",
            (limit,),
        ) as cur:
            return [dict(r) for r in await cur.fetchall()]

    async def _build_live_panel(self) -> tuple[str, InlineKeyboardMarkup]:
        c = await db.today_counts()
        mode = await db.get_setting("publish_mode") or "auto"
        paused = (await db.get_setting("is_paused")) == "1"
        short = (await db.get_setting("shortener_enabled")) == "1"
        src = await db.active_sources()
        recent = await self._recent_seen(5)
        ms, cs = self.s["migros_tracker"], self.s["coupon_scanner"]

        def g(k: str) -> int:
            return c.get(k, 0)

        state_icon = "⏸️ DURAKLATILDI" if paused else "🟢 CANLI ÇALIŞIYOR"
        mode_label = "Otomatik" if mode == "auto" else "Onaylı"
        now_str = datetime.now().strftime("%H:%M:%S")
        active_scans = [k for k, v in self._scan_locks.items() if v]
        scan_line = f"\n⚡ Aktif tarama: <b>{', '.join(active_scans)}</b>" if active_scans else ""

        txt = (
            f"📟 <b>Fırsat Radarı Canlı Panel</b>  <i>({now_str})</i>\n"
            f"Durum: <b>{state_icon}</b> • Mod: <b>{mode_label}</b>\n"
            f"Kısaltma: {'Açık' if short else 'Kapalı'} • Kaynak kanal: <b>{len(src)}</b> • "
            f"Oturum mesajı: <b>{self.s['listener'].processed}</b>{scan_line}\n\n"
            "<b>📊 Son 24 Saat Özeti</b>\n"
            f"• Ürün: {g('deal:captured')} yakalandı / <b>{g('deal:published')} yayınlandı</b>\n"
            f"• Kupon: {g('coupon:captured')} yakalandı / <b>{g('coupon:published')} yayınlandı</b>\n"
            f"• Amazon Depo: {g('depo:captured')} yakalandı / <b>{g('depo:published')} yayınlandı</b>\n"
            f"• Migros: {g('migros:captured')} yakalandı / <b>{g('migros:published')} yayınlandı</b>\n"
            f"• Reddedilen: {sum(v for k, v in c.items() if k.endswith(':rejected'))} • "
            f"Hata: {sum(v for k, v in c.items() if k.endswith(':error'))}\n"
        )

        if cs.last_run or ms.last_run:
            parts = []
            if cs.last_run:
                parts.append(f"Kupon {cs.last_run:%H:%M}")
            if ms.last_run:
                parts.append(f"Migros {ms.last_run:%H:%M}")
            txt += f"<i>Son tarama: {' • '.join(parts)}</i>\n"

        if recent:
            txt += "\n<b>🔥 Son İşlenen 5 Ürün</b>\n"
            for r in recent:
                t = html.escape((r.get("title") or "Başlıksız")[:48])
                pr = f" ({r['price']:g}₺)" if r.get("price") else ""
                plat = html.escape(r.get("platform") or "-")
                tm = (r.get("created_at") or "")[11:19]
                txt += f"• <code>{tm}</code> [{plat}] {t}{pr}\n"

        kb = InlineKeyboardMarkup([
            [
                InlineKeyboardButton("🔄 Canlı Yenile", callback_data="ctl:refresh"),
                InlineKeyboardButton("▶️ Devam Et" if paused else "⏸️ Duraklat", callback_data="ctl:toggle_pause"),
            ],
            [
                InlineKeyboardButton(
                    f"🔀 Mod: {'Onaya Geç' if mode == 'auto' else 'Otomatiğe Geç'}",
                    callback_data="ctl:toggle_mode",
                ),
                InlineKeyboardButton("📡 Kaynaklar", callback_data="ctl:sources"),
            ],
            [
                InlineKeyboardButton("📦 Depo Tara", callback_data="ctl:scan_depo"),
                InlineKeyboardButton("🎟️ Kupon Tara", callback_data="ctl:scan_coupon"),
                InlineKeyboardButton("🛒 Migros", callback_data="ctl:scan_migros"),
            ],
        ])
        return txt, kb

    async def _run_live_scan(self, target_msg, key: str, label: str, coro_fn) -> None:
        if self._scan_locks.get(key):
            await target_msg.reply_text(f"⚡ {label} zaten şu an çalışıyor, lütfen bitmesini bekleyin.")
            return
        self._scan_locks[key] = True
        started = time.monotonic()
        status_msg = await target_msg.reply_text(f"⏳ <b>{label}</b> başlatıldı... <i>(0 sn)</i>", parse_mode=ParseMode.HTML)
        done = asyncio.Event()

        async def ticker():
            while not done.is_set():
                await asyncio.sleep(4)
                if done.is_set():
                    break
                elapsed = int(time.monotonic() - started)
                try:
                    await status_msg.edit_text(
                        f"⏳ <b>{label}</b> devam ediyor... <i>({elapsed} sn geçti)</i>",
                        parse_mode=ParseMode.HTML,
                    )
                except Exception:
                    pass

        tick_task = asyncio.create_task(ticker())
        try:
            count = await coro_fn()
            done.set()
            await tick_task
            elapsed = round(time.monotonic() - started, 1)
            await status_msg.edit_text(
                f"✅ <b>{label} tamamlandı!</b>\n"
                f"• Süre: <b>{elapsed} sn</b>\n"
                f"• İşlenen / Paylaşılan: <b>{count}</b>",
                parse_mode=ParseMode.HTML,
            )
        except Exception as e:
            done.set()
            await tick_task
            logger.exception(f"{label} hatası")
            await status_msg.edit_text(
                f"❌ <b>{label} sırasında hata:</b> <code>{html.escape(str(e)[:180])}</code>",
                parse_mode=ParseMode.HTML,
            )
        finally:
            self._scan_locks[key] = False

    async def help(self, update: Update, context):
        await update.message.reply_text(HELP, parse_mode=ParseMode.HTML)

    async def recent_items(self, update: Update, context):
        rows = await self._recent_seen(10)
        if not rows:
            return await update.message.reply_text("Henüz kayıtlı ürün yok.")
        lines = ["<b>🔥 Son Yakalanan 10 Ürün</b>\n"]
        for i, r in enumerate(rows, 1):
            t = html.escape((r.get("title") or "Başlıksız")[:60])
            pr = f" — <b>{r['price']:g}₺</b>" if r.get("price") else ""
            plat = html.escape(r.get("platform") or "-")
            tm = (r.get("created_at") or "")[11:19]
            lines.append(f"{i}. <code>{tm}</code> [{plat}] {t}{pr}")
        await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)

    async def mode(self, update: Update, context):
        arg = (context.args[0].lower() if context.args else "")
        if arg in ("oto", "auto", "otomatik"):
            await db.set_setting("publish_mode", "auto")
            await update.message.reply_text("🚀 Tam otomatik mod: fırsatlar doğrudan kanala gidecek.")
        elif arg in ("onay", "approval"):
            await db.set_setting("publish_mode", "approval")
            await update.message.reply_text("🕵️ Onay modu: fırsatlar önce sana gelecek.")
        else:
            cur = await db.get_setting("publish_mode")
            await update.message.reply_text(f"Şu anki mod: {cur}\nKullanım: /mod oto veya /mod onay")

    async def add_source(self, update: Update, context):
        if not context.args:
            return await update.message.reply_text("Kullanım: /kaynak_ekle @kanaladi")
        name = context.args[0].strip().lstrip("@").lower()
        if name.startswith("https://t.me/") or name.startswith("t.me/"):
            name = name.split("t.me/", 1)[1].split("/")[0]
        if "@" + name == config.TARGET_CHANNEL_ID.lower():
            return await update.message.reply_text("Kendi kanalını kaynak olarak ekleyemezsin.")
        joined = await self.s["listener"].add_source(name)
        await update.message.reply_text(
            f"✅ @{name} eklendi ve anında dinlenmeye başlandı." if joined
            else f"⚠️ @{name} listeye eklendi ama kanala katılınamadı (kullanıcı adını kontrol et).")

    async def remove_source(self, update: Update, context):
        if not context.args:
            return await update.message.reply_text("Kullanım: /kaynak_sil @kanaladi")
        ok = await self.s["listener"].remove_source(context.args[0])
        await update.message.reply_text("🗑️ Çıkarıldı." if ok else "Bu kanal listede yok.")

    async def sources(self, update: Update, context):
        src = await db.active_sources()
        txt = "\n".join(f"• @{s}" for s in src) or "Henüz kaynak yok."
        await update.message.reply_text(f"📡 Dinlenen kanallar ({len(src)}):\n{txt}")

    async def add_link(self, update: Update, context):
        text = update.message.text.partition(" ")[2].strip()
        if not text:
            return await update.message.reply_text("Kullanım: /ekle <amazon/hb/migros linki> [açıklama]")
        msg = await update.message.reply_text("⏳ Link inceleniyor ve hazırlanıyor...")
        res = await self.s["pipeline"].handle_text(text, force=True)
        await msg.edit_text(f"✅ Sonuç: {res}")

    async def migros_scan(self, update: Update, context):
        await self._run_live_scan(update.message, "migros", "Migros Taraması", self.s["migros_tracker"].scan_once)

    async def coupon_scan(self, update: Update, context):
        await self._run_live_scan(update.message, "kupon", "Amazon/HB Kupon Taraması", self.s["coupon_scanner"].scan_once)

    async def depo_scan(self, update: Update, context):
        from amazon_api import api as amazon_api
        fn = self.s["api_scanner"].scan_once if amazon_api.configured else self.s["depo_scanner"].scan_once
        await self._run_live_scan(update.message, "depo", "Amazon Depo Taraması", fn)

    async def pause(self, update: Update, context):
        await db.set_setting("is_paused", "1")
        await update.message.reply_text("⏸️ Paylaşım anında duraklatıldı.")

    async def resume(self, update: Update, context):
        await db.set_setting("is_paused", "0")
        await update.message.reply_text("▶️ Paylaşım kaldığı yerden devam ediyor.")

    async def shortener_toggle(self, update: Update, context):
        arg = (context.args[0].lower() if context.args else "")
        if arg in ("ac", "aç", "on"):
            await db.set_setting("shortener_enabled", "1")
            await update.message.reply_text(f"🔗 Kısaltma açık ({config.SHORTENER_PROVIDER}).")
        elif arg in ("kapat", "off"):
            await db.set_setting("shortener_enabled", "0")
            await update.message.reply_text("🔗 Kısaltma kapalı.")
        else:
            cur = await db.get_setting("shortener_enabled")
            await update.message.reply_text(
                f"Kısaltma: {'açık' if cur == '1' else 'kapalı'}\nKullanım: /kisaltma ac | kapat")

    async def stats(self, update: Update, context):
        msg = await update.message.reply_text("⏳ Tıklama sayıları canlı çekiliyor...")
        links = await shortener.refresh_stats(24)
        if not links:
            return await msg.edit_text("Son 24 saatte kısaltılmış link yok.")
        total = sum(l.get("clicks") or 0 for l in links)
        lines = [f"📊 <b>Son 24 saat</b> – {len(links)} link, toplam {total} tıklama\n"]
        for i, l in enumerate(links[:10], 1):
            t = html.escape((l.get("title") or l.get("short_url"))[:60])
            lines.append(f"{i}. <b>{l.get('clicks') or 0}</b> tık – {t}\n   {l['short_url']}")
        await msg.edit_text(
            "\n".join(lines),
            parse_mode=ParseMode.HTML,
            link_preview_options=LinkPreviewOptions(is_disabled=True),
        )

    async def status(self, update: Update, context):
        txt, kb = await self._build_live_panel()
        await update.message.reply_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)

    async def on_panel_action(self, update: Update, context):
        q = update.callback_query
        if not q.from_user or q.from_user.id not in config.ADMIN_IDS:
            return await q.answer("Yetkin yok.", show_alert=True)
        act = q.data.split(":", 1)[1]

        if act == "toggle_pause":
            paused = (await db.get_setting("is_paused")) == "1"
            await db.set_setting("is_paused", "0" if paused else "1")
            await q.answer("▶️ Devam ediyor" if paused else "⏸️ Duraklatıldı")
        elif act == "toggle_mode":
            cur = await db.get_setting("publish_mode") or "auto"
            nxt = "approval" if cur == "auto" else "auto"
            await db.set_setting("publish_mode", nxt)
            await q.answer("🕵️ Onay moduna geçildi" if nxt == "approval" else "🚀 Otomatik moda geçildi")
        elif act == "sources":
            src = await db.active_sources()
            await q.answer(f"{len(src)} aktif kanal")
            txt_src = "\n".join(f"• @{s}" for s in src) or "Henüz kaynak yok."
            await q.message.reply_text(f"📡 <b>Dinlenen Kanallar ({len(src)}):</b>\n{txt_src}", parse_mode=ParseMode.HTML)
            return
        elif act in ("scan_depo", "scan_coupon", "scan_migros"):
            await q.answer("Tarama başlatılıyor...")
            if act == "scan_depo":
                from amazon_api import api as amazon_api
                fn = self.s["api_scanner"].scan_once if amazon_api.configured else self.s["depo_scanner"].scan_once
                asyncio.create_task(self._run_live_scan(q.message, "depo", "Amazon Depo Taraması", fn))
            elif act == "scan_coupon":
                asyncio.create_task(self._run_live_scan(q.message, "kupon", "Kupon Taraması", self.s["coupon_scanner"].scan_once))
            elif act == "scan_migros":
                asyncio.create_task(self._run_live_scan(q.message, "migros", "Migros Taraması", self.s["migros_tracker"].scan_once))
            return
        else:
            await q.answer("Güncellendi")

        txt, kb = await self._build_live_panel()
        try:
            await q.edit_message_text(txt, parse_mode=ParseMode.HTML, reply_markup=kb)
        except BadRequest:
            pass

    async def on_decision(self, update: Update, context):
        q = update.callback_query
        if not q.from_user or q.from_user.id not in config.ADMIN_IDS:
            return await q.answer("Yetkin yok.", show_alert=True)
        action, pid = q.data.split(":")
        await q.answer("İşleniyor...")
        msg = await self.s["publisher"].handle_decision(int(pid), action == "pub")
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        try:
            await q.message.reply_text(f"#{pid}: {msg}")
        except Exception as e:
            logger.warning(f"Karar yanıtı gönderilemedi: {e}")
