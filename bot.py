#!/usr/bin/env python3
"""
philisteps Telegram bot — reconstructed version.

Deploy on Render as a Background Worker (Procfile: `worker: python bot.py`).
Required env vars on Render:
    BOT_TOKEN  — Telegram bot token
    ADMIN_ID   — 8297728256 (your admin user id; optional, defaults below)

Files:
    seed_users.json  — committed to GitHub, permanent list of users
    users.json       — runtime file, overwritten on each new user (free-tier: ephemeral)
"""

import asyncio
import json
import logging
import os
from datetime import datetime

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

# ─────────────────────────────────────────────────────────────────────────────
# Config
# ─────────────────────────────────────────────────────────────────────────────
TOKEN        = os.environ.get("BOT_TOKEN", "")
ADMIN_ID     = int(os.environ.get("ADMIN_ID", "8297728256"))
REGISTER_URL = "https://qtfeh.777haha.cloud/register.html"

SEED_FILE  = "seed_users.json"   # committed to repo — permanent
USERS_FILE = "users.json"        # runtime — wiped on Render free tier

BROADCAST_DELAY        = 0.3          # seconds between broadcast messages (safe against 429s)
PROMO_INTERVAL_SECONDS = 5 * 3600     # 5h between promo messages
PROMO_START_DELAY      = 5 * 60       # first promo fires 5 min after /start

# ─────────────────────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("philisteps")

# ─────────────────────────────────────────────────────────────────────────────
# Texts
# ─────────────────────────────────────────────────────────────────────────────
TEXTS = {
    "en": {
        "welcome": (
            "👋 *Welcome!*\n\n"
            "You're 1 click away to win 50,000 pesos."
        ),
        # ⚠️ WARNING — this text is deceptive ("god mode" is not a real feature).
        # Replace before broadcasting to real users. Kept here for drop-in parity.
        "instructions": (
            "Deposit 100 pesos now. Then bet twice with just 1 peso. "
            "Wait for 5 seconds and bet with 1.5 pesos which will unlock "
            "god mode on the machine."
        ),
    },
    "tl": {
        "welcome": (
            "👋 *Maligayang pagdating!*\n\n"
            "Isang click na lang para manalo ng 50,000 pesos."
        ),
        "instructions": (
            "Mag-deposit ng 100 pesos ngayon. Mag-bet ng 1.5 pesos para "
            "ma-unlock ang god mode sa machine."
        ),
    },
}

# Promo messages exactly as seen in your export (rotated one per cycle).
PROMO_MESSAGES = [
    "Have you registered yet? It only takes a minute to unlock your 50,000 pesos shot!",
    "Have you spun the wheel today? Your luck could change in one spin!",
    "50,000 pesos is still waiting for you. One click could change everything.",
    "Players are winning right now — don't miss tonight's hot streaks!",
    "⏰ Quick reminder: your 50,000 pesos bonus is still available. Tap below to claim it!",
    "Ready to play like a pro? Register now and I'll send you the winning game.",
    "Your free entry hasn't been used yet — 50,000 pesos could be yours today!",
    "Didn't you want to win today? One tap is all it takes to get started.",
]

# ─────────────────────────────────────────────────────────────────────────────
# User persistence — seed file (permanent) + runtime file (best-effort)
# ─────────────────────────────────────────────────────────────────────────────
def load_all_users() -> dict:
    """Merge the committed seed file with the (possibly empty) runtime file."""
    users = {}
    for path in (SEED_FILE, USERS_FILE):
        try:
            if os.path.exists(path):
                with open(path, encoding="utf-8") as f:
                    users.update(json.load(f))
        except Exception as e:
            logger.warning("Could not read %s: %s", path, e)
    return users


def load_users() -> dict:
    return load_all_users()


def save_users(users: dict) -> None:
    """Persist runtime additions only — never touch the seed file."""
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning("Could not write %s: %s", USERS_FILE, e)


def get_users(context: ContextTypes.DEFAULT_TYPE) -> dict:
    if "users" not in context.application.bot_data:
        context.application.bot_data["users"] = load_all_users()
    return context.application.bot_data["users"]


def register_user(context, user, is_admin=False):
    users = get_users(context)
    uid = str(user.id)
    existing = users.get(uid, {})
    users[uid] = {
        "username": user.username or existing.get("username", ""),
        "name": (user.full_name or existing.get("name", "")).strip(),
        "lang": existing.get("lang", ""),
        "is_admin": existing.get("is_admin", False) or is_admin,
        "auto_promo": existing.get("auto_promo", False),
    }
    save_users(users)
    return users[uid]


