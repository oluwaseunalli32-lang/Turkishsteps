#!/usr/bin/env python3
"""
philisteps bot — Original Gambling Funnel + Global Promo Scheduler + Admin Panel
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

REGISTER_URL = "https://qtfeh.777haha.cloud/register.html"

SEED_FILE = "seed_users.json"
USERS_FILE = "users.json"

BROADCAST_DELAY = 0.3
PROMO_INTERVAL_SECONDS = 5 * 3600
PROMO_START_DELAY = 5 * 3600
STARTUP_GRACE_SECONDS = 20
PH_TZ = timezone(timedelta(hours=8))
ADMIN_PAGE_SIZE = 20
TG_SAFE_CHUNK = 3800
GLOBAL_PROMO_JOB_NAME = "global_promo"

# ─────────────────────────────────────────────────────────────────────────────
# Logging
# ─────────────────────────────────────────────────────────────────────────────
logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s | %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("philisteps")

# ─────────────────────────────────────────────────────────────────────────────
# 5-Hour Automation Messages
# ─────────────────────────────────────────────────────────────────────────────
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
def promo_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Click here to register", url=REGISTER_URL)],
        [InlineKeyboardButton("Play now", callback_data="reminder_play")],
    ])

# ─────────────────────────────────────────────────────────────────────────────
# Admin panel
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

def _ordered(users):
    return sorted(
        users.items(),
        key=lambda kv: (kv[1].get("is_admin") or int(kv[0]) in ADMIN_IDS),
        reverse=True,
    )

def _build_admin_page(users, page):
    ordered = _ordered(users)
    total = len(ordered)
    total_pages = max(1, (total + ADMIN_PAGE_SIZE - 1) // ADMIN_PAGE_SIZE)
    page = max(1, min(page, total_pages))
    start = (page - 1) * ADMIN_PAGE_SIZE
    page_items = ordered[start:start + ADMIN_PAGE_SIZE]

    lines = [f"👥 <strong>Total users: {total}</strong>  (page {page}/{total_pages})"]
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
    buttons.append([InlineKeyboardButton("▶️ Proceed as user", callback_data="admin_proceed")])
    return text, InlineKeyboardMarkup(buttons)

async def send_admin_panel(update, context, page=1, edit=False):
    try:
        users = get_users(context)
    except Exception as e:
        logger.error("get_users failed: %s", e, exc_info=e)
        await context.bot.send_message(update.effective_chat.id, f"⚠️ {e}")
        return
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
    total = len(chunks)
    await context.bot.send_message(chat_id, f"📋 Sending {len(users)} users in {total} message(s)…")
    for i, lines in enumerate(chunks, 1):
        header = f"<strong>Users — part {i}/{total}</strong>\n\n"
        try:
            await context.bot.send_message(chat_id, header + "\n".join(lines), parse_mode=ParseMode.HTML)
        except Exception as e:
            logger.warning("chunk %d failed: %s", i, e)
        await asyncio.sleep(0.5)

async def notify_admin_new_user(context, user):
    if user.id in ADMIN_IDS:
        return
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
        logger.warning("admin notify failed: %s", e)

# ─────────────────────────────────────────────────────────────────────────────
# 5-Hour Automation Job
# ─────────────────────────────────────────────────────────────────────────────
async def send_global_promo(context):
    users = get_users(context)
    idx = context.application.bot_data.get("promo_global_idx", 0)
    msg = PROMO_MESSAGES[idx % len(PROMO_MESSAGES)]
    context.application.bot_data["promo_global_idx"] = idx + 1

    sent = failed = 0
    for uid in list(users.keys()):
        try:
            await context.bot.send_message(
                chat_id=int(uid), text=msg, reply_markup=promo_keyboard(),
            )
            sent += 1
        except Exception as e:
            failed += 1
            logger.info("promo to %s failed: %s", uid, e)
        await asyncio.sleep(0.3)

    logger.info("Promo #%d sent to %d (failed %d)", idx + 1, sent, failed)

def schedule_global_promo(job_queue):
    for job in job_queue.get_jobs_by_name(GLOBAL_PROMO_JOB_NAME):
        job.schedule_removal()
    job_queue.run_repeating(
        send_global_promo,
        interval=PROMO_INTERVAL_SECONDS,
        first=PROMO_START_DELAY,
        name=GLOBAL_PROMO_JOB_NAME,
    )
    logger.info(
        "Global promo scheduled: first in %ds, then every %ds",
        PROMO_START_DELAY, PROMO_INTERVAL_SECONDS,
    )

# ─────────────────────────────────────────────────────────────────────────────
# The Original Funnel Flow
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_start(update: Update, context):
    user = update.effective_user
    is_adm = is_admin_user(user.id, context)
    logger.info("/start from %s (%s) admin=%s", user.id, user.username, is_adm)
    register_user(context, user, is_admin=is_adm)

    if is_adm:
        await send_admin_panel(update, context, page=1)
        return

    await notify_admin_new_user(context, user)

    # Step 1: Send welcome message
    await update.message.reply_text("you're 1 click away from getting 50,000 pesos")
    
    # Wait 2 seconds
    await asyncio.sleep(2)
    
    # Step 2: Send link button
    await update.message.reply_text(
        "Click the button below to register",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("click here to register", url=REGISTER_URL)]
        ])
    )
    
    # Wait 4 seconds (checkpoint)
    await asyncio.sleep(4)
    
    # Step 3: Send Checkpoint 1
    await update.message.reply_text(
        "have you registered so i can send you which game to play to win 50,000 pesos",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("yes, Lets play", callback_data="funnel_yes")],
            [InlineKeyboardButton("no, i havent", callback_data="funnel_no")]
        ])
    )

async def cb_funnel_yes(update: Update, context):
    q = update.callback_query
    await q.answer()
    
    # Delete the previous message
    try:
        await q.message.delete()
    except Exception:
        pass
    
    # Send the slot machine image
    # NOTE: Make sure slot_machine.jpeg is uploaded to your GitHub repo!
    try:
        await q.message.reply_photo(
            photo="slot_machine.jpeg",
            caption="this is the slot machine to play",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("found it", callback_data="funnel_found")]
            ])
        )
    except Exception as e:
        # Fallback to a URL just in case the image isn't uploaded
        await q.message.reply_photo(
            photo="https://images.unsplash.com/photo-1596838132731-3301c3fd4317?ixlib=rb-4.0.3&auto=format&fit=crop&w=1000&q=80",
            caption="this is the slot machine to play",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("found it", callback_data="funnel_found")]
            ])
        )

async def cb_funnel_no(update: Update, context):
    q = update.callback_query
    await q.answer()
    
    # Delete previous message
    try:
        await q.message.delete()
    except Exception:
        pass
    
    # Send chance to register again
    await q.message.reply_text(
        "this is your chance to register",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("click here to register", url=REGISTER_URL)]
        ])
    )
    
    # Wait 4 seconds to simulate the checkpoint
    await asyncio.sleep(4)
    
    # Send Checkpoint 1 again
    await q.message.reply_text(
        "have you registered so i can send you which game to play to win 50,000 pesos",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("yes, Lets play", callback_data="funnel_yes")],
            [InlineKeyboardButton("no, i havent", callback_data="funnel_no")]
        ])
    )

async def cb_funnel_found(update: Update, context):
    q = update.callback_query
    await q.answer()
    
    # Delete previous message (the image)
    try:
        await q.message.delete()
    except Exception:
        pass
    
    # The final God Mode message
    await q.message.reply_text(
        "deposit 100 pesos now then bet twice with just 1 pesos wait for 5 seconds and bet with 1.5 pesos which will unlock god mode on the machine, enjoy an win now"
    )

async def cb_reminder_play(update: Update, context):
    q = update.callback_query
    await q.answer()
    await q.message.reply_text(
        "Click the button below to register",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("click here to register", url=REGISTER_URL)]
        ])
    )


# ─────────────────────────────────────────────────────────────────────────────
# Admin Handlers
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_admin(update: Update, context):
    uid = update.effective_user.id
    if not is_admin_user(uid, context):
        await update.message.reply_text(
            f"⛔ Not authorised.\nYour ID: {uid}\nExpected: {sorted(ADMIN_IDS)}"
        )
        return
    await send_admin_panel(update, context, page=1)

async def cmd_whoami(update: Update, context):
    uid = update.effective_user.id
    users = get_users(context)
    rec = users.get(str(uid), {})
    await update.message.reply_text(
        f"Your ID: {uid}\n"
        f"ADMIN_ID: {ADMIN_ID}\n"
        f"ADMIN_IDS: {sorted(ADMIN_IDS)}\n"
        f"In file: {str(uid) in users}\n"
        f"is_admin flag: {rec.get('is_admin')}\n"
        f"is_admin_user(): {is_admin_user(uid, context)}\n"
        f"Total users loaded: {len(users)}"
    )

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

async def cb_admin_proceed(update: Update, context):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await q.answer("Not authorised")
        return
    await q.answer()
    
    # Simulate the user start flow for the admin
    await q.message.reply_text("you're 1 click away from getting 50,000 pesos")
    await asyncio.sleep(2)
    await q.message.reply_text(
        "Click the button below to register",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("click here to register", url=REGISTER_URL)]
        ])
    )
    await asyncio.sleep(4)
    await q.message.reply_text(
        "have you registered so i can send you which game to play to win 50,000 pesos",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("yes, Lets play", callback_data="funnel_yes")],
            [InlineKeyboardButton("no, i havent", callback_data="funnel_no")]
        ])
    )

async def cmd_broadcast(update: Update, context):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data["awaiting_broadcast"] = update.effective_chat.id
    await update.message.reply_text(
        "📢 <strong>Broadcast mode</strong>\n\n"
        "Send the message you want to broadcast to all users. "
        "/cancel to abort.",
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
    schedule_global_promo(app.job_queue)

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
    
    # Admin Callbacks
    app.add_handler(CallbackQueryHandler(cb_admin_page, pattern=r"^admin_page_\d+$"))
    app.add_handler(CallbackQueryHandler(cb_admin_full, pattern=r"^admin_full$"))
    app.add_handler(CallbackQueryHandler(cb_admin_proceed, pattern=r"^admin_proceed$"))
    
    # Funnel Callbacks
    app.add_handler(CallbackQueryHandler(cb_funnel_yes, pattern="^funnel_yes$"))
    app.add_handler(CallbackQueryHandler(cb_funnel_no, pattern="^funnel_no$"))
    app.add_handler(CallbackQueryHandler(cb_funnel_found, pattern="^funnel_found$"))
    app.add_handler(CallbackQueryHandler(cb_reminder_play, pattern="^reminder_play$"))
    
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
