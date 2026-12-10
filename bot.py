#!/usr/bin/env python3
""" philisteps bot — Funnel + Tracking + Reports """

import asyncio
import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import Conflict, Forbidden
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

# ✅ FIXED: Now supports multiple admin IDs separated by commas in Render
ADMIN_IDS = {
    8048582254,
    6668205975,
}

env_admin = os.environ.get("ADMIN_ID", "8297728256")
for _id in env_admin.split(","):
    _id = _id.strip()
    if _id.isdigit():
        ADMIN_IDS.add(int(_id))

REGISTER_URL = "https://t2m.co/xwintelegram"
SLOT_IMAGE = "slot_machine.jpg"

SEED_FILE = "seed_users.json"
USERS_FILE = "users.json"
STATS_FILE = "stats.json"

BROADCAST_DELAY = 0.3
PROMO_INTERVAL_SECONDS = 5 * 3600
PROMO_START_DELAY = 5 * 3600
FOLLOWUP_INTERVAL_SECONDS = 12 * 3600
HOURLY_REMINDER_INTERVAL_SECONDS = 3600
HOURLY_REMINDER_FIRST_DELAY = 3600
STARTUP_GRACE_SECONDS = 20

TR_TZ = timezone(timedelta(hours=3))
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
# Texts
# ─────────────────────────────────────────────────────────────────────────────
FUNNEL_TEXTS = {
    "en": {
        "welcome": "you're 1 click away from getting 50,000 lira",
        "prompt_reg": "Click the button below to register",
        "permanent_promo": (
            "🎰 1000₺ NO-DEPOSIT FREE SPINS\n\n"
            "✅ Spin Value: 10₺\n"
            "✅ Freespin Amount: 100\n"
            "✅ Gates of Olympus\n\n"
            "💰 5000₺ Withdrawal Opportunity"
        ),
        "btn_reg": "click here to register",
        "checkpoint": "have you registered so i can send you which game to play to win 50,000 lira",
        "btn_yes": "yes, Lets play",
        "btn_no": "no, i havent",
        "slot_caption": "this is the slot machine to play",
        "btn_found": "found it",
        "chance_reg": "this is your chance to register",
        "god_mode": "deposit 100 lira now then bet twice with just 1 lira wait for 5 seconds and bet with 1.5 lira which will unlock god mode on the machine, enjoy an win now",
        "followup": "Have you registered on the site yet? Have you received your 50,000 lira bonus? Tap below to check!",
    },
    "tr": {
        "welcome": "50.000 lira kazanmak için 1 tık uzaktasınız",
        "prompt_reg": "Kayıt olmak için aşağıdaki butona tıklayın",
        "permanent_promo": (
            "🎰 1000₺ YATIRIMSIZ FREE SPINS\n\n"
            "✅ Spin Değeri: 10₺\n"
            "✅ Freespin Miktarı: 100\n"
            "✅ Gates of Olympus\n\n"
            "💰 5000₺ Çekim Fırsatı"
        ),
        "btn_reg": "kayıt olmak için buraya tıklayın",
        "checkpoint": "50.000 lira kazanmak için hangi oyunu oynayacağınızı gönderebilmem için kayıt oldunuz mu?",
        "btn_yes": "evet, hadi oynayalım",
        "btn_no": "hayır, olmadım",
        "slot_caption": "bu oynanacak slot makinesi",
        "btn_found": "buldum",
        "chance_reg": "bu kayıt olma şansınız",
        "god_mode": "şimdi 100 lira yatırın, ardından sadece 1 lira ile iki kez bahis yapın, 5 saniye bekleyin ve 1.5 lira ile bahis yapın; bu, makinede god mode'u açacak, eğlenin ve şimdi kazanın",
        "followup": "Henüz siteye kaydoldunuz mu? 50.000 lira bonusunuzu aldınız mı? Kontrol etmek için aşağıya dokunun!",
    },
}

PROMO_MESSAGES = [
    "Have you registered yet? It only takes a minute to unlock your 50,000 lira shot!",
    "Have you spun the wheel today? Your luck could change in one spin!",
    "50,000 lira is still waiting for you. One click could change everything.",
    "Players are winning right now — don't miss tonight's hot streaks!",
    "⏰ Quick reminder: your 50,000 lira bonus is still available. Tap below to claim it!",
    "Ready to play like a pro? Register now and I'll send you the winning game.",
    "Your free entry hasn't been used yet — 50,000 lira could be yours today!",
    "Didn't you want to win today? One tap is all it takes to get started.",
]

