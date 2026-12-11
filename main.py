"""Fırsat Radarı – giriş noktası.

Telethon dinleyici + python-telegram-bot yönetim botu + Migros/kupon tarayıcıları
tek asyncio döngüsünde çalışır. Ctrl+C ile temiz kapanır.
"""
from __future__ import annotations

import asyncio
import sys
import time

from loguru import logger
from telegram.ext import Application

import config
from admin_bot import AdminBot
from channel_listener import ChannelListener
from coupon_tracker import CouponScanner
from database import db
from amazon_api import api as amazon_api
from amazon_api_scanner import AmazonAPIScanner
from amazon_depo import DepoScanner
from migros_tracker import MigrosTracker
from pipeline import Pipeline
from publisher import Publisher

logger.remove()
logger.add(sys.stderr, level="INFO",
           format="<green>{time:HH:mm:ss}</green> | <level>{level: <7}</level> | {message}")
logger.add(config.LOG_DIR / "firsat_radari_{time:YYYY-MM-DD}.log", level="DEBUG",
           rotation="00:00", retention="7 days", encoding="utf-8")


async def housekeeping() -> None:
    """2 günden eski indirilmiş görselleri siler."""
    while True:
        try:
            cutoff = time.time() - 2 * 86400
            for f in config.MEDIA_DIR.glob("*"):
                if f.is_file() and f.stat().st_mtime < cutoff:
                    f.unlink(missing_ok=True)
        except Exception as e:
            logger.warning(f"Temizlik hatası: {e}")
        await asyncio.sleep(6 * 3600)


async def main() -> None:
    problems = config.validate()
    if problems:
        for p in problems:
            logger.error(f"ayarlar.txt sorunu: {p}")
        logger.error("ayarlar.txt dosyasını düzeltip tekrar başlat.")
        return

    await db.connect()
    app = Application.builder().token(config.BOT_TOKEN).build()
    publisher = Publisher(app.bot)
    pipeline = Pipeline(publisher)
    listener = ChannelListener(pipeline)
    coupon_scanner = CouponScanner(pipeline.handle_campaign)
    migros_tracker = MigrosTracker(pipeline.handle_migros)
    depo_scanner = DepoScanner(pipeline.handle_depo, db.is_seen)
    api_scanner = AmazonAPIScanner(pipeline)
    admin_ui = AdminBot(app, {
        "publisher": publisher, "pipeline": pipeline, "listener": listener,
        "coupon_scanner": coupon_scanner, "migros_tracker": migros_tracker,
        "depo_scanner": depo_scanner, "api_scanner": api_scanner,
    })

    # 1) Telethon (ilk çalıştırmada terminalden giriş ister)
    await listener.start()

    # 2) Yönetim botu
    await app.initialize()
    await app.start()
    await app.updater.start_polling(drop_pending_updates=True)
    await admin_ui.register_commands()
    me = await app.bot.get_me()
    logger.success(f"Yönetim botu hazır: @{me.username}")

    tasks = [asyncio.create_task(housekeeping(), name="housekeeping")]
    if config.ENABLE_COUPON_SCANNER:
        tasks.append(asyncio.create_task(coupon_scanner.run_forever(), name="coupons"))
    if amazon_api.configured:
        logger.success("Amazon Creators API etkin: fırsat + Depo taraması resmi API ile yapılacak")
        tasks.append(asyncio.create_task(api_scanner.run_forever(), name="amazon_api"))
    elif config.ENABLE_DEPO_SCANNER:
        logger.info("Amazon Creators API anahtarı yok; Depo için sayfa taraması kullanılıyor")
        tasks.append(asyncio.create_task(depo_scanner.run_forever(), name="depo"))
    if config.ENABLE_MIGROS_SCANNER:
        tasks.append(asyncio.create_task(migros_tracker.run_forever(), name="migros"))

    mode = await db.get_setting("publish_mode")
    for admin in config.ADMIN_IDS:
        try:
            await app.bot.send_message(
                admin, f"✅ Fırsat Radarı çalışıyor.\nMod: {mode}\nKomutlar için /yardim")
        except Exception as e:
            logger.warning(f"Admin'e başlangıç mesajı gönderilemedi ({admin}): {e}. "
                           "Bota Telegram'dan bir kez /start yazman gerekebilir.")

    try:
        await listener.run_until_disconnected()
    finally:
        logger.info("Kapatılıyor...")
        for t in tasks:
            t.cancel()
        try:
            await app.updater.stop()
            await app.stop()
            await app.shutdown()
        except Exception:
            pass
        await listener.stop()
        await db.close()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Durduruldu (Ctrl+C).")
