#!/usr/bin/env python3
"""Telegram downloader bot: link in, video/audio/image out.

Modes:
  - webhook (production on Render): set BOT_TOKEN + WEBHOOK_URL (or RENDER_EXTERNAL_URL) + PORT
  - polling (local test): set BOT_TOKEN only, run `python bot.py --poll`
"""
import asyncio
import logging
import os
import re
import shutil
import sys
import tempfile
import uuid

import yt_dlp
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("dlbot")

BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
MAX_BYTES = 49 * 1024 * 1024  # stay under Telegram's 50 MB bot limit

URL_RE = re.compile(r"https?://\S+", re.I)
IMG_EXT_RE = re.compile(r"\.(jpe?g|png|gif|webp|bmp)(\?\S*)?$", re.I)

# short token -> url, survives only while the process is up (fine for free tier)
PENDING: dict[str, str] = {}

HELP_TEXT = (
    "ابعتلي لينك فيديو أو أغنية أو صورة من أي موقع وأنا أحمّلهولك.\n\n"
    "- فيديو: تختار الجودة (720 أو 480 أو أقل).\n"
    "- صوت: MP3.\n"
    "- صورة: بتتبعت على طول.\n\n"
    "أقصى حجم 50 ميجا (حد تليجرام). لو الفيديو أكبر، اختار جودة أقل.\n"
    "مفيش تحميل من مواقع مدفوعة أو محمية."
)


def extract_url(text: str) -> str | None:
    m = URL_RE.search(text or "")
    return m.group(0) if m else None


def ytdlp_info(url: str) -> dict:
    opts = {"quiet": True, "no_warnings": True, "noplaylist": True,
            "skip_download": True}
    with yt_dlp.YoutubeDL(opts) as ydl:
        return ydl.extract_info(url, download=False)


def pick_has_video(info: dict) -> bool:
    fmts = info.get("formats") or []
    if any(f.get("vcodec") not in (None, "none") for f in fmts):
        return True
    return info.get("ext") in ("mp4", "webm", "mkv", "mov") or bool(info.get("duration"))


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("أهلاً 👋\n\n" + HELP_TEXT)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    url = extract_url(msg.text)
    if not url:
        await msg.reply_text("ابعتلي لينك يبدأ بـ http أو https 🙂")
        return

    await ctx.bot.send_chat_action(msg.chat_id, ChatAction.TYPING)

    # direct image file
    if IMG_EXT_RE.search(url):
        try:
            await msg.reply_photo(url, caption="📷 اتفضل")
        except Exception:
            await msg.reply_document(url, caption="📷 اتفضل")
        return

    try:
        info = await asyncio.to_thread(ytdlp_info, url)
    except Exception as e:
        log.warning("info failed for %s: %s", url, e)
        await msg.reply_text(
            "مقدرتش أقرأ اللينك ده 😕 يمكن الموقع مش مدعوم، أو المحتوى خاص "
            "أو مدفوع. جرّب لينك تاني.")
        return

    if info.get("_type") == "playlist" or (info.get("entries") and not info.get("formats")):
        await msg.reply_text("ده لينك قائمة تشغيل كاملة. ابعتلي لينك فيديو واحد منها.")
        return

    title = (info.get("title") or "الملف").strip()[:120]
    token = uuid.uuid4().hex[:8]
    PENDING[token] = url

    if pick_has_video(info):
        kb = [[InlineKeyboardButton("🎬 فيديو 720p", callback_data=f"v720:{token}"),
               InlineKeyboardButton("🎬 فيديو 480p", callback_data=f"v480:{token}")],
              [InlineKeyboardButton("🎬 أقل جودة", callback_data=f"vlow:{token}"),
               InlineKeyboardButton("🎵 صوت MP3", callback_data=f"mp3:{token}")]]
        await msg.reply_text(f"📹 {title}\n\nاختار اللي تحبه:",
                             reply_markup=InlineKeyboardMarkup(kb))
    else:
        kb = [[InlineKeyboardButton("🎵 صوت MP3", callback_data=f"mp3:{token}")]]
        await msg.reply_text(f"🎵 {title}\n\nاضغط للتحميل:",
                             reply_markup=InlineKeyboardMarkup(kb))