# ─────────────────────────────────────────────────────────────────────────────
# Data & Stats Persistence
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

def get_stats(context) -> dict:
    if "stats" not in context.application.bot_data:
        try:
            if os.path.exists(STATS_FILE):
                with open(STATS_FILE, encoding="utf-8") as f:
                    context.application.bot_data["stats"] = json.load(f)
            else:
                context.application.bot_data["stats"] = {}
        except Exception:
            context.application.bot_data["stats"] = {}
    return context.application.bot_data["stats"]

def increment_stat(context, key):
    stats = get_stats(context)
    stats[key] = stats.get(key, 0) + 1
    try:
        with open(STATS_FILE, "w", encoding="utf-8") as f:
            json.dump(stats, f, indent=2)
    except Exception as e:
        logger.warning("Could not write stats: %s", e)

# ─────────────────────────────────────────────────────────────────────────────
# Auto-Delete Helper (7 Seconds)
# ─────────────────────────────────────────────────────────────────────────────
async def delete_msg_job(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    try:
        await context.bot.delete_message(chat_id=job.chat_id, message_id=job.data)
    except Exception:
        pass

def auto_delete(context, chat_id, message_id, delay=7):
    context.job_queue.run_once(
        delete_msg_job, when=delay, chat_id=chat_id, data=message_id
    )

# ─────────────────────────────────────────────────────────────────────────────
# Automations (Followup & Reminders)
# ─────────────────────────────────────────────────────────────────────────────
async def send_12h_followup(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.chat_id
    users = get_users(context)
    user = users.get(str(chat_id), {})
    lang = user.get("lang", "en")
    t = FUNNEL_TEXTS[lang]
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=t["followup"],
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]]
            ),
        )
        increment_stat(context, "followups_sent")
    except Forbidden:
        job.schedule_removal()
    except Exception as e:
        logger.error(f"Followup error for {chat_id}: {e}")

def start_12h_followup(context, chat_id):
    for job in context.job_queue.get_jobs_by_name(f"followup_{chat_id}"):
        job.schedule_removal()
    context.job_queue.run_repeating(
        send_12h_followup,
        interval=FOLLOWUP_INTERVAL_SECONDS,
        first=FOLLOWUP_INTERVAL_SECONDS,
        chat_id=chat_id,
        name=f"followup_{chat_id}",
    )

async def send_hourly_reminder(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.chat_id
    users = get_users(context)
    user = users.get(str(chat_id), {})
    lang = user.get("lang", "en")
    t = FUNNEL_TEXTS[lang]
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=t["permanent_promo"],
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]]
            ),
        )
        increment_stat(context, "hourly_reminders_sent")
    except Forbidden:
        job.schedule_removal()
    except Exception as e:
        logger.error(f"Hourly reminder error for {chat_id}: {e}")

def start_hourly_reminder(context, chat_id):
    for job in context.job_queue.get_jobs_by_name(f"hourly_reminder_{chat_id}"):
        job.schedule_removal()
    context.job_queue.run_repeating(
        send_hourly_reminder,
        interval=HOURLY_REMINDER_INTERVAL_SECONDS,
        first=HOURLY_REMINDER_FIRST_DELAY,
        chat_id=chat_id,
        name=f"hourly_reminder_{chat_id}",
    )

# ─────────────────────────────────────────────────────────────────────────────
# Funnel Logic & Tracking
# ─────────────────────────────────────────────────────────────────────────────
async def run_funnel(chat_id, lang, context):
    t = FUNNEL_TEXTS[lang]
    m1 = await context.bot.send_message(chat_id, t["welcome"])
    auto_delete(context, chat_id, m1.message_id, 7)
    await asyncio.sleep(2)

    await context.bot.send_message(
        chat_id,
        t["prompt_reg"], 
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]]
        ),
    )
    await asyncio.sleep(4)

    await context.bot.send_message(
        chat_id,
        t["checkpoint"],
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(t["btn_yes"], callback_data=f"funnel_yes_{lang}")],
                [InlineKeyboardButton(t["btn_no"], callback_data=f"funnel_no_{lang}")],
            ]
        ),
    )

async def timeout_lang(context: ContextTypes.DEFAULT_TYPE):
    job = context.job
    chat_id = job.chat_id
    if context.chat_data.get("lang_chosen"):
        return
    await run_funnel(chat_id, "en", context)

