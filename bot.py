#!/usr/bin/env python3
"""
philisteps bot — full reconstruction matching the messages.html export.

Verified from export:
  * Promo interval = exactly 5 hours (promos at :43:52 every 5h)
  * First promo = 5 hours after /start
  * 8 promo messages rotating in fixed order (order below)
  * Admin panel format: 👥 <strong>Total users: N</strong> + numbered list
    with clickable @username links and em-dash for unset lang
  * Broadcast flow: /broadcast → admin sends → ✅ Broadcast complete summary
  * Admin buttons: 🔄 Refresh list (admin_refresh) / ▶️ Proceed as user (admin_proceed)
  * Promo buttons: Click here to register (url) / Play now (reminder_play)
  * Register URL: https://qtfeh.777haha.cloud/register.html
  * Timestamps in UTC+8 (Philippine time)

Fixes included:
  * Persistent user list (seed_users.json + users.json merge)
  * Multi-admin (ADMIN_ID + ADMIN_IDS env + is_admin flag in file)
  * Promo job duplication bug (cancel-before-reschedule)
  * Conflict-safe startup (grace delay + drop_pending_updates + error handler)
  * /whoami diagnostic command
"""

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import Conflict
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
TOKEN = os.environ.get("BOT_TOKEN", "").strip()
if not TOKEN:
    raise SystemExit("BOT_TOKEN env var not set on Render")

ADMIN_ID = int(os.environ.get("ADMIN_ID", "8297728256"))
ADMIN_IDS = {
    int(x.strip()) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()
}
ADMIN_IDS.add(ADMIN_ID)

REGISTER_URL = "https://qtfeh.777haha.cloud/register.html"

SEED_FILE = "seed_users.json"
USERS_FILE = "users.json"

# Verified from export:
BROADCAST_DELAY         = 0.3          # safe pacing for ~3 msg/s
PROMO_INTERVAL_SECONDS  = 5 * 3600     # exactly 5 hours between promos
PROMO_START_DELAY       = 5 * 3600     # first promo exactly 5 hours after /start
STARTUP_GRACE_SECONDS   = 20           # wait for any old instance to die
PH_TZ                   = timezone(timedelta(hours=8))  # UTC+8 (Philippine time)

# ─────────────────────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("philisteps")

# ─────────────────────────────────────────────────────────────────────────────
# Texts (welcome is a guess — export doesn't show what new users see)
# ─────────────────────────────────────────────────────────────────────────────
TEXTS = {
    "en": {
        "welcome": "👋 *Welcome!*\n\nYou're 1 click away to win 50,000 pesos.",
        # ⚠️ WARNING — replace before broadcasting to real users.
        "instructions": (
            "Deposit 100 pesos now. Then bet twice with just 1 peso. "
            "Wait for 5 seconds and bet with 1.5 pesos which will unlock "
            "god mode on the machine."
        ),
    },
    "tl": {
        "welcome": "👋 *Maligayang pagdating!*\n\nIsang click na lang para manalo ng 50,000 pesos.",
        "instructions": (
            "Mag-deposit ng 100 pesos ngayon. Mag-bet ng 1.5 pesos para "
            "ma-unlock ang god mode sa machine."
        ),
    },
}

# Exact rotation from export (Nov 8 00:43 → Nov 9 21:43 loops back to #1):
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
# User persistence
# ─────────────────────────────────────────────────────────────────────────────
def load_all_users() -> dict:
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
    try:
        with open(USERS_FILE, "w", encoding="utf-8") as f:
            json.dump(users, f, indent=2, ensure_ascii=False)
    except Exception as e:
        logger.warning("Could not write %s: %s", USERS_FILE, e)


def get_users(context) -> dict:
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


def is_admin_user(user_id: int, context=None) -> bool:
    if user_id in ADMIN_IDS:
        return True
    if context is not None:
        users = get_users(context)
        rec = users.get(str(user_id))
        if rec and rec.get("is_admin"):
            return True
    return False


# ─────────────────────────────────────────────────────────────────────────────
# Keyboards — matched to export
# ─────────────────────────────────────────────────────────────────────────────
def promo_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Click here to register", url=REGISTER_URL)],
        [InlineKeyboardButton("Play now", callback_data="reminder_play")],
    ])


def admin_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh list", callback_data="admin_refresh")],
        [InlineKeyboardButton("▶️ Proceed as user", callback_data="admin_proceed")],
    ])


def language_keyboard():
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("English 🇬🇧", callback_data="lang_en"),
        InlineKeyboardButton("Tagalog 🇵🇭", callback_data="lang_tl"),
    ]])


