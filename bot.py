#!/usr/bin/env python3
"""
Educational Telegram bot — daily lessons, admin panel, broadcast.

Same infrastructure as before:
  * Persistent users (seed_users.json + users.json merge)
  * Paginated admin panel (20 users / page)
  * Broadcast fan-out with safe pacing
  * Conflict-safe startup (grace delay + drop_pending_updates)

Replaces gambling promos with a daily educational lesson.
Users opt-in with /start, opt-out with /stop. Admin can broadcast anytime.

Required env vars on Render:
    BOT_TOKEN   — bot token from @BotFather
    ADMIN_ID    — your Telegram numeric id (default: 8297728256)
    ADMIN_IDS   — optional, comma-separated extra admins

Files:
    seed_users.json — committed to repo, permanent user list
    users.json      — runtime, ephemeral on Render free tier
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
    raise SystemExit("BOT_TOKEN env var not set")

ADMIN_ID = int(os.environ.get("ADMIN_ID", "8297728256"))
ADMIN_IDS = {
    int(x.strip()) for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()
}
ADMIN_IDS.add(ADMIN_ID)

SEED_FILE = "seed_users.json"
USERS_FILE = "users.json"

BROADCAST_DELAY = 0.3
LESSON_INTERVAL_SECONDS = 24 * 3600     # daily lesson
LESSON_START_DELAY = 10 * 60            # first lesson 10 min after boot
STARTUP_GRACE_SECONDS = 20
PH_TZ = timezone(timedelta(hours=8))

ADMIN_PAGE_SIZE = 20
TG_SAFE_CHUNK = 3800
GLOBAL_LESSON_JOB_NAME = "global_lesson"

# ─────────────────────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("edu-bot")

# ─────────────────────────────────────────────────────────────────────────────
# Lesson content — replace these with your own. Each is a standalone message.
# ─────────────────────────────────────────────────────────────────────────────
LESSONS = [
    "💡 *Lesson 1 — Compound Interest*\n\n"
    "Saving ₱100/month at 5% annual interest grows to about ₱15,500 in 10 years. "
    "That's 29% more than the ₱12,000 you put in. The earlier you start, the more "
    "compound growth you capture.",

    "📚 *Lesson 2 — Pomodoro Technique*\n\n"
    "Work in 25-minute focused blocks followed by 5-minute breaks. After 4 blocks, "
    "take a longer break. Studies show this can improve retention and reduce burnout "
    "compared to long, unfocused sessions.",

    "🧠 *Lesson 3 — Spaced Repetition*\n\n"
    "Review new material after 1 day, 3 days, 1 week, and 1 month. Your brain "
    "retains information far better when review is spaced out than when you cram.",

    "💰 *Lesson 4 — Emergency Fund*\n\n"
    "Aim to save 3–6 months of essential expenses in an easily accessible account. "
    "This protects you from debt if you lose income or face a sudden expense.",

    "🔬 *Lesson 5 — Science Fact*\n\n"
    "A teaspoon of neutron star material would weigh about 6 billion tons on Earth. "
    "Neutron stars are the densest objects in the universe after black holes.",

    "📖 *Lesson 6 — Active Recall*\n\n"
    "Instead of re-reading notes, close the book and try to recall the key points "
    "from memory. This feels harder — that's the point. Active recall is one of the "
    "most effective study methods known to learning science.",

    "🎯 *Lesson 7 — SMART Goals*\n\n"
    "Make goals *S*pecific, *M*easurable, *A*chievable, *R*elevant, and *T*ime-bound. "
    "Instead of 'save more', write 'save ₱2,000/month by December 2026'. Clarity "
    "drives action.",

    "🌱 *Lesson 8 — Habit Stacking*\n\n"
    "Attach a new habit to an existing one. 'After I pour my morning coffee, I will "
    "review my budget for 2 minutes.' The existing habit becomes the cue — no willpower "
    "needed.",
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
        "subscribed": existing.get("subscribed", True),  # default: yes on /start
        "lessons_received": existing.get("lessons_received", 0),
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
# Keyboards
# ─────────────────────────────────────────────────────────────────────────────
def lesson_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📖 Next lesson now", callback_data="lesson_next")],
        [InlineKeyboardButton("🔕 Stop daily lessons", callback_data="lesson_stop")],
    ])


def welcome_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Yes, send me lessons", callback_data="sub_yes")],
        [InlineKeyboardButton("📖 Show me one now", callback_data="lesson_next")],
    ])


# ─────────────────────────────────────────────────────────────────────────────
# Admin panel (paginated — unchanged from working version)
# ─────────────────────────────────────────────────────────────────────────────
def _format_user_line(i, uid, u):
    if u.get("username"):
        username = f'<a href="https://t.me/{u["username"]}">@{u["username"]}</a>'
    else:
        username = "(no username)"
    name = u.get("name") or "(no name)"
    sub = "✅" if u.get("subscribed") else "🔕"
    is_adm = u.get("is_admin") or int(uid) in ADMIN_IDS
    tag = " [ADMIN]" if is_adm else ""
    return f"{i}. {username} — <code>{uid}</code> — {name} — {sub}{tag}"


def _ordered(users):
    return sorted(
        users.items(),
        key=lambda kv: (kv[1].get("is_admin") or int(kv[0]) in ADMIN_IDS),
        reverse=True,
    )


def _build_admin_page(users, page):
    ordered = _ordered(users)
    total = len(ordered)
    subscribed = sum(1 for _, u in ordered if u.get("subscribed"))
    total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * ADMIN_PAGE_SIZE
    page_items = ordered[start:start + ADMIN_PAGE_SIZE]

    header = (
        f"👥 <strong>Total users: {total}</strong>  "
        f"(subscribed: {subscribed}, page {page}/{total_pages})"
    )
    lines = [header]
    for i, (uid, u) in enumerate(page_items, start + 1):
        lines.append(_format_user_line(i, uid, u))
    text = "\n".join(lines)

    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton("◀️ Prev", callback_data=f"admin_page_{page-1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton("Next ▶️", callback_data=f"admin_page_{page+1}"))

    buttons = []
    if nav:
        buttons.append(nav)
    buttons.append([
        InlineKeyboardButton("🔄 Refresh", callback_data=f"admin_page_{page}"),
        InlineKeyboardButton("📋 Full list", callback_data="admin_full"),
    ])
    return text, InlineKeyboardMarkup(buttons)


async def send_admin_panel(update, context, page=1, edit=False):
    users = get_users(context)
    text, kb = _build_admin_page(users, page)
    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=kb,
            )
            return
        except Exception as e:
            logger.warning("edit failed: %s", e)
    if update.message:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await context.bot.send_message(
            update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=kb,
        )


def _chunk_users(users):
    chunks, current, current_len = [], [], 0
    for i, (uid, u) in enumerate(_ordered(users), 1):
        line = _format_user_line(i, uid, u)
        ll = len(line) + 1
        if current and current_len + ll > TG_SAFE_CHUNK:
            chunks.append(current)
            current, current_len = [line], ll
        else:
            current.append(line)
            current_len += ll
    if current:
        chunks.append(current)
    return chunks


async def send_full_list(update, context):
    users = get_users(context)
    chunks = _chunk_users(users)
    chat_id = update.effective_chat.id
    await context.bot.send_message(chat_id, f"📋 Sending {len(users)} users in {len(chunks)} message(s)…")
    for i, lines in enumerate(chunks, 1):
        header = f"<strong>Users — part {i}/{len(chunks)}</strong>\n\n"
        try:
            await context.bot.send_message(chat_id, header + "\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception as e:
            logger.warning("chunk %d failed: %s", i, e)
        await asyncio.sleep(0.5)


async def notify_admin_new_user(context, user):
    if user.id in ADMIN_IDS:
        return
    uname = f"@{user.username}" if user.username else "(no username)"
    ts = datetime.now(PH_TZ).strftime("%Y-%m-%d %H:%M:%S")
    try:
        await context.bot.send_message(
            ADMIN_ID,
            "🆕 <strong>New user started the bot</strong>\n\n"
            f"🆔 ID: <code>{user.id}</code>\n"
            f"👤 Username: {uname}\n"
            f"📝 Name: {user.full_name or '(no name)'}\n"
            f"🕐 Time: {ts}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as e:
        logger.warning("admin notify failed: %s", e)


# ─────────────────────────────────────────────────────────────────────────────
# Lesson scheduler
# ─────────────────────────────────────────────────────────────────────────────
def _next_lesson_for(context, uid) -> str:
    users = get_users(context)
    rec = users.get(str(uid), {})
    idx = rec.get("lessons_received", 0)
    return LESSONS[idx % len(LESSONS)]


def _bump_lesson_count(context, uid):
    users = get_users(context)
    uid = str(uid)
    if uid in users:
        users[uid]["lessons_received"] = users[uid].get("lessons_received", 0) + 1
        save_users(users)


async def send_global_lesson(context):
    users = get_users(context)
    idx = context.application.bot_data.get("global_lesson_idx", 0)
    lesson = LESSONS[idx % len(LESSONS)]
    context.application.bot_data["global_lesson_idx"] = idx + 1

    sent = failed = skipped = 0
    for uid, u in list(users.items()):
        if not u.get("subscribed"):
            skipped += 1
            continue
        try:
            await context.bot.send_message(
                chat_id=int(uid), text=lesson,
                parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard(),
            )
            users[uid]["lessons_received"] = u.get("lessons_received", 0) + 1
            sent += 1
        except Exception as e:
            failed += 1
            logger.info("lesson to %s failed: %s", uid, e)
        await asyncio.sleep(0.3)

    save_users(users)
    logger.info("Lesson #%d: sent=%d failed=%d skipped=%d", idx + 1, sent, failed, skipped)


def schedule_global_lesson(job_queue):
    for job in job_queue.get_jobs_by_name(GLOBAL_LESSON_JOB_NAME):
        job.schedule_removal()
    job_queue.run_repeating(
        send_global_lesson,
        interval=LESSON_INTERVAL_SECONDS,
        first=LESSON_START_DELAY,
        name=GLOBAL_LESSON_JOB_NAME,
    )
    logger.info(
        "Lesson scheduler: first in %ds, then every %ds",
        LESSON_START_DELAY, LESSON_INTERVAL_SECONDS,
    )


# ─────────────────────────────────────────────────────────────────────────────
# User commands
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context):
    user = update.effective_user
    is_adm = is_admin_user(user.id, context)
    register_user(context, user, is_admin=is_adm)

    if is_adm:
        await send_admin_panel(update, context, page=1)
        return

    await update.message.reply_text(
        f"👋 *Welcome, {user.first_name}!*\n\n"
        "I send a short educational lesson every day — finance, study tips, "
        "science facts, and more.\n\n"
        "Tap the button below to confirm, or use these commands:\n"
        "• /lesson — get a lesson right now\n"
        "• /topics — see what I teach\n"
        "• /stop — stop daily lessons\n"
        "• /help — all commands",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=welcome_keyboard(),
    )
    await notify_admin_new_user(context, user)


async def cmd_lesson(update: Update, context):
    uid = update.effective_user.id
    lesson = _next_lesson_for(context, uid)
    await update.message.reply_text(
        lesson, parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard(),
    )
    _bump_lesson_count(context, uid)


async def cmd_topics(update: Update, context):
    await update.message.reply_text(
        "📚 *Topics I teach*\n\n"
        "• 💰 Personal finance — saving, budgeting, compound interest\n"
        "• 🧠 Learning science — active recall, spaced repetition, Pomodoro\n"
        "• 🔬 Science facts — quick curiosities\n"
        "• 🌱 Habits — stacking, small changes that compound\n\n"
        "One lesson a day. Reply with /stop to opt out anytime.",
        parse_mode=ParseMode.MARKDOWN,
    )


async def cmd_stop(update: Update, context):
    uid = str(update.effective_user.id)
    users = get_users(context)
    if uid in users:
        users[uid]["subscribed"] = False
        save_users(users)
    await update.message.reply_text(
        "🔕 You won't receive daily lessons anymore.\n\n"
        "Send /start to re-subscribe anytime."
    )


async def cmd_help(update: Update, context):
    await update.message.reply_text(
        "*Commands*\n\n"
        "/start — subscribe to daily lessons\n"
        "/lesson — get a lesson now\n"
        "/topics — what I teach\n"
        "/stop — stop daily lessons\n"
        "/help — this message\n\n"
        "One short lesson a day. No spam.",
        parse_mode=ParseMode.MARKDOWN,
    )


async def cb_sub_yes(update: Update, context):
    q = update.callback_query
    await q.answer("Subscribed ✅")
    uid = str(q.from_user.id)
    users = get_users(context)
    if uid in users:
        users[uid]["subscribed"] = True
        save_users(users)
    await q.edit_message_text(
        "✅ You're subscribed. Your first lesson is on its way!"
    )
    lesson = _next_lesson_for(context, q.from_user.id)
    await context.bot.send_message(
        q.from_user.id, lesson,
        parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard(),
    )
    _bump_lesson_count(context, q.from_user.id)


async def cb_lesson_next(update: Update, context):
    q = update.callback_query
    await q.answer()
    lesson = _next_lesson_for(context, q.from_user.id)
    await context.bot.send_message(
        q.from_user.id, lesson,
        parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard(),
    )
    _bump_lesson_count(context, q.from_user.id)


async def cb_lesson_stop(update: Update, context):
    q = update.callback_query
    await q.answer("Unsubscribed 🔕")
    uid = str(q.from_user.id)
    users = get_users(context)
    if uid in users:
        users[uid]["subscribed"] = False
        save_users(users)
    await q.edit_message_text(
        "🔕 Daily lessons stopped. Send /start anytime to resume."
    )


# ─────────────────────────────────────────────────────────────────────────────
# Admin commands
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_admin(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        await update.message.reply_text(
            f"⛔ Not authorised.\nYour ID: {update.effective_user.id}"
        )
        return
    await send_admin_panel(update, context, page=1)


async def cmd_broadcast(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data["awaiting_broadcast"] = update.effective_chat.id
    await update.message.reply_text(
        "📢 <strong>Broadcast mode</strong>\n\n"
        "Send the message to broadcast. It can be text, photo, video, etc.\n"
        "/cancel to abort.",
        parse_mode=ParseMode.HTML,
    )


async def cmd_cancel(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data.pop("awaiting_broadcast", None)
    await update.message.reply_text("Cancelled.")


async def cb_admin_page(update: Update, context):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await q.answer("Not authorised")
        return
    await q.answer()
    try:
        page = int(q.data.replace("admin_page_", ""))
    except ValueError:
        page = 1
    await send_admin_panel(update, context, page=page, edit=True)


async def cb_admin_full(update: Update, context):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await q.answer("Not authorised")
        return
    await q.answer()
    await send_full_list(update, context)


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
            logger.info("broadcast to %s failed: %s", uid, e)
        await asyncio.sleep(BROADCAST_DELAY)

    await update.message.reply_text(
        "✅ <strong>Broadcast complete</strong>\n\n"
        f"📤 Total: <strong>{total}</strong>\n"
        f"✅ Delivered: <strong>{delivered}</strong>\n"
        f"❌ Failed: <strong>{failed}</strong>",
        parse_mode=ParseMode.HTML,
    )


# ─────────────────────────────────────────────────────────────────────────────
# Error handler
# ─────────────────────────────────────────────────────────────────────────────
async def error_handler(update, context):
    err = context.error
    if isinstance(err, Conflict):
        logger.error("⚠️ CONFLICT: duplicate instance polling. Check Render services.")
    else:
        logger.error("Update %s error %s", update, err, exc_info=err)


# ─────────────────────────────────────────────────────────────────────────────
# Startup
# ─────────────────────────────────────────────────────────────────────────────
async def on_startup(app: Application):
    users = load_all_users()
    app.bot_data["users"] = users
    logger.info("Loaded %d users into memory at startup", len(users))
    schedule_global_lesson(app.job_queue)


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
    app.add_handler(CommandHandler("lesson", cmd_lesson))
    app.add_handler(CommandHandler("topics", cmd_topics))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("help", cmd_help))

    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("cancel", cmd_cancel))

    app.add_handler(CallbackQueryHandler(cb_admin_page, pattern=r"^admin_page_\d+$"))
    app.add_handler(CallbackQueryHandler(cb_admin_full, pattern=r"^admin_full$"))
    app.add_handler(CallbackQueryHandler(cb_sub_yes, pattern=r"^sub_yes$"))
    app.add_handler(CallbackQueryHandler(cb_lesson_next, pattern=r"^lesson_next$"))
    app.add_handler(CallbackQueryHandler(cb_lesson_stop, pattern=r"^lesson_stop$"))

    app.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, handle_broadcast_payload))
    app.add_error_handler(error_handler)

    logger.info("Startup grace: sleeping %ds", STARTUP_GRACE_SECONDS)
    time.sleep(STARTUP_GRACE_SECONDS)

    logger.info("Starting bot (long polling)…")
    app.run_polling(
        allowed_updates=Update.ALL_TYPES,
        drop_pending_updates=True,
    )


if __name__ == "__main__":
    main()