def format_selector(choice: str) -> tuple[str, list]:
    if choice == "v720":
        return ("bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo[height<=720]+bestaudio/"
                "best[height<=720]/best"), []
    if choice == "v480":
        return ("bestvideo[height<=480][ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo[height<=480]+bestaudio/"
                "best[height<=480]/best"), []
    if choice == "vlow":
        return ("worstvideo[ext=mp4]+worstaudio/worstvideo+worstaudio/"
                "worst"), []
    # mp3
    return "bestaudio/best", [{
        "key": "FFmpegExtractAudio",
        "preferredcodec": "mp3",
        "preferredquality": "192",
    }]


def download(url: str, choice: str, dest_dir: str) -> str:
    fmt, post = format_selector(choice)
    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "outtmpl": os.path.join(dest_dir, "%(title).80s.%(ext)s"),
        "format": fmt,
        "postprocessors": post,
        "merge_output_format": "mp4" if choice.startswith("v") else None,
        "max_filesize": MAX_BYTES,
        "socket_timeout": 30,
        "retries": 3,
    }
    opts = {k: v for k, v in opts.items() if v is not None}
    with yt_dlp.YoutubeDL(opts) as ydl:
        ydl.download([url])
    files = [os.path.join(dest_dir, f) for f in os.listdir(dest_dir)]
    if not files:
        raise RuntimeError("no file produced")
    return max(files, key=os.path.getsize)


async def on_choice(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    try:
        choice, token = q.data.split(":", 1)
    except ValueError:
        return
    url = PENDING.pop(token, None)
    if not url:
        await q.edit_message_text("الطلب ده انتهى (البوت اتشغّل من جديد). ابعت اللينك تاني 🙂")
        return

    label = {"v720": "فيديو 720p", "v480": "فيديو 480p",
             "vlow": "أقل جودة", "mp3": "صوت MP3"}.get(choice, choice)
    await q.edit_message_text(f"⏳ بحمّل: {label} ...")

    dest = tempfile.mkdtemp(prefix="dl_")
    try:
        path = await asyncio.to_thread(download, url, choice, dest)
        size = os.path.getsize(path)
        if size > MAX_BYTES:
            await q.edit_message_text(
                f"الملف طلع {size // (1024*1024)} ميجا، أكبر من حد تليجرام "
                "(50 ميجا). ابعت اللينك تاني واختار جودة أقل.")
            return
        await ctx.bot.send_chat_action(q.message.chat_id, ChatAction.UPLOAD_VIDEO)
        fname = os.path.basename(path)
        if choice == "mp3":
            await q.message.reply_audio(open(path, "rb"), filename=fname, title=fname)
        else:
            try:
                await q.message.reply_video(open(path, "rb"), filename=fname,
                                            supports_streaming=True)
            except Exception:
                await q.message.reply_document(open(path, "rb"), filename=fname)
        await q.edit_message_text(f"✅ اتفضل: {label}")
    except yt_dlp.utils.DownloadError as e:
        err = str(e)
        log.warning("download failed %s %s: %s", url, choice, err)
        if "File is larger than max-filesize" in err:
            await q.edit_message_text(
                "الجودة دي أكبر من 50 ميجا. ابعت اللينك تاني واختار جودة أقل.")
        else:
            await q.edit_message_text(
                "التحميل فشل 😕 يمكن الموقع رافض أو المحتوى محمي. جرّب لينك تاني.")
    except Exception as e:
        log.exception("unexpected error")
        await q.edit_message_text("حصل خطأ غير متوقع. جرّب تاني.")
    finally:
        shutil.rmtree(dest, ignore_errors=True)


def main():
    if not BOT_TOKEN:
        sys.exit("BOT_TOKEN env var is required")
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler(["start", "help"], cmd_start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(CallbackQueryHandler(on_choice))

    if "--poll" in sys.argv:
        log.info("starting in polling mode")
        app.run_polling()
    else:
        base = (os.environ.get("WEBHOOK_URL")
                or os.environ.get("RENDER_EXTERNAL_URL", "")).rstrip("/")
        port = int(os.environ.get("PORT", "10000"))
        if not base:
            sys.exit("WEBHOOK_URL or RENDER_EXTERNAL_URL is required for webhook mode")
        log.info("starting webhook on port %s, url %s", port, base)
        app.run_webhook(listen="0.0.0.0", port=port,
                        webhook_url=f"{base}/{BOT_TOKEN}",
                        url_path=BOT_TOKEN,
                        allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