# ─────────────────────────────────────────────────────────────────────────────
# Admin panel — HTML matches export exactly
# ─────────────────────────────────────────────────────────────────────────────
def _format_user_line(i, uid, u):
    if u.get("username"):
        username = f'<a href="https://t.me/{u["username"]}">@{u["username"]}</a>'
    else:
        username = "(no username)"
    name = u.get("name") or "(no name)"
    lang = u.get("lang") or "—"
    is_adm = u.get("is_admin") or int(uid) in ADMIN_IDS
    tag = " [ADMIN]" if is_adm else ""
    return f"{i}. {username} — <code>{uid}</code> — {name} — lang: {lang}{tag}"


async def send_admin_panel(update: Update, context, edit=False):
    try:
        users = get_users(context)
    except Exception as e:
        logger.error("get_users() failed: %s", e, exc_info=e)
        await context.bot.send_message(
            update.effective_chat.id,
            f"⚠️ Could not load users: {e}",
        )
        return

    lines = [f"👥 <strong>Total users: {len(users)}</strong>"]
    ordered = sorted(
        users.items(),
        key=lambda kv: (kv[1].get("is_admin") or int(kv[0]) in ADMIN_IDS),
        reverse=True,
    )
    for i, (uid, u) in enumerate(ordered, 1):
        lines.append(_format_user_line(i, uid, u))
    text = "\n".join(lines)
    kb = admin_keyboard()

    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=kb,
            )
            return
        except Exception as e:
            logger.warning("edit_message_text failed, sending new: %s", e)

    if update.message:
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=kb,
        )
    else:
        await context.bot.send_message(
            update.effective_chat.id,
            text, parse_mode=ParseMode.HTML, reply_markup=kb,
        )


async def notify_admin_new_user(context, user):
    uname = f"@{user.username}" if user.username else "(no username)"
    name = user.full_name or "(no name)"
    ts = datetime.now(PH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    text = (
        "🆕 <strong>New user started the bot</strong>\n\n"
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
# Promo scheduling — 5h interval, 5h first delay (matches export)
# ─────────────────────────────────────────────────────────────────────────────
def _cancel_promo_job(chat_id, job_queue):
    for job in job_queue.get_jobs_by_name(f"promo_{chat_id}"):
        job.schedule_removal()


async def send_promo_message(context):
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
            chat_id=chat_id, text=msg, reply_markup=promo_keyboard(),
        )
        logger.info("Promo #%d sent to %s", idx + 1, chat_id)
    except Exception as e:
        logger.warning("Promo to %s failed: %s — removing job", chat_id, e)
        _cancel_promo_job(chat_id, context.job_queue)


def start_auto_promo(chat_id, job_queue):
    _cancel_promo_job(chat_id, job_queue)
    job_queue.run_repeating(
        send_promo_message,
        interval=PROMO_INTERVAL_SECONDS,
        first=PROMO_START_DELAY,
        chat_id=chat_id,
        name=f"promo_{chat_id}",
    )


# ─────────────────────────────────────────────────────────────────────────────
# User handlers
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context):
    user = update.effective_user
    is_adm = is_admin_user(user.id, context)

    logger.info("/start from %s (%s) admin=%s", user.id, user.username, is_adm)
    register_user(context, user, is_admin=is_adm)

    # Admin sees the panel; regular user sees the welcome (matches export)
    if is_adm:
        await send_admin_panel(update, context)
    else:
        await update.message.reply_text(
            TEXTS["en"]["welcome"],
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=language_keyboard(),
        )

    await notify_admin_new_user(context, user)

    users = get_users(context)
    users[str(user.id)]["auto_promo"] = True
    save_users(users)
    start_auto_promo(user.id, context.job_queue)


async def cb_language(update: Update, context):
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


async def cb_reminder_play(update: Update, context):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text(
        "Tap the button below to register 👇", reply_markup=promo_keyboard(),
    )


# ─────────────────────────────────────────────────────────────────────────────
# Admin handlers
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_admin(update: Update, context):
    uid = update.effective_user.id
    logger.info("/admin from %s", uid)
    try:
        if not is_admin_user(uid, context):
            logger.warning("/admin denied for %s (ADMIN_IDS=%s)", uid, sorted(ADMIN_IDS))
            await update.message.reply_text(
                f"⛔ Not authorised.\nYour ID: {uid}\n"
                f"Expected: {sorted(ADMIN_IDS)}"
            )
            return
        await send_admin_panel(update, context)
    except Exception as e:
        logger.error("/admin failed: %s", e, exc_info=e)
        try:
            await update.message.reply_text(f"⚠️ /admin error: {e}")
        except Exception:
            pass


