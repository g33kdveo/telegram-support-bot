import json
import math
import sqlite3
import os
import random
import string
import time
import asyncio
import copy
import uuid
import re
import hashlib
import urllib.parse
import threading
import requests
from contextlib import asynccontextmanager
from html import escape as html_escape
from http.server import SimpleHTTPRequestHandler, HTTPServer, ThreadingHTTPServer

# Monkey patch Pyppeteer to allow running in threads (disables signal handlers)
import pyppeteer.launcher
original_launcher_init = pyppeteer.launcher.Launcher.__init__
def patched_launcher_init(self, *args, **kwargs):
    kwargs['handleSIGINT'] = False
    kwargs['handleSIGTERM'] = False
    kwargs['handleSIGHUP'] = False
    original_launcher_init(self, *args, **kwargs)
pyppeteer.launcher.Launcher.__init__ = patched_launcher_init

from scraper import RogersRoofingScraper, fetch_authenticated_stock_snapshot, get_stored_cookies
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat, BotCommandScopeChatAdministrators, WebAppInfo, __version__ as ptb_version
from telegram.error import ChatMigrated
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler, filters,
    CallbackQueryHandler, ContextTypes
)

BOT_INSTANCE_ID = uuid.uuid4().hex[:8]
BOT_STARTED_AT = time.time()

# ===== CONFIG =====
TOKEN = os.getenv("BOT_TOKEN")
PRICE_ADMIN_ID = 6006281662
ADMIN_IDS = [int(x) for x in os.getenv("ADMIN_IDS", "").split(",") if x.strip()]
if PRICE_ADMIN_ID not in ADMIN_IDS:
    ADMIN_IDS.append(PRICE_ADMIN_ID)
SUPPORT_GROUP_ID = int(os.getenv("SUPPORT_GROUP_ID") or 0)
WEBAPP_URL = os.getenv("WEBAPP_URL")

CHADS_USERNAME = os.getenv("CHADS_USERNAME")
CHADS_PASSWORD = os.getenv("CHADS_PASSWORD")
CHADS_COOKIE = os.getenv("CHADS_COOKIE")
CHADS_API_KEY = "10158.426.2c537a06-1eeb-5fb9-8467-fd12c44af451"

if not WEBAPP_URL and os.getenv("RAILWAY_PUBLIC_DOMAIN"):
    WEBAPP_URL = f"https://{os.getenv('RAILWAY_PUBLIC_DOMAIN')}/webapp.html"

REVIEW_CHANNEL_ID = os.getenv("REVIEW_CHANNEL_ID")
REVIEW_TOPIC_ID = int(os.getenv("REVIEW_TOPIC_ID") or 0)
DB_FILE = os.getenv("DB_FILE", "bot_database.db")
APP_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.abspath(
    os.getenv("DATA_DIR") or os.path.dirname(os.path.abspath(DB_FILE))
)
TICKET_TIMEOUT = 24 * 60 * 60
REFERRAL_CHAT_ID = -1003786439934
REFERRAL_TOPIC_ID = 575
RETENTION_DAYS = int(os.getenv("RETENTION_DAYS") or 15)
DELETE_TIMEOUT = 14 * 24 * 60 * 60
SETTINGS_FILE = os.path.join(DATA_DIR, "webapp_settings.json")
LEGACY_SETTINGS_FILE = os.path.join(APP_DIR, "webapp_settings.json")
STOCK_STATE_FILE = os.path.join(DATA_DIR, "stock_monitor_state.json")
LEGACY_STOCK_STATE_FILE = os.path.join(APP_DIR, "stock_monitor_state.json")
PRODUCT_CACHE_FILE = os.path.join(DATA_DIR, "scraped_products.json")
CATALOG_REFRESH_STATE_FILE = os.path.join(DATA_DIR, "catalog_refresh_state.json")
SESSION_REFRESH_COOLDOWN = 10 * 60
STOCK_NOTIFICATION_COOLDOWN = 24 * 60 * 60
MANUAL_STOCK_CHECK_COOLDOWN = 5 * 60
STOCK_MONITOR_RETRY_DELAY = 5
STOCK_MONITOR_MAX_ATTEMPTS = 3
ADMIN_TOKEN = hashlib.sha256((TOKEN or "fallback").encode()).hexdigest()[:32]

# ===== GLOBAL STATE =====
DEFAULT_CONFIG = {
    "texts": {
        "welcome": "👋 Hi! Thanks for reaching out to GeekdHouse Support Bot.\n\nWe want to help you as best as we can.\n\nPlease create one ticket per user at a time.\n\nChoose an option from the menu below:",
        "ticket_created": "✅ Your ticket has been created! 🎉\n\n🎫 Ticket {ticket_id} has been sent to our staff.\n⏳ They will be with you shortly! 🚀\n\nUse /mytickets to view your ticket.",
        "service_closed": "⛔ Sorry, this service is currently closed. Please choose another option."
    },
    "menu": [
        {
            "id": "shop_webapp",
            "name": "🛍️ Open Shop",
            "type": "web_app",
            "visible": True
        },
        {
            "id": "create_order",
            "name": "🛒 Create an Order",
            "type": "category",
            "visible": True,
            "message": "✅ You selected: 🛒 Create Order\n\n👇 Next, please choose from the options below:",
            "items": [
                {"id": "order_singles", "name": "📦 Singles (1-5 pieces)", "type": "service", "status": True, "visible": True, "response_message": "✅ You have chosen {service_name}\nYour ticket has been created! 🎉\n\nPlease have your order ready!\n🎫 Ticket {ticket_id} has been sent to our staff.\n⏳ They will be with you shortly! 🚀"},
                {"id": "order_value", "name": "🔽🛬Value Shipping ($75 Minimum)", "type": "service", "status": True, "visible": True, "response_message": "✅ You have chosen {service_name}\nYour ticket has been created! 🎉\n\nPlease have your order ready!\n🎫 Ticket {ticket_id} has been sent to our staff.\n⏳ They will be with you shortly! 🚀"},
                {"id": "order_bulk", "name": "🚛 Bulk (10+ pieces SHIPPED)", "type": "service", "status": True, "visible": True, "response_message": "✅ You have chosen {service_name}\nYour ticket has been created! 🎉\n\nPlease have your order ready!\n🎫 Ticket {ticket_id} has been sent to our staff.\n⏳ They will be with you shortly! 🚀"}
            ]
        },
        {
            "id": "support",
            "name": "❓ Support",
            "type": "service",
            "status": True,
            "visible": True
        }
    ]
}

global_config = copy.deepcopy(DEFAULT_CONFIG)