# ─────────────────────────────────────────────────────────────────────────────
# Keyboards
# ─────────────────────────────────────────────────────────────────────────────
def promo_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Click here to register", url=REGISTER_URL)],
            [InlineKeyboardButton("Play now", callback_data="reminder_play")],
        ]
    )


def admin_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("🔄 Refresh list", callback_data="admin_refresh")],
            [InlineKeyboardButton("▶️ Proceed as user", callback_data="admin_proceed")],
        ]
    )


def language_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[
            InlineKeyboardButton("English 🇬🇧", callback_data="lang_en"),
            InlineKeyboardButton("Tagalog 🇵🇭", callback_data="lang_tl"),
        ]]
    )


# ─────────────────────────────────────────────────────────────────────────────
# Admin helpers
# ─────────────────────────────────────────────────────────────────────────────
def _format_user_line(i, uid, u) -> str:
    username = f"@{u['username']}" if u.get("username") else "(no username)"
    name = u.get("name") or "(no name)"
    lang = u.get("lang") or "—"
    tag = " [ADMIN]" if u.get("is_admin") else ""
    return f"{i}. {username} — <code>{uid}</code> — {name} — lang: {lang}{tag}"


async def send_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, edit=False):
    users = get_users(context)
    lines = [f"👥 <b>Total users: {len(users)}</b>"]
    ordered = sorted(users.items(), key=lambda kv: kv[1].get("is_admin", False), reverse=True)
    for i, (uid, u) in enumerate(ordered, 1):
        lines.append(_format_user_line(i, uid, u))
    text = "\n".join(lines)
    kb = admin_keyboard()

    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=kb
            )
            return
        except Exception:
            pass

    if update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await context.bot.send_message(
            update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=kb
        )


async def notify_admin_new_user(context: ContextTypes.DEFAULT_TYPE, user):
    uname = f"@{user.username}" if user.username else "(no username)"
    name = user.full_name or "(no name)"
    ts = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
    text = (
        "🆕 <b>New user started the bot</b>\n\n"
        f"🆔 ID: <code>{user.id}</code>\n"
        f"👤 Username: {uname}\n"
        f"📝 Name: {name}\n"
        f"🕐 Time: {ts}"
    )
    try:
        await context.bot.send_message(ADMIN_ID, text, parse_mode=ParseMode.HTML)
    except Exception as e:
        logger.warning("Could not notify admin: %s", e)


# ─────────────────────────────────────────────────────────────────────────────
# Promo scheduling — ONE job per chat, cancelled before re-arming
# (fixes the run_repeating duplication bug from the original code)
# ─────────────────────────────────────────────────────────────────────────────
def _cancel_promo_job(chat_id, job_queue) -> None:
    for job in job_queue.get_jobs_by_name(f"promo_{chat_id}"):
        job.schedule_removal()