async def cmd_whoami(update: Update, context):
    """Diagnostic: shows exactly why /admin might be failing."""
    uid = update.effective_user.id
    try:
        users = get_users(context)
        rec = users.get(str(uid), {})
        text = (
            f"Your Telegram ID: {uid}\n"
            f"ADMIN_ID env value: {ADMIN_ID}\n"
            f"ADMIN_IDS env value: {sorted(ADMIN_IDS)}\n"
            f"In users file: {str(uid) in users}\n"
            f"is_admin flag in file: {rec.get('is_admin')}\n"
            f"is_admin_user() returns: {is_admin_user(uid, context)}\n"
            f"Total users loaded: {len(users)}"
        )
        await update.message.reply_text(text)
    except Exception as e:
        await update.message.reply_text(f"whoami error: {e}")


async def cb_admin_refresh(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        await update.callback_query.answer()
        return
    await update.callback_query.answer()
    await send_admin_panel(update, context, edit=True)


async def cb_admin_proceed(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        await update.callback_query.answer()
        return
    await update.callback_query.answer()
    await update.effective_chat.send_message(
        TEXTS["en"]["welcome"],
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=language_keyboard(),
    )


async def cmd_broadcast(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data["awaiting_broadcast"] = update.effective_chat.id
    await update.message.reply_text(
        "📢 <strong>Broadcast mode</strong>\n\n"
        "Send me the message you want to broadcast to all users. "
        "It can be text, photo, video, sticker, document, forwarded content, etc.\n\n"
        "Type /cancel to abort.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data.pop("awaiting_broadcast", None)
    await update.message.reply_text("Broadcast cancelled.")


async def handle_broadcast_payload(update: Update, context):
    chat_id = context.application.bot_data.get("awaiting_broadcast")
    if not chat_id or update.effective_chat.id != chat_id:
        return
    if not is_admin_user(update.effective_user.id, context):
        return

    context.application.bot_data.pop("awaiting_broadcast", None)
    users = get_users(context)
    total, delivered, failed = len(users), 0, 0

    for uid in users:
        try:
            await update.message.copy(chat_id=int(uid))
            delivered += 1
        except Exception as e:
            failed += 1
            logger.info("Broadcast to %s failed: %s", uid, e)
        await asyncio.sleep(BROADCAST_DELAY)

    await update.message.reply_text(
        "✅ <strong>Broadcast complete</strong>\n\n"
        f"📤 Total: <strong>{total}</strong>\n"
        f"✅ Delivered: <strong>{delivered}</strong>\n"
        f"❌ Failed: <strong>{failed}</strong>",
        parse_mode=ParseMode.HTML,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Global error handler
# ─────────────────────────────────────────────────────────────────────────────
async def error_handler(update, context):
    err = context.error
    if isinstance(err, Conflict):
        logger.error(
            "⚠️ CONFLICT: another instance is polling with the same token. "
            "Go to render.com → confirm only ONE worker is running. "
            "Also check: api.telegram.org/botTOKEN/deleteWebhook"
        )
    else:
        logger.error("Update %s caused error %s", update, err, exc_info=err)


# ─────────────────────────────────────────────────────────────────────────────
# Startup hook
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
    app = (
        Application.builder()
        .token(TOKEN)
        .post_init(on_startup)
        .connect_timeout(30)
        .read_timeout(30)
        .write_timeout(30)
        .build()
    )

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("whoami", cmd_whoami))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("cancel", cmd_cancel))

    app.add_handler(CallbackQueryHandler(cb_admin_refresh, pattern="^admin_refresh$"))
    app.add_handler(CallbackQueryHandler(cb_admin_proceed, pattern="^admin_proceed$"))
    app.add_handler(CallbackQueryHandler(cb_language, pattern="^lang_(en|tl)$"))
    app.add_handler(CallbackQueryHandler(cb_reminder_play, pattern="^reminder_play$"))

    app.add_handler(
        MessageHandler(filters.ALL & ~filters.COMMAND, handle_broadcast_payload)
    )
    app.add_error_handler(error_handler)

    logger.info("Startup grace: sleeping %ds before polling…", STARTUP_GRACE_SECONDS)
    time.sleep(STARTUP_GRACE_SECONDS)

    logger.info("Starting bot (long polling)…")
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