# ===== PERSISTENCE HELPERS =====
def init_db():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS tickets (
        id TEXT PRIMARY KEY,
        user_id INTEGER,
        section TEXT,
        status TEXT DEFAULT 'Created',
        created_at REAL,
        last_activity REAL,
        closed INTEGER DEFAULT 0
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        banned INTEGER DEFAULT 0,
        started INTEGER DEFAULT 0
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS referrals (
        code TEXT PRIMARY KEY,
        user_id INTEGER,
        created_at REAL
    )''')
    c.execute('''CREATE TABLE IF NOT EXISTS config (
        key TEXT PRIMARY KEY,
        value TEXT
    )''')
    conn.commit()

    try:
        c.execute("ALTER TABLE users ADD COLUMN points INTEGER DEFAULT 0")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        c.execute("ALTER TABLE tickets ADD COLUMN referral_code TEXT")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    try:
        c.execute("ALTER TABLE tickets ADD COLUMN last_prompt_at REAL")
        c.execute("ALTER TABLE tickets ADD COLUMN snooze_until REAL")
        conn.commit()
    except sqlite3.OperationalError:
        pass

    return conn


def migrate_json_to_db(conn):
    json_file = "bot_data.json"
    if os.path.exists(json_file):
        print("📦 Found bot_data.json, migrating to SQLite…")
        try:
            with open(json_file, 'r') as f:
                data = json.load(f)

            c = conn.cursor()

            c.execute("SELECT value FROM config WHERE key = 'migration_done'")
            if c.fetchone():
                print("ℹ️ Migration already marked as done in DB. Skipping JSON import.")
                return

            c.execute("SELECT count(*) FROM tickets")
            if c.fetchone()[0] > 0:
                print("ℹ️ Tickets table is not empty. Skipping JSON migration to prevent overwrite.")
                c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", ("migration_done", "1"))
                conn.commit()
                return

            tickets = data.get("tickets", {})
            for k, v in tickets.items():
                if k.isdigit():
                    t_id = v.get('id', f"OLD-{k}")
                    u_id = int(k)
                else:
                    t_id = v.get('id', k)
                    u_id = v.get('user_id', 0)

                c.execute("INSERT OR IGNORE INTO tickets (id, user_id, section, created_at, last_activity, closed) VALUES (?, ?, ?, ?, ?, ?)",
                          (t_id, u_id, v.get('section', 'Support'), v.get('created_at', time.time()), v.get('last_activity', time.time()), 0))

            for uid in data.get("user_started", []):
                c.execute("INSERT OR IGNORE INTO users (user_id, started) VALUES (?, 1)", (uid,))

            if "config" in data:
                c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", ("main_config", json.dumps(data["config"])))

            if "counter" in data:
                c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", ("ticket_counter", str(data["counter"])))

            c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", ("migration_done", "1"))
            conn.commit()
            print("✅ Migration complete. Renaming bot_data.json to bot_data.json.bak")
            os.rename(json_file, json_file + ".bak")
        except Exception as e:
            print(f"❌ Migration failed: {e}")


def load_config():
    global global_config
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    c.execute("SELECT value FROM config WHERE key = 'main_config'")
    row = c.fetchone()
    if row:
        loaded_conf = json.loads(row[0])
        global_config.update(loaded_conf)

        for k, v in DEFAULT_CONFIG["texts"].items():
            if k not in global_config["texts"]:
                global_config["texts"][k] = v

        def sync_menu(default_items, target_items):
            target_ids = {x['id'] for x in target_items}
            for item in default_items:
                if item['id'] not in target_ids:
                    target_items.append(item)
                elif item.get('items'):
                    target_item = next((x for x in target_items if x['id'] == item['id']), None)
                    if target_item:
                        if 'items' not in target_item: target_item['items'] = []
                        sync_menu(item['items'], target_item['items'])

        if "menu" in global_config:
            sync_menu(DEFAULT_CONFIG["menu"], global_config["menu"])
    else:
        save_config()

    file_settings = _load_webapp_settings()
    db_settings = global_config.get("webapp_settings")
    if file_settings and db_settings:
        file_hidden = len(file_settings.get('h', []))
        db_hidden = len(db_settings.get('h', []))
        if file_hidden > db_hidden:
            global_config["webapp_settings"] = file_settings
            print(f"📦 Using file settings ({file_hidden} hidden) over DB ({db_hidden} hidden)")
        else:
            print(f"📦 Using DB settings ({db_hidden} hidden items)")
    elif file_settings and not db_settings:
        global_config["webapp_settings"] = file_settings
        print(f"📦 Loaded webapp settings from file ({len(file_settings.get('h', []))} hidden items)")
    elif db_settings:
        print(f"📦 Using DB settings ({len(db_settings.get('h', []))} hidden items)")
        _save_webapp_settings()

    conn.close()


def save_config():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", ("main_config", json.dumps(global_config)))
    conn.commit()
    conn.close()
    _save_webapp_settings()


def _save_webapp_settings():
    try:
        settings = global_config.get("webapp_settings", {"h": [], "r": {}})
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
    except Exception as e:
        print(f"⚠️ Could not save webapp_settings.json: {e}")


def _load_webapp_settings():
    try:
        settings_path = next(
            (
                path
                for path in (SETTINGS_FILE, LEGACY_SETTINGS_FILE)
                if os.path.exists(path)
            ),
            None,
        )
        if settings_path:
            with open(settings_path, "r", encoding="utf-8") as f:
                settings = json.load(f)
            if isinstance(settings, dict):
                return settings
    except Exception as e:
        print(f"⚠️ Could not load webapp_settings.json: {e}")
    return None


def get_next_counter():
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT value FROM config WHERE key = 'ticket_counter'")
    row = c.fetchone()
    count = int(row[0]) if row else 0
    count += 1
    c.execute("INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)", ("ticket_counter", str(count)))
    conn.commit()
    conn.close()
    return count


def generate_ticket_id():
    count = get_next_counter()

    if count < 100:
        suffix = str(count)
    else:
        def num_to_letters(n):
            res = ""
            while n > 0:
                n, remainder = divmod(n - 1, 26)
                res = chr(65 + remainder) + res
            return res
        suffix = num_to_letters(count - 99)

    random_chars = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))
    return f"{random_chars}-{suffix}"


# ===== DB HELPERS =====
def db_get_ticket(ticket_id):
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE id = ?", (ticket_id,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def db_get_active_tickets(user_id):
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE user_id = ? AND closed = 0 ORDER BY created_at DESC", (user_id,))
    rows = c.fetchall()
    conn.close()
    return [dict(row) for row in rows]


def db_create_ticket(ticket_id, user_id, section, referral_code=None):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO tickets (id, user_id, section, created_at, last_activity, referral_code) VALUES (?, ?, ?, ?, ?, ?)",
              (ticket_id, user_id, section, time.time(), time.time(), referral_code))
    conn.commit()
    conn.close()


def db_update_ticket_activity(ticket_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE tickets SET last_activity = ?, last_prompt_at = NULL, snooze_until = NULL WHERE id = ?", (time.time(), ticket_id))
    conn.commit()
    conn.close()


def db_update_ticket_status(ticket_id, status):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE tickets SET status = ? WHERE id = ?", (status, ticket_id))
    conn.commit()
    conn.close()


def db_close_ticket(ticket_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("UPDATE tickets SET closed = 1 WHERE id = ?", (ticket_id,))
    conn.commit()
    conn.close()


def db_is_user_banned(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT banned FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row and row[0] == 1


def db_set_user_banned(user_id, banned):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (user_id, started) VALUES (?, 1)", (user_id,))
    c.execute("UPDATE users SET banned = ? WHERE user_id = ?", (1 if banned else 0, user_id))
    conn.commit()
    conn.close()


def db_register_user(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (user_id, started) VALUES (?, 1)", (user_id,))
    conn.commit()
    conn.close()


def db_get_referral(code):
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM referrals WHERE code = ?", (code,))
    row = c.fetchone()
    conn.close()
    return dict(row) if row else None


def db_create_referral(code, user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT INTO referrals (code, user_id, created_at) VALUES (?, ?, ?)", (code, user_id, time.time()))
    conn.commit()
    conn.close()


def db_get_user_points(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT points FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row[0] if row else 0


def db_add_user_points(user_id, points):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("INSERT OR IGNORE INTO users (user_id, started) VALUES (?, 1)", (user_id,))
    c.execute("UPDATE users SET points = points + ? WHERE user_id = ?", (points, user_id))
    conn.commit()
    conn.close()


def db_check_user_started(user_id):
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT started FROM users WHERE user_id = ?", (user_id,))
    row = c.fetchone()
    conn.close()
    return row is not None


def resolve_ticket_id(update: Update, context):
    import re
    ticket_pattern = re.compile(r'^[A-Z0-9]+-\d+$')

    ticket_id = context.user_data.get('reply_ticket_id')
    if ticket_id:
        return ticket_id

    if context.args:
        for arg in context.args:
            candidate = arg.strip().upper()
            if ticket_pattern.match(candidate):
                t = db_get_ticket(candidate)
                if t:
                    context.user_data['reply_ticket_id'] = candidate
                    return candidate

    if update.message and update.message.reply_to_message:
        text = update.message.reply_to_message.text or update.message.reply_to_message.caption or ""
        m = re.search(r'Ticket[:\s]+([A-Z0-9]+-\d+)', text)
        if m:
            candidate = m.group(1)
            t = db_get_ticket(candidate)
            if t:
                context.user_data['reply_ticket_id'] = candidate
                return candidate

    return None


async def send_to_support_group(bot, text, photo=None, **kwargs):
    global SUPPORT_GROUP_ID
    if not SUPPORT_GROUP_ID:
        print(f"⚠️ Cannot send message to support group: ID is 0. Message: {text}")
        return
    try:
        if photo:
            await bot.send_photo(chat_id=SUPPORT_GROUP_ID, photo=photo, caption=text, **kwargs)
        else:
            await bot.send_message(chat_id=SUPPORT_GROUP_ID, text=text, **kwargs)
    except ChatMigrated as e:
        print(f"⚠️ Group upgraded to Supergroup. Updating SUPPORT_GROUP_ID to {e.new_chat_id}")
        SUPPORT_GROUP_ID = e.new_chat_id
        if photo:
            await bot.send_photo(chat_id=SUPPORT_GROUP_ID, photo=photo, caption=text, **kwargs)
        else:
            await bot.send_message(chat_id=SUPPORT_GROUP_ID, text=text, **kwargs)


async def handle_chat_migration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global SUPPORT_GROUP_ID
    new_id = update.message.migrate_to_chat_id
    print(f"⚠️ Group upgraded to Supergroup (Event). Updating SUPPORT_GROUP_ID to {new_id}")
    SUPPORT_GROUP_ID = new_id


# ===== MENU HELPERS =====
def find_menu_item(menu, target_id):
    for i, item in enumerate(menu):
        if item['id'] == target_id:
            return item, menu, i
        if item.get('items'):
            found, parent, idx = find_menu_item(item['items'], target_id)
            if found:
                return found, parent, idx
    return None, None, None


# ===== ADMIN HELPERS =====
def get_admin_help_text(context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.get('reply_ticket_id'):
        return (
            "\n\n📝 <b>Reply Mode Commands:</b>\n"
            "/done — Exit reply mode\n"
            "/close — Close the current ticket\n"
            "/ticketstatus &lt;status&gt; — Update ticket status\n"
            "/ticketinfo — View ticket details\n"
            "/ping — Ping the user\n"
            "/cancel — Cancel current action\n"
            "/help — Show this help"
        )
    else:
        return (
            "\n\n🛠️ <b>Admin Commands:</b>\n"
            "/reply — Reply to a ticket\n"
            "/settings — Bot settings\n"
            "/appsettings — Manage web app\n"
            "/status &lt;service&gt; &lt;open|closed&gt; — Toggle service\n"
            "/ticketinfo &lt;id&gt; — View ticket details\n"
            "/block &lt;user_id&gt; — Block a user\n"
            "/unblock &lt;user_id&gt; — Unblock a user\n"
            "/listreferrals — List all referral codes\n"
            "/myreferrals &lt;id&gt; addpoint/removepoint &lt;n&gt; — Manage points\n"
            "/help — Show this help"
        )


# ===== WEBAPP HELPERS =====
def get_webapp_url(user_id, admin_mode=False):
    base_url = WEBAPP_URL
    if not base_url:
        return None

    is_admin = "1" if (admin_mode and user_id in ADMIN_IDS) else "0"
    params = {"admin": is_admin}
    if is_admin == "1":
        params["token"] = ADMIN_TOKEN
    if admin_mode and user_id == PRICE_ADMIN_ID:
        params["prices"] = "1"

    return f"{base_url}?{urllib.parse.urlencode(params)}"


# ===== COMMANDS =====
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if db_is_user_banned(update.effective_user.id):
        return
    config = global_config
    keyboard = []
    is_private_chat = update.effective_chat.type == "private"
    private_chat_required = False

    for item in config.get("menu", []):
        if item.get("visible", True):
            if item.get("type") == "web_app":
                if not is_private_chat:
                    private_chat_required = True
                    continue
                url = get_webapp_url(update.effective_user.id)
                if url:
                    keyboard.append([InlineKeyboardButton(item["name"], web_app=WebAppInfo(url=url))])
            else:
                keyboard.append([InlineKeyboardButton(item["name"], callback_data=item["id"])])

    msg = config["texts"]["welcome"]
    if private_chat_required:
        msg += "\n\nOpen a private chat with this bot to use the shop."
    reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
    await update.message.reply_text(msg, reply_markup=reply_markup, parse_mode='HTML')


async def handle_menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user

    if db_is_user_banned(user.id):
        await query.answer("⛔ You are blocked.", show_alert=True)
        return

    choice = query.data
    item, _, _ = find_menu_item(global_config["menu"], choice)

    if not item:
        await query.answer("❌ Option not found.", show_alert=True)
        return

    await query.answer()
    db_register_user(user.id)

    if item["type"] == "category":
        keyboard = []
        private_chat_required = False
        for sub in item.get("items", []):
            if sub.get("visible", True):
                status_icon = ""
                if sub["type"] == "service":
                    status_icon = " 🟢" if sub.get("status", True) else " 🔴 (Closed)"

                if sub.get("type") == "web_app":
                    if update.effective_chat.type != "private":
                        private_chat_required = True
                        continue
                    url = get_webapp_url(user.id)
                    if url:
                        keyboard.append([InlineKeyboardButton(f"{sub['name']}{status_icon}", web_app=WebAppInfo(url=url))])
                else:
                    keyboard.append([InlineKeyboardButton(f"{sub['name']}{status_icon}", callback_data=sub["id"])])

        menu_message = item.get("message", "👇 Choose an option:")
        if private_chat_required:
            menu_message += "\n\nOpen a private chat with this bot to use the shop."
        reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None
        await query.message.edit_text(
            menu_message,
            reply_markup=reply_markup
        )
    elif item["type"] == "service":
        if not item.get("status", True):
            await query.answer(global_config["texts"]["service_closed"], show_alert=True)
            await query.message.reply_text(global_config["texts"]["service_closed"])
            return

        requires_referral = False
        create_order_cat, _, _ = find_menu_item(global_config["menu"], "create_order")
        if create_order_cat and create_order_cat.get("items"):
            found, _, _ = find_menu_item(create_order_cat["items"], item["id"])
            if found:
                requires_referral = True

        if requires_referral:
            context.user_data['ticket_creation_state'] = {
                'section_name': item["name"],
                'response_message': item.get("response_message")
            }
            await query.message.edit_text("🔗 <b>Referral Code</b>\n\nDo you have a referral code from a friend?\n\nType the code below, or type <b>skip</b> to proceed.", parse_mode='HTML')
        else:
            await create_new_ticket(update, context, item["name"], item.get("response_message"))
    elif item["type"] == "auto_response":
        await query.message.reply_text(item.get("response_message", "ℹ️ Info"))


async def create_new_ticket(update: Update, context: ContextTypes.DEFAULT_TYPE, section_name: str, custom_msg=None, referral_code=None):
    user = update.effective_user
    if db_is_user_banned(user.id):
        if update.callback_query:
            await update.callback_query.message.reply_text("⛔ You are blocked from creating tickets.")
        else:
            await update.message.reply_text("⛔ You are blocked from creating tickets.")
        return

    ticket_id = generate_ticket_id()
    db_create_ticket(ticket_id, user.id, section_name, referral_code)

    # Handle Referral Logic
    referral_note = ""
    if referral_code:
        ref_data = db_get_referral(referral_code)
        if ref_data:
            creator_id = ref_data['user_id']
            creator_display = f"ID {creator_id}"
            try:
                creator_info = await context.bot.get_chat(creator_id)
                creator_link = f'<a href="tg://user?id={creator_id}">{html_escape(creator_info.first_name)}</a>'
                if creator_info.username:
                    creator_display = f"{creator_link} (@{creator_info.username})"
                creator_display += f' (<a href="tg://user?id={creator_id}">DM Link</a>)'
            except Exception as e:
                print(f"Could not fetch creator info for {creator_id}: {e}")
                creator_display = f"ID {creator_id}"

            referral_note = f"\n🔗 <b>Referral Used:</b> {referral_code} (By {creator_display})"

            user_display = user.mention_html()
            if user.username:
                user_display += f" (@{user.username})"
            user_display += f' (<a href="tg://user?id={user.id}">DM Link</a>)'

            log_msg = (
                f"Referral code Used!\n"
                f"Code: {referral_code}\n"
                f"Created by: {creator_display}\n"
                f"Used by: {user_display}"
            )
            try:
                await context.bot.send_message(chat_id=REFERRAL_CHAT_ID, message_thread_id=REFERRAL_TOPIC_ID, text=log_msg, parse_mode='HTML')
            except Exception as e:
                print(f"Failed to log referral usage: {e}")

    if custom_msg:
        msg_text = custom_msg
    else:
        msg_text = global_config["texts"]["ticket_created"]

    msg_text = msg_text.replace("{ticket_id}", ticket_id).replace("{service_name}", section_name) if msg_text else "Ticket Created."

    if update.callback_query:
        await update.callback_query.message.edit_text(msg_text)
    else:
        await update.message.reply_text(msg_text)

    keyboard = [[InlineKeyboardButton("Reply to Ticket ✍️", callback_data=f"reply_{ticket_id}")]]
    reply_markup = InlineKeyboardMarkup(keyboard)

    user_display = user.mention_html()
    if user.username:
        user_display += f" (@{user.username})"
    user_display += f' (<a href="tg://user?id={user.id}">DM Link</a>)'
    await send_to_support_group(
        context.bot,
        text=f"🆕 <b>New Ticket Created!</b>\n"
             f"👤 User: {user_display}\n"
             f"🎫 Ticket ID: {ticket_id}\n"
             f"📂 Category: {section_name}{referral_note}",
        parse_mode='HTML',
        reply_markup=reply_markup
    )


async def handle_webapp_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if db_is_user_banned(user.id):
        return
    try:
        data = json.loads(update.effective_message.web_app_data.data)
    except json.JSONDecodeError:
        return

    if data.get("action") == "save_settings":
        if user.id not in ADMIN_IDS:
            return

        new_settings = data.get("settings", {})
        global_config["webapp_settings"] = new_settings
        save_config()
        await update.message.reply_text("✅ <b>Shop Settings Saved!</b>\nChanges (hidden items, renames) are now live.", parse_mode='HTML')
        return

    if data.get("action") == "web_app_order":
        cart = data.get("cart", {})
        if not cart:
            return

        summary = "🛒 <b>New Web App Order</b>\n\n"
        total = 0.0
        for item in cart.values():
            line_total = item['price'] * item['qty']
            total += line_total
            summary += f"• {item['qty']}x {item['parentName']} ({item['name']}) - ${line_total:.2f}\n"

        summary += f"\n<b>Total: ${total:.2f}</b>"

        ticket_id = generate_ticket_id()
        db_create_ticket(ticket_id, user.id, "Web App Order")

        await update.message.reply_text(f"✅ Order received!\nTicket ID: {ticket_id}\n\n{summary}", parse_mode='HTML')

        user_display = f"{user.first_name} (@{user.username})" if user.username else f"{user.first_name} ({user.id})"
        admin_msg = f"🆕 <b>Web App Order</b>\n👤 {user_display}\n🎫 Ticket: {ticket_id}\n\n{summary}"
        await send_to_support_group(context.bot, text=admin_msg, parse_mode='HTML')


# ===== DM HANDLER =====
async def handle_dm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = update.message.text or update.message.caption
    photo = update.message.photo[-1].file_id if update.message.photo else None

    if update.effective_chat.id == SUPPORT_GROUP_ID or update.effective_chat.type != 'private':
        return

    if db_is_user_banned(user.id):
        return

    if not db_check_user_started(user.id):
        db_register_user(user.id)
        await start(update, context)
        return

    if 'review_state' in context.user_data:
        await handle_review_step(update, context)
        return

    if 'ship_state' in context.user_data:
        await handle_shipping_step(update, context)
        return

    if 'ticket_creation_state' in context.user_data:
        await handle_ticket_creation_step(update, context)
        return

    active_tickets = db_get_active_tickets(user.id)

    if active_tickets:
        selected_ticket_id = context.user_data.get('current_ticket_id')
        ticket = None

        if selected_ticket_id:
            ticket = next((t for t in active_tickets if t['id'] == selected_ticket_id), None)

        if not ticket:
            ticket = active_tickets[0]
            context.user_data['current_ticket_id'] = ticket['id']

        db_update_ticket_activity(ticket['id'])

        msg_content = f"📨 Message from ({user.id}) Ticket {ticket['id']}"
        if text:
            msg_content += f":\n{text}"

        await send_to_support_group(
            context.bot,
            text=msg_content,
            photo=photo
        )
    else:
        await update.message.reply_text("❗ Please select an option from the menu to proceed! 📋")


async def handle_ticket_creation_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get('ticket_creation_state')
    text = update.message.text.strip()

    referral_code = None

    if text.lower() != 'skip':
        ref = db_get_referral(text)
        if ref:
            if ref['user_id'] == update.effective_user.id:
                await update.message.reply_text("❌ You cannot use your own referral code. Type a different code or 'skip'.")
                return
            referral_code = text
            await update.message.reply_text("✅ Referral code applied!")
        else:
            await update.message.reply_text("❌ Invalid referral code. Please try again or type 'skip'.")
            return

    del context.user_data['ticket_creation_state']
    await create_new_ticket(update, context, state['section_name'], state['response_message'], referral_code)


# ===== MY REFERRALS COMMAND =====
async def myreferrals_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if db_is_user_banned(user.id):
        return

    if user.id in ADMIN_IDS and context.args:
        if len(context.args) >= 3:
            try:
                target_id = int(context.args[0])
                action = context.args[1].lower()
                amount = int(context.args[2])

                if action == "addpoint":
                    db_add_user_points(target_id, amount)
                    await update.message.reply_text(f"✅ Added {amount} points to User {target_id}.")
                    try:
                        await context.bot.send_message(target_id, f"🎉 You have received {amount} referral points from an admin!")
                    except:
                        pass
                elif action == "removepoint":
                    db_add_user_points(target_id, -amount)
                    await update.message.reply_text(f"✅ Removed {amount} points from User {target_id}.")
                else:
                    await update.message.reply_text("Usage: /myreferrals <userid> addpoint/removepoint <amount>")
            except ValueError:
                await update.message.reply_text("Invalid format. Usage: /myreferrals <userid> addpoint <amount>")
        else:
            await update.message.reply_text("Usage: /myreferrals <userid> addpoint <amount>")
        return

    points = db_get_user_points(user.id)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()
    c.execute("SELECT code FROM referrals WHERE user_id = ?", (user.id,))
    row = c.fetchone()
    conn.close()

    code_msg = f"Your Referral Code: <code>{row[0]}</code>" if row else "You don't have a referral code yet. Use /refer to generate one!"

    msg = (
        f"🏆 <b>My Referrals</b>\n\n"
        f"💰 Current Points: <b>{points}</b>\n\n"
        f"{code_msg}\n\n"
        f"<i>Share your code to earn more points!</i>"
    )
    await update.message.reply_text(msg, parse_mode='HTML')


# ===== LIST REFERRALS COMMAND (ADMIN ONLY) =====
async def listreferrals_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT r.code, r.user_id, r.created_at, u.points FROM referrals r LEFT JOIN users u ON r.user_id = u.user_id ORDER BY r.created_at DESC")
    rows = c.fetchall()
    conn.close()

    if not rows:
        await update.message.reply_text("📭 No referral codes have been generated yet.")
        return

    lines = ["📋 <b>All Referral Codes</b>\n"]
    for row in rows:
        created_str = time.strftime('%Y-%m-%d', time.localtime(row['created_at']))
        points = row['points'] if row['points'] is not None else 0
        try:
            chat = await context.bot.get_chat(row['user_id'])
            name = html_escape(chat.first_name)
            if chat.username:
                name += f" (@{chat.username})"
        except Exception:
            name = f"ID {row['user_id']}"

        lines.append(f"• <code>{row['code']}</code> — {name} — {points} pts — {created_str}")

    # Telegram message limit: split if needed
    msg = "\n".join(lines)
    if len(msg) > 4000:
        chunks = []
        chunk = lines[0]
        for line in lines[1:]:
            if len(chunk) + len(line) + 1 > 4000:
                chunks.append(chunk)
                chunk = line
            else:
                chunk += "\n" + line
        chunks.append(chunk)
        for chunk in chunks:
            await update.message.reply_text(chunk, parse_mode='HTML')
    else:
        await update.message.reply_text(msg, parse_mode='HTML')


# ===== MY TICKETS COMMAND =====
async def mytickets_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if db_is_user_banned(user.id):
        return
    tickets = db_get_active_tickets(user.id)

    if not tickets:
        await update.message.reply_text("📭 You have no active tickets.")
        return

    keyboard = []
    for t in tickets:
        status = t.get('status', 'Created')
        keyboard.append([InlineKeyboardButton(f"Ticket {t['id']} - {status}", callback_data=f"sel_ticket_{t['id']}")])

    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("🗂 <b>My Active Tickets</b>\nSelect a ticket to view/reply:", reply_markup=reply_markup, parse_mode='HTML')


async def handle_myticket_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    ticket_id = query.data.replace("sel_ticket_", "")

    ticket = db_get_ticket(ticket_id)
    if not ticket or ticket['closed']:
        await query.message.edit_text("❌ This ticket is closed or invalid.")
        return

    context.user_data['current_ticket_id'] = ticket_id
    status = ticket.get('status', 'Created')
    section = ticket.get('section', 'Unknown')

    await query.message.edit_text(
        f"🎫 <b>Current Ticket: {ticket_id}</b>\n"
        f"📂 Section: {section}\n"
        f"📊 Status: {status}\n\n"
        f"👇 Any messages you send now will be sent to this ticket.",
        parse_mode='HTML'
    )


# ===== BLOCK/UNBLOCK COMMANDS =====
async def block_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /block <user_id>")
        return
    try:
        uid = int(context.args[0])
        db_set_user_banned(uid, True)

        active_tickets = db_get_active_tickets(uid)
        for t in active_tickets:
            db_close_ticket(t['id'])

        await update.message.reply_text(f"⛔ User {uid} has been blocked and active tickets closed.")
    except ValueError:
        await update.message.reply_text("Invalid ID.")


async def unblock_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS: return
    if not context.args:
        await update.message.reply_text("Usage: /unblock <user_id>")
        return
    try:
        uid = int(context.args[0])
        db_set_user_banned(uid, False)
        await update.message.reply_text(f"✅ User {uid} has been unblocked.")
    except ValueError:
        await update.message.reply_text("Invalid ID.")


# ===== PING COMMAND =====
async def ping_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS: return

    ticket_id = resolve_ticket_id(update, context)
    if not ticket_id:
        await update.message.reply_text("❗ No ticket found. Use /reply first, reply to a ticket message, or specify: /ping <ticket_id>")
        return

    ticket = db_get_ticket(ticket_id)
    if not ticket:
        await update.message.reply_text("❌ Ticket not found.")
        return

    try:
        await context.bot.send_message(chat_id=ticket['user_id'], text="🔔 <b>You have been pinged by the staff!</b>", parse_mode='HTML')
        await update.message.reply_text(f"✅ Ping sent to User {ticket['user_id']}.")
    except Exception as e:
        await update.message.reply_text(f"❌ Failed to ping: {e}")


# ===== HELP COMMAND =====
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id in ADMIN_IDS:
        msg = "🛠️ <b>Admin Help</b>" + get_admin_help_text(context)
    else:
        msg = (
            "📚 <b>Available Commands:</b>\n\n"
            "/start — Show the main menu\n"
            "/menu — Open the shop\n"
            "/mytickets — View your active tickets\n"
            "/close — Close your current ticket\n"
            "/review — Leave a review for your order\n"
            "/refer — Generate your referral code\n"
            "/myreferrals — Check your referral points & code\n"
            "/redeempoints — Redeem referral points on an active order\n"
            "/help — Show this help message"
        )
    await update.message.reply_text(msg, parse_mode='HTML')


# ===== REPLY COMMAND (ADMIN ONLY) =====
async def handle_reply_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return

    if context.args:
        try:
            target_id = int(context.args[0])
            message = " ".join(context.args[1:])
            if not message:
                await update.message.reply_text("❗ Usage: /reply <user_id> <message>")
                return

            await context.bot.send_message(chat_id=target_id, text=f"💬 Staff: {message}")
            await update.message.reply_text(f"✅ Message sent to {target_id}!")
            return
        except ValueError:
            await update.message.reply_text("❗ Invalid User ID.")
            return

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE closed = 0 ORDER BY last_activity DESC LIMIT 20")
    tickets = c.fetchall()
    conn.close()

    if not tickets:
        await update.message.reply_text("📭 No open tickets right now.")
        return

    keyboard = []
    for t in tickets:
        tid = t['id']
        section = t['section']
        keyboard.append([
            InlineKeyboardButton(f"Ticket {tid} ({section})", callback_data=f"reply_{tid}"),
            InlineKeyboardButton("Ping 🔔", callback_data=f"ping_{tid}")
        ])

    reply_markup = InlineKeyboardMarkup(keyboard)
    await update.message.reply_text("👇 Select a ticket to reply to:", reply_markup=reply_markup)


async def handle_reply_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    admin_user = update.effective_user

    if admin_user.id not in ADMIN_IDS:
        return

    ticket_id = query.data.split("_")[1]
    context.user_data['reply_ticket_id'] = ticket_id

    ticket = db_get_ticket(ticket_id)
    ticket_display = ticket['id'] if ticket else ticket_id
    target_user_id = ticket['user_id'] if ticket else "Unknown"

    help_text = get_admin_help_text(context)

    if update.effective_chat.type == 'private':
        await query.message.edit_text(f"✏️ Now reply to Ticket {ticket_display} (User {target_user_id}).\nType your message here:{help_text}", parse_mode='HTML')
    else:
        await query.answer(f"✏️ You are now replying to Ticket {ticket_display}", show_alert=True)
        await context.bot.send_message(chat_id=update.effective_chat.id, text=f"ℹ️ {admin_user.first_name} is now replying to Ticket {ticket_display}.")


async def handle_ping_selection(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if update.effective_user.id not in ADMIN_IDS:
        return

    ticket_id = query.data.split("_")[1]
    ticket = db_get_ticket(ticket_id)

    if ticket:
        target_id = ticket['user_id']
        try:
            await context.bot.send_message(chat_id=target_id, text="❗ You are currently being pinged by the staff!")
            await query.message.reply_text(f"✅ Ping sent to User {target_id} (Ticket {ticket_id})!")
        except Exception as e:
            await query.message.reply_text(f"❌ Failed to ping {target_id}: {e}")
    else:
        await query.message.reply_text("❌ Ticket not found.")


async def stop_reply_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return

    if context.user_data.pop('reply_ticket_id', None):
        await send_to_support_group(
            context.bot,
            text=f"ℹ️ Admin {user.first_name} disconnected from the ticket."
        )

    help_text = get_admin_help_text(context)
    await update.message.reply_text(f"✅ Disconnected from ticket.{help_text}", parse_mode='HTML')


async def close_ticket_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if db_is_user_banned(user.id):
        return

    if user.id in ADMIN_IDS:
        ticket_id = resolve_ticket_id(update, context)
        if not ticket_id:
            await update.message.reply_text("❗ No ticket found. Use /reply first, reply to a ticket message, or specify: /close <ticket_id>")
            return

        ticket = db_get_ticket(ticket_id)
        if ticket and not ticket['closed']:
            target_user_id = ticket['user_id']
            db_close_ticket(ticket_id)

            try:
                await context.bot.send_message(chat_id=target_user_id, text=f"🔒 Ticket {ticket_id} has been closed.")
            except:
                pass

            await send_to_support_group(context.bot, text=f"🔒 Ticket {ticket_id} closed by admin.")
            context.user_data.pop('reply_ticket_id', None)

            help_text = get_admin_help_text(context)
            await update.message.reply_text(f"✅ Ticket closed.{help_text}", parse_mode='HTML')
        else:
            await update.message.reply_text("❗ Ticket already closed or not found.")

    else:
        user_tickets = db_get_active_tickets(user.id)
        if user_tickets:
            ticket = user_tickets[0]
            ticket_id = ticket['id']
            db_close_ticket(ticket_id)
            await update.message.reply_text(f"🔒 Ticket {ticket_id} has been closed.")
            await send_to_support_group(
                context.bot,
                text=f"🔒 Ticket {ticket_id} closed by user {user.first_name}."
            )
        else:
            await update.message.reply_text("❗ You do not have an open ticket.")


async def cancel_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return

    cancelled = False
    if context.user_data.get('editing_text'):
        del context.user_data['editing_text']
        cancelled = True

    if context.user_data.get('admin_state'):
        del context.user_data['admin_state']
        cancelled = True

    if cancelled:
        await update.message.reply_text("🚫 Action cancelled.")
    else:
        await update.message.reply_text("ℹ️ No active action to cancel.")


# ===== TICKET INFO COMMAND =====
async def ticketinfo_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS: return

    ticket_id = resolve_ticket_id(update, context)
    if not ticket_id:
        await update.message.reply_text("❗ No ticket found. Use: /ticketinfo <ticket_id>, or reply to a ticket message, or use /reply first.")
        return

    ticket = db_get_ticket(ticket_id)
    if not ticket:
        await update.message.reply_text("❌ Ticket not found.")
        return

    created_str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ticket['created_at']))
    last_act_str = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ticket['last_activity']))

    user_id = ticket['user_id']
    user_name = f"Unknown (ID: {user_id})"
    username_str = ""
    try:
        chat_member = await context.bot.get_chat(user_id)
        user_name = html_escape(chat_member.first_name)
        if chat_member.username:
            username_str = f" (@{html_escape(chat_member.username)})"
    except Exception:
        pass

    points = db_get_user_points(user_id)
    referral = ticket.get('referral_code') or "None"

    dm_link = f'<a href="tg://user?id={user_id}">Open DM</a>'
    info_text = (
        f"📋 <b>Ticket Information</b>\n"
        f"-----------------------------\n"
        f"🎫 <b>Ticket ID:</b> {ticket['id']}\n"
        f"👤 <b>User:</b> {user_name}{username_str}\n"
        f"🆔 <b>User ID:</b> {user_id}\n"
        f"💬 <b>DM:</b> {dm_link}\n"
        f"💰 <b>User Points:</b> {points}\n"
        f"📂 <b>Section:</b> {ticket['section']}\n"
        f"📊 <b>Status:</b> {ticket['status']}\n"
        f"🔗 <b>Referral Code Used:</b> {referral}\n"
        f"📅 <b>Created:</b> {created_str}\n"
        f"⏱ <b>Last Activity:</b> {last_act_str}\n"
        f"🔒 <b>Closed:</b> {'Yes' if ticket['closed'] else 'No'}"
    )

    try:
        dm_keyboard = [[InlineKeyboardButton("💬 Open DM with User", url=f"tg://user?id={user_id}")]]
        reply_markup = InlineKeyboardMarkup(dm_keyboard)
        await update.message.reply_text(info_text, parse_mode='HTML', reply_markup=reply_markup)
    except Exception:
        await update.message.reply_text(info_text, parse_mode='HTML')


# ===== TICKET STATUS COMMAND =====
async def ticket_status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_user.id not in ADMIN_IDS: return

    ticket_id = resolve_ticket_id(update, context)
    if not ticket_id:
        await update.message.reply_text("❗ No ticket found. Use /reply first, reply to a ticket message, or specify a ticket ID.")
        return

    valid_options = ["accepted", "shipdetails", "paid", "package", "shipped", "delivered", "complete"]

    if not context.args:
        options_str = ", ".join(valid_options)
        await update.message.reply_text(f"Usage: /ticketstatus <status>\nOptions: {options_str}")
        return

    status_key = context.args[0].lower()
    ticket = db_get_ticket(ticket_id)
    if not ticket:
        await update.message.reply_text("❌ Ticket not found.")
        return

    user_id = ticket['user_id']

    if status_key == "accepted":
        new_status = "Order Accepted"
        msg = "✅ Your order has been accepted!"
    elif status_key == "paid":
        new_status = "Order Paid"
        msg = "💰 Payment received! Your order is marked as paid."
    elif status_key == "package":
        new_status = "Packaging Order"
        msg = "📦 We are currently packaging your order."
    elif status_key == "shipped":
        context.user_data['admin_state'] = {'action': 'waiting_tracking', 'ticket_id': ticket_id}
        await update.message.reply_text("🚚 <b>Shipping Order</b>\nPlease enter the USPS tracking code:", parse_mode='HTML')
        return
    elif status_key == "delivered":
        if "bulk" not in ticket['section'].lower() and "value" not in ticket['section'].lower():
            await update.message.reply_text("⚠️ Warning: This ticket does not seem to be Bulk. Proceeding anyway.")

        if ticket.get('referral_code'):
            ref_code = ticket['referral_code']
            ref_data = db_get_referral(ref_code)
            if ref_data:
                referrer_id = ref_data['user_id']
                db_add_user_points(referrer_id, 1)
                try:
                    await context.bot.send_message(chat_id=referrer_id, text=f"🎉 <b>Referral Bonus!</b>\n\nA user you referred has completed an order! You have received 1 referral point.\nUse /myreferrals to check your balance.", parse_mode='HTML')
                except Exception as e:
                    print(f"Failed to notify referrer {referrer_id}: {e}")

                try:
                    referrer_info = await context.bot.get_chat(referrer_id)
                    referrer_display = f'<a href="tg://user?id={referrer_id}">{html_escape(referrer_info.first_name)}</a>'
                    if referrer_info.username:
                        referrer_display += f" (@{referrer_info.username})"
                except Exception:
                    referrer_display = f"ID {referrer_id}"

                try:
                    buyer_info = await context.bot.get_chat(ticket['user_id'])
                    buyer_display = f'<a href="tg://user?id={ticket["user_id"]}">{html_escape(buyer_info.first_name)}</a>'
                    if buyer_info.username:
                        buyer_display += f" (@{buyer_info.username})"
                except Exception:
                    buyer_display = f"ID {ticket['user_id']}"

                completion_log = (
                    f"✅ Referral Point Earned! (Order Delivered)\n"
                    f"Code: {ref_code}\n"
                    f"Referrer: {referrer_display}\n"
                    f"Buyer: {buyer_display}\n"
                    f"Ticket: {ticket_id}"
                )
                try:
                    await context.bot.send_message(chat_id=REFERRAL_CHAT_ID, message_thread_id=REFERRAL_TOPIC_ID, text=completion_log, parse_mode='HTML')
                except Exception as e:
                    print(f"Failed to log referral completion: {e}")

        new_status = "Order Delivered"
        db_update_ticket_status(ticket_id, new_status)
        db_close_ticket(ticket_id)

        # Prompt admin about points discount
        points = db_get_user_points(user_id)
        if points > 0:
            keyboard = [
                [InlineKeyboardButton(f"✅ Yes, deduct 1 point ({points - 1} remaining)", callback_data=f"ptsdiscount_yes_{ticket_id}_{user_id}")],
                [InlineKeyboardButton("❌ No discount applied", callback_data=f"ptsdiscount_no_{ticket_id}_{user_id}")]
            ]
            await update.message.reply_text(
                f"✅ Status updated to Delivered. Ticket closed.\n\n"
                f"⚠️ <b>This user has {points} referral point(s).</b> Did you apply a points discount?",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode='HTML'
            )
        else:
            await update.message.reply_text(f"✅ Status updated to Delivered. Ticket closed.")

        final_msg = "🎉 <b>Order Delivered!</b>\n\nThank you for shopping with GeekdHouse! We hope you had a great experience and we hope to see you back soon! Use /review to leave a review! Any feedback is appreciated!\n\nAdditionally, use /refer to generate a referral code that gets you future discounts on your orders!"
        await context.bot.send_message(chat_id=user_id, text=final_msg, parse_mode='HTML')
        return

    elif status_key == "complete":
        if "singles" not in ticket['section'].lower():
            await update.message.reply_text("⚠️ Warning: This ticket does not seem to be Singles. Proceeding anyway.")

        if ticket.get('referral_code'):
            ref_code = ticket['referral_code']
            ref_data = db_get_referral(ref_code)
            if ref_data:
                referrer_id = ref_data['user_id']
                db_add_user_points(referrer_id, 1)
                try:
                    await context.bot.send_message(chat_id=referrer_id, text=f"🎉 <b>Referral Bonus!</b>\n\nA user you referred has completed an order! You have received 1 referral point.\nUse /myreferrals to check your balance.", parse_mode='HTML')
                except Exception as e:
                    print(f"Failed to notify referrer {referrer_id}: {e}")

                # Completion log for singles (mirrors delivered)
                try:
                    referrer_info = await context.bot.get_chat(referrer_id)
                    referrer_display = f'<a href="tg://user?id={referrer_id}">{html_escape(referrer_info.first_name)}</a>'
                    if referrer_info.username:
                        referrer_display += f" (@{referrer_info.username})"
                except Exception:
                    referrer_display = f"ID {referrer_id}"

                try:
                    buyer_info = await context.bot.get_chat(ticket['user_id'])
                    buyer_display = f'<a href="tg://user?id={ticket["user_id"]}">{html_escape(buyer_info.first_name)}</a>'
                    if buyer_info.username:
                        buyer_display += f" (@{buyer_info.username})"
                except Exception:
                    buyer_display = f"ID {ticket['user_id']}"

                completion_log = (
                    f"✅ Referral Point Earned! (Order Complete)\n"
                    f"Code: {ref_code}\n"
                    f"Referrer: {referrer_display}\n"
                    f"Buyer: {buyer_display}\n"
                    f"Ticket: {ticket_id}"
                )
                try:
                    await context.bot.send_message(chat_id=REFERRAL_CHAT_ID, message_thread_id=REFERRAL_TOPIC_ID, text=completion_log, parse_mode='HTML')
                except Exception as e:
                    print(f"Failed to log referral completion: {e}")

        new_status = "Order Complete"
        db_update_ticket_status(ticket_id, new_status)
        db_close_ticket(ticket_id)

        # Prompt admin about points discount
        points = db_get_user_points(user_id)
        if points > 0:
            keyboard = [
                [InlineKeyboardButton(f"✅ Yes, deduct 1 point ({points - 1} remaining)", callback_data=f"ptsdiscount_yes_{ticket_id}_{user_id}")],
                [InlineKeyboardButton("❌ No discount applied", callback_data=f"ptsdiscount_no_{ticket_id}_{user_id}")]
            ]
            await update.message.reply_text(
                f"✅ Status updated to Complete. Ticket closed.\n\n"
                f"⚠️ <b>This user has {points} referral point(s).</b> Did you apply a points discount?",
                reply_markup=InlineKeyboardMarkup(keyboard),
                parse_mode='HTML'
            )
        else:
            await update.message.reply_text(f"✅ Status updated to Complete. Ticket closed.")

        final_msg = "🎉 <b>Order Complete!</b>\n\nThank you for shopping with GeekdHouse! We hope you had a great experience and we hope to see you back soon! Use /review to leave a review! Any feedback is appreciated!\n\nAdditionally, use /refer to generate a referral code that gets you future discounts on your orders!"
        await context.bot.send_message(chat_id=user_id, text=final_msg, parse_mode='HTML')
        return

    elif status_key == "shipdetails":
        if "bulk" not in ticket['section'].lower() and "value" not in ticket['section'].lower():
            await update.message.reply_text("⚠️ Warning: This ticket does not seem to be Bulk. Proceeding anyway.")

        keyboard = [
            [InlineKeyboardButton("📦 Ship to Me", callback_data=f"ship_opt_ship_{ticket_id}")],
            [InlineKeyboardButton("🏃 Pick Up from Staff", callback_data=f"ship_opt_pickup_{ticket_id}")]
        ]
        try:
            await context.bot.send_message(chat_id=user_id, text="🚚 <b>Shipping Options</b>\n\nHow would you like to receive your order?", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
            await update.message.reply_text(f"✅ Sent shipping options to User {user_id}.")
        except Exception as e:
            await update.message.reply_text(f"❌ Failed to send to user: {e}")
        return
    else:
        await update.message.reply_text("❌ Unknown status.")
        return

    db_update_ticket_status(ticket_id, new_status)
    await context.bot.send_message(chat_id=user_id, text=f"ℹ️ Status Update: <b>{new_status}</b>\n{msg}", parse_mode='HTML')
    await update.message.reply_text(f"✅ Status updated to: {new_status}")


# ===== POINTS DISCOUNT CALLBACK =====
async def handle_points_discount_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if update.effective_user.id not in ADMIN_IDS:
        return

    parts = query.data.split("_")
    # Format: ptsdiscount_yes/no_ticketid_userid
    action = parts[1]
    ticket_id = parts[2]
    user_id = int(parts[3])

    if action == "yes":
        current_points = db_get_user_points(user_id)
        if current_points > 0:
            db_add_user_points(user_id, -1)
            new_points = current_points - 1
            await query.message.edit_text(
                f"✅ 1 point deducted from User {user_id}. They now have {new_points} point(s)."
            )
            try:
                await context.bot.send_message(
                    chat_id=user_id,
                    text=f"💸 1 referral point has been redeemed on your order. You have {new_points} point(s) remaining.\nUse /myreferrals to check your balance.",
                    parse_mode='HTML'
                )
            except Exception as e:
                print(f"Failed to notify user {user_id} of point deduction: {e}")
        else:
            await query.message.edit_text(f"⚠️ User {user_id} has no points to deduct.")
    else:
        await query.message.edit_text(f"✅ No discount applied. Ticket {ticket_id} remains closed.")


# ===== REDEEM POINTS COMMAND (USER) =====
async def redeempoints_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if db_is_user_banned(user.id):
        return

    points = db_get_user_points(user.id)
    if points <= 0:
        await update.message.reply_text(
            "❌ <b>No Points Available</b>\n\n"
            "You don't have any referral points to redeem.\n"
            "Use /refer to get your referral code and start earning!",
            parse_mode='HTML'
        )
        return

    active_tickets = db_get_active_tickets(user.id)
    if not active_tickets:
        await update.message.reply_text(
            "❗ <b>No Active Ticket</b>\n\n"
            "You need an active order ticket to redeem points.\n"
            "Please create an order first.",
            parse_mode='HTML'
        )
        return

    ticket = active_tickets[0]
    ticket_id = ticket['id']

    # Notify user
    await update.message.reply_text(
        f"✅ <b>Point Redemption Requested!</b>\n\n"
        f"💰 Your balance: <b>{points} point(s)</b>\n"
        f"🎫 Ticket: <b>{ticket_id}</b>\n\n"
        f"Staff has been notified and will apply your discount.",
        parse_mode='HTML'
    )

    # Notify admin group
    user_display = user.mention_html()
    if user.username:
        user_display += f" (@{user.username})"
    user_display += f' (<a href="tg://user?id={user.id}">DM Link</a>)'

    await send_to_support_group(
        context.bot,
        text=(
            f"💸 <b>Points Redemption Request</b>\n"
            f"👤 User: {user_display}\n"
            f"🎫 Ticket: {ticket_id}\n"
            f"💰 Current Points: <b>{points}</b>\n\n"
            f"Please apply the discount manually and deduct their point when closing the order."
        ),
        parse_mode='HTML'
    )


# ===== REVIEW SYSTEM =====
async def review_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if db_is_user_banned(update.effective_user.id):
        return
    keyboard = [
        [InlineKeyboardButton("1 ⭐", callback_data="rev_star_1"), InlineKeyboardButton("2 ⭐", callback_data="rev_star_2"), InlineKeyboardButton("3 ⭐", callback_data="rev_star_3"), InlineKeyboardButton("4 ⭐", callback_data="rev_star_4"), InlineKeyboardButton("5 ⭐", callback_data="rev_star_5")],
        [InlineKeyboardButton("1.5", callback_data="rev_star_1.5"), InlineKeyboardButton("2.5", callback_data="rev_star_2.5"), InlineKeyboardButton("3.5", callback_data="rev_star_3.5"), InlineKeyboardButton("4.5", callback_data="rev_star_4.5")]
    ]
    await update.message.reply_text("🌟 <b>Leave a Review</b>\n\nPlease rate your experience:", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
    context.user_data['review_state'] = {'step': 'stars', 'data': {}}


async def handle_review_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not context.user_data.get('review_state'):
        await query.message.edit_text("❌ Review session expired. Type /review again.")
        return

    if query.data.startswith("rev_star_"):
        stars = query.data.replace("rev_star_", "")
        context.user_data['review_state']['data']['stars'] = stars
        context.user_data['review_state']['step'] = 'text'
        await query.message.edit_text(f"⭐ You selected <b>{stars} Stars</b>.\n\n✍️ Now, please write your review of the order:", parse_mode='HTML')


async def handle_review_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get('review_state')
    step = state['step']
    data = state['data']
    user = update.effective_user

    if step == 'text':
        data['text'] = update.message.text
        state['step'] = 'photos'
        data['photos'] = []
        await update.message.reply_text("📸 <b>Upload Photos</b>\n\nPlease upload photos of your order.\nType <b>done</b> when finished, or <b>skip</b> to skip photos.", parse_mode='HTML')
        return

    if step == 'photos':
        msg_text = (update.message.text or "").lower()

        if msg_text == 'skip' or msg_text == 'done':
            stars = data['stars']
            review_text = data['text']
            photos = data['photos']

            user_display = user.mention_html()
            if user.username:
                user_display += f" (@{user.username})"
            user_display += f' (<a href="tg://user?id={user.id}">DM Link</a>)'
            admin_text = (
                f"🌟 <b>New Review!</b>\n"
                f"👤 User: {user_display}\n"
                f"⭐ Rating: {stars}/5\n"
                f"💬 Review: {review_text}"
            )

            target_chat_id = SUPPORT_GROUP_ID
            target_thread_id = None

            if REVIEW_CHANNEL_ID:
                target_chat_id = REVIEW_CHANNEL_ID
            elif REVIEW_TOPIC_ID:
                target_thread_id = REVIEW_TOPIC_ID

            try:
                await context.bot.send_message(chat_id=target_chat_id, message_thread_id=target_thread_id, text=admin_text, parse_mode='HTML')

                if photos:
                    for photo_id in photos:
                        await context.bot.send_photo(chat_id=target_chat_id, message_thread_id=target_thread_id, photo=photo_id, caption="📷 Review Photo")
            except Exception as e:
                print(f"❌ Failed to send review to {target_chat_id} (Topic {target_thread_id}): {e}")

            await update.message.reply_text("✅ <b>Thank you for your review!</b>", parse_mode='HTML')
            del context.user_data['review_state']
            return

        if update.message.photo:
            photo_id = update.message.photo[-1].file_id
            data['photos'].append(photo_id)
            await update.message.reply_text(f"✅ Photo received ({len(data['photos'])} total). Send more or type <b>done</b>.", parse_mode='HTML')
        else:
            await update.message.reply_text("❗ Please send a photo or type 'done'/'skip'.")


# ===== SHIPPING DETAILS FLOW =====
async def handle_shipping_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user = update.effective_user

    parts = data.split("_", 3)
    action = parts[1]
    sub_action = parts[2]
    ticket_id = parts[3]

    if action == "opt":
        if sub_action == "pickup":
            context.user_data['ship_state'] = {'step': 'method', 'ticket_id': ticket_id, 'data': {'type': 'pickup'}}
            keyboard = [
                [InlineKeyboardButton("Standard ($20, 3-7 days)", callback_data=f"ship_meth_std_{ticket_id}")],
                [InlineKeyboardButton("Priority ($35, 2-4 days)", callback_data=f"ship_meth_prio_{ticket_id}")]
            ]
            await query.message.edit_text("🏃 <b>Pickup Selected</b>\n\nPlease choose a processing speed:", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')

        elif sub_action == "ship":
            context.user_data['ship_state'] = {'step': 'name', 'ticket_id': ticket_id, 'data': {'type': 'ship'}}
            await query.message.edit_text("📝 <b>Shipping Details</b>\n\nPlease enter your <b>Full Name</b>:", parse_mode='HTML')

    elif action == "meth":
        state = context.user_data.get('ship_state')
        if not state or state['ticket_id'] != ticket_id:
            await query.message.edit_text("❌ Session expired.")
            return

        method_name = "Standard Shipping ($20, 3-7 days)" if sub_action == "std" else "Priority Shipping ($35, 2-4 days)"
        state['data']['method'] = method_name

        d = state['data']
        ship_type = d.get('type', 'ship')

        user_display = user.mention_html()
        if user.username:
            user_display += f" (@{user.username})"
        user_display += f' (<a href="tg://user?id={user.id}">DM Link</a>)'

        if ship_type == 'pickup':
            summary = (
                f"🏃 <b>Pickup Request</b>\n"
                f"🎫 Ticket: {ticket_id}\n"
                f"👤 User: {user_display}\n\n"
                f"⚡ Speed: {method_name}"
            )
            msg_user = "✅ <b>Thank you!</b>\n\nYour pickup request has been sent to the staff."
        else:
            summary = (
                f"📦 <b>Shipping Details Received</b>\n"
                f"🎫 Ticket: {ticket_id}\n"
                f"👤 User: {user_display}\n\n"
                f"📛 Name: {d.get('name')}\n"
                f"🏠 Address: {d.get('address')}\n"
                f"🚚 Method: {method_name}"
            )
            msg_user = "✅ <b>Thank you!</b>\n\nYour shipping details have been sent to the staff."

        await send_to_support_group(context.bot, text=summary, parse_mode='HTML')
        await query.message.edit_text(msg_user, parse_mode='HTML')

        del context.user_data['ship_state']


async def handle_shipping_step(update: Update, context: ContextTypes.DEFAULT_TYPE):
    state = context.user_data.get('ship_state')
    step = state['step']
    ticket_id = state['ticket_id']
    text = update.message.text

    if step == 'name':
        state['data']['name'] = text
        state['step'] = 'address'
        await update.message.reply_text("✅ Name saved.\n\n📍 Now, please enter your <b>Full Shipping Address</b>:", parse_mode='HTML')

    elif step == 'address':
        if not re.search(r"\d+\s+.+,\s*.+,\s*[A-Za-z]{2}\s+\d{5}", text):
            await update.message.reply_text(
                "❌ <b>Invalid Address Format</b>\n\n"
                "Please use the format:\n"
                "<code>Street Address, City, State ZipCode</code>\n\n"
                "Example: <i>123 Main St, New York, NY 10001</i>\n\n"
                "Please try again:",
                parse_mode='HTML'
            )
            return

        state['data']['address'] = text
        state['step'] = 'method'

        keyboard = [
            [InlineKeyboardButton("Standard ($20, 3-7 days)", callback_data=f"ship_meth_std_{ticket_id}")],
            [InlineKeyboardButton("Priority ($35, 2-4 days)", callback_data=f"ship_meth_prio_{ticket_id}")]
        ]
        await update.message.reply_text("✅ Address saved.\n\n🚚 Please choose a shipping method:", reply_markup=InlineKeyboardMarkup(keyboard))


# ===== REFERRAL SYSTEM =====
async def refer_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if db_is_user_banned(update.effective_user.id):
        return
    msg = (
        "- GEEKDHOUSE REFERRALS -\n\n"
        "Generate a referral code unique to you that you can share with your friends.\n\n"
        "Each time someone successfully orders using your referral code, you will gain referral points. "
        "Each point is equivelant to $5 off your order. You are limited to using 2 points per order, "
        "unless your order is $200+ in which case you can use 3 points. Your points are stored and "
        "remembered for as long as you are a customer with us!\n\n"
        "To redeem your points on an order, use /redeempoints during an active order and staff will apply your discount.\n\n"
        "Please note that anyone who is referred will also have to be a member of the main channel.\n\n"
        "Do you agree to the terms and wish to generate a referral link?"
    )

    keyboard = [
        [InlineKeyboardButton("Yes", callback_data="refer_yes"), InlineKeyboardButton("No", callback_data="refer_no")]
    ]
    await update.message.reply_text(msg, reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_referral_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    user = update.effective_user

    if data == "refer_no":
        await query.message.edit_text("Referral cancelled, have a good day!")
        return

    if data == "refer_yes":
        code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))

        while db_get_referral(code):
            code = ''.join(random.choices(string.ascii_uppercase + string.digits, k=6))

        db_create_referral(code, user.id)

        user_display = user.mention_html()
        if user.username:
            user_display += f" (@{user.username})"
        user_display += f' (<a href="tg://user?id={user.id}">DM Link</a>)'
        log_msg = (
            f"Referral code created!\n"
            f"Code: {code}\n"
            f"User info: {user_display} ID: {user.id}"
        )
        try:
            await context.bot.send_message(chat_id=REFERRAL_CHAT_ID, message_thread_id=REFERRAL_TOPIC_ID, text=log_msg, parse_mode='HTML')
        except Exception as e:
            print(f"Failed to log referral creation: {e}")

        response = (
            f"Thank you for using the GeekdHouse Referral Program! Here is your unique code:\n\n"
            f"<code>{code}</code>\n\n"
            f"Remember, please make sure to have your friends join the main channel! "
            f"Points are applied once a successful order is placed using the referral code.\n\n"
            f"Use /myreferrals to keep track of your points!"
        )
        await query.message.edit_text(response, parse_mode='HTML')


# ===== ADMIN REPLY MESSAGES =====
async def handle_admin_dm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user

    if context.user_data.get('admin_state'):
        state = context.user_data['admin_state']
        if state['action'] == 'waiting_tracking':
            tracking_code = update.message.text
            ticket_id = state['ticket_id']
            ticket = db_get_ticket(ticket_id)

            if ticket:
                db_update_ticket_status(ticket_id, "Order Shipped")

                msg = (
                    f"🚚 <b>Your order has been shipped!</b>\n\n"
                    f"Here is your tracking code:\n<code>{tracking_code}</code>\n\n"
                    f"You can look at the status of your delivery by entering this code in the search bar at usps.com\n\n"
                    f"We recommend you to scroll down on the tracking site and sign your phone number up for text updates rather than checking the site over and over.\n\n"
                    f"Additionally, you can download 17track and input the tracking code there to have the app send you notification updates."
                )
                try:
                    await context.bot.send_message(chat_id=ticket['user_id'], text=msg, parse_mode='HTML')
                    await update.message.reply_text("✅ Tracking sent and status updated to Shipped!")
                except Exception as e:
                    await update.message.reply_text(f"❌ Failed to send to user: {e}")
            else:
                await update.message.reply_text("❌ Ticket not found.")

            del context.user_data['admin_state']
            return

    if context.user_data.get('editing_text'):
        key = context.user_data['editing_text']

        if key.startswith("svc_msg_"):
            svc_id = key.replace("svc_msg_", "")
            item, _, _ = find_menu_item(global_config["menu"], svc_id)
            if item:
                target_field = "response_message" if item["type"] in ["service", "auto_response"] else "message"
                item[target_field] = update.message.text
                save_config()
                await update.message.reply_text(f"✅ Message for '{item['name']}' updated!")
            del context.user_data['editing_text']
            return

        new_text = update.message.text
        if new_text:
            global_config['texts'][key] = new_text
            save_config()
            del context.user_data['editing_text']
            await update.message.reply_text(f"✅ Text for '{key}' has been updated!")
            return

    if context.user_data.get('admin_state'):
        state = context.user_data['admin_state']
        if state['action'] == 'add_svc_name':
            name = update.message.text
            parent_id = state['parent_id']
            new_id = str(uuid.uuid4())[:8]

            context.user_data['admin_state'] = {'action': 'add_svc_type', 'name': name, 'id': new_id, 'parent_id': parent_id}
            keyboard = [
                [InlineKeyboardButton("📂 Category (Sub-menu)", callback_data='add_type_category')],
                [InlineKeyboardButton("🎫 Service (Ticket)", callback_data='add_type_service')],
                [InlineKeyboardButton("🤖 Automated Response", callback_data='add_type_auto_response')]
            ]
            await update.message.reply_text(f"Select type for '{name}':", reply_markup=InlineKeyboardMarkup(keyboard))
            return

    if 'review_state' in context.user_data:
        await handle_review_step(update, context)
        return

    if 'ship_state' in context.user_data:
        await handle_shipping_step(update, context)
        return

    if 'ticket_creation_state' in context.user_data:
        await handle_ticket_creation_step(update, context)
        return

    ticket_id = context.user_data.get('reply_ticket_id')

    if update.effective_chat.id == SUPPORT_GROUP_ID and not ticket_id:
        return

    if not ticket_id:
        await handle_dm(update, context)
        return

    text = update.message.text or update.message.caption
    photo = update.message.photo[-1].file_id if update.message.photo else None

    ticket = db_get_ticket(ticket_id)
    if ticket and not ticket['closed']:
        db_update_ticket_activity(ticket_id)
        target_user_id = ticket['user_id']

        if photo:
            caption = f"💬 Staff: {text}" if text else "💬 Staff"
            await context.bot.send_photo(chat_id=target_user_id, photo=photo, caption=caption)
        else:
            await context.bot.send_message(chat_id=target_user_id, text=f"💬 Staff: {text}")

        await update.message.reply_text("✅ Message sent to user!")
    else:
        await update.message.reply_text("❌ Ticket not found (might be closed).")


# ===== SETTINGS / ADMIN COMMAND CENTER =====
async def settings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return
    print(f"⚙️ Settings command triggered by {user.id} in chat {update.effective_chat.id}")
    await show_settings_menu(update, context)


async def show_settings_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    keyboard = [
        [InlineKeyboardButton("📝 Edit Texts", callback_data='settings_texts')],
        [InlineKeyboardButton("️ Manage Services", callback_data='settings_services')],
        [InlineKeyboardButton("❌ Close Menu", callback_data='settings_close')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    text = "⚙️ <b>Admin Command Center</b>\nSelect a category to configure:"

    try:
        if update.callback_query:
            await update.callback_query.message.edit_text(text, reply_markup=reply_markup, parse_mode='HTML')
        else:
            await update.message.reply_text(text, reply_markup=reply_markup, parse_mode='HTML')
    except Exception as e:
        print(f"❌ Error showing settings menu: {e}")


async def appsettings_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("Open a private chat with this bot to manage the shop.")
        return

    url = get_webapp_url(user.id, admin_mode=True)
    if not url:
        await update.message.reply_text("⚠️ Shop URL Not Set. Check WEBAPP_URL env var.")
        return

    keyboard = [[InlineKeyboardButton("🛍️ Manage Shop Settings", web_app=WebAppInfo(url=url))]]
    await update.message.reply_text("⚙️ <b>App Settings</b>\nClick below to manage the shop:", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')


async def handle_settings_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    if update.effective_user.id not in ADMIN_IDS:
        return

    if data == 'settings_close':
        await query.message.delete()
        return

    if data == 'settings_no_url':
        await query.answer("⚠️ WEBAPP_URL is missing. Check bot logs.", show_alert=True)
        return

    if data == 'settings_menu':
        await show_settings_menu(update, context)
        return

    if data == 'settings_texts':
        keyboard = []
        for key in global_config["texts"]:
            keyboard.append([InlineKeyboardButton(f"Edit: {key}", callback_data=f"set_text_{key}")])
        keyboard.append([InlineKeyboardButton("🔙 Back", callback_data='settings_menu')])
        await query.message.edit_text("📝 <b>Edit Texts</b>\nSelect a text to edit:", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
        return

    if data.startswith("set_text_"):
        key = data.replace("set_text_", "")
        context.user_data['editing_text'] = key
        current_text = global_config["texts"].get(key, "N/A")

        placeholders = ""
        if key == "ticket_created":
            placeholders = "\nAvailable placeholders: {ticket_id}, {service_name}"

        msg_text = (
            f"📝 Editing <b>{key}</b>.\n\n"
            f"Current text:\n<pre>{current_text}</pre>\n\n"
            f"👇 Reply with the new text:{placeholders}"
        )
        await query.message.edit_text(msg_text, parse_mode='HTML')
        return

    if data == 'settings_services':
        await show_services_editor(update, context, global_config["menu"], "root")
        return

    if data.startswith("svc_open_"):
        svc_id = data.replace("svc_open_", "")
        item, _, _ = find_menu_item(global_config["menu"], svc_id)
        if item and item.get("items") is not None:
            await show_services_editor(update, context, item["items"], svc_id)
        return

    if data.startswith("svc_add_"):
        parent_id = data.replace("svc_add_", "")
        context.user_data['admin_state'] = {'action': 'add_svc_name', 'parent_id': parent_id}
        await query.message.edit_text("➕ <b>Add New Service</b>\n\nPlease reply with the <b>Name</b> of the new service/category:")
        return

    if data.startswith("add_type_"):
        state = context.user_data.get('admin_state')
        if not state or 'name' not in state:
            await query.message.edit_text("❌ Session expired.")
            return

        new_type = data.replace("add_type_", "")
        new_item = {
            "id": state['id'],
            "name": state['name'],
            "type": new_type,
            "visible": True
        }
        if new_type == "category":
            new_item["items"] = []
            new_item["message"] = f"👇 Options for {state['name']}:"
        elif new_type == "auto_response":
            new_item["response_message"] = f"ℹ️ Info for {state['name']}"
        else:
            new_item["status"] = True

        parent_id = state['parent_id']
        if parent_id == "root":
            global_config["menu"].append(new_item)
        else:
            parent, _, _ = find_menu_item(global_config["menu"], parent_id)
            if parent:
                if "items" not in parent: parent["items"] = []
                parent["items"].append(new_item)

        save_config()
        del context.user_data['admin_state']
        await query.message.edit_text(f"✅ Added '{state['name']}'!")
        return

    if data.startswith("svc_edit_"):
        svc_id = data.replace("svc_edit_", "")
        item, _, _ = find_menu_item(global_config["menu"], svc_id)
        if not item: return

        keyboard = []
        vis_icon = "👁️ Visible" if item.get("visible", True) else "🚫 Hidden"
        keyboard.append([InlineKeyboardButton(f"Visibility: {vis_icon}", callback_data=f"svc_tog_vis_{svc_id}")])

        if item["type"] == "service":
            stat_icon = "🟢 Open" if item.get("status", True) else "🔴 Closed"
            keyboard.append([InlineKeyboardButton(f"Status: {stat_icon}", callback_data=f"svc_tog_stat_{svc_id}")])

        msg_label = "Edit Menu Text" if item["type"] == "category" else "Edit Response"
        keyboard.append([InlineKeyboardButton(f"📝 {msg_label}", callback_data=f"svc_set_msg_{svc_id}")])
        keyboard.append([InlineKeyboardButton("🗑️ Delete", callback_data=f"svc_del_{svc_id}")])
        keyboard.append([InlineKeyboardButton("🔙 Back", callback_data='settings_services')])

        await query.message.edit_text(f"⚙️ Editing: <b>{item['name']}</b>", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')
        return

    if data.startswith("svc_tog_vis_"):
        svc_id = data.replace("svc_tog_vis_", "")
        item, _, _ = find_menu_item(global_config["menu"], svc_id)
        if item:
            item["visible"] = not item.get("visible", True)
            save_config()
            update.callback_query.data = f"svc_edit_{svc_id}"
            await handle_settings_callback(update, context)
        return

    if data.startswith("svc_tog_stat_"):
        svc_id = data.replace("svc_tog_stat_", "")
        item, _, _ = find_menu_item(global_config["menu"], svc_id)
        if item:
            item["status"] = not item.get("status", True)
            save_config()
            update.callback_query.data = f"svc_edit_{svc_id}"
            await handle_settings_callback(update, context)
        return

    if data.startswith("svc_del_"):
        svc_id = data.replace("svc_del_", "")
        item, parent_list, idx = find_menu_item(global_config["menu"], svc_id)
        if parent_list is not None:
            del parent_list[idx]
            save_config()
            await query.message.edit_text("🗑️ Item deleted.")
        return

    if data.startswith("svc_set_msg_"):
        svc_id = data.replace("svc_set_msg_", "")
        context.user_data['editing_text'] = f"svc_msg_{svc_id}"
        item, _, _ = find_menu_item(global_config["menu"], svc_id)
        target_field = "response_message" if item["type"] in ["service", "auto_response"] else "message"
        current = item.get(target_field, "N/A")
        await query.message.edit_text(f"📝 Edit Message for <b>{item['name']}</b>\n\nCurrent:\n<pre>{current}</pre>\n\n👇 Reply with new text:", parse_mode='HTML')
        return


async def show_services_editor(update: Update, context: ContextTypes.DEFAULT_TYPE, menu_list, parent_id):
    keyboard = []
    for item in menu_list:
        icon = "📂" if item["type"] == "category" else "🎫"
        if item["type"] == "auto_response": icon = "🤖"

        name = item["name"]
        if not item.get("visible", True): name += " (Hidden)"

        row = [InlineKeyboardButton(f"{icon} {name}", callback_data=f"svc_edit_{item['id']}")]
        if item["type"] == "category":
            row.append(InlineKeyboardButton("Open ➡️", callback_data=f"svc_open_{item['id']}"))
        keyboard.append(row)

    keyboard.append([InlineKeyboardButton("➕ Add New", callback_data=f"svc_add_{parent_id}")])
    back_cb = 'settings_services' if parent_id != 'root' else 'settings_menu'
    keyboard.append([InlineKeyboardButton("🔙 Back", callback_data=back_cb)])

    await update.callback_query.message.edit_text(f"🛠️ <b>Manage Services</b>\nLevel: {parent_id}", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')


async def status_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in ADMIN_IDS:
        return

    if len(context.args) < 2:
        await update.message.reply_text("❗ Usage: /status <service_name_or_id> <open|closed>")
        return

    target = context.args[0].lower()
    state = context.args[1].lower()

    if state not in ['open', 'closed']:
        await update.message.reply_text("❗ State must be 'open' or 'closed'.")
        return

    is_open = (state == 'open')

    def find_and_update(menu, target):
        for item in menu:
            if target in item['id'].lower() or target in item['name'].lower():
                if item['type'] == 'service':
                    item['status'] = is_open
                    return item
            if item.get('items'):
                found = find_and_update(item['items'], target)
                if found: return found
        return None

    found_item = find_and_update(global_config["menu"], target)

    if not found_item:
        await update.message.reply_text(f"❗ Service '{target}' not found.")
        return

    save_config()
    await update.message.reply_text(f"✅ Service <b>{found_item['name']}</b> is now <b>{state.upper()}</b>.", parse_mode='HTML')


# ===== MENU COMMAND =====
async def menu_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if db_is_user_banned(user.id):
        return
    if update.effective_chat.type != "private":
        await update.message.reply_text("Open a private chat with this bot to use the shop.")
        return
    url = get_webapp_url(user.id)

    if not url:
        await update.message.reply_text("⚠️ Shop URL is not configured. Please contact admin.")
        return

    keyboard = [[InlineKeyboardButton("🛍️ Open Shop", web_app=WebAppInfo(url=url))]]
    await update.message.reply_text("👇 <b>Tap below to open the shop:</b>", reply_markup=InlineKeyboardMarkup(keyboard), parse_mode='HTML')


LOGIN_NOTIFICATION_SENT = False
LOGIN_NOTIFIED_RUNS = set()
LOGIN_NOTIFICATION_RESULTS = {}
STOCK_CHECK_STATE = None
STOCK_CHECK_IN_PROGRESS = False
STOCK_MONITOR_AUTH_WARNING_SENT = False
LAST_SESSION_REFRESH_ATTEMPT = 0
STOCK_MONITOR_FAILURE_COUNT = 0
STOCK_MONITOR_FAILURE_WARNING_SENT = False
STOCK_MONITOR_RATE_LIMIT_UNTIL = 0
STOCK_API_RATE_LIMIT_COUNT = 0
STOCK_MONITOR_STARTED = False
STOCK_MONITOR_INTERVAL = 60
FULL_CATALOG_INTERVAL = 30 * 60
MONITOR_PRE_FULL_BUFFER = 60
NEXT_FULL_SCRAPE_AT = 0
LOGIN_NOTIFICATION_TIMES = {}
STARTUP_FULL_JOB_SCHEDULED = False
LAST_FULL_SCRAPE_COMPLETED = 0
FULL_SCRAPE_GENERATION = 0
STOCK_MONITOR_COMPARISONS_SINCE_FULL = 0
STOCK_CHANGES_DETECTED_SINCE_FULL = 0
FULL_SCRAPE_FAILURE_COUNT = 0
FULL_SCRAPE_FAILURE_WARNING_SENT = False
LAST_FULL_SCRAPE_ERROR = None
STOCK_QUANTITY_CHANGE_HISTORY = []
LAST_STOCK_MONITOR_SUCCESS = 0
LAST_STOCK_MONITOR_GROUP_COUNT = 0
LAST_STOCK_MONITOR_COMPARISON_COMPLETED = False
MANUAL_CHECK_PENDING = False
LAST_MANUAL_CHECK = 0


def _stock_api_rate_limit_delay(server_retry_after=None):
    global STOCK_API_RATE_LIMIT_COUNT
    STOCK_API_RATE_LIMIT_COUNT += 1
    fallback = min(300 * (2 ** (STOCK_API_RATE_LIMIT_COUNT - 1)), 1800)
    try:
        server_delay = float(server_retry_after)
    except (TypeError, ValueError):
        server_delay = 0
    return max(1.0, fallback, server_delay)


def _reset_stock_api_rate_limit():
    global STOCK_API_RATE_LIMIT_COUNT, STOCK_MONITOR_RATE_LIMIT_UNTIL
    STOCK_API_RATE_LIMIT_COUNT = 0
    STOCK_MONITOR_RATE_LIMIT_UNTIL = 0


def _adapt_stock_monitor_interval(retry_after):
    global STOCK_MONITOR_INTERVAL
    previous_interval = STOCK_MONITOR_INTERVAL
    STOCK_MONITOR_INTERVAL = max(STOCK_MONITOR_INTERVAL, math.ceil(retry_after))
    if STOCK_MONITOR_INTERVAL > previous_interval:
        print(
            f"[stock-monitor] cadence backed off from {previous_interval}s "
            f"to {STOCK_MONITOR_INTERVAL}s after API rate limit"
        )
    return STOCK_MONITOR_INTERVAL


def _stock_snapshot(scrape_result):
    snapshot = {}
    product_key_counts = {}
    product_identity_keys = {}
    for group in scrape_result.get("data", []):
        if not isinstance(group, dict):
            continue
        group_name = str(group.get("name", "Unknown product"))
        group_base_id = _snapshot_record_id(group)
        group_identity = (group_base_id, group_name)
        for product in group.get("products", []):
            if not isinstance(product, dict):
                continue
            product_base_id = _snapshot_record_id(product)
            product_name = str(product.get("name", product_base_id))
            identity = (product_base_id, group_identity, product_name)
            product_id = product_identity_keys.get(identity)
            if product_id is None:
                product_key_counts[product_base_id] = product_key_counts.get(product_base_id, 0) + 1
                product_id = _snapshot_collision_key(product_base_id, product_key_counts[product_base_id])
                product_identity_keys[identity] = product_id
            snapshot[product_id] = {
                "group": group_name,
                "name": product_name,
                "qty": product.get("qty"),
            }
    return snapshot


def _snapshot_record_id(record):
    return str(
        record.get("id") or record.get("sku") or record.get("slug") or record.get("name")
    )


def _snapshot_collision_key(base_id, occurrence):
    if occurrence == 1:
        return base_id
    return f"{base_id}::duplicate:{occurrence}"


def _format_stock_value(value):
    return "unknown" if value is None or value == "" else str(value)


def _stock_changes_report(now=None):
    now = time.time() if now is None else now
    cutoff = now - 30 * 60
    recent_changes = [
        change for change in STOCK_QUANTITY_CHANGE_HISTORY
        if change["timestamp"] >= cutoff
    ]

    if LAST_STOCK_MONITOR_SUCCESS <= 0:
        lines = ["Stock monitor has not completed a successful snapshot in this process."]
    else:
        checked_at = time.strftime(
            "%Y-%m-%d %H:%M:%S UTC",
            time.gmtime(LAST_STOCK_MONITOR_SUCCESS),
        )
        age_seconds = max(0, int(now - LAST_STOCK_MONITOR_SUCCESS))
        lines = [
            f"Last successful monitor snapshot: {checked_at} ({age_seconds}s ago)",
            f"Logical groups in snapshot: {LAST_STOCK_MONITOR_GROUP_COUNT}",
        ]
        if age_seconds >= 30 * 60:
            lines.append("Latest successful snapshot is older than 30 minutes.")
        elif not LAST_STOCK_MONITOR_COMPARISON_COMPLETED:
            lines.append("Snapshot succeeded, but no comparison baseline was available yet.")

    lines.append(f"Quantity changes in the last 30 minutes: {len(recent_changes)}")
    if recent_changes:
        lines.append("Recent sample (up to 10):")
        for change in sorted(recent_changes, key=lambda entry: entry["timestamp"], reverse=True)[:10]:
            lines.append(
                f"• {change['group']} - {change['variant']}: "
                f"{_format_stock_value(change['old_qty'])} → {_format_stock_value(change['new_qty'])}"
            )
    elif LAST_STOCK_MONITOR_COMPARISON_COMPLETED and now - LAST_STOCK_MONITOR_SUCCESS < 30 * 60:
        lines.append("No quantity changes were detected by successful comparisons in this window.")
    return "📊 Stock monitor diagnostics (read-only; no scrape)\n" + "\n".join(lines)


async def stock_changes_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.effective_user or update.effective_user.id not in ADMIN_IDS:
        return
    await update.message.reply_text(_stock_changes_report())


async def check_stock_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global MANUAL_CHECK_PENDING, LAST_MANUAL_CHECK

    if update.effective_user.id not in ADMIN_IDS:
        return

    now = time.time()
    if MANUAL_CHECK_PENDING:
        await update.message.reply_text("⏳ A stock check is already queued or running. Please wait for it to finish.")
        return

    cooldown_remaining = MANUAL_STOCK_CHECK_COOLDOWN - (now - LAST_MANUAL_CHECK)
    if cooldown_remaining > 0:
        minutes = max(1, int((cooldown_remaining + 59) // 60))
        await update.message.reply_text(f"⏳ /checkstock is on cooldown. Try again in about {minutes} minute(s).")
        return

    MANUAL_CHECK_PENDING = True
    try:
        async with _scrape_slot("manual"):
            await _wait_for_active_scrape()
            await _run_check_stock_command(update, context)
    finally:
        MANUAL_CHECK_PENDING = False
        LAST_MANUAL_CHECK = time.time()


async def _run_check_stock_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    global STOCK_CHECK_STATE, STOCK_CHECK_IN_PROGRESS, SCRAPE_IN_PROGRESS

    await _claim_stock_check()
    run_id = uuid.uuid4().hex[:8]
    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source=checkstock run={run_id}] starting stock-only comparison"
    )

    await update.message.reply_text("🔎 Running stock-only check. Images and the shop cache will not be refreshed.")

    try:
        loop = asyncio.get_running_loop()

        def run_stock_scrape():
            scraper = RogersRoofingScraper(
                username=CHADS_USERNAME,
                password=CHADS_PASSWORD,
                api_key=CHADS_API_KEY,
                run_id=run_id,
                run_label="checkstock",
                instance_id=BOT_INSTANCE_ID,
            )
            return scraper.get_stock_snapshot()

        result = await loop.run_in_executor(None, run_stock_scrape)
        if not result or not isinstance(result.get("data"), list) or not result["data"]:
            await update.message.reply_text("❌ Stock-only check failed or returned no products.")
            return

        current = _stock_snapshot(result)
        if STOCK_CHECK_STATE is None:
            STOCK_CHECK_STATE = current
            await update.message.reply_text(
                f"✅ Stock baseline saved for {len(current)} variants. Run /checkstock again after changing stock to compare."
            )
            return

        changes = []
        previous = STOCK_CHECK_STATE
        for product_id, item in current.items():
            old_item = previous.get(product_id)
            if old_item and old_item.get("qty") != item.get("qty"):
                changes.append(
                    f"📦 <b>{html_escape(item['group'])} - {html_escape(item['name'])}</b>: "
                    f"{html_escape(_format_stock_value(old_item.get('qty')))} → "
                    f"{html_escape(_format_stock_value(item.get('qty')))}"
                )
        for product_id, item in previous.items():
            if product_id not in current:
                changes.append(f"❌ Removed from stock feed: {html_escape(item['group'])} - {html_escape(item['name'])}")

        STOCK_CHECK_STATE = current
        if not changes:
            await update.message.reply_text("✅ Stock check complete. No stock changes detected since the last /checkstock.")
            return

        message = "📊 <b>Stock-only check results</b>\n\n" + "\n".join(changes[:100])
        if len(changes) > 100:
            message += f"\n\n…and {len(changes) - 100} more changes."
        await context.bot.send_message(chat_id=PRICE_ADMIN_ID, text=message, parse_mode="HTML")
        await update.message.reply_text(f"✅ Stock check complete. Found {len(changes)} stock change(s); results were sent by DM.")
    finally:
        STOCK_CHECK_IN_PROGRESS = False


# ===== AUTO REFRESH JOB =====
async def auto_refresh_job(context: ContextTypes.DEFAULT_TYPE):
    global LAST_FULL_SCRAPE_COMPLETED
    global STOCK_MONITOR_COMPARISONS_SINCE_FULL, STOCK_CHANGES_DETECTED_SINCE_FULL
    global NEXT_FULL_SCRAPE_AT

    run_id = uuid.uuid4().hex[:8]
    source = getattr(getattr(context, "job", None), "name", None) or "full-scrape"
    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source={source} run={run_id}] requested; waiting for priority coordinator"
    )
    async with _scrape_slot("full"):
        full_started_at = time.time()
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source={source} run={run_id}] acquired full-scrape slot"
        )
        monitor_was_started = STOCK_MONITOR_STARTED
        _pause_stock_monitor(context)
        try:
            refreshed = await _run_auto_refresh_job(context, run_id)
        finally:
            login_dm_at = LOGIN_NOTIFICATION_TIMES.pop(run_id, None)
            cycle_anchor = login_dm_at or full_started_at
            NEXT_FULL_SCRAPE_AT = cycle_anchor + FULL_CATALOG_INTERVAL
            if locals().get("refreshed", False):
                await _report_stock_cycle_summary(context, run_id)
                STOCK_MONITOR_COMPARISONS_SINCE_FULL = 0
                STOCK_CHANGES_DETECTED_SINCE_FULL = 0
                LAST_FULL_SCRAPE_COMPLETED = time.time()
                _start_stock_monitor_after_full_scrape(context)
            elif monitor_was_started:
                cooldown = max(1.0, STOCK_MONITOR_RATE_LIMIT_UNTIL - time.time())
                _schedule_stock_monitor_resume(context, cooldown)
            await _record_full_scrape_outcome(context, locals().get("refreshed", False), run_id)
            _schedule_next_full_scrape(context, FULL_CATALOG_INTERVAL, anchor_time=cycle_anchor)


async def _record_full_scrape_outcome(context, refreshed, run_id):
    """Track consecutive full-scrape failures and warn the admin once per streak."""
    global FULL_SCRAPE_FAILURE_COUNT, FULL_SCRAPE_FAILURE_WARNING_SENT
    if refreshed:
        FULL_SCRAPE_FAILURE_COUNT = 0
        FULL_SCRAPE_FAILURE_WARNING_SENT = False
        return
    FULL_SCRAPE_FAILURE_COUNT += 1
    if FULL_SCRAPE_FAILURE_COUNT < 2 or FULL_SCRAPE_FAILURE_WARNING_SENT:
        return
    FULL_SCRAPE_FAILURE_WARNING_SENT = True
    detail = LAST_FULL_SCRAPE_ERROR or "unknown error"
    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source=full run={run_id}] {FULL_SCRAPE_FAILURE_COUNT} consecutive failures; warning admin"
    )
    try:
        await context.bot.send_message(
            chat_id=PRICE_ADMIN_ID,
            text=(
                f"⚠️ Full catalog scrape failed {FULL_SCRAPE_FAILURE_COUNT} times in a row "
                f"({detail}). The menu is serving the existing cache and the next attempt "
                "remains on its 30-minute schedule."
            ),
        )
    except Exception as error:
        print(f"⚠️ Could not DM full-scrape failure warning: {error}")


async def _report_stock_cycle_summary(context, full_run_id):
    if STOCK_MONITOR_COMPARISONS_SINCE_FULL <= 0:
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=full run={full_run_id}] no zero-change DM: "
            "no successful stock comparison completed during this interval"
        )
        return
    if STOCK_CHANGES_DETECTED_SINCE_FULL > 0:
        return

    try:
        await context.bot.send_message(
            chat_id=PRICE_ADMIN_ID,
            text="✅ No stock changes were detected during the last 30-minute monitoring period.",
        )
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=full run={full_run_id}] sent one zero-stock-change DM"
        )
    except Exception as error:
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=full run={full_run_id}] could not send zero-change DM: {error}"
        )


def _schedule_next_full_scrape(context, delay=FULL_CATALOG_INTERVAL, anchor_time=None):
    job_queue = getattr(context, "job_queue", None)
    if job_queue is None:
        return
    scheduled_at = time.time()
    run_at = (anchor_time if anchor_time is not None else scheduled_at) + delay
    run_after = max(1.0, run_at - scheduled_at)
    for job in job_queue.get_jobs_by_name("periodic_full_scrape"):
        job.schedule_removal()
    job_queue.run_once(
        auto_refresh_job,
        when=run_after,
        name="periodic_full_scrape",
    )
    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} source=full-scheduler] "
        f"next catalog run at {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(run_at))}"
    )


def _load_catalog_next_run_at():
    try:
        with open(CATALOG_REFRESH_STATE_FILE, "r", encoding="utf-8") as state_file:
            state = json.load(state_file)
        if not isinstance(state, dict):
            raise ValueError("catalog refresh state must be a JSON object")
        if state.get("reason") != "catalog_api_rate_limit":
            return 0.0
        return max(0.0, float(state.get("next_run_at", 0)))
    except FileNotFoundError:
        return 0.0
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        print(f"⚠️ Could not load catalog refresh schedule: {error}")
        return 0.0


def _save_catalog_next_run_at(timestamp):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(CATALOG_REFRESH_STATE_FILE, "w", encoding="utf-8") as state_file:
            json.dump(
                {
                    "next_run_at": timestamp,
                    "reason": "catalog_api_rate_limit",
                },
                state_file,
            )
    except OSError as error:
        print(f"⚠️ Could not save catalog refresh schedule: {error}")


def _clear_catalog_rate_limit():
    try:
        os.remove(CATALOG_REFRESH_STATE_FILE)
    except FileNotFoundError:
        pass
    except OSError as error:
        print(f"⚠️ Could not clear catalog rate-limit state: {error}")


def _catalog_refresh_delay(now=None):
    current_time = time.time() if now is None else now
    return max(0.0, _load_catalog_next_run_at() - current_time)


def _schedule_stock_monitor_resume(context, delay):
    job_queue = getattr(context, "job_queue", None)
    if job_queue is None:
        return

    job_name = "stock_monitor_rate_limit_resume"
    for job in job_queue.get_jobs_by_name(job_name):
        job.schedule_removal()
    job_queue.run_once(
        resume_stock_monitor_job,
        when=max(1.0, delay),
        name=job_name,
        job_kwargs={"misfire_grace_time": 60},
    )


async def resume_stock_monitor_job(context: ContextTypes.DEFAULT_TYPE):
    async with _scrape_slot("monitor"):
        if STOCK_MONITOR_RATE_LIMIT_UNTIL > time.time():
            _schedule_stock_monitor_resume(
                context,
                STOCK_MONITOR_RATE_LIMIT_UNTIL - time.time(),
            )
            return
        if not STOCK_MONITOR_STARTED:
            _start_stock_monitor_after_full_scrape(context, first_delay=1)


async def _run_auto_refresh_job(context: ContextTypes.DEFAULT_TYPE, run_id=None):
    global PRODUCT_CACHE, SCRAPE_IN_PROGRESS, STOCK_CHECK_IN_PROGRESS
    global STOCK_MONITOR_RATE_LIMIT_UNTIL, STOCK_MONITOR_INTERVAL, LAST_FULL_SCRAPE_ERROR

    run_id = run_id or uuid.uuid4().hex[:8]

    await _claim_full_scrape()

    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source=full run={run_id}] starting catalog refresh"
    )

    try:
        loop = asyncio.get_running_loop()

        def run_scrape():
            scraper = RogersRoofingScraper(
                username=CHADS_USERNAME,
                password=CHADS_PASSWORD,
                api_key=CHADS_API_KEY,
                run_id=run_id,
                run_label="full",
                instance_id=BOT_INSTANCE_ID,
                login_callback=lambda: asyncio.run_coroutine_threadsafe(
                    notify_login_success(context.bot, run_id), loop
                )
            )
            return scraper.get_products()

        fresh_result = await loop.run_in_executor(None, run_scrape)

        if fresh_result and fresh_result.get("rate_limited"):
            retry_after = _stock_api_rate_limit_delay(fresh_result.get("retry_after"))
            STOCK_MONITOR_RATE_LIMIT_UNTIL = time.time() + retry_after
            _adapt_stock_monitor_interval(retry_after)
            _save_catalog_next_run_at(time.time() + retry_after)
            PRODUCT_CACHE["last_attempt"] = time.time()
            LAST_FULL_SCRAPE_ERROR = f"HTTP 429 (retry after {retry_after:.0f}s)"
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=full run={run_id}] HTTP 429; keeping existing cache and "
                f"not scheduling an extra catalog retry (next run in 30 minutes)."
            )
            return False

        if fresh_result and isinstance(fresh_result.get('data'), list) and len(fresh_result['data']) > 0:
            _clear_catalog_rate_limit()
            new_count = len(fresh_result['data'])
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=full run={run_id}] found {new_count} groups"
            )

            if not fresh_result.get('imagePathPrefix'):
                fresh_result['imagePathPrefix'] = "/products/"

            try:
                os.makedirs(DATA_DIR, exist_ok=True)
                with open(PRODUCT_CACHE_FILE, "w", encoding="utf-8") as f:
                    json.dump(fresh_result, f, indent=2)
            except Exception as e:
                print(f"⚠️ Could not save scraped_products.json: {e}")

            PRODUCT_CACHE["data"] = fresh_result
            PRODUCT_CACHE["timestamp"] = time.time()
            PRODUCT_CACHE["last_attempt"] = time.time()
            _reset_stock_api_rate_limit()
            await notify_shop_updates(
                context.bot,
                fresh_result,
                send_notifications=False,
                update_baseline=False,
            )
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=full run={run_id}] cache refreshed: {new_count} groups"
            )
            LAST_FULL_SCRAPE_ERROR = None
            return True
        else:
            print("❌ Scrape returned no products. Keeping existing cache.")
            PRODUCT_CACHE["last_attempt"] = time.time()
            LAST_FULL_SCRAPE_ERROR = "scrape returned no products"
            return False
    except Exception as e:
        print(f"❌ Error during auto-refresh: {str(e)}")
        LAST_FULL_SCRAPE_ERROR = str(e)
        return False
    finally:
        with SCRAPE_LOCK:
            SCRAPE_IN_PROGRESS = False


def _start_stock_monitor_after_full_scrape(context, first_delay=None):
    global STOCK_MONITOR_STARTED
    if STOCK_MONITOR_STARTED:
        return

    job_queue = getattr(context, "job_queue", None)
    if job_queue is None:
        return

    job_queue.run_repeating(
        stock_monitor_job,
        interval=STOCK_MONITOR_INTERVAL,
        first=STOCK_MONITOR_INTERVAL if first_delay is None else max(1, first_delay),
        name="stock_monitor",
    )
    STOCK_MONITOR_STARTED = True
    scheduled_first = STOCK_MONITOR_INTERVAL if first_delay is None else max(1, first_delay)
    print(
        f"✅ Stock monitor scheduled every {STOCK_MONITOR_INTERVAL}s; "
        f"first check in {scheduled_first}s."
    )


def _pause_stock_monitor(context):
    global STOCK_MONITOR_STARTED, FULL_SCRAPE_GENERATION
    FULL_SCRAPE_GENERATION += 1
    job_queue = getattr(context, "job_queue", None)
    if job_queue is not None:
        for job in job_queue.get_jobs_by_name("stock_monitor"):
            job.schedule_removal()
    STOCK_MONITOR_STARTED = False


async def stock_monitor_job(context: ContextTypes.DEFAULT_TYPE):
    generation = FULL_SCRAPE_GENERATION
    run_id = uuid.uuid4().hex[:8]
    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source=stock-monitor run={run_id}] requested"
    )
    async with _scrape_slot("monitor"):
        if generation != FULL_SCRAPE_GENERATION or not STOCK_MONITOR_STARTED:
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=stock-monitor run={run_id}] discarded as stale after full-scrape priority"
            )
            return
        first_allowed_run = LAST_FULL_SCRAPE_COMPLETED + 60
        if time.time() < first_allowed_run:
            return
        if not _monitor_window_is_open():
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=stock-monitor run={run_id}] skipped: within "
                f"{MONITOR_PRE_FULL_BUFFER}s of scheduled full scrape"
            )
            _pause_stock_monitor(context)
            return
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=stock-monitor run={run_id}] acquired scrape slot"
        )
        await _run_stock_monitor_job(context, run_id)


def _monitor_window_is_open(now=None):
    if not NEXT_FULL_SCRAPE_AT:
        return True
    now = time.time() if now is None else now
    return now + MONITOR_PRE_FULL_BUFFER < NEXT_FULL_SCRAPE_AT


async def _run_stock_monitor_job(context: ContextTypes.DEFAULT_TYPE, run_id=None):
    global SCRAPE_IN_PROGRESS, STOCK_MONITOR_AUTH_WARNING_SENT
    global LAST_SESSION_REFRESH_ATTEMPT, STOCK_MONITOR_FAILURE_COUNT
    global STOCK_MONITOR_FAILURE_WARNING_SENT
    global STOCK_MONITOR_RATE_LIMIT_UNTIL
    global STOCK_MONITOR_COMPARISONS_SINCE_FULL, STOCK_CHANGES_DETECTED_SINCE_FULL

    run_id = run_id or uuid.uuid4().hex[:8]

    await _claim_full_scrape()

    try:
        loop = asyncio.get_running_loop()
        result = None
        try:
            cooldown_remaining = STOCK_MONITOR_RATE_LIMIT_UNTIL - time.time()
            if cooldown_remaining > 0:
                result = {
                    "ok": False,
                    "auth_required": False,
                    "rate_limited": True,
                    "cooldown_active": True,
                    "retry_after": cooldown_remaining,
                    "error": f"HTTP 429 cooldown ({math.ceil(cooldown_remaining)}s remaining)",
                }
            else:
                for attempt in range(STOCK_MONITOR_MAX_ATTEMPTS):
                    print(
                        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                        f"source=stock-monitor run={run_id}] request attempt {attempt + 1}"
                    )
                    result = await loop.run_in_executor(
                        None,
                        fetch_authenticated_stock_snapshot,
                        CHADS_API_KEY,
                    )
                    if result.get("rate_limited"):
                        retry_after = _stock_api_rate_limit_delay(result.get("retry_after"))
                        STOCK_MONITOR_RATE_LIMIT_UNTIL = time.time() + retry_after
                        result["retry_after"] = retry_after
                        print(
                            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                            f"source=stock-monitor run={run_id}] API returned 429; "
                            f"cooldown {retry_after:.0f}s"
                        )
                        break
                    if result.get("ok") or result.get("auth_required"):
                        break
                    if attempt < STOCK_MONITOR_MAX_ATTEMPTS - 1:
                        await asyncio.sleep(STOCK_MONITOR_RETRY_DELAY)
        except Exception as e:
            result = {"ok": False, "auth_required": False, "error": str(e)}
    finally:
        with SCRAPE_LOCK:
            SCRAPE_IN_PROGRESS = False

    if result.get("auth_required"):
        if not STOCK_MONITOR_AUTH_WARNING_SENT:
            STOCK_MONITOR_AUTH_WARNING_SENT = True
            try:
                await context.bot.send_message(
                    chat_id=PRICE_ADMIN_ID,
                    text="⚠️ Stock monitor session expired. Attempting a guarded re-login.",
                )
            except Exception as e:
                print(f"⚠️ Could not send stock monitor warning: {e}")

        if time.time() - LAST_SESSION_REFRESH_ATTEMPT >= SESSION_REFRESH_COOLDOWN:
            LAST_SESSION_REFRESH_ATTEMPT = time.time()
            _pause_stock_monitor(context)
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=stock-monitor run={run_id}] session expired; "
                "monitor paused until the next scheduled full catalog scrape"
            )
        return

    if result.get("cooldown_active"):
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=stock-monitor run={run_id}] paused by API rate limit; "
            f"retrying in {math.ceil(result['retry_after'])}s"
        )
        return

    if result.get("rate_limited"):
        retry_after = max(1.0, float(result.get("retry_after") or 300))
        _adapt_stock_monitor_interval(retry_after)
        _pause_stock_monitor(context)
        _schedule_stock_monitor_resume(context, retry_after)

    if not result.get("ok"):
        STOCK_MONITOR_FAILURE_COUNT += 1
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=stock-monitor run={run_id}] failed "
            f"({STOCK_MONITOR_FAILURE_COUNT} consecutive cycle(s)): {result.get('error')}"
        )
        if STOCK_MONITOR_FAILURE_COUNT >= 3 and not STOCK_MONITOR_FAILURE_WARNING_SENT:
            STOCK_MONITOR_FAILURE_WARNING_SENT = True
            try:
                await context.bot.send_message(
                    chat_id=PRICE_ADMIN_ID,
                    text="⚠️ Stock monitor is having repeated API/network failures. The 30-minute full scraper remains active.",
                )
            except Exception as e:
                print(f"⚠️ Could not send stock monitor failure warning: {e}")
        return

    _reset_stock_api_rate_limit()
    STOCK_MONITOR_FAILURE_COUNT = 0
    STOCK_MONITOR_FAILURE_WARNING_SENT = False
    STOCK_MONITOR_AUTH_WARNING_SENT = False
    STOCK_MONITOR_RATE_LIMIT_UNTIL = 0
    print(
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source=stock-monitor run={run_id}] snapshot succeeded: "
        f"{len(result['snapshot'])} logical groups from "
        f"{result.get('source_group_rows', len(result['snapshot']))} feed rows, "
        f"{result.get('variant_count', sum(len(group['variants']) for group in result['snapshot'].values()))} variants"
    )
    notification_context = (
        f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
        f"source=stock-monitor run={run_id}]"
    )
    comparison = await notify_shop_updates(
        context.bot,
        {"data": _snapshot_to_groups(result["snapshot"])},
        log_context=notification_context,
    )
    if comparison and comparison.get("compared"):
        STOCK_MONITOR_COMPARISONS_SINCE_FULL += 1
        STOCK_CHANGES_DETECTED_SINCE_FULL += comparison["detected_changes"]
    _record_stock_monitor_result(result, comparison)


def _record_stock_monitor_result(result, comparison):
    global LAST_STOCK_MONITOR_SUCCESS, LAST_STOCK_MONITOR_GROUP_COUNT
    global LAST_STOCK_MONITOR_COMPARISON_COMPLETED, STOCK_QUANTITY_CHANGE_HISTORY

    checked_at = time.time()
    snapshot = result.get("snapshot") or {}
    LAST_STOCK_MONITOR_SUCCESS = checked_at
    LAST_STOCK_MONITOR_GROUP_COUNT = len(snapshot)
    LAST_STOCK_MONITOR_COMPARISON_COMPLETED = bool(comparison and comparison.get("compared"))

    if comparison:
        for change in comparison.get("quantity_changes", []):
            STOCK_QUANTITY_CHANGE_HISTORY.append({"timestamp": checked_at, **change})

    cutoff = checked_at - 30 * 60
    STOCK_QUANTITY_CHANGE_HISTORY = [
        change for change in STOCK_QUANTITY_CHANGE_HISTORY
        if change["timestamp"] >= cutoff
    ][-250:]


def _snapshot_to_groups(snapshot):
    return [
        {
            "id": group_id,
            "name": item["name"],
            "cat": item.get("category", "Uncategorized"),
            "products": [
                {
                    "id": variant_id,
                    "name": variant.get("name", variant_id),
                    "qty": variant.get("qty"),
                }
                for variant_id, variant in item["variants"].items()
            ],
        }
        for group_id, item in snapshot.items()
    ]


# ===== BACKGROUND JOBS =====
async def check_timeouts(context: ContextTypes.DEFAULT_TYPE):
    now = time.time()

    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    c.execute("SELECT * FROM tickets WHERE closed = 0")
    tickets = c.fetchall()

    for t in tickets:
        ticket_id = t['id']
        last_activity = t['last_activity']
        last_prompt_at = t['last_prompt_at']
        snooze_until = t['snooze_until']

        inactivity = now - last_activity

        if inactivity > DELETE_TIMEOUT:
            db_close_ticket(ticket_id)
            await send_to_support_group(context.bot, text=f"⏳ Ticket {ticket_id} closed automatically (2 weeks inactivity).")
            try:
                await context.bot.send_message(chat_id=t['user_id'], text=f"⏳ Ticket {ticket_id} has been closed due to extended inactivity.")
            except:
                pass
            continue

        if inactivity > TICKET_TIMEOUT:
            if snooze_until and now < snooze_until:
                continue

            should_prompt = False
            if not last_prompt_at:
                should_prompt = True
            elif snooze_until and now >= snooze_until:
                should_prompt = True

            if should_prompt:
                keyboard = [
                    [InlineKeyboardButton("Yes (Close)", callback_data=f"inact_yes_{ticket_id}")],
                    [InlineKeyboardButton("No (Keep Open)", callback_data=f"inact_no_{ticket_id}")]
                ]
                await send_to_support_group(
                    context.bot,
                    text=f"⏳ <b>Inactivity Alert</b>\nTicket {ticket_id} has been inactive for over 24 hours.\nClose it?",
                    reply_markup=InlineKeyboardMarkup(keyboard),
                    parse_mode='HTML'
                )
                c.execute("UPDATE tickets SET last_prompt_at = ?, snooze_until = NULL WHERE id = ?", (now, ticket_id))
                conn.commit()

    conn.close()


async def handle_inactivity_response(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data

    parts = data.split("_")
    action = parts[1]
    ticket_id = parts[2]

    if action == "yes":
        db_close_ticket(ticket_id)
        await query.message.edit_text(f"✅ Ticket {ticket_id} closed by admin.")
        ticket = db_get_ticket(ticket_id)
        if ticket:
            try:
                await context.bot.send_message(chat_id=ticket['user_id'], text=f"🔒 Ticket {ticket_id} has been closed.")
            except:
                pass
    elif action == "no":
        snooze_time = time.time() + (4 * 60 * 60)
        conn = sqlite3.connect(DB_FILE)
        c = conn.cursor()
        c.execute("UPDATE tickets SET snooze_until = ? WHERE id = ?", (snooze_time, ticket_id))
        conn.commit()
        conn.close()
        await query.message.edit_text(f"✅ Ticket {ticket_id} kept open. Will ask again in 4 hours.")


async def cleanup_database(context: ContextTypes.DEFAULT_TYPE):
    """Deletes closed tickets older than RETENTION_DAYS and reclaims disk space."""
    cutoff = time.time() - (RETENTION_DAYS * 24 * 60 * 60)
    conn = sqlite3.connect(DB_FILE)
    c = conn.cursor()

    c.execute("DELETE FROM tickets WHERE closed = 1 AND last_activity < ?", (cutoff,))
    deleted = c.rowcount
    conn.commit()
    if deleted > 0:
        try:
            conn.execute("VACUUM")
        except Exception as e:
            print(f"VACUUM warning: {e}")
        print(f"Database cleanup: Removed {deleted} old tickets and reclaimed space.")
    conn.close()


# ===== SET BOT COMMANDS =====
async def set_commands(app):
    global SUPPORT_GROUP_ID
    await app.bot.delete_my_commands()

    user_commands = [
        BotCommand("start", "Show the main menu"),
        BotCommand("menu", "Open the Shop"),
        BotCommand("mytickets", "View your active tickets"),
        BotCommand("close", "Close current ticket"),
        BotCommand("review", "Leave a review"),
        BotCommand("refer", "Get your referral code"),
        BotCommand("myreferrals", "Check referral points & code"),
        BotCommand("redeempoints", "Redeem points on an active order"),
        BotCommand("help", "Show available commands")
    ]
    admin_commands = [
        BotCommand("checkstock", "Run a manual stock check"),
        BotCommand("stockchanges", "View stock monitor diagnostics"),
        BotCommand("reply", "Reply to a ticket"),
        BotCommand("settings", "Edit support menu settings"),
        BotCommand("appsettings", "Manage the Web App"),
        BotCommand("status", "Open or close a service"),
        BotCommand("ticketstatus", "Update ticket status"),
        BotCommand("ticketinfo", "View ticket details"),
        BotCommand("done", "Stop replying to a ticket"),
        BotCommand("cancel", "Cancel an admin action"),
        BotCommand("block", "Block a user"),
        BotCommand("unblock", "Unblock a user"),
        BotCommand("ping", "Ping a ticket user"),
        BotCommand("listreferrals", "List referral codes"),
    ]
    all_commands = user_commands + admin_commands
    await app.bot.set_my_commands(
        user_commands,
        scope=BotCommandScopeAllPrivateChats(),
    )

    for admin_id in ADMIN_IDS:
        try:
            await app.bot.set_my_commands(
                all_commands,
                scope=BotCommandScopeChat(chat_id=admin_id),
            )
        except Exception as error:
            print(f"⚠️ Could not register private admin commands for {admin_id}: {error}")

    try:
        await app.bot.set_my_commands(
            all_commands,
            scope=BotCommandScopeChatAdministrators(chat_id=SUPPORT_GROUP_ID),
        )
    except ChatMigrated as e:
        print(f"⚠️ Group upgraded to Supergroup. Updating SUPPORT_GROUP_ID to {e.new_chat_id}")
        SUPPORT_GROUP_ID = e.new_chat_id
        await app.bot.set_my_commands(
            all_commands,
            scope=BotCommandScopeChatAdministrators(chat_id=SUPPORT_GROUP_ID),
        )


async def startup_post_init(app):
    global STARTUP_FULL_JOB_SCHEDULED
    if not STARTUP_FULL_JOB_SCHEDULED:
        delay = _catalog_refresh_delay()
        app.job_queue.run_once(
            auto_refresh_job,
            when=delay,
            name="startup_product_refresh",
            job_kwargs={"misfire_grace_time": 60},
        )
        STARTUP_FULL_JOB_SCHEDULED = True
        if delay > 0:
            next_run_at = time.time() + delay
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=startup] process started at "
                f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(BOT_STARTED_AT))}; "
                f"catalog refresh deferred until "
                f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(next_run_at))}"
            )
        else:
            print(
                f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
                f"source=startup] process started at "
                f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(BOT_STARTED_AT))}; "
                "scheduled initial full scrape"
            )
    try:
        await set_commands(app)
    except Exception as error:
        print(f"⚠️ Could not register Telegram commands during startup: {error}")


def _load_initial_cache():
    cache_paths = (PRODUCT_CACHE_FILE, os.path.join(APP_DIR, "scraped_products.json"))
    for full_path in dict.fromkeys(cache_paths):
        try:
            if not os.path.exists(full_path):
                continue
            with open(full_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if data and isinstance(data.get('data'), list) and len(data['data']) > 0:
                print(f"📦 Loaded {len(data['data'])} groups from scraped_products.json")
                return {"data": data, "timestamp": time.time(), "last_attempt": 0}
        except Exception as e:
            print(f"⚠️ Could not load scraped_products.json: {e}")

    return {"data": None, "timestamp": 0, "last_attempt": 0}


PRODUCT_CACHE = _load_initial_cache()
CACHE_DURATION = 1800
FAILURE_COOLDOWN = 3600
SCRAPE_LOCK = threading.Lock()
SCRAPE_IN_PROGRESS = False
SHOP_UPDATE_STATE = None
SHOP_NOTIFICATION_TIMES = {}
SCRAPE_COORDINATOR_CONDITION = asyncio.Condition()
SCRAPE_COORDINATOR_ACTIVE = None
FULL_SCRAPES_WAITING = 0


@asynccontextmanager
async def _scrape_slot(kind):
    global SCRAPE_COORDINATOR_ACTIVE, FULL_SCRAPES_WAITING
    async with SCRAPE_COORDINATOR_CONDITION:
        is_full_scrape = kind == "full"
        if is_full_scrape:
            FULL_SCRAPES_WAITING += 1
        try:
            await SCRAPE_COORDINATOR_CONDITION.wait_for(
                lambda: SCRAPE_COORDINATOR_ACTIVE is None
                and (is_full_scrape or FULL_SCRAPES_WAITING == 0)
            )
        finally:
            if is_full_scrape:
                FULL_SCRAPES_WAITING -= 1
                SCRAPE_COORDINATOR_CONDITION.notify_all()
        SCRAPE_COORDINATOR_ACTIVE = kind

    try:
        yield
    finally:
        async with SCRAPE_COORDINATOR_CONDITION:
            SCRAPE_COORDINATOR_ACTIVE = None
            SCRAPE_COORDINATOR_CONDITION.notify_all()


async def _wait_for_active_scrape():
    while True:
        with SCRAPE_LOCK:
            active = SCRAPE_IN_PROGRESS or STOCK_CHECK_IN_PROGRESS
        if not active:
            return
        await asyncio.sleep(1)


async def _claim_full_scrape():
    while True:
        with SCRAPE_LOCK:
            if not SCRAPE_IN_PROGRESS and not STOCK_CHECK_IN_PROGRESS:
                globals()["SCRAPE_IN_PROGRESS"] = True
                return
        await asyncio.sleep(1)


async def _claim_stock_check():
    while True:
        with SCRAPE_LOCK:
            if not SCRAPE_IN_PROGRESS and not STOCK_CHECK_IN_PROGRESS:
                globals()["STOCK_CHECK_IN_PROGRESS"] = True
                return
        await asyncio.sleep(1)


def _without_prices(value):
    if isinstance(value, list):
        return [_without_prices(item) for item in value]
    if not isinstance(value, dict):
        return value

    def is_price_field(key):
        field_name = str(key).lower().replace("_", "")
        return (
            "price" in field_name
            or "cost" in field_name
            or field_name in {"amount", "amounts"}
        )

    return {
        key: _without_prices(item)
        for key, item in value.items()
        if not is_price_field(key)
    }


def _request_can_see_prices(path):
    parsed = urllib.parse.urlparse(path)
    params = urllib.parse.parse_qs(parsed.query)
    return (
        params.get("prices", [""])[0] == "1"
        and params.get("token", [""])[0] == ADMIN_TOKEN
    )


def _product_snapshot(scrape_result):
    snapshot = {}
    group_identity_keys = {}
    duplicate_group_counts = {}
    variant_identity_keys = {}
    duplicate_variant_counts_by_group = {}
    for group in scrape_result.get("data", []):
        if not isinstance(group, dict):
            continue
        group_base_id = _snapshot_record_id(group)
        group_name = str(group.get("name", group_base_id))
        group_identity = (group_base_id, group_name)
        group_id = group_identity_keys.get(group_identity)
        if group_id is None:
            if group_base_id not in snapshot:
                group_id = group_base_id
            else:
                duplicate_group_counts[group_base_id] = duplicate_group_counts.get(group_base_id, 1) + 1
                group_id = f"{group_base_id}::duplicate:{duplicate_group_counts[group_base_id]}"
            group_identity_keys[group_identity] = group_id

        variants = snapshot.get(group_id, {}).get("variants", {})
        variant_identity_map = variant_identity_keys.setdefault(group_id, {})
        duplicate_variant_counts = duplicate_variant_counts_by_group.setdefault(group_id, {})
        for product in group.get("products", []):
            if not isinstance(product, dict):
                continue
            product_base_id = _snapshot_record_id(product)
            product_name = str(product.get("name", product_base_id))
            variant_identity = (product_base_id, product_name)
            product_id = variant_identity_map.get(variant_identity)
            if product_id is None:
                if product_base_id not in variants:
                    product_id = product_base_id
                else:
                    duplicate_variant_counts[product_base_id] = duplicate_variant_counts.get(product_base_id, 1) + 1
                    product_id = f"{product_base_id}::duplicate:{duplicate_variant_counts[product_base_id]}"
                variant_identity_map[variant_identity] = product_id
            variants[product_id] = {
                "name": product_name,
                "qty": product.get("qty"),
            }
        snapshot[group_id] = {
            "name": group_name,
            "category": str(group.get("cat") or group.get("category") or "Uncategorized"),
            "variants": variants,
        }
    return snapshot


def _resolve_image_url(raw_path, base_url="https://chadsflooring.bz"):
    if not raw_path:
        return None
    if raw_path.startswith("//"):
        raw_path = "https:" + raw_path

    if raw_path.startswith(("http://", "https://")):
        parsed = urllib.parse.urlparse(raw_path)
        if parsed.hostname == "img.chadsflooring.bz":
            return raw_path
        if parsed.hostname not in {"chadsflooring.bz", "www.chadsflooring.bz"}:
            return raw_path
        raw_path = parsed.path

    path = raw_path.lstrip("/")
    if path.startswith("uploads/products/"):
        path = path[len("uploads/"):]
    elif not path.startswith("products/"):
        path = "products/" + path
    return f"https://img.chadsflooring.bz/{path}"


def _build_image_request_headers(img_url, cookies=None, user_agent=None):
    headers = {
        "User-Agent": user_agent or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Referer": "https://chadsflooring.bz/",
        "Accept": "image/webp,image/apng,image/*,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }

    cookie_pairs = []
    seen_names = set()
    for cookie in cookies or []:
        if not isinstance(cookie, dict):
            continue
        name = str(cookie.get("name") or "").strip()
        value = str(cookie.get("value") or "").strip()
        if not name or name in seen_names:
            continue
        seen_names.add(name)
        cookie_pairs.append(f"{name}={value}")

    if CHADS_COOKIE and not cookie_pairs:
        for part in CHADS_COOKIE.split(";"):
            pair = part.strip()
            if "=" in pair:
                name, value = pair.split("=", 1)
                cookie_pairs.append(f"{name.strip()}={value.strip()}")

    if cookie_pairs:
        headers["Cookie"] = "; ".join(cookie_pairs)

    return headers


def _is_trusted_product_image_url(img_url):
    parsed = urllib.parse.urlparse(img_url)
    return parsed.scheme == "https" and parsed.hostname == "img.chadsflooring.bz"


def _fetch_product_image(img_url, cookies=None, user_agent=None):
    current_url = img_url
    headers = _build_image_request_headers(img_url, cookies, user_agent)

    for _ in range(4):
        if not _is_trusted_product_image_url(current_url):
            return None, current_url

        response = requests.get(current_url, headers=headers, timeout=15, allow_redirects=False)
        if 300 <= response.status_code < 400:
            location = response.headers.get("Location")
            if not location:
                raise ValueError("Image source returned a redirect without a location")
            location = urllib.parse.urljoin(current_url, location)
            if not location.startswith("https://"):
                raise ValueError("Refusing an insecure image redirect")
            if not _is_trusted_product_image_url(location):
                return None, location
            current_url = location
            continue

        response.raise_for_status()
        content_type = response.headers.get("Content-Type", "image/webp")
        if not content_type.lower().startswith("image/"):
            raise ValueError(f"Image source returned non-image content: {content_type}")
        return (response.content, content_type), None

    raise ValueError("Image source redirected too many times")


def _load_shop_update_state():
    try:
        state_path = next(
            (
                path
                for path in (STOCK_STATE_FILE, LEGACY_STOCK_STATE_FILE)
                if os.path.exists(path)
            ),
            STOCK_STATE_FILE,
        )
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
        if not isinstance(state, dict):
            return None, {}
        if "snapshot" in state:
            return state.get("snapshot") or {}, state.get("notification_times") or {}
        return state, {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None, {}


def _save_shop_update_state(snapshot, notification_times):
    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        with open(STOCK_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"snapshot": snapshot, "notification_times": notification_times}, f)
    except OSError as e:
        print(f"⚠️ Could not save stock monitor state: {e}")


def _quantity_number(value):
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace("+", "").replace(",", "").strip())
    except (TypeError, ValueError):
        return None


def _normalize_product_snapshot(snapshot):
    normalized = {}
    for group_id, group in (snapshot or {}).items():
        if not isinstance(group, dict):
            continue
        variants = {}
        for variant_id, variant in (group.get("variants") or {}).items():
            if isinstance(variant, dict):
                variant_name = re.sub(r"\s+", " ", str(variant.get("name", variant_id))).strip()
                quantity = variant.get("qty")
            else:
                variant_name = re.sub(r"\s+", " ", str(variant)).strip()
                quantity = None
            normalized_name = re.sub(r"\s+", " ", variant_name).casefold()
            canonical_variant_id = (
                f"name:{normalized_name}" if normalized_name else f"id:{variant_id}"
            )
            variants[canonical_variant_id] = {
                "name": variant_name,
                "qty": quantity,
            }
        normalized[str(group_id)] = {
            "name": str(group.get("name", group_id)),
            "category": str(group.get("category") or "Uncategorized"),
            "variants": variants,
        }
    return normalized


def _format_stock_notification(item, variant):
    product_name = html_escape(item["name"])
    variant_name = str(variant.get("name") or "").strip()
    category = html_escape(item.get("category") or "Uncategorized")
    if not variant_name or variant_name.casefold() == str(item["name"]).strip().casefold():
        return f"🆕 🔥 <b>New product added:</b> {product_name} ({category})"
    return (
        f"🆕 🔥 <b>New product added:</b> {product_name} - "
        f"{html_escape(variant_name)} ({category})"
    )


async def notify_shop_updates(
    bot,
    scrape_result,
    send_notifications=True,
    update_baseline=True,
    log_context="[stock-notifications]",
):
    global SHOP_UPDATE_STATE, SHOP_NOTIFICATION_TIMES

    current = _normalize_product_snapshot(_product_snapshot(scrape_result))
    if SHOP_UPDATE_STATE is None:
        SHOP_UPDATE_STATE, SHOP_NOTIFICATION_TIMES = _load_shop_update_state()
        if SHOP_UPDATE_STATE is None:
            SHOP_UPDATE_STATE = current
            _save_shop_update_state(current, SHOP_NOTIFICATION_TIMES)
            group_count = len(current)
            variant_count = sum(len(item["variants"]) for item in current.values())
            print(
                f"{log_context} initialized notification baseline: "
                f"{group_count} groups, {variant_count} variants; no alerts this cycle"
            )
            return None

    if not send_notifications and not update_baseline:
        return None

    previous = _normalize_product_snapshot(SHOP_UPDATE_STATE)
    notifications = []
    quantity_changes = []
    detected_changes = 0
    now = time.time()

    for group_id, item in current.items():
        old_item = previous.get(group_id)
        if old_item is None:
            detected_changes += 1
            if len(item["variants"]) > 1:
                for variant_id, variant in item["variants"].items():
                    key = f"variant:{group_id}:{variant_id}"
                    if now - SHOP_NOTIFICATION_TIMES.get(key, 0) >= STOCK_NOTIFICATION_COOLDOWN:
                        notifications.append(_format_stock_notification(item, variant))
                        SHOP_NOTIFICATION_TIMES[key] = now
            else:
                key = f"group:{group_id}"
                if now - SHOP_NOTIFICATION_TIMES.get(key, 0) >= STOCK_NOTIFICATION_COOLDOWN:
                    variant = next(iter(item["variants"].values()), {"name": ""})
                    notifications.append(_format_stock_notification(item, variant))
                    SHOP_NOTIFICATION_TIMES[key] = now
            continue

        for variant_id, variant in item["variants"].items():
            old_variant = old_item["variants"].get(variant_id)
            key = (
                f"variant:{group_id}:{variant_id}"
                if len(item["variants"]) > 1
                else f"group:{group_id}"
            )
            if old_variant is None:
                detected_changes += 1
                if now - SHOP_NOTIFICATION_TIMES.get(key, 0) >= STOCK_NOTIFICATION_COOLDOWN:
                    notifications.append(_format_stock_notification(item, variant))
                    SHOP_NOTIFICATION_TIMES[key] = now
                continue

            old_quantity = _quantity_number(old_variant.get("qty"))
            current_quantity = _quantity_number(variant.get("qty"))
            if (
                old_quantity is not None
                and current_quantity is not None
                and current_quantity != old_quantity
            ):
                detected_changes += 1
                quantity_changes.append({
                    "group": item["name"],
                    "variant": variant.get("name") or item["name"],
                    "old_qty": old_variant.get("qty"),
                    "new_qty": variant.get("qty"),
                })
                if (
                    current_quantity > old_quantity
                    and now - SHOP_NOTIFICATION_TIMES.get(key, 0) >= STOCK_NOTIFICATION_COOLDOWN
                ):
                    notifications.append(_format_stock_notification(item, variant))
                    SHOP_NOTIFICATION_TIMES[key] = now

    SHOP_UPDATE_STATE = current
    _save_shop_update_state(current, SHOP_NOTIFICATION_TIMES)
    if log_context != "[stock-notifications]":
        print(
            f"{log_context} comparison complete: {len(current)} groups, "
            f"{detected_changes} changes detected, {len(notifications)} notifications eligible"
        )
    if not send_notifications or not notifications:
        return {
            "compared": True,
            "detected_changes": detected_changes,
            "notifications": len(notifications),
            "quantity_changes": quantity_changes,
        }

    for index, notification in enumerate(notifications):
        try:
            await bot.send_message(
                chat_id=PRICE_ADMIN_ID,
                text=notification,
                parse_mode="HTML",
            )
        except Exception as e:
            print(f"⚠️ Could not DM new-product notification: {e}")
        if index < len(notifications) - 1:
            await asyncio.sleep(2)
    return {
        "compared": True,
        "detected_changes": detected_changes,
        "notifications": len(notifications),
        "quantity_changes": quantity_changes,
    }


async def notify_login_success(bot, run_id=None):
    global LOGIN_NOTIFICATION_SENT
    if run_id is not None and run_id in LOGIN_NOTIFIED_RUNS:
        return LOGIN_NOTIFICATION_RESULTS.get(run_id, False)

    if run_id is not None:
        LOGIN_NOTIFIED_RUNS.add(run_id)
        LOGIN_NOTIFICATION_RESULTS[run_id] = False

    try:
        await bot.send_message(
            chat_id=PRICE_ADMIN_ID,
            text="✅ Successful login completed.",
            parse_mode="HTML",
        )
    except Exception as error:
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=login run={run_id or 'unknown'}] login succeeded but its "
            f"single admin DM attempt failed; not retrying to avoid duplicate messages: {error}"
        )
        return False

    LOGIN_NOTIFICATION_SENT = True
    sent_at = time.time()
    if run_id is not None:
        LOGIN_NOTIFICATION_RESULTS[run_id] = True
        LOGIN_NOTIFICATION_TIMES[run_id] = sent_at
        print(
            f"[scrape instance={BOT_INSTANCE_ID} pid={os.getpid()} "
            f"source=login run={run_id}] successful-login DM sent at "
            f"{time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime(sent_at))}"
        )
    return True


class BoundedThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *args, max_workers=24, **kwargs):
        self._request_semaphore = threading.BoundedSemaphore(max_workers)
        super().__init__(*args, **kwargs)

    def process_request(self, request, client_address):
        if not self._request_semaphore.acquire(blocking=False):
            try:
                request.sendall(
                    b"HTTP/1.1 503 Service Unavailable\r\n"
                    b"Content-Type: text/plain\r\n"
                    b"Content-Length: 11\r\n\r\nServer busy"
                )
            except Exception:
                pass
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except RuntimeError as error:
            self._request_semaphore.release()
            print(f"❌ Web server could not start a request thread: {error}")
            self.shutdown_request(request)

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._request_semaphore.release()


class BotRequestHandler(SimpleHTTPRequestHandler):
    def do_GET(self):
        global PRODUCT_CACHE

        if self.path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
            return

        if self.path.startswith('/healthz'):
            cached = PRODUCT_CACHE.get("data") or {}
            self.send_json({"ok": True, "groups": len(cached.get("data", []))})
            return

        if self.path.startswith('/api/settings'):
            settings = global_config.get("webapp_settings", {"h": [], "r": {}})
            self.send_json(settings)
            return

        if self.path.startswith('/api/img'):
            try:
                import hashlib as img_hashlib
                parsed = urllib.parse.urlparse(self.path)
                params = urllib.parse.parse_qs(parsed.query)
                raw_path = params.get('u', [''])[0]
                if not raw_path:
                    self.send_response(400)
                    self.send_header('Content-Type', 'text/plain')
                    self.end_headers()
                    self.wfile.write(b"Missing ?u= parameter")
                    return

                cache_dirs = (
                    os.path.join(DATA_DIR, "cached_images"),
                    os.path.join(APP_DIR, "cached_images"),
                )
                os.makedirs(cache_dirs[0], exist_ok=True)

                ct_map = {'webp': 'image/webp', 'png': 'image/png', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'gif': 'image/gif'}

                if raw_path.startswith('__cached__:'):
                    cache_name = raw_path[len('__cached__:'):]
                    import re as re_mod
                    if not re_mod.match(r'^[a-f0-9]+\.\w+$', cache_name):
                        self.send_response(400)
                        self.send_header('Content-Type', 'text/plain')
                        self.end_headers()
                        self.wfile.write(b"Invalid cache key")
                        return
                    cache_path = next(
                        (
                            os.path.join(cache_dir, cache_name)
                            for cache_dir in cache_dirs
                            if os.path.exists(os.path.join(cache_dir, cache_name))
                        ),
                        None,
                    )
                    if cache_path:
                        with open(cache_path, 'rb') as cf:
                            img_data = cf.read()
                        ext = cache_name.rsplit('.', 1)[-1].lower() if '.' in cache_name else ''
                        content_type = ct_map.get(ext, 'image/webp')
                        self.send_response(200)
                        self.send_header('Content-Type', content_type)
                        self.send_header('Access-Control-Allow-Origin', '*')
                        self.send_header('Cache-Control', 'public, max-age=86400')
                        self.send_header('Content-Length', str(len(img_data)))
                        self.end_headers()
                        self.wfile.write(img_data)
                        return
                    else:
                        self.send_response(404)
                        self.send_header('Content-Type', 'text/plain')
                        self.end_headers()
                        self.wfile.write(b"Cached image not found")
                        return

                cookies, user_agent = get_stored_cookies()
                img_url = _resolve_image_url(raw_path, "https://chadsflooring.bz")
                if not img_url:
                    self.send_response(400)
                    self.send_header('Content-Type', 'text/plain')
                    self.end_headers()
                    self.wfile.write(b"Missing image URL")
                    return

                if not img_url.startswith("https://"):
                    self.send_response(400)
                    self.send_header('Content-Type', 'text/plain')
                    self.end_headers()
                    self.wfile.write(b"HTTPS image URL required")
                    return

                if not _is_trusted_product_image_url(img_url):
                    self.send_response(302)
                    self.send_header('Location', img_url)
                    self.send_header('Cache-Control', 'public, max-age=86400')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    return

                image_result, redirect_url = _fetch_product_image(
                    img_url,
                    cookies=cookies,
                    user_agent=user_agent,
                )
                if redirect_url:
                    self.send_response(302)
                    self.send_header('Location', redirect_url)
                    self.send_header('Cache-Control', 'public, max-age=86400')
                    self.send_header('Access-Control-Allow-Origin', '*')
                    self.end_headers()
                    return

                img_data, content_type = image_result

                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Access-Control-Allow-Origin', '*')
                self.send_header('Cache-Control', 'public, max-age=86400')
                self.send_header('Content-Length', str(len(img_data)))
                self.end_headers()
                self.wfile.write(img_data)
            except Exception as e:
                print(f"❌ Image proxy error for {self.path}: {e}")
                self.send_response(404)
                self.send_header('Content-Type', 'text/plain')
                self.send_header('Access-Control-Allow-Origin', '*')
                self.end_headers()
                self.wfile.write(f"Image proxy error: {e}".encode())
            return

        if self.path.startswith('/api/products'):
            if PRODUCT_CACHE["data"]:
                items = PRODUCT_CACHE["data"].get("data", [])
                print(f"✅ Serving {len(items)} products from cache")
                response_data = PRODUCT_CACHE["data"] if _request_can_see_prices(self.path) else _without_prices(PRODUCT_CACHE["data"])
                self.send_json(response_data)
            else:
                print("⏳ Product cache is not ready; serving retryable response without starting another scraper.")
                self.send_json(
                    {"data": [], "error": True, "message": "Initial catalog refresh is in progress"},
                    status=503,
                )
            return

        return super().do_GET()

    def do_OPTIONS(self):
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type, Authorization')
        self.end_headers()

    def do_POST(self):
        if self.path.startswith('/api/save_settings'):
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                body = self.rfile.read(content_length)
                data = json.loads(body.decode('utf-8'))

                token = data.get('token', '')
                if token != ADMIN_TOKEN:
                    self.send_json({"error": True, "message": "Unauthorized"}, status=403)
                    return

                new_settings = data.get('settings', {})
                if not isinstance(new_settings, dict):
                    self.send_json({"error": True, "message": "Invalid settings"}, status=400)
                    return

                if 'h' not in new_settings:
                    new_settings['h'] = []
                if 'r' not in new_settings:
                    new_settings['r'] = {}

                global_config["webapp_settings"] = new_settings
                save_config()
                print(f"✅ Admin settings saved: {len(new_settings.get('h', []))} hidden items")
                self.send_json({"success": True, "message": "Settings saved"})
            except Exception as e:
                print(f"❌ Error saving settings: {e}")
                self.send_json({"error": True, "message": str(e)}, status=500)
            return

        self.send_json({"error": True, "message": "Not found"}, status=404)

    def send_json(self, data, status=200):
        try:
            response = json.dumps(data).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-type', 'application/json')
            self.send_header('Access-Control-Allow-Origin', '*')
            self.send_header('Cache-Control', 'no-cache')
            self.end_headers()
            self.wfile.write(response)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, format, *args):
        pass  # Suppress default HTTP server logs


def run_simple_server():
    port = int(os.getenv("PORT", 8080))
    print(f"🌍 Starting Web Server on port {port}…")
    server_address = ('0.0.0.0', port)
    httpd = BoundedThreadingHTTPServer(server_address, BotRequestHandler)
    httpd.serve_forever()


def main():
    global BOT_STARTED_AT
    BOT_STARTED_AT = time.time()
    print(f"🚀 Bot is starting… (PTB Version: {ptb_version})")
    if not TOKEN:
        print("❌ Error: BOT_TOKEN is missing! Set it in your environment variables.")
        return
    if not SUPPORT_GROUP_ID:
        print("⚠️ Warning: SUPPORT_GROUP_ID is missing or 0. Messages to the admin group will fail.")
    print(f"ℹ️ Current Support Group ID: {SUPPORT_GROUP_ID}")

    if not WEBAPP_URL:
        print("⚠️ Warning: WEBAPP_URL is missing. The /menu command and Shop button will not work.")
    else:
        print(f"ℹ️ Web App URL: {WEBAPP_URL}")

    if not ADMIN_IDS:
        print("⚠️ Warning: ADMIN_IDS is empty. No admins will be able to reply.")
    print(f"📂 Database File Path: {os.path.abspath(DB_FILE)}")

    os.makedirs(DATA_DIR, exist_ok=True)
    if "RAILWAY_ENVIRONMENT" in os.environ and not os.path.isabs(DB_FILE):
        print("⚠️ WARNING: Running on Railway with a relative DB_FILE path. Ensure you have a Volume mounted and DB_FILE points to it, or data will be lost on restart!")

    conn = init_db()
    migrate_json_to_db(conn)
    conn.close()
    load_config()

    if os.getenv("PORT"):
        threading.Thread(target=run_simple_server, daemon=True).start()

    app = ApplicationBuilder().token(TOKEN).post_init(startup_post_init).build()

    # Handlers
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu_command))
    app.add_handler(CommandHandler("checkstock", check_stock_command))
    app.add_handler(CommandHandler("stockchanges", stock_changes_command))
    app.add_handler(CommandHandler("reply", handle_reply_command))
    app.add_handler(CommandHandler("settings", settings_command))
    app.add_handler(CommandHandler("appsettings", appsettings_command))
    app.add_handler(CommandHandler("status", status_command))
    app.add_handler(CommandHandler("ticketstatus", ticket_status_command))
    app.add_handler(CommandHandler("ticketinfo", ticketinfo_command))
    app.add_handler(CommandHandler("done", stop_reply_command))
    app.add_handler(CommandHandler("close", close_ticket_command))
    app.add_handler(CommandHandler("cancel", cancel_command))
    app.add_handler(CommandHandler("review", review_command))
    app.add_handler(CommandHandler("mytickets", mytickets_command))
    app.add_handler(CommandHandler("block", block_command))
    app.add_handler(CommandHandler("unblock", unblock_command))
    app.add_handler(CommandHandler("ping", ping_command))
    app.add_handler(CommandHandler("refer", refer_command))
    app.add_handler(CommandHandler("myreferrals", myreferrals_command))
    app.add_handler(CommandHandler("listreferrals", listreferrals_command))
    app.add_handler(CommandHandler("redeempoints", redeempoints_command))
    app.add_handler(CommandHandler("help", help_command))

    app.add_handler(CallbackQueryHandler(handle_reply_selection, pattern=r"^reply_[\w-]+$"))
    app.add_handler(CallbackQueryHandler(handle_ping_selection, pattern=r"^ping_[\w-]+$"))
    app.add_handler(CallbackQueryHandler(handle_settings_callback, pattern=r"^(settings_|set_text_|toggle_svc_|toggle_btn_|svc_|add_type_)"))
    app.add_handler(CallbackQueryHandler(handle_review_callback, pattern=r"^rev_star_"))
    app.add_handler(CallbackQueryHandler(handle_myticket_selection, pattern=r"^sel_ticket_"))
    app.add_handler(CallbackQueryHandler(handle_shipping_callback, pattern=r"^ship_"))
    app.add_handler(CallbackQueryHandler(handle_referral_callback, pattern=r"^refer_"))
    app.add_handler(CallbackQueryHandler(handle_inactivity_response, pattern=r"^inact_"))
    app.add_handler(CallbackQueryHandler(handle_points_discount_callback, pattern=r"^ptsdiscount_"))

    # Menu handler (catch-all for dynamic IDs)
    app.add_handler(CallbackQueryHandler(handle_menu_callback))

    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, handle_chat_migration))
    app.add_handler(MessageHandler(filters.StatusUpdate.WEB_APP_DATA, handle_webapp_data))
    app.add_handler(MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND & filters.User(ADMIN_IDS), handle_admin_dm))
    app.add_handler(MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND & filters.ChatType.PRIVATE, handle_dm))

    # Job Queue
    app.job_queue.run_repeating(check_timeouts, interval=60, first=10)
    app.job_queue.run_repeating(cleanup_database, interval=86400, first=60)

    print("Bot is running...")
    app.run_polling(drop_pending_updates=True)


# ===== MAIN =====
if __name__ == "__main__":
    main()
