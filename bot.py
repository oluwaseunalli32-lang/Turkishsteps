#!/usr/bin/env python3
"""
Simple Educational Telegram Bot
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
SEED_FILE = "seed_users.json"
USERS_FILE = "users.json"

BROADCAST_DELAY = 0.3
LESSON_INTERVAL_SECONDS = 24 * 3600  # 24 hours
LESSON_START_DELAY = 60              # First lesson 60 seconds after boot (for testing)
STARTUP_GRACE_SECONDS = 15           # Give old instances time to die

# ─────────────────────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(format="%(asctime)s %(levelname)s | %(message)s", level=logging.INFO)
logger = logging.getLogger("edu-bot")

# ─────────────────────────────────────────────────────────────────────────────
# Educational Content (Change this text later if you want)
# ─────────────────────────────────────────────────────────────────────────────
LESSONS = [
    "💡 *Lesson 1: Compound Interest*\n\nSaving ₱100/month at 5% annual interest grows to about ₱15,500 in 10 years. The earlier you start, the more compound growth you capture.",
    "📚 *Lesson 2: Pomodoro Technique*\n\nWork in 25-minute focused blocks followed by 5-minute breaks. This improves retention and reduces burnout.",
    "🧠 *Lesson 3: Spaced Repetition*\n\nReview new material after 1 day, 3 days, 1 week, and 1 month. Your brain retains information better when review is spaced out.",
    "💰 *Lesson 4: Emergency Fund*\n\nAim to save 3–6 months of essential expenses. This protects you from debt if you lose income.",
    "🔬 *Lesson 5: Science Fact*\n\nA teaspoon of neutron star material would weigh about 6 billion tons on Earth!",
]

# ─────────────────────────────────────────────────────────────────────────────
# Database (Save/Load Users)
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
        "name": (user.full_name or existing.get("name", "")).strip(),
        "username": user.username or existing.get("username", ""),
        "is_admin": existing.get("is_admin", False) or is_admin,
        "subscribed": existing.get("subscribed", True),
        "lessons_received": existing.get("lessons_received", 0),
    }
    save_users(users)

# ─────────────────────────────────────────────────────────────────────────────
# Keyboards
# ─────────────────────────────────────────────────────────────────────────────
def lesson_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📖 Get Next Lesson", callback_data="get_lesson")],
        [InlineKeyboardButton("🔕 Stop Daily Lessons", callback_data="stop_lessons")]
    ])

# ─────────────────────────────────────────────────────────────────────────────
# Handlers (Commands)
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    is_admin = user.id == ADMIN_ID
    register_user(context, user, is_admin=is_admin)

    if is_admin:
        await send_admin_panel(update, context)
        return

    # THIS IS THE NEW WELCOME MESSAGE (No gambling!)
    await update.message.reply_text(
        f"👋 *Welcome {user.first_name}!*\n\n"
        "I am an educational bot. I will send you one short lesson every day.\n\n"
        "Use the buttons below to get a lesson now or to stop the daily messages.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=lesson_keyboard()
    )

async def cmd_lesson(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)
    users = get_users(context)
    idx = users.get(uid, {}).get("lessons_received", 0)
    lesson = LESSONS[idx % len(LESSONS)]
    
    users[uid]["lessons_received"] = idx + 1
    save_users(users)
    
    await update.message.reply_text(lesson, parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard())

async def cmd_stop(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = str(update.effective_user.id)
    users = get_users(context)
    if uid in users:
        users[uid]["subscribed"] = False
        save_users(users)
    await update.message.reply_text("🔕 You will no longer receive daily lessons.\nSend /start to resume.")

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "*Commands*\n\n"
        "/start - Subscribe to lessons\n"
        "/lesson - Get a lesson right now\n"
        "/stop - Stop daily lessons\n"
        "/help - Show this menu",
        parse_mode=ParseMode.MARKDOWN
    )

# ─────────────────────────────────────────────────────────────────────────────
# Button Callbacks
# ─────────────────────────────────────────────────────────────────────────────
async def cb_get_lesson(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = str(q.from_user.id)
    users = get_users(context)
    idx = users.get(uid, {}).get("lessons_received", 0)
    lesson = LESSONS[idx % len(LESSONS)]
    
    users[uid]["lessons_received"] = idx + 1
    save_users(users)
    
    await q.message.reply_text(lesson, parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard())

async def cb_stop_lessons(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer("Unsubscribed")
    uid = str(q.from_user.id)
    users = get_users(context)
    if uid in users:
        users[uid]["subscribed"] = False
        save_users(users)
    await q.edit_message_text("🔕 Daily lessons stopped. Send /start to resume.")

# ─────────────────────────────────────────────────────────────────────────────
# Scheduler (Sends daily lessons automatically)
# ─────────────────────────────────────────────────────────────────────────────
async def send_daily_lesson(context: ContextTypes.DEFAULT_TYPE):
    users = get_users(context)
    idx = context.application.bot_data.get("global_idx", 0)
    lesson = LESSONS[idx % len(LESSONS)]
    context.application.bot_data["global_idx"] = idx + 1

    sent, failed = 0, 0
    for uid, u in list(users.items()):
        if not u.get("subscribed"): continue
        try:
            await context.bot.send_message(chat_id=int(uid), text=lesson, parse_mode=ParseMode.MARKDOWN, reply_markup=lesson_keyboard())
            users[uid]["lessons_received"] = u.get("lessons_received", 0) + 1
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.3)
    
    save_users(users)
    logger.info(f"Daily lesson sent: {sent} success, {failed} failed")

# ─────────────────────────────────────────────────────────────────────────────
# Admin Panel (Paginated)
# ─────────────────────────────────────────────────────────────────────────────
def _format_user_line(i, uid, u):
    name = u.get("name") or "(no name)"
    sub = "✅" if u.get("subscribed") else "🔕"
    tag = " [ADMIN]" if int(uid) == ADMIN_ID else ""
    return f"{i}. {name} — {sub}{tag}"

async def send_admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE, page=1, edit=False):
    users = get_users(context)
    total = len(users)
    subscribed = sum(1 for u in users.values() if u.get("subscribed"))
    
    text = f"👥 <b>Total users: {total}</b> (Subscribed: {subscribed})\n\n"
    lines = []
    for i, (uid, u) in enumerate(list(users.items())[:20], 1):
        lines.append(_format_user_line(i, uid, u))
    
    text += "\n".join(lines)
    if total > 20:
        text += f"\n\n(Showing 20 of {total} users)"

    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📋 Broadcast to All", callback_data="admin_broadcast")]
    ])

    if edit and update.callback_query:
        await update.callback_query.edit_message_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
    else:
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)

async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id != ADMIN_ID: return
    context.application.bot_data["awaiting_broadcast"] = True
    await update.message.reply_text("📢 Send me the message you want to broadcast to everyone. /cancel to abort.")

async def cb_admin_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    context.application.bot_data["awaiting_broadcast"] = True
    await q.message.reply_text("📢 Send me the message you want to broadcast to everyone. /cancel to abort.")

async def handle_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.application.bot_data.get("awaiting_broadcast"): return
    if update.effective_user.id != ADMIN_ID: return
    
    context.application.bot_data["awaiting_broadcast"] = False
    users = get_users(context)
    sent, failed = 0, 0
    
    await update.message.reply_text("Broadcasting...")
    for uid in users:
        try:
            await update.message.copy(chat_id=int(uid))
            sent += 1
        except Exception:
            failed += 1
        await asyncio.sleep(0.3)
    await update.message.reply_text(f"✅ Broadcast complete.\nSent: {sent}\nFailed: {failed}")

# ─────────────────────────────────────────────────────────────────────────────
# Main Setup
# ─────────────────────────────────────────────────────────────────────────────
async def on_startup(app: Application):
    app.bot_data["users"] = load_all_users()
    logger.info(f"Loaded {len(app.bot_data['users'])} users.")
    
    # Schedule daily lessons
    app.job_queue.run_repeating(
        send_daily_lesson,
        interval=LESSON_INTERVAL_SECONDS,
        first=LESSON_START_DELAY,
        name="daily_lesson"
    )

def main():
    app = Application.builder().token(TOKEN).post_init(on_startup).build()

    # User commands
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("lesson", cmd_lesson))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(CommandHandler("help", cmd_help))

    # Admin commands
    app.add_handler(CommandHandler("admin", cmd_start))  # /admin opens the panel
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))

    # Callbacks (Buttons)
    app.add_handler(CallbackQueryHandler(cb_get_lesson, pattern="^get_lesson$"))
    app.add_handler(CallbackQueryHandler(cb_stop_lessons, pattern="^stop_lessons$"))
    app.add_handler(CallbackQueryHandler(cb_admin_broadcast, pattern="^admin_broadcast$"))

    # Broadcast message catcher
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_broadcast))

    logger.info("Bot starting...")
    time.sleep(STARTUP_GRACE_SECONDS) # Wait for Render to kill old instance
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