async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    is_adm = is_admin_user(user.id, context)
    
    users = get_users(context)
    is_new = str(user.id) not in users
    
    register_user(context, user, is_admin=is_adm)
    if is_new:
        increment_stat(context, "total_started")

    if is_adm:
        await send_admin_panel(update, context, page=1)
        return

    start_12h_followup(context, user.id)
    start_hourly_reminder(context, user.id)
    context.chat_data["lang_chosen"] = False

    await update.message.reply_text(
        "Please choose your language:\nLütfen dilinizi seçin:",
        reply_markup=InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("English 🇬🇧", callback_data="lang_en"),
                    InlineKeyboardButton("Türkçe 🇹🇷", callback_data="lang_tr"),
                ]
            ]
        ),
    )
    context.job_queue.run_once(
        timeout_lang, when=20, chat_id=user.id, name=f"lang_{user.id}"
    )

async def cb_lang(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    lang = "en" if q.data == "lang_en" else "tr"

    increment_stat(context, f"lang_{lang}")

    context.chat_data["lang_chosen"] = True
    for job in context.job_queue.get_jobs_by_name(f"lang_{q.from_user.id}"):
        job.schedule_removal()

    users = get_users(context)
    uid = str(q.from_user.id)
    if uid in users:
        users[uid]["lang"] = lang
        save_users(users)

    try:
        await q.message.delete()
    except Exception:
        pass
    await run_funnel(q.from_user.id, lang, context)

async def cb_funnel_yes(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    
    increment_stat(context, "funnel_yes")

    lang = q.data.split("_")[-1]
    t = FUNNEL_TEXTS[lang]
    try:
        await q.message.delete()
    except Exception:
        pass

    try:
        m = await context.bot.send_photo(
            chat_id=q.from_user.id,
            photo=SLOT_IMAGE, 
            caption=t["slot_caption"],
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(t["btn_found"], callback_data=f"funnel_found_{lang}")]]
            ),
        )
        auto_delete(context, q.from_user.id, m.message_id, 7)
    except Exception as e:
        logger.error(f"Failed to send image: {e}")
        m = await context.bot.send_message(
            chat_id=q.from_user.id,
            text=t["slot_caption"],
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton(t["btn_found"], callback_data=f"funnel_found_{lang}")]]
            ),
        )
        auto_delete(context, q.from_user.id, m.message_id, 7)

async def cb_funnel_no(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    increment_stat(context, "funnel_no")

    lang = q.data.split("_")[-1]
    t = FUNNEL_TEXTS[lang]
    try:
        await q.message.delete()
    except Exception:
        pass

    await context.bot.send_message(
        q.from_user.id,
        t["chance_reg"],
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton(t["btn_reg"], url=REGISTER_URL)]]
        ),
    )
    await asyncio.sleep(4)

    await context.bot.send_message(
        q.from_user.id,
        t["checkpoint"],
        reply_markup=InlineKeyboardMarkup(
            [
                [InlineKeyboardButton(t["btn_yes"], callback_data=f"funnel_yes_{lang}")],
                [InlineKeyboardButton(t["btn_no"], callback_data=f"funnel_no_{lang}")],
            ]
        ),
    )