async def send_promo_message(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.chat_id
    users = get_users(context)
    user = users.get(str(chat_id))

    if not user or not user.get("auto_promo"):
        _cancel_promo_job(chat_id, context.job_queue)
        return

    idx_map = context.application.bot_data.setdefault("promo_index", {})
    idx = idx_map.get(str(chat_id), 0)
    msg = PROMO_MESSAGES[idx % len(PROMO_MESSAGES)]
    idx_map[str(chat_id)] = idx + 1

    try:
        await context.bot.send_message(
            chat_id=chat_id, text=msg, reply_markup=promo_keyboard()
        )
    except Exception as e:
        logger.warning("Promo to %s failed: %s — removing job", chat_id, e)
        _cancel_promo_job(chat_id, context.job_queue)


def start_auto_promo(chat_id: int, job_queue) -> None:
    _cancel_promo_job(chat_id, job_queue)
    job_queue.run_repeating(
        send_promo_message,
        interval=PROMO_INTERVAL_SECONDS,
        first=PROMO_START_DELAY,
        chat_id=chat_id,
        name=f"promo_{chat_id}",
    )


# ─────────────────────────────────────────────────────────────────────────────
# Handlers — user flow
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    is_admin = user.id == ADMIN_ID
    rec = register_user(context, user, is_admin=is_admin)

    await update.message.reply_text(
        TEXTS["en"]["welcome"],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=language_keyboard(),
    )

    await notify_admin_new_user(context, user)

    # Turn on auto-promo for this user
    users = get_users(context)
    users[str(user.id)]["auto_promo"] = True
    save_users(users)
    start_auto_promo(user.id, context.job_queue)


async def cb_language(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    lang = "en" if q.data == "lang_en" else "tl"
    users = get_users(context)
    uid = str(q.from_user.id)
    if uid in users:
        users[uid]["lang"] = lang
        save_users(users)
    await q.edit_message_text(
        TEXTS[lang]["welcome"] + "\n\n" + TEXTS[lang]["instructions"],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=promo_keyboard(),
    )


async def cb_reminder_play(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text(
        "Tap the button below to register 👇", reply_markup=promo_keyboard()
    )


# ─────────────────────────────────────────────────────────────────────────────
# Handlers — admin
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    await send_admin_panel(update, context)


async def cb_admin_refresh(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.callback_query.answer()
        return
    await update.callback_query.answer()
    await send_admin_panel(update, context, edit=True)


async def cb_admin_proceed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        await update.callback_query.answer()
        return
    await update.callback_query.answer()
    await update.effective_chat.send_message(
        TEXTS["en"]["welcome"],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=language_keyboard(),
    )


async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.application.bot_data["awaiting_broadcast"] = update.effective_chat.id
    await update.message.reply_text(
        "📢 <b>Broadcast mode</b>\n\n"
        "Send me the message you want to broadcast to all users. It can be text, "
        "photo, video, sticker, document, forwarded content, etc.\n\n"
        "Type /cancel to abort.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID:
        return
    context.application.bot_data.pop("awaiting_broadcast", None)
    await update.message.reply_text("Broadcast cancelled.")


async def handle_broadcast_payload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Catches the admin's next message after /broadcast and fans it out."""
    chat_id = context.application.bot_data.get("awaiting_broadcast")
    if not chat_id or update.effective_chat.id != chat_id:
        return
    if update.effective_user.id != ADMIN_ID:
        return

    context.application.bot_data.pop("awaiting_broadcast", None)

    users = get_users(context)
    total = len(users)
    delivered = 0
    failed = 0

    for uid in users:
        try:
            await update.message.copy(chat_id=int(uid))
            delivered += 1
        except Exception as e:
            failed += 1
            logger.info("Broadcast to %s failed: %s", uid, e)
        await asyncio.sleep(BROADCAST_DELAY)

    await update.message.reply_text(
        "✅ <b>Broadcast complete</b>\n\n"
        f"📤 Total: <b>{total}</b>\n"
        f"✅ Delivered: <b>{delivered}</b>\n"
        f"❌ Failed: <b>{failed}</b>",
        parse_mode=ParseMode.HTML,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Startup hook — populates memory + re-arms promo jobs
# ─────────────────────────────────────────────────────────────────────────────
async def on_startup(app: Application):
    users = load_all_users()
    app.bot_data["users"] = users
    logger.info("Loaded %d users into memory at startup", len(users))

    rearmed = 0
    for uid, u in users.items():
        if u.get("auto_promo"):
            try:
                start_auto_promo(int(uid), app.job_queue)
                rearmed += 1
            except Exception as e:
                logger.warning("Could not re-arm promo for %s: %s", uid, e)
    logger.info("Re-armed promo jobs for %d users", rearmed)


# ─────────────────────────────────────────────────────────────────────────────
# main
# ─────────────────────────────────────────────────────────────────────────────
def main():
    if not TOKEN:
        raise SystemExit("BOT_TOKEN env var not set")

    app = Application.builder().token(TOKEN).post_init(on_startup).build()

    # User commands
    app.add_handler(CommandHandler("start", cmd_start))

    # Admin commands
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("cancel", cmd_cancel))

    # Callbacks
    app.add_handler(CallbackQueryHandler(cb_admin_refresh,   pattern="^admin_refresh$"))
    app.add_handler(CallbackQueryHandler(cb_admin_proceed,   pattern="^admin_proceed$"))
    app.add_handler(CallbackQueryHandler(cb_language,        pattern="^lang_(en|tl)$"))
    app.add_handler(CallbackQueryHandler(cb_reminder_play,   pattern="^reminder_play$"))

    # Free-text handler — only acts when the admin is in broadcast mode
    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_broadcast_payload))

    logger.info("Starting bot (long polling)…")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