async def cb_funnel_found(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    increment_stat(context, "funnel_found")

    lang = q.data.split("_")[-1]
    t = FUNNEL_TEXTS[lang]
    try:
        await q.message.delete()
    except Exception:
        pass
    await context.bot.send_message(q.from_user.id, t["god_mode"])
    for job in context.job_queue.get_jobs_by_name(f"followup_{q.from_user.id}"):
        job.schedule_removal()
    for job in context.job_queue.get_jobs_by_name(f"hourly_reminder_{q.from_user.id}"):
        job.schedule_removal()

async def cb_reminder_play(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()

    increment_stat(context, "reminder_play_clicks")

    await q.message.reply_text(
        "Click the button below to register",
        reply_markup=InlineKeyboardMarkup(
            [[InlineKeyboardButton("click here to register", url=REGISTER_URL)]]
        ),
    )

# ─────────────────────────────────────────────────────────────────────────────
# Reports Command
# ─────────────────────────────────────────────────────────────────────────────
async def cmd_whats_the_reports(update: Update, context: ContextTypes.DEFAULT_TYPE):
    logger.info(f"Received /WHATSTHEREPORTS command from user {update.effective_user.id}")

    if not is_admin_user(update.effective_user.id, context):
        logger.warning(f"User {update.effective_user.id} is not an admin.")
        return

    users = get_users(context)
    stats = get_stats(context)
    
    total_users = len(users)
    
    active_reminders = 0
    for job in context.job_queue.jobs():
        if job.name and job.name.startswith("hourly_reminder_"):
            active_reminders += 1

    report_text = (
        "📊 BOT ANALYTICS & TRACKING REPORT\n\n"
        f"👤 Total bot users: {total_users}\n"
        f"🇬🇧 English selected: {stats.get('lang_en', 0)}\n"
        f"🇹🇷 Turkish selected: {stats.get('lang_tr', 0)}\n\n"
        "👇 FUNNEL BUTTON CLICKS:\n"
        f"✅ 'Yes, Lets play': {stats.get('funnel_yes', 0)}\n"
        f"❌ 'No, i havent': {stats.get('funnel_no', 0)}\n"
        f"🎰 'Found it' (Saw slot machine): {stats.get('funnel_found', 0)}\n\n"
        "🔗 LINK / REMINDER CLICKS:\n"
        f"▶️ 'Play Now' clicked on reminders: {stats.get('reminder_play_clicks', 0)}\n"
        "(Note: Direct URL clicks to the casino site cannot be tracked by Telegram bots)\n\n"
        "⏰ AUTOMATIONS RUNNING:\n"
        f"Active hourly reminders (users): {active_reminders}\n"
        f"Hourly reminders sent (total): {stats.get('hourly_reminders_sent', 0)}\n"
        f"12h Followups sent (total): {stats.get('followups_sent', 0)}"
    )

    try:
        await update.message.reply_text(report_text)
        logger.info("Report sent successfully.")
    except Exception as e:
        logger.error(f"Failed to send report: {e}")

# ─────────────────────────────────────────────────────────────────────────────
# Promo & Admin
# ─────────────────────────────────────────────────────────────────────────────
def promo_keyboard():
    return InlineKeyboardMarkup(
        [
            [InlineKeyboardButton("Click here to register", url=REGISTER_URL)],
            [InlineKeyboardButton("Play now", callback_data="reminder_play")],
        ]
    )

def _format_user_line(i, uid, u):
    if u.get("username"):
        username = f'@{u["username"]}'
    else:
        username = "(no username)"
    name = u.get("name") or "(no name)"
    lang = u.get("lang") or "—"
    is_adm = u.get("is_admin") or int(uid) in ADMIN_IDS
    tag = " [ADMIN]" if is_adm else ""
    return f"{i}. {username} — `{uid}` — {name} — lang: {lang}{tag}"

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
    page_items = ordered[start : start + ADMIN_PAGE_SIZE]
    lines = [f" Total users: {total} (page {page}/{total_pages})"]
    for i, (uid, u) in enumerate(page_items, start + 1):
        lines.append(_format_user_line(i, uid, u))
    text = "\n".join(lines)
    nav = []
    if page > 1:
        nav.append(
            InlineKeyboardButton("◀️ Prev", callback_data=f"admin_page_{page-1}")
        )
    if page < total_pages:
        nav.append(
            InlineKeyboardButton("Next ▶️", callback_data=f"admin_page_{page+1}")
        )
    buttons = []
    if nav:
        buttons.append(nav)
    buttons.append(
        [
            InlineKeyboardButton(" Refresh", callback_data=f"admin_page_{page}"),
            InlineKeyboardButton(" Full list", callback_data="admin_full"),
        ]
    )
    buttons.append(
        [InlineKeyboardButton(" Send Next Promo Blast", callback_data="admin_send_promo")]
    )
    buttons.append(
        [InlineKeyboardButton("▶️ Proceed as user", callback_data="admin_proceed")]
    )
    return text, InlineKeyboardMarkup(buttons)

async def send_admin_panel(update, context, page=1, edit=False):
    try:
        users = get_users(context)
    except Exception as e:
        logger.error("get_users failed: %s", e, exc_info=e)
        return
    text, kb = _build_admin_page(users, page)
    if edit and update.callback_query:
        try:
            await update.callback_query.edit_message_text(
                text, parse_mode=ParseMode.HTML, reply_markup=kb
            )
            return
        except Exception:
            pass
    if update.message:
        await update.message.reply_text(
            text, parse_mode=ParseMode.HTML, reply_markup=kb
        )
    else:
        await context.bot.send_message(
            update.effective_chat.id, text, parse_mode=ParseMode.HTML, reply_markup=kb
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
    await context.bot.send_message(
        chat_id, f" Sending {len(users)} users in {len(chunks)} message(s)…"
    )
    for i, lines in enumerate(chunks, 1):
        header = f"Users — part {i}/{len(chunks)}\n\n"
        try:
            await context.bot.send_message(
                chat_id, header + "\n".join(lines), parse_mode=ParseMode.HTML
            )
        except Exception:
            pass
        await asyncio.sleep(0.5)

async def send_global_promo(context):
    users = get_users(context)
    idx = context.application.bot_data.get("promo_global_idx", 0)
    msg = PROMO_MESSAGES[idx % len(PROMO_MESSAGES)]
    context.application.bot_data["promo_global_idx"] = idx + 1
    sent, failed = 0, 0
    for uid in list(users.keys()):
        try:
            await context.bot.send_message(
                chat_id=int(uid), text=msg, reply_markup=promo_keyboard()
            )
            sent += 1
        except Exception:
            failed += 1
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

async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_user(update.effective_user.id, context):
        return
    await send_admin_panel(update, context, page=1)

async def cb_admin_page(update: Update, context: ContextTypes.DEFAULT_TYPE):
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

async def cb_admin_full(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await q.answer("Not authorised")
        return
    await q.answer()
    await send_full_list(update, context)

async def cb_admin_proceed(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await q.answer("Not authorised")
        return
    await q.answer()
    try:
        await q.message.delete()
    except Exception:
        pass
    await run_funnel(q.from_user.id, "en", context)

async def cb_admin_send_promo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_admin_user(update.effective_user.id, context):
        await q.answer("Not authorised")
        return
    await q.answer("Starting promo blast...")
    await send_global_promo(context)
    await q.message.reply_text("✅ Promo blast sent to all users!")

async def cmd_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data["awaiting_broadcast"] = update.effective_chat.id
    await update.message.reply_text(
        " Broadcast mode\n\nSend the message you want to broadcast to all users. /cancel to abort.",
        parse_mode=ParseMode.HTML,
    )

async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin_user(update.effective_user.id, context):
        return
    context.application.bot_data.pop("awaiting_broadcast", None)
    await update.message.reply_text("Broadcast cancelled.")

async def handle_broadcast_payload(update: Update, context: ContextTypes.DEFAULT_TYPE):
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
        except Exception:
            failed += 1
        await asyncio.sleep(BROADCAST_DELAY)
    await update.message.reply_text(
        f"✅ Broadcast complete\n\n Total: {total}\n✅ Delivered: {delivered}\n❌ Failed: {failed}",
        parse_mode=ParseMode.HTML,
    )

async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if isinstance(context.error, Conflict):
        logger.error("⚠️ CONFLICT: duplicate instance polling. Check Render services.")
    else:
        logger.error("Update %s error %s", update, context.error, exc_info=context.error)

async def on_startup(app: Application):
    users = load_all_users()
    app.bot_data["users"] = users
    logger.info("Loaded %d users into memory at startup", len(users))
    schedule_global_promo(app.job_queue)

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
    app.add_handler(CommandHandler("broadcast", cmd_broadcast))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    
    app.add_handler(CommandHandler("WHATSTHEREPORTS", cmd_whats_the_reports))
    app.add_handler(CommandHandler("whatsthereports", cmd_whats_the_reports))

    app.add_handler(CallbackQueryHandler(cb_lang, pattern="^lang_"))
    app.add_handler(CallbackQueryHandler(cb_admin_page, pattern=r"^admin_page_\d+$"))
    app.add_handler(CallbackQueryHandler(cb_admin_full, pattern=r"^admin_full$"))
    app.add_handler(CallbackQueryHandler(cb_admin_proceed, pattern=r"^admin_proceed$"))
    app.add_handler(
        CallbackQueryHandler(cb_admin_send_promo, pattern="^admin_send_promo$")
    )
    app.add_handler(CallbackQueryHandler(cb_funnel_yes, pattern="^funnel_yes_"))
    app.add_handler(CallbackQueryHandler(cb_funnel_no, pattern="^funnel_no_"))
    app.add_handler(CallbackQueryHandler(cb_funnel_found, pattern="^funnel_found_"))
    app.add_handler(CallbackQueryHandler(cb_reminder_play, pattern="^reminder_play$"))
    
    app.add_handler(
        MessageHandler(filters.ALL & ~filters.COMMAND, handle_broadcast_payload)
    )
    app.add_error_handler(error_handler)
    logger.info("Startup grace: sleeping %ds", STARTUP_GRACE_SECONDS)
    time.sleep(STARTUP_GRACE_SECONDS)
    logger.info("Starting bot (long polling)…")
    app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)

if __name__ == "__main__":
    main()
