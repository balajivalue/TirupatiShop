import asyncio
import hashlib
import hmac
import inspect
import json
import logging
import os
import re
import secrets
import signal
import time
import urllib.parse
import csv
import io
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from html import escape, unescape

import httpx
import tornado.web
from telegram import (
    BotCommand,
    BotCommandScopeChat,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
    WebAppInfo,
)
from telegram.constants import ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

try:
    import asyncpg
except ImportError:
    asyncpg = None

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("tirupati")

# === SECRET SETTINGS (stored safely on Render Environment) ===
BOT_TOKEN = os.environ["BOT_TOKEN"]
RESELLER_API_KEY = os.environ["RESELLER_API_KEY"]
ADMIN_ID = int(os.environ["ADMIN_ID"])
WEBHOOK_SECRET = os.environ["WEBHOOK_SECRET"]
DEMO_MODE = os.environ.get("DEMO_MODE", "false").lower() == "true"
CHANNEL_ID = os.environ.get("CHANNEL_ID", "@TirupatiBulkDigital").strip()
BOT_USERNAME = os.environ.get("BOT_USERNAME", "TirupatiBulkBot").strip().lstrip("@")
IST = timezone(timedelta(hours=5, minutes=30))

# Admin Web App & Permanent Database
ADMIN_PASS = os.environ.get("ADMIN_PASS", "").strip()
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
LOCAL_STORE_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "catalog_data.json"
)
SESSION_COOKIE_NAME = "tbd_admin_sess"
SESSION_TTL_SECONDS = 30 * 24 * 3600

# Payment details: NO shop defaults. UPI_ID / BINANCE_PAY_ID must be set on Render.
BINANCE_API_KEY = os.environ.get("BINANCE_API_KEY", "").strip()
BINANCE_API_SECRET = os.environ.get("BINANCE_API_SECRET", "").strip()
BINANCE_API_BASE = os.environ.get("BINANCE_API_BASE", "https://api.binance.com").strip().rstrip("/")
UPI_ID = os.environ.get("UPI_ID", "").strip()
BINANCE_PAY_ID = os.environ.get("BINANCE_PAY_ID", "").strip()
BEP20_USDT_ADDRESS = os.environ.get("BEP20_USDT_ADDRESS", "").strip()
# Binance Payment Assistant (Agent Pay) receive-link API — receive only,
# payout endpoints are never called. Keys from Binance App API Management
# (payment permissions); AI Payment Limits must be set in the app first.
PAYMENT_API_KEY = os.environ.get("PAYMENT_API_KEY", "").strip()
PAYMENT_API_SECRET = os.environ.get("PAYMENT_API_SECRET", "").strip()
PAYMENT_BASE_URL = os.environ.get(
    "PAYMENT_BASE_URL", "https://bpay.binanceapi.com").strip().rstrip("/")
BSC_RPC_URL = os.environ.get("BSC_RPC_URL", "https://bsc-dataseed.binance.org").strip().rstrip("/")
BEP20_USDT_CONTRACT = "0x55d398326f99059fF775485246999027B3197955"
QR_IMAGE_FILES = ("upi_qr.jpg", "upi_qr.jpeg", "upi_qr.png")
LOGO_IMAGE_FILES = ("logo.png", "logo.jpg", "logo.jpeg")
SHOP_BANNER_FILES = ("shop_banner.png", "shop_banner.jpg", "shop_banner.jpeg")
WELCOME_BANNER_FILES = ("welcome_banner.png", "welcome_banner.jpg", "welcome_banner.jpeg")
PRODUCT_BANNER_FILES = ("product_banner.png", "product_banner.jpg", "product_banner.jpeg")
SHOP_LOGO_URL = os.environ.get("SHOP_LOGO_URL", "").strip()
SHOP_BANNER_URL = os.environ.get("SHOP_BANNER_URL", "").strip()
WELCOME_BANNER_URL = os.environ.get("WELCOME_BANNER_URL", "").strip()
PRODUCT_BANNER_URL = os.environ.get("PRODUCT_BANNER_URL", "").strip()
LOW_STOCK_THRESHOLD = 2

# Qamify API settings
QAMIFY_BASE_URL = "https://api.qamify.co"
QAMIFY_BALANCE_PATH = os.environ.get("QAMIFY_BALANCE_PATH", "/v1/balance").strip()
USD_INR_RATE = Decimal(os.environ.get("USD_INR_RATE", "100"))
LOW_BALANCE_USD = Decimal("5.00")

# === SUPPORT & POLICY ===
SUPPORT_TG_URL = os.environ.get("SUPPORT_TG_URL", "https://t.me/JayShriKrishna1").strip()
SUPPORT_WA_URL = os.environ.get("SUPPORT_WA_URL", "").strip()  # legacy env, ignored: Tirupati support is Telegram only

# === TELEGRAM BOT API 9.4+ BUTTON COLOR & ICON HELPER ===
_BTN_PARAMS = inspect.signature(InlineKeyboardButton.__init__).parameters
_SUPPORTS_STYLE = "style" in _BTN_PARAMS
_SUPPORTS_ICON = "icon_custom_emoji_id" in _BTN_PARAMS


def make_btn(
    text: str,
    callback_data: str | None = None,
    url: str | None = None,
    web_app: WebAppInfo | None = None,
    style: str | None = None,
    icon_id: str | None = None,
    wide: bool = False,
    copy_text: str | None = None,
) -> InlineKeyboardButton:
    raw_icon = str(icon_id).strip() if icon_id else ""
    display_text = text
    custom_emoji_id = ""
    if raw_icon:
        if raw_icon.isdigit():
            custom_emoji_id = raw_icon
        else:
            display_text = f"{raw_icon} {text}"

    if wide:
        # Pad single-button rows with invisible braille blanks so Telegram
        # stretches the button to maximum width (Qamify-style full screen).
        display_text = display_text + ("\u2800" * max(0, 52 - len(display_text)))
    kwargs: dict = {"text": display_text}
    if callback_data is not None:
        kwargs["callback_data"] = callback_data
    if url is not None:
        kwargs["url"] = url
    if web_app is not None:
        kwargs["web_app"] = web_app
    if copy_text is not None:
        if "copy_text" in _BTN_PARAMS:
            try:
                from telegram import CopyTextButton as _CopyTextButton
                kwargs["copy_text"] = _CopyTextButton(text=str(copy_text))
            except Exception:
                kwargs.setdefault("api_kwargs", {})["copy_text"] = {
                    "text": str(copy_text)}
        else:
            kwargs.setdefault("api_kwargs", {})["copy_text"] = {
                "text": str(copy_text)}
    api_kwargs: dict = dict(kwargs.pop("api_kwargs", {}) or {})
    if style:
        if _SUPPORTS_STYLE:
            kwargs["style"] = style
        else:
            api_kwargs["style"] = style
    if custom_emoji_id:
        if _SUPPORTS_ICON:
            kwargs["icon_custom_emoji_id"] = custom_emoji_id
        else:
            api_kwargs["icon_custom_emoji_id"] = custom_emoji_id
    if api_kwargs:
        kwargs["api_kwargs"] = api_kwargs
    return InlineKeyboardButton(**kwargs)


# === INTERNAL CATEGORY FIELD (admin/data compatibility only; buyer UI is a flat all-items list) ===
CATEGORIES: dict[str, dict[str, str]] = {
    "ott": {"label": "OTT Subscription"},
    "ai": {"label": "AI Tools"},
    "software": {"label": "Software"},
}
CAT_ORDER = ("ott", "ai", "software")

DEFAULT_DETAILS_PROMPT = (
    "Reply right here with your email ID or phone number needed for activation/delivery, "
    "or tap Skip if not needed."
)

# === INITIAL SEED GROUPS (used only once when DB is empty) ===
SEED_GROUPS: list[dict] = []


# === INITIAL SEED ITEMS (43 items — used only once when DB is empty) ===
def _si(
    source: str,
    item_id: str,
    name: str,
    short_label: str,
    price_inr: int,
    cat: str,
    delivery: str,
    description: str,
    group_key: str = "",
    details_prompt: str = "",
    sort_order: int = 50,
    in_stock: bool = True,
    warranty: str = "",
    image_url: str = "",
    validity: str = "",
    account_type: str = "",
    devices: str = "",
    delivery_instructions: str = "",
    enabled: bool = True,
) -> dict:
    return {
        "source": source,
        "item_id": str(item_id),
        "name": name,
        "short_label": short_label,
        "price_inr": int(price_inr),
        "cost_inr": 0,
        "usdt_price": "",
        "cat": cat,
        "group_key": group_key,
        "delivery": delivery,
        "in_stock": bool(in_stock),
        "enabled": bool(enabled),
        "warranty": warranty,
        "validity": validity,
        "account_type": account_type,
        "devices": devices,
        "description": description,
        "delivery_instructions": delivery_instructions,
        "details_prompt": details_prompt,
        "validity_days": 0,
        "needs_details": "none",
        "price_posted_at": 0.0,
        "icon_id": "",
        "image_url": image_url,
        "sort_order": int(sort_order),
        "updated_at": time.time(),
    }


SEED_ITEMS: list[dict] = [
    # Tirupati bulk catalogue. DISABLED + price 0 until admin sets
    # wholesale price and stock in the panel. Nothing can sell by mistake.
    _si("m", "prime_bulk", "Amazon Prime", "Amazon Prime", 0, "ott", "manual", "Amazon Prime wholesale plan. Set price and stock in panel before enabling.", sort_order=1, in_stock=False, enabled=False),
    _si("m", "sony_6m", "Sony 6M", "Sony 6M", 0, "ott", "manual", "Sony 6-month wholesale plan. Set price and stock in panel before enabling.", sort_order=2, in_stock=False, enabled=False, validity="6M"),
    _si("m", "hotstar_super_1y", "Hotstar Super 1Y", "Hotstar Super 1Y", 0, "ott", "manual", "Hotstar Super 1-year wholesale plan. Set price and stock in panel before enabling.", sort_order=3, in_stock=False, enabled=False, validity="1Y"),
    _si("m", "hotstar_premium_1y", "Hotstar Premium 1Y", "Hotstar Premium 1Y", 0, "ott", "manual", "Hotstar Premium 1-year wholesale plan. Set price and stock in panel before enabling.", sort_order=4, in_stock=False, enabled=False, validity="1Y"),
    _si("m", "zee5_4k_1y", "Zee5 4K 1Y", "Zee5 4K 1Y", 0, "ott", "manual", "Zee5 4K 1-year wholesale plan. Set price and stock in panel before enabling.", sort_order=5, in_stock=False, enabled=False, validity="1Y"),
]

# === SHOP INTERNALS & LIVE RAM STORE ===
TEST_PRODUCT_IDS = {71, 124, 125, 197}
ITEMS_PER_PAGE = 25
MAX_SEARCH_RESULTS = 20
FULL_WIDTH_PAD = "\n\u200d" + ("\u2800" * 64) + "\u200d"
CACHE_TTL_SECONDS = 300
BG_REFRESH_SECONDS = 180
REF_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"

_items_store: dict[tuple[str, str], dict] = {}
_groups_store: dict[str, dict] = {}
_orders_store: dict[str, dict] = {}
_credits_store: dict[int, int] = {}
_users_store: dict[int, dict] = {}
_ledger_store: list[dict] = []
_campaigns_store: dict[str, dict] = {}
_ledger_next_id: int = 1
_settings_store: dict[str, str] = {}
_stock_store: list[dict] = []
_stock_next_id: int = 1
_bot_username: str = BOT_USERNAME
_store_lock = asyncio.Lock()
_db_pool = None
_storage_mode = "local_file"  # "postgres" or "local_file"
_external_url = ""
_bot_app_ref: Application | None = None

_catalog_cache: list[dict] = []
_catalog_fetched_at: float = 0.0
_qamify_snapshot: dict[int, dict] = {}
_http_client: httpx.AsyncClient | None = None
_tg_http_client: httpx.AsyncClient | None = None
_refresh_lock = asyncio.Lock()
_user_locks: dict[int, asyncio.Lock] = {}
_bg_tasks: set[asyncio.Task] = set()
_qr_path_cache: str | None = None
_qr_path_checked: bool = False
_logo_path_cache: str | None = None
_logo_path_checked: bool = False
_shop_banner_path_cache: str | None = None
_shop_banner_path_checked: bool = False
_welcome_banner_path_cache: str | None = None
_welcome_banner_path_checked: bool = False
_product_banner_path_cache: str | None = None
_product_banner_path_checked: bool = False
_img_bytes_cache: dict[str, tuple[bytes, str, float]] = {}
IMG_CACHE_TTL_SECONDS = 6 * 3600
IMG_CACHE_MAX_ITEMS = 40
_login_attempts: dict[str, list[float]] = {}


# === ORDER NUMBERING / CLOSURE CONSTANTS ===
ORDER_REF_RE = re.compile(r"^TBD-(\d{8})-(\d{4,})$")
FINAL_ORDER_STATUSES = ("delivered", "refunded", "cancelled", "rejected")
CANCELLABLE_ORDER_STATUSES = (
    "awaiting_payment", "submitted", "approved", "prebooked", "api_error",
)
CANCEL_REASONS = {
    "changed_mind": "Buyer changed mind",
    "out_of_stock": "Out of stock",
    "supplier_failed": "Supplier could not fulfil",
    "duplicate_payment": "Duplicate payment",
    "wrong_item": "Wrong item ordered",
    "other": "Cancelled by Tirupati Bulk Digital",
}
_order_action_lock = asyncio.Lock()


def _order_defaults(od: dict) -> dict:
    od.setdefault("legacy_ref", "")
    od.setdefault("credit_reserved_inr", 0)
    od.setdefault("credit_state", "")
    od.setdefault("credit_issued_inr", 0)
    od.setdefault("cancel_reason", "")
    od.setdefault("payment_confirmed_at", 0.0)
    od.setdefault("payment_confirmed_via", "")
    od.setdefault("chat_active", False)
    od.setdefault("chat_stage", "")
    od.setdefault("cat", "")
    od.setdefault("cashback_inr", 0)
    od.setdefault("cashback_campaign_id", "")
    od.setdefault("cashback_state", "")
    # Update 3 fields (all optional; old code ignores them on rollback)
    od.setdefault("expires_at", 0.0)
    od.setdefault("validity_days", 0)
    od.setdefault("renewal_sent", "")
    od.setdefault("abandoned_reminded_at", 0.0)
    od.setdefault("review_state", "")
    od.setdefault("review_rating", 0)
    od.setdefault("review_text", "")
    od.setdefault("review_at", 0.0)
    od.setdefault("review_posted_at", 0.0)
    od.setdefault("details_needed", "none")
    od.setdefault("details_state", "none")
    od.setdefault("buyer_email", "")
    od.setdefault("buyer_mobile", "")
    try:
        od["quantity"] = max(1, int(od.get("quantity") or 1))
    except (TypeError, ValueError):
        od["quantity"] = 1
    try:
        od["unit_price_inr"] = max(0, int(od.get("unit_price_inr") or 0))
    except (TypeError, ValueError):
        od["unit_price_inr"] = 0
    return od


def order_quantity(od: dict | None) -> int:
    try:
        return max(1, int((od or {}).get("quantity") or 1))
    except (TypeError, ValueError):
        return 1



NEEDS_DETAILS_VALUES = ("none", "email", "mobile", "email_or_mobile")


def _item_defaults(d: dict) -> dict:
    d.setdefault("image_url", "")
    d.setdefault("cost_inr", 0)
    d.setdefault("validity", "")
    d.setdefault("account_type", "")
    d.setdefault("devices", "")
    d.setdefault("delivery_instructions", "")
    try:
        d["validity_days"] = max(0, int(d.get("validity_days") or 0))
    except (TypeError, ValueError):
        d["validity_days"] = 0
    nd = str(d.get("needs_details") or "none").strip().lower()
    d["needs_details"] = nd if nd in NEEDS_DETAILS_VALUES else "none"
    try:
        d["price_posted_at"] = float(d.get("price_posted_at") or 0)
    except (TypeError, ValueError):
        d["price_posted_at"] = 0.0
    if d.get("description") is not None:
        d["description"] = str(d.get("description") or "")[:4000]
    return d


def _ist_day_str(ts: float | None = None) -> str:
    dt = datetime.fromtimestamp(ts, tz=IST) if ts else datetime.now(IST)
    return dt.strftime("%Y%m%d")


def _format_order_ref(day: str, seq: int) -> str:
    return f"TBD-{day}-{int(seq)}"


def _order_seq_of(ref: str) -> tuple[str, int] | None:
    m = ORDER_REF_RE.match(str(ref or "").strip().upper())
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _renumber_orders_inplace(orders: list[dict]) -> list[tuple[str, str]]:
    """Assign TBD-YYYYMMDD-1001 numbers to legacy orders, per IST day.

    Idempotent: already-numbered orders are untouched and reserve their
    sequence. Returns [(old_ref, new_ref)] for rows that changed.
    """
    taken: dict[str, set[int]] = {}
    for od in orders:
        parsed = _order_seq_of(str(od.get("ref") or ""))
        if parsed:
            taken.setdefault(parsed[0], set()).add(parsed[1])
    legacy = [od for od in orders if not _order_seq_of(str(od.get("ref") or ""))]
    legacy.sort(key=lambda o: (float(o.get("created_at") or 0), str(o.get("ref") or "")))
    changed: list[tuple[str, str]] = []
    next_seq: dict[str, int] = {}
    for od in legacy:
        day = _ist_day_str(float(od.get("created_at") or 0) or None)
        seq = next_seq.get(day, 1001)
        used = taken.setdefault(day, set())
        while seq in used:
            seq += 1
        used.add(seq)
        next_seq[day] = seq + 1
        old_ref = str(od.get("ref") or "")
        new_ref = _format_order_ref(day, seq)
        if not od.get("legacy_ref"):
            od["legacy_ref"] = old_ref
        od["ref"] = new_ref
        changed.append((old_ref, new_ref))
    return changed


# === PERMANENT STORAGE (PostgreSQL with safe local JSON fallback) ===
def parse_pg_dsn(raw_url: str) -> tuple[str, str | bool | None]:
    dsn = raw_url.strip()
    if dsn.startswith("postgres://"):
        dsn = "postgresql://" + dsn[len("postgres://") :]
    parsed = urllib.parse.urlsplit(dsn)
    params = urllib.parse.parse_qs(parsed.query, keep_blank_values=False)
    sslmode = (params.pop("sslmode", [""])[0] or "").lower()
    params.pop("channel_binding", None)
    clean_query = urllib.parse.urlencode({k: v[-1] for k, v in params.items()})
    clean_dsn = urllib.parse.urlunsplit(
        (parsed.scheme, parsed.netloc, parsed.path, clean_query, parsed.fragment)
    )
    ssl_arg: str | bool | None = None
    if sslmode in ("require", "verify-ca", "verify-full"):
        ssl_arg = "require"
    elif sslmode == "disable":
        ssl_arg = False
    elif parsed.hostname and (
        "neon.tech" in parsed.hostname
        or ("." in parsed.hostname and "render.com" in parsed.hostname)
    ):
        ssl_arg = "require"
    return clean_dsn, ssl_arg


def _save_local_json() -> None:
    payload = {
        "groups": list(_groups_store.values()),
        "items": list(_items_store.values()),
        "orders": sorted(_orders_store.values(), key=lambda o: float(o.get("created_at") or 0))[-500:],
        "settings": dict(_settings_store),
        "stock": list(_stock_store),
        "credits": {str(k): int(v) for k, v in _credits_store.items()},
        "users": list(_users_store.values()),
        "wallet_ledger": list(_ledger_store),
        "campaigns": list(_campaigns_store.values()),
    }
    tmp = LOCAL_STORE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    os.replace(tmp, LOCAL_STORE_PATH)


def _load_local_json_or_seed() -> None:
    global _stock_next_id
    _groups_store.clear()
    _items_store.clear()
    _orders_store.clear()
    _stock_store.clear()
    _credits_store.clear()
    _users_store.clear()
    _ledger_store.clear()
    _campaigns_store.clear()
    _stock_next_id = 1
    if os.path.isfile(LOCAL_STORE_PATH):
        try:
            with open(LOCAL_STORE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            for g in data.get("groups") or []:
                gd = dict(g)
                gd.setdefault("icon_id", "")
                _groups_store[gd["group_key"]] = gd
            for it in data.get("items") or []:
                d = _item_defaults(dict(it))
                _items_store[(d["source"], str(d["item_id"]))] = d
            loaded_orders = []
            for od in data.get("orders") or []:
                odd = _order_defaults(dict(od))
                loaded_orders.append(odd)
            _renumber_orders_inplace(loaded_orders)
            for odd in loaded_orders:
                _orders_store[str(odd["ref"])] = odd
            _credits_store.clear()
            for ck, cv in (data.get("credits") or {}).items():
                try:
                    _credits_store[int(ck)] = max(0, int(cv))
                except (TypeError, ValueError):
                    continue
            for gk in ("spotify", "youtube"):
                if gk in _groups_store and _groups_store[gk].get("cat") == "ott":
                    _groups_store[gk]["cat"] = "ott"
            for u in data.get("users") or []:
                try:
                    ud = _user_defaults(dict(u))
                    _users_store[int(ud["user_id"])] = ud
                except Exception:
                    continue
            for e in data.get("wallet_ledger") or []:
                try:
                    _ledger_store.append(_ledger_defaults(dict(e)))
                except Exception:
                    continue
            _ledger_store.sort(key=lambda x: (float(x.get("created_at") or 0), int(x.get("id") or 0)))
            for c in data.get("campaigns") or []:
                try:
                    cd = _campaign_defaults(dict(c))
                    if cd["id"]:
                        _campaigns_store[cd["id"]] = cd
                except Exception:
                    continue
            _backfill_users_from_orders()
            _settings_store.clear()
            for sk, sv in (data.get("settings") or {}).items():
                _settings_store[str(sk)] = str(sv)
            max_sid = 0
            for st in data.get("stock") or []:
                sd = dict(st)
                sid = int(sd.get("id") or 0)
                if sid <= 0:
                    max_sid += 1
                    sid = max_sid
                else:
                    max_sid = max(max_sid, sid)
                sd["id"] = sid
                _stock_store.append(sd)
            _stock_next_id = max_sid + 1
            if _items_store:
                log.info(
                    "Loaded %s items, %s orders from local fallback file",
                    len(_items_store),
                    len(_orders_store),
                )
                return
        except Exception as err:
            log.warning("Could not read local catalog JSON: %s", err)
    for g in SEED_GROUPS:
        _groups_store[g["group_key"]] = dict(g)
    for it in SEED_ITEMS:
        _items_store[(it["source"], str(it["item_id"]))] = dict(it)
    try:
        _save_local_json()
    except OSError as err:
        log.warning("Could not save local catalog JSON: %s", err)
    log.info("Seeded %s items into local fallback (add DATABASE_URL for permanent storage)", len(_items_store))


async def init_storage() -> None:
    global _db_pool, _storage_mode
    if DATABASE_URL and asyncpg is not None:
        try:
            clean_dsn, ssl_arg = parse_pg_dsn(DATABASE_URL)
            kwargs: dict = {"min_size": 1, "max_size": 4, "command_timeout": 10}
            if ssl_arg is not None:
                kwargs["ssl"] = ssl_arg
            _db_pool = await asyncpg.create_pool(clean_dsn, **kwargs)
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS shop_groups (
                        group_key TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        cat TEXT NOT NULL,
                        icon_id TEXT NOT NULL DEFAULT '',
                        sort_order INTEGER NOT NULL DEFAULT 50
                    );
                    CREATE TABLE IF NOT EXISTS shop_items (
                        source TEXT NOT NULL,
                        item_id TEXT NOT NULL,
                        name TEXT NOT NULL,
                        short_label TEXT NOT NULL,
                        price_inr INTEGER NOT NULL,
                        usdt_price TEXT NOT NULL DEFAULT '',
                        cat TEXT NOT NULL,
                        group_key TEXT NOT NULL DEFAULT '',
                        delivery TEXT NOT NULL,
                        in_stock BOOLEAN NOT NULL DEFAULT TRUE,
                        enabled BOOLEAN NOT NULL DEFAULT TRUE,
                        warranty TEXT NOT NULL DEFAULT '',
                        description TEXT NOT NULL DEFAULT '',
                        details_prompt TEXT NOT NULL DEFAULT '',
                        icon_id TEXT NOT NULL DEFAULT '',
                        image_url TEXT NOT NULL DEFAULT '',
                        sort_order INTEGER NOT NULL DEFAULT 50,
                        updated_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        PRIMARY KEY (source, item_id)
                    );
                    CREATE TABLE IF NOT EXISTS shop_settings (
                        k TEXT PRIMARY KEY,
                        v TEXT NOT NULL DEFAULT ''
                    );
                    CREATE TABLE IF NOT EXISTS shop_stock (
                        id BIGSERIAL PRIMARY KEY,
                        source TEXT NOT NULL,
                        item_id TEXT NOT NULL,
                        secret_value TEXT NOT NULL,
                        status TEXT NOT NULL DEFAULT 'available',
                        order_ref TEXT NOT NULL DEFAULT '',
                        buyer_id BIGINT NOT NULL DEFAULT 0,
                        added_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        sold_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        UNIQUE (source, item_id, secret_value)
                    );
                    CREATE INDEX IF NOT EXISTS idx_shop_stock_lookup
                        ON shop_stock (source, item_id, status, id);
                    CREATE TABLE IF NOT EXISTS shop_orders (
                        ref TEXT PRIMARY KEY,
                        buyer_id BIGINT NOT NULL,
                        buyer_name TEXT NOT NULL DEFAULT '',
                        buyer_username TEXT NOT NULL DEFAULT '',
                        source TEXT NOT NULL,
                        item_id TEXT NOT NULL,
                        item_name TEXT NOT NULL,
                        delivery TEXT NOT NULL,
                        amount_inr INTEGER NOT NULL,
                        usdt_price TEXT NOT NULL DEFAULT '',
                        method TEXT NOT NULL DEFAULT 'UPI',
                        status TEXT NOT NULL DEFAULT 'submitted',
                        proof_note TEXT NOT NULL DEFAULT '',
                        buyer_details TEXT NOT NULL DEFAULT '',
                        cost_usd TEXT NOT NULL DEFAULT '',
                        warranty TEXT NOT NULL DEFAULT '',
                        demo_mode BOOLEAN NOT NULL DEFAULT FALSE,
                        chat_active BOOLEAN NOT NULL DEFAULT FALSE,
                        chat_stage TEXT NOT NULL DEFAULT '',
                        created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        updated_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        delivered_at DOUBLE PRECISION NOT NULL DEFAULT 0
                    );
                    """
                )
                await conn.execute(
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS image_url TEXT NOT NULL DEFAULT ''"
                )
                await conn.execute(
                    "ALTER TABLE shop_groups ADD COLUMN IF NOT EXISTS icon_id TEXT NOT NULL DEFAULT ''"
                )
                await conn.execute(
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS cost_inr INTEGER NOT NULL DEFAULT 0"
                )
                await conn.execute(
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS validity TEXT NOT NULL DEFAULT ''"
                )
                await conn.execute(
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS account_type TEXT NOT NULL DEFAULT ''"
                )
                await conn.execute(
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS devices TEXT NOT NULL DEFAULT ''"
                )
                await conn.execute(
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS delivery_instructions TEXT NOT NULL DEFAULT ''"
                )
                await conn.execute(
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS chat_active BOOLEAN NOT NULL DEFAULT FALSE"
                )
                await conn.execute(
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS chat_stage TEXT NOT NULL DEFAULT ''"
                )
                for _col_sql in (
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS legacy_ref TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS credit_reserved_inr INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS credit_state TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS credit_issued_inr INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS cancel_reason TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS payment_confirmed_at DOUBLE PRECISION NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS payment_confirmed_via TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS cat TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS cashback_inr INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS cashback_campaign_id TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS cashback_state TEXT NOT NULL DEFAULT ''",
                    # Update 3 (additive only; rollback file ignores these)
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS validity_days INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS needs_details TEXT NOT NULL DEFAULT 'none'",
                    "ALTER TABLE shop_items ADD COLUMN IF NOT EXISTS price_posted_at DOUBLE PRECISION NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS expires_at DOUBLE PRECISION NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS validity_days INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS renewal_sent TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS abandoned_reminded_at DOUBLE PRECISION NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS review_state TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS review_rating INTEGER NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS review_text TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS review_at DOUBLE PRECISION NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS review_posted_at DOUBLE PRECISION NOT NULL DEFAULT 0",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS details_needed TEXT NOT NULL DEFAULT 'none'",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS details_state TEXT NOT NULL DEFAULT 'none'",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS buyer_email TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS buyer_mobile TEXT NOT NULL DEFAULT ''",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS quantity INTEGER NOT NULL DEFAULT 1",
                    "ALTER TABLE shop_orders ADD COLUMN IF NOT EXISTS unit_price_inr INTEGER NOT NULL DEFAULT 0",
                ):
                    await conn.execute(_col_sql)
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_credits (
                        user_id BIGINT PRIMARY KEY,
                        balance_inr INTEGER NOT NULL DEFAULT 0,
                        updated_at DOUBLE PRECISION NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS shop_order_counters (
                        day TEXT PRIMARY KEY,
                        next_seq INTEGER NOT NULL DEFAULT 1001
                    );
                    CREATE INDEX IF NOT EXISTS idx_shop_orders_legacy_ref
                        ON shop_orders (legacy_ref);
                    CREATE INDEX IF NOT EXISTS idx_shop_orders_buyer
                        ON shop_orders (buyer_id, created_at DESC);
                    CREATE TABLE IF NOT EXISTS shop_users (
                        user_id BIGINT PRIMARY KEY,
                        name TEXT NOT NULL DEFAULT '',
                        username TEXT NOT NULL DEFAULT '',
                        username_history TEXT NOT NULL DEFAULT '',
                        first_seen DOUBLE PRECISION NOT NULL DEFAULT 0,
                        last_active DOUBLE PRECISION NOT NULL DEFAULT 0
                    );
                    CREATE TABLE IF NOT EXISTS wallet_ledger (
                        id BIGSERIAL PRIMARY KEY,
                        user_id BIGINT NOT NULL,
                        amount_inr INTEGER NOT NULL DEFAULT 0,
                        entry_type TEXT NOT NULL DEFAULT '',
                        order_ref TEXT NOT NULL DEFAULT '',
                        campaign_id TEXT NOT NULL DEFAULT '',
                        note TEXT NOT NULL DEFAULT '',
                        balance_after INTEGER NOT NULL DEFAULT 0,
                        idempotency_key TEXT NOT NULL DEFAULT '',
                        created_at DOUBLE PRECISION NOT NULL DEFAULT 0
                    );
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_wallet_ledger_idem
                        ON wallet_ledger (idempotency_key) WHERE idempotency_key <> '';
                    CREATE INDEX IF NOT EXISTS idx_wallet_ledger_user
                        ON wallet_ledger (user_id, created_at DESC);
                    CREATE TABLE IF NOT EXISTS shop_campaigns (
                        id TEXT PRIMARY KEY,
                        name TEXT NOT NULL DEFAULT '',
                        campaign_type TEXT NOT NULL DEFAULT 'cashback',
                        value DOUBLE PRECISION NOT NULL DEFAULT 5,
                        starts_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        ends_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        scope_type TEXT NOT NULL DEFAULT 'all',
                        scope_value TEXT NOT NULL DEFAULT '',
                        announce BOOLEAN NOT NULL DEFAULT TRUE,
                        announce_text TEXT NOT NULL DEFAULT '',
                        last_day_reminder BOOLEAN NOT NULL DEFAULT FALSE,
                        paused BOOLEAN NOT NULL DEFAULT FALSE,
                        announced_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        last_day_sent_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        created_at DOUBLE PRECISION NOT NULL DEFAULT 0,
                        updated_at DOUBLE PRECISION NOT NULL DEFAULT 0
                    );
                    """
                )
                await conn.execute(
                    "ALTER TABLE shop_users ADD COLUMN IF NOT EXISTS reminders_opt_out BOOLEAN NOT NULL DEFAULT FALSE"
                )
                # Spotify/YouTube groups belong with their Music items.
                await conn.execute(
                    "UPDATE shop_groups SET cat = 'ott' "
                    "WHERE group_key IN ('spotify', 'youtube') AND cat = 'ott'"
                )
                # Renumber legacy orders SB-XXXX -> TBD-YYYYMMDD-1001 (idempotent).
                _all_refs = await conn.fetch(
                    "SELECT ref, legacy_ref, created_at FROM shop_orders"
                )
                _renum = [dict(r) for r in _all_refs]
                for _old_ref, _new_ref in _renumber_orders_inplace(_renum):
                    await conn.execute(
                        "UPDATE shop_orders SET ref = $1, legacy_ref = $2 WHERE ref = $3",
                        _new_ref, _old_ref, _old_ref,
                    )
                    await conn.execute(
                        "UPDATE shop_stock SET order_ref = $1 WHERE order_ref = $2",
                        _new_ref, _old_ref,
                    )
                count = await conn.fetchval("SELECT COUNT(*) FROM shop_items")
                if int(count or 0) == 0:
                    for g in SEED_GROUPS:
                        await conn.execute(
                            """
                            INSERT INTO shop_groups (group_key, label, cat, sort_order)
                            VALUES ($1, $2, $3, $4)
                            ON CONFLICT (group_key) DO NOTHING
                            """,
                            g["group_key"],
                            g["label"],
                            g["cat"],
                            int(g["sort_order"]),
                        )
                    for it in SEED_ITEMS:
                        await conn.execute(
                            """
                            INSERT INTO shop_items (
                                source, item_id, name, short_label, price_inr, usdt_price,
                                cat, group_key, delivery, in_stock, enabled, warranty,
                                description, details_prompt, icon_id, image_url, sort_order, updated_at
                            ) VALUES (
                                $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18
                            ) ON CONFLICT (source, item_id) DO NOTHING
                            """,
                            it["source"],
                            it["item_id"],
                            it["name"],
                            it["short_label"],
                            it["price_inr"],
                            it["usdt_price"],
                            it["cat"],
                            it["group_key"],
                            it["delivery"],
                            it["in_stock"],
                            it["enabled"],
                            it["warranty"],
                            it["description"],
                            it["details_prompt"],
                            it["icon_id"],
                            it.get("image_url", ""),
                            it["sort_order"],
                            it["updated_at"],
                        )
                    log.info("Seeded %s items into PostgreSQL", len(SEED_ITEMS))

                g_rows = await conn.fetch("SELECT * FROM shop_groups")
                i_rows = await conn.fetch("SELECT * FROM shop_items")
                o_rows = await conn.fetch(
                    "SELECT * FROM shop_orders ORDER BY created_at DESC LIMIT 1000"
                )
                _groups_store.clear()
                _items_store.clear()
                _orders_store.clear()
                for r in g_rows:
                    gd = dict(r)
                    gd.setdefault("icon_id", "")
                    _groups_store[gd["group_key"]] = gd
                for r in i_rows:
                    d = _item_defaults(dict(r))
                    _items_store[(d["source"], str(d["item_id"]))] = d
                for r in o_rows:
                    odd = _order_defaults(dict(r))
                    _orders_store[str(odd["ref"])] = odd
                _credits_store.clear()
                for r in await conn.fetch("SELECT user_id, balance_inr FROM user_credits"):
                    _credits_store[int(r["user_id"])] = max(0, int(r["balance_inr"] or 0))
                _users_store.clear()
                for r in await conn.fetch("SELECT * FROM shop_users"):
                    ud = _user_defaults(dict(r))
                    _users_store[int(ud["user_id"])] = ud
                _ledger_store.clear()
                for r in await conn.fetch("SELECT * FROM wallet_ledger ORDER BY created_at ASC, id ASC"):
                    _ledger_store.append(_ledger_defaults(dict(r)))
                _campaigns_store.clear()
                for r in await conn.fetch("SELECT * FROM shop_campaigns"):
                    cd = _campaign_defaults(dict(r))
                    if cd["id"]:
                        _campaigns_store[cd["id"]] = cd
                _backfill_users_from_orders()
                s_rows = await conn.fetch("SELECT k, v FROM shop_settings")
                _settings_store.clear()
                for r in s_rows:
                    _settings_store[str(r["k"])] = str(r["v"])
                st_rows = await conn.fetch(
                    "SELECT id, source, item_id, secret_value, status, order_ref, buyer_id, added_at, sold_at "
                    "FROM shop_stock ORDER BY id ASC"
                )
                _stock_store.clear()
                for r in st_rows:
                    _stock_store.append(dict(r))
            _storage_mode = "postgres"
            await _seed_opening_balances()
            await backfill_update3()
            log.info(
                "Permanent PostgreSQL connected: %s items, %s groups, %s recent orders",
                len(_items_store),
                len(_groups_store),
                len(_orders_store),
            )
            return
        except Exception as err:
            log.error("PostgreSQL connection failed (%s) — falling back to local file", err)
            if _db_pool:
                try:
                    await _db_pool.close()
                except Exception:
                    pass
                _db_pool = None
    elif DATABASE_URL and asyncpg is None:
        log.error("DATABASE_URL is set, but asyncpg is not installed (check requirements.txt)")

    _storage_mode = "local_file"
    _load_local_json_or_seed()
    await _seed_opening_balances()
    await backfill_update3()


async def db_upsert_item(it: dict) -> None:
    it = _item_defaults(dict(it))
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_items (
                        source, item_id, name, short_label, price_inr, cost_inr, usdt_price,
                        cat, group_key, delivery, in_stock, enabled, warranty,
                        validity, account_type, devices,
                        description, delivery_instructions, details_prompt, icon_id, image_url, sort_order, updated_at,
                        validity_days, needs_details, price_posted_at
                    ) VALUES (
                        $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,$23,$24,$25,$26
                    )
                    ON CONFLICT (source, item_id) DO UPDATE SET
                        name = EXCLUDED.name,
                        short_label = EXCLUDED.short_label,
                        price_inr = EXCLUDED.price_inr,
                        cost_inr = EXCLUDED.cost_inr,
                        usdt_price = EXCLUDED.usdt_price,
                        cat = EXCLUDED.cat,
                        group_key = EXCLUDED.group_key,
                        delivery = EXCLUDED.delivery,
                        in_stock = EXCLUDED.in_stock,
                        enabled = EXCLUDED.enabled,
                        warranty = EXCLUDED.warranty,
                        validity = EXCLUDED.validity,
                        account_type = EXCLUDED.account_type,
                        devices = EXCLUDED.devices,
                        description = EXCLUDED.description,
                        delivery_instructions = EXCLUDED.delivery_instructions,
                        details_prompt = EXCLUDED.details_prompt,
                        icon_id = EXCLUDED.icon_id,
                        image_url = EXCLUDED.image_url,
                        sort_order = EXCLUDED.sort_order,
                        updated_at = EXCLUDED.updated_at,
                        validity_days = EXCLUDED.validity_days,
                        needs_details = EXCLUDED.needs_details,
                        price_posted_at = EXCLUDED.price_posted_at
                    """,
                    it["source"],
                    it["item_id"],
                    it["name"],
                    it["short_label"],
                    int(it["price_inr"]),
                    int(it.get("cost_inr") or 0),
                    it["usdt_price"],
                    it["cat"],
                    it["group_key"],
                    it["delivery"],
                    it["in_stock"],
                    it["enabled"],
                    it["warranty"],
                    str(it.get("validity") or ""),
                    str(it.get("account_type") or ""),
                    str(it.get("devices") or ""),
                    it["description"],
                    str(it.get("delivery_instructions") or ""),
                    it["details_prompt"],
                    it["icon_id"],
                    it.get("image_url", ""),
                    it["sort_order"],
                    it["updated_at"],
                    int(it.get("validity_days") or 0),
                    str(it.get("needs_details") or "none"),
                    float(it.get("price_posted_at") or 0),
                )
        _items_store[(it["source"], str(it["item_id"]))] = dict(it)
        if _db_pool is None:
            _save_local_json()


async def db_delete_item(source: str, item_id: str) -> bool:
    async with _store_lock:
        key = (source, str(item_id))
        if key not in _items_store:
            return False
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    "DELETE FROM shop_items WHERE source = $1 AND item_id = $2",
                    source,
                    str(item_id),
                )
        _items_store.pop(key, None)
        if _db_pool is None:
            _save_local_json()
        return True


async def db_upsert_group(g: dict) -> None:
    rec = dict(g)
    rec["icon_id"] = str(rec.get("icon_id") or "").strip()[:40]
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_groups (group_key, label, cat, icon_id, sort_order)
                    VALUES ($1, $2, $3, $4, $5)
                    ON CONFLICT (group_key) DO UPDATE SET
                        label = EXCLUDED.label,
                        cat = EXCLUDED.cat,
                        icon_id = EXCLUDED.icon_id,
                        sort_order = EXCLUDED.sort_order
                    """,
                    rec["group_key"],
                    rec["label"],
                    rec["cat"],
                    rec["icon_id"],
                    int(rec["sort_order"]),
                )
        _groups_store[rec["group_key"]] = rec
        if _db_pool is None:
            _save_local_json()


async def db_delete_group(group_key: str) -> bool:
    async with _store_lock:
        if group_key not in _groups_store:
            return False
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE shop_items SET group_key = '' WHERE group_key = $1",
                    group_key,
                )
                await conn.execute(
                    "DELETE FROM shop_groups WHERE group_key = $1",
                    group_key,
                )
        for it in _items_store.values():
            if it.get("group_key") == group_key:
                it["group_key"] = ""
        _groups_store.pop(group_key, None)
        if _db_pool is None:
            _save_local_json()
        return True


async def db_upsert_order(od: dict) -> None:
    now = time.time()
    _existing = _orders_store.get(str(od.get("ref") or ""))
    if _existing:
        # Partial upserts (checkout / approval card) must not wipe fields
        # they do not mention, incl. Update 3 expiry/review/details state.
        od = dict(od)
        if not od.get("created_at"):
            od["created_at"] = _existing.get("created_at")
        for _k in ("cat", "buyer_details", "expires_at", "validity_days",
                   "renewal_sent", "abandoned_reminded_at", "review_state",
                   "review_rating", "review_text", "review_at",
                   "review_posted_at", "details_needed", "details_state",
                   "buyer_email", "buyer_mobile", "delivered_at", "quantity", "unit_price_inr",
                   "cashback_inr", "cashback_campaign_id", "cashback_state"):
            if _k not in od and _existing.get(_k) not in (None, "", 0, 0.0):
                od[_k] = _existing.get(_k)
    rec = {
        "ref": str(od["ref"]),
        "buyer_id": int(od["buyer_id"]),
        "buyer_name": str(od.get("buyer_name") or "")[:80],
        "buyer_username": str(od.get("buyer_username") or "")[:60],
        "source": str(od["source"]),
        "item_id": str(od["item_id"]),
        "item_name": str(od["item_name"])[:140],
        "delivery": str(od.get("delivery") or "manual"),
        "amount_inr": int(od.get("amount_inr") or 0),
        "usdt_price": str(od.get("usdt_price") or "")[:20],
        "method": str(od.get("method") or "UPI")[:20],
        "status": str(od.get("status") or "submitted")[:30],
        "proof_note": str(od.get("proof_note") or "")[:300],
        "buyer_details": str(od.get("buyer_details") or "")[:300],
        "cost_usd": str(od.get("cost_usd") or "")[:20],
        "warranty": str(od.get("warranty") or "")[:100],
        "demo_mode": bool(od.get("demo_mode", DEMO_MODE)),
        "chat_active": bool(od.get("chat_active", False)),
        "chat_stage": str(od.get("chat_stage") or "")[:30],
        "created_at": float(od.get("created_at") or now),
        "updated_at": float(od.get("updated_at") or now),
        "delivered_at": float(od.get("delivered_at") or 0.0),
        "legacy_ref": str(od.get("legacy_ref") or "")[:40],
        "credit_reserved_inr": max(0, int(od.get("credit_reserved_inr") or 0)),
        "credit_state": str(od.get("credit_state") or "")[:20],
        "credit_issued_inr": max(0, int(od.get("credit_issued_inr") or 0)),
        "cancel_reason": str(od.get("cancel_reason") or "")[:60],
        "payment_confirmed_at": float(od.get("payment_confirmed_at") or 0.0),
        "payment_confirmed_via": str(od.get("payment_confirmed_via") or "")[:30],
        "cat": str(od.get("cat") or "")[:20],
        "cashback_inr": max(0, int(od.get("cashback_inr") or 0)),
        "cashback_campaign_id": str(od.get("cashback_campaign_id") or "")[:40],
        "cashback_state": str(od.get("cashback_state") or "")[:20],
        "expires_at": float(od.get("expires_at") or 0.0),
        "validity_days": max(0, int(od.get("validity_days") or 0)),
        "renewal_sent": str(od.get("renewal_sent") or "")[:20],
        "abandoned_reminded_at": float(od.get("abandoned_reminded_at") or 0.0),
        "review_state": str(od.get("review_state") or "")[:20],
        "review_rating": max(0, min(5, int(od.get("review_rating") or 0))),
        "review_text": str(od.get("review_text") or "")[:500],
        "review_at": float(od.get("review_at") or 0.0),
        "review_posted_at": float(od.get("review_posted_at") or 0.0),
        "details_needed": (str(od.get("details_needed") or "none").lower()
                           if str(od.get("details_needed") or "none").lower()
                           in NEEDS_DETAILS_VALUES else "none"),
        "details_state": str(od.get("details_state") or "none")[:20],
        "buyer_email": str(od.get("buyer_email") or "")[:120],
        "buyer_mobile": str(od.get("buyer_mobile") or "")[:20],
        "quantity": order_quantity(od),
        "unit_price_inr": max(0, int(od.get("unit_price_inr") or 0)),
    }
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_orders (
                        ref, buyer_id, buyer_name, buyer_username, source, item_id,
                        item_name, delivery, amount_inr, usdt_price, method, status,
                        proof_note, buyer_details, cost_usd, warranty, demo_mode, chat_active, chat_stage,
                        created_at, updated_at, delivered_at,
                        legacy_ref, credit_reserved_inr, credit_state, credit_issued_inr,
                        cancel_reason, payment_confirmed_at, payment_confirmed_via,
                        cat, cashback_inr, cashback_campaign_id, cashback_state,
                        expires_at, validity_days, renewal_sent, abandoned_reminded_at,
                        review_state, review_rating, review_text, review_at, review_posted_at,
                        details_needed, details_state, buyer_email, buyer_mobile, quantity, unit_price_inr
                    ) VALUES (
                        $1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20,$21,$22,
                        $23,$24,$25,$26,$27,$28,$29,$30,$31,$32,$33,
                        $34,$35,$36,$37,$38,$39,$40,$41,$42,$43,$44,$45,$46,$47,$48
                    )
                    ON CONFLICT (ref) DO UPDATE SET
                        buyer_name = CASE WHEN EXCLUDED.buyer_name <> '' THEN EXCLUDED.buyer_name ELSE shop_orders.buyer_name END,
                        buyer_username = CASE WHEN EXCLUDED.buyer_username <> '' THEN EXCLUDED.buyer_username ELSE shop_orders.buyer_username END,
                        method = EXCLUDED.method,
                        status = EXCLUDED.status,
                        proof_note = EXCLUDED.proof_note,
                        buyer_details = EXCLUDED.buyer_details,
                        cost_usd = EXCLUDED.cost_usd,
                        chat_active = EXCLUDED.chat_active,
                        chat_stage = EXCLUDED.chat_stage,
                        updated_at = EXCLUDED.updated_at,
                        delivered_at = EXCLUDED.delivered_at,
                        legacy_ref = CASE WHEN EXCLUDED.legacy_ref <> '' THEN EXCLUDED.legacy_ref ELSE shop_orders.legacy_ref END,
                        credit_reserved_inr = EXCLUDED.credit_reserved_inr,
                        credit_state = EXCLUDED.credit_state,
                        credit_issued_inr = EXCLUDED.credit_issued_inr,
                        cancel_reason = EXCLUDED.cancel_reason,
                        payment_confirmed_at = EXCLUDED.payment_confirmed_at,
                        payment_confirmed_via = EXCLUDED.payment_confirmed_via,
                        cat = CASE WHEN EXCLUDED.cat <> '' THEN EXCLUDED.cat ELSE shop_orders.cat END,
                        cashback_inr = EXCLUDED.cashback_inr,
                        cashback_campaign_id = EXCLUDED.cashback_campaign_id,
                        cashback_state = EXCLUDED.cashback_state,
                        expires_at = EXCLUDED.expires_at,
                        validity_days = EXCLUDED.validity_days,
                        renewal_sent = EXCLUDED.renewal_sent,
                        abandoned_reminded_at = EXCLUDED.abandoned_reminded_at,
                        review_state = EXCLUDED.review_state,
                        review_rating = EXCLUDED.review_rating,
                        review_text = EXCLUDED.review_text,
                        review_at = EXCLUDED.review_at,
                        review_posted_at = EXCLUDED.review_posted_at,
                        details_needed = EXCLUDED.details_needed,
                        details_state = EXCLUDED.details_state,
                        buyer_email = EXCLUDED.buyer_email,
                        buyer_mobile = EXCLUDED.buyer_mobile,
                        quantity = EXCLUDED.quantity,
                        unit_price_inr = EXCLUDED.unit_price_inr
                    """,
                    rec["ref"],
                    rec["buyer_id"],
                    rec["buyer_name"],
                    rec["buyer_username"],
                    rec["source"],
                    rec["item_id"],
                    rec["item_name"],
                    rec["delivery"],
                    rec["amount_inr"],
                    rec["usdt_price"],
                    rec["method"],
                    rec["status"],
                    rec["proof_note"],
                    rec["buyer_details"],
                    rec["cost_usd"],
                    rec["warranty"],
                    rec["demo_mode"],
                    rec["chat_active"],
                    rec["chat_stage"],
                    rec["created_at"],
                    rec["updated_at"],
                    rec["delivered_at"],
                    rec["legacy_ref"],
                    rec["credit_reserved_inr"],
                    rec["credit_state"],
                    rec["credit_issued_inr"],
                    rec["cancel_reason"],
                    rec["payment_confirmed_at"],
                    rec["payment_confirmed_via"],
                    rec["cat"],
                    rec["cashback_inr"],
                    rec["cashback_campaign_id"],
                    rec["cashback_state"],
                    rec["expires_at"],
                    rec["validity_days"],
                    rec["renewal_sent"],
                    rec["abandoned_reminded_at"],
                    rec["review_state"],
                    rec["review_rating"],
                    rec["review_text"],
                    rec["review_at"],
                    rec["review_posted_at"],
                    rec["details_needed"],
                    rec["details_state"],
                    rec["buyer_email"],
                    rec["buyer_mobile"],
                    rec["quantity"],
                    rec["unit_price_inr"],
                )
        _orders_store[rec["ref"]] = rec
        record_user(rec["buyer_id"], rec["buyer_name"], rec["buyer_username"],
                    ts=rec["created_at"] or None)
        if _db_pool is None:
            _save_local_json()


async def db_update_order_status(
    ref: str,
    status: str,
    cost_usd: str | None = None,
    delivered: bool = False,
    chat_active: bool | None = None,
    chat_stage: str | None = None,
) -> None:
    cur = _orders_store.get(ref)
    if not cur:
        return
    updated = dict(cur)
    updated["status"] = status
    updated["updated_at"] = time.time()
    if cost_usd is not None:
        updated["cost_usd"] = str(cost_usd)
    if delivered:
        updated["delivered_at"] = time.time()
        _apply_expiry_on_delivery(updated)
        if chat_active is None:
            updated["chat_active"] = False
        if chat_stage is None:
            updated["chat_stage"] = "completed"
    if chat_active is not None:
        updated["chat_active"] = bool(chat_active)
    if chat_stage is not None:
        updated["chat_stage"] = str(chat_stage)[:30]
    await db_upsert_order(updated)
    if delivered and status == "delivered":
        try:
            await award_cashback_for_order(ref)
        except Exception as err:
            log.warning("Cashback award failed for %s: %s", ref, err)


async def db_set_chat_stage(ref: str, stage: str) -> None:
    cur = _orders_store.get(ref)
    if not cur:
        return
    updated = dict(cur)
    updated["chat_stage"] = str(stage)[:30]
    updated["updated_at"] = time.time()
    await db_upsert_order(updated)


async def db_touch_order(ref: str) -> None:
    cur = _orders_store.get(ref)
    if not cur:
        return
    updated = dict(cur)
    updated["updated_at"] = time.time()
    await db_upsert_order(updated)


def get_open_chats_for_buyer(buyer_id: int) -> list[dict]:
    rows = [
        od
        for od in _orders_store.values()
        if int(od.get("buyer_id") or 0) == int(buyer_id)
        and bool(od.get("chat_active"))
        and od.get("status") == "approved"
    ]
    rows.sort(key=lambda x: float(x.get("updated_at") or x.get("created_at") or 0), reverse=True)
    return rows


def get_all_open_chats() -> list[dict]:
    rows = [
        od
        for od in _orders_store.values()
        if bool(od.get("chat_active")) and od.get("status") == "approved"
        and not is_owner_order(od)
    ]
    rows.sort(key=lambda x: float(x.get("updated_at") or x.get("created_at") or 0), reverse=True)
    return rows


def get_pending_submitted_for_buyer(buyer_id: int) -> list[dict]:
    rows = [
        od
        for od in _orders_store.values()
        if int(od.get("buyer_id") or 0) == int(buyer_id)
        and od.get("status") == "submitted"
    ]
    rows.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    return rows




def get_user_credit(user_id: int) -> int:
    return max(0, int(_credits_store.get(int(user_id), 0)))


async def db_adjust_credit(user_id: int, delta_inr: int, entry_type: str = "",
                           order_ref: str = "", campaign_id: str = "",
                           note: str = "", idempotency_key: str = "") -> int:
    """Adjust Tirupati Wallet balance and record the movement in the ledger.

    Idempotent when idempotency_key is given: a retry/double-tap with
    the same key changes nothing and returns the current balance.
    """
    uid = int(user_id)
    delta = int(delta_inr)
    if not entry_type:
        entry_type = "admin_add" if delta >= 0 else "admin_deduct"
    async with _store_lock:
        if idempotency_key and _ledger_entry_exists(idempotency_key):
            return get_user_credit(uid)
        old_bal = get_user_credit(uid)
        new_bal = max(0, old_bal + delta)
        actual = new_bal - old_bal
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                async with conn.transaction():
                    if idempotency_key:
                        exists = await conn.fetchval(
                            "SELECT 1 FROM wallet_ledger WHERE idempotency_key = $1",
                            idempotency_key,
                        )
                        if exists:
                            return get_user_credit(uid)
                    await conn.execute(
                        """
                        INSERT INTO user_credits (user_id, balance_inr, updated_at)
                        VALUES ($1, $2, $3)
                        ON CONFLICT (user_id) DO UPDATE SET
                            balance_inr = EXCLUDED.balance_inr,
                            updated_at = EXCLUDED.updated_at
                        """,
                        uid, new_bal, time.time(),
                    )
                    if actual != 0 or idempotency_key:
                        row = await conn.fetchrow(
                            """
                            INSERT INTO wallet_ledger (user_id, amount_inr, entry_type,
                                order_ref, campaign_id, note, balance_after,
                                idempotency_key, created_at)
                            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                            ON CONFLICT (idempotency_key) WHERE idempotency_key <> ''
                            DO NOTHING RETURNING id
                            """,
                            uid, actual, entry_type, order_ref, campaign_id,
                            note[:200], new_bal, idempotency_key, time.time(),
                        )
                        if row is not None:
                            _ledger_store.append(_ledger_defaults({
                                "id": int(row["id"]), "user_id": uid,
                                "amount_inr": actual, "entry_type": entry_type,
                                "order_ref": order_ref, "campaign_id": campaign_id,
                                "note": note, "balance_after": new_bal,
                                "idempotency_key": idempotency_key,
                                "created_at": time.time(),
                            }))
            _credits_store[uid] = new_bal
        else:
            _credits_store[uid] = new_bal
            if actual != 0 or idempotency_key:
                await _append_ledger_locked({
                    "user_id": uid, "amount_inr": actual, "entry_type": entry_type,
                    "order_ref": order_ref, "campaign_id": campaign_id,
                    "note": note, "balance_after": new_bal,
                    "idempotency_key": idempotency_key, "created_at": time.time(),
                })
            _save_local_json()
    return new_bal


def get_reserved_credit(user_id: int, exclude_ref: str = "") -> int:
    total = 0
    for od in _orders_store.values():
        if int(od.get("buyer_id") or 0) != int(user_id):
            continue
        if exclude_ref and str(od.get("ref")) == exclude_ref:
            continue
        if od.get("credit_state") == "reserved" and od.get("status") in CANCELLABLE_ORDER_STATUSES:
            total += max(0, int(od.get("credit_reserved_inr") or 0))
    return total


def get_available_credit(user_id: int, exclude_ref: str = "") -> int:
    return max(0, get_user_credit(user_id) - get_reserved_credit(user_id, exclude_ref))


# === SB WALLET: LEDGER, USER DIRECTORY, CAMPAIGNS ===
# Tirupati Wallet is the customer-facing name for the existing store-credit
# balance. One balance, every movement recorded in a ledger. Cashback
# campaigns credit the wallet on delivery; selling credit packs is a
# later phase and intentionally not built here.
LEDGER_LABELS = {
    "opening_balance": "Opening balance",
    "cashback": "Cashback",
    "cashback_reversal": "Cashback reversed",
    "refund": "Refund to Tirupati Wallet",
    "admin_add": "Added by Tirupati Bulk Digital",
    "admin_deduct": "Deducted by Tirupati Bulk Digital",
    "spend": "Paid for order",
    "reservation_release": "Reserved amount released",
    "crypto_topup": "Crypto top-up (Binance)",
}


def _user_defaults(u: dict) -> dict:
    u["user_id"] = int(u.get("user_id") or 0)
    u["name"] = str(u.get("name") or "")[:80]
    u["username"] = str(u.get("username") or "").strip().lstrip("@")[:60]
    hist = u.get("username_history") or []
    if isinstance(hist, str):
        hist = [h for h in hist.split(",") if h]
    u["username_history"] = [str(h).strip().lstrip("@")[:60] for h in hist if str(h).strip()]
    u["first_seen"] = float(u.get("first_seen") or 0)
    u["last_active"] = float(u.get("last_active") or 0)
    u["reminders_opt_out"] = bool(u.get("reminders_opt_out", False))
    return u


def _ledger_defaults(e: dict) -> dict:
    e["id"] = int(e.get("id") or 0)
    e["user_id"] = int(e.get("user_id") or 0)
    e["amount_inr"] = int(e.get("amount_inr") or 0)
    e["entry_type"] = str(e.get("entry_type") or "")[:40]
    e["order_ref"] = str(e.get("order_ref") or "")[:40]
    e["campaign_id"] = str(e.get("campaign_id") or "")[:40]
    e["note"] = str(e.get("note") or "")[:200]
    e["balance_after"] = int(e.get("balance_after") or 0)
    e["idempotency_key"] = str(e.get("idempotency_key") or "")[:80]
    e["created_at"] = float(e.get("created_at") or 0)
    return e


def _campaign_defaults(c: dict) -> dict:
    c["id"] = str(c.get("id") or "")[:40]
    c["name"] = str(c.get("name") or "")[:80]
    c["campaign_type"] = str(c.get("campaign_type") or c.get("type") or "cashback")[:20]
    try:
        c["value"] = float(c.get("value") if c.get("value") is not None else 5)
    except (TypeError, ValueError):
        c["value"] = 5.0
    c["starts_at"] = float(c.get("starts_at") or 0)
    c["ends_at"] = float(c.get("ends_at") or 0)
    c["scope_type"] = str(c.get("scope_type") or "all")[:20]
    c["scope_value"] = str(c.get("scope_value") or "")[:500]
    c["announce"] = bool(c.get("announce", True))
    c["announce_text"] = str(c.get("announce_text") or "")[:1000]
    c["last_day_reminder"] = bool(c.get("last_day_reminder", False))
    c["paused"] = bool(c.get("paused", False))
    c["announced_at"] = float(c.get("announced_at") or 0)
    c["last_day_sent_at"] = float(c.get("last_day_sent_at") or 0)
    c["created_at"] = float(c.get("created_at") or 0)
    c["updated_at"] = float(c.get("updated_at") or 0)
    return c


def record_user(user_id: int, name: str = "", username: str = "",
                ts: float | None = None) -> bool:
    """Silent directory update. No registration, no checkout gate.

    Returns True when something worth persisting changed.
    """
    uid = int(user_id or 0)
    if uid <= 0:
        return False
    now = float(ts or time.time())
    uname = str(username or "").strip().lstrip("@")[:60]
    nm = str(name or "").strip()[:80]
    cur = _users_store.get(uid)
    if cur is None:
        _users_store[uid] = _user_defaults({
            "user_id": uid, "name": nm, "username": uname,
            "username_history": [uname] if uname else [],
            "first_seen": now, "last_active": now,
        })
        return True
    changed = False
    if nm and cur.get("name") != nm:
        cur["name"] = nm
        changed = True
    if uname and cur.get("username") != uname:
        cur["username"] = uname
        hist = cur.setdefault("username_history", [])
        if uname not in hist:
            hist.append(uname)
        changed = True
    if not cur.get("first_seen") or now < float(cur["first_seen"]):
        cur["first_seen"] = now
        changed = True
    if now - float(cur.get("last_active") or 0) > 3600:
        changed = True
    cur["last_active"] = max(float(cur.get("last_active") or 0), now)
    return changed


def record_user_from_tg(user) -> None:
    if user is None:
        return
    try:
        changed = record_user(
            int(user.id),
            str(getattr(user, "full_name", "") or getattr(user, "first_name", "") or ""),
            str(getattr(user, "username", "") or ""),
        )
        if changed:
            fire_and_forget(db_upsert_user(int(user.id)))
    except Exception:
        pass


def _backfill_users_from_orders() -> None:
    for od in sorted(_orders_store.values(), key=lambda o: float(o.get("created_at") or 0)):
        uid = int(od.get("buyer_id") or 0)
        if uid > 0:
            record_user(uid, str(od.get("buyer_name") or ""),
                        str(od.get("buyer_username") or ""),
                        ts=float(od.get("created_at") or 0) or None)
    for uid in list(_credits_store.keys()):
        if int(uid) not in _users_store:
            record_user(int(uid))


async def db_upsert_user(user_id: int) -> None:
    uid = int(user_id)
    u = _users_store.get(uid)
    if not u:
        return
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_users (user_id, name, username, username_history,
                                            first_seen, last_active, reminders_opt_out)
                    VALUES ($1,$2,$3,$4,$5,$6,$7)
                    ON CONFLICT (user_id) DO UPDATE SET
                        name = EXCLUDED.name, username = EXCLUDED.username,
                        username_history = EXCLUDED.username_history,
                        first_seen = LEAST(shop_users.first_seen, EXCLUDED.first_seen),
                        last_active = GREATEST(shop_users.last_active, EXCLUDED.last_active),
                        reminders_opt_out = EXCLUDED.reminders_opt_out
                    """,
                    uid, u.get("name", ""), u.get("username", ""),
                    ",".join(u.get("username_history") or []),
                    float(u.get("first_seen") or 0), float(u.get("last_active") or 0),
                    bool(u.get("reminders_opt_out", False)),
                )
        else:
            _save_local_json()


def _ledger_entry_exists(idempotency_key: str) -> bool:
    if not idempotency_key:
        return False
    return any(e.get("idempotency_key") == idempotency_key for e in _ledger_store)


async def _append_ledger_locked(entry: dict) -> dict:
    """Append a ledger row. Caller must hold _store_lock."""
    global _ledger_next_id
    entry = _ledger_defaults(entry)
    if _db_pool is not None:
        async with _db_pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                INSERT INTO wallet_ledger (user_id, amount_inr, entry_type, order_ref,
                    campaign_id, note, balance_after, idempotency_key, created_at)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)
                ON CONFLICT (idempotency_key) WHERE idempotency_key <> '' DO NOTHING
                RETURNING id
                """,
                entry["user_id"], entry["amount_inr"], entry["entry_type"],
                entry["order_ref"], entry["campaign_id"], entry["note"],
                entry["balance_after"], entry["idempotency_key"], entry["created_at"],
            )
            if row is None:
                return entry  # duplicate idempotency key: already recorded
            entry["id"] = int(row["id"])
    else:
        if not entry["id"]:
            entry["id"] = max([int(e.get("id") or 0) for e in _ledger_store] + [0]) + 1
    _ledger_store.append(entry)
    return entry


async def record_wallet_event(user_id: int, entry_type: str, order_ref: str = "",
                              note: str = "", idempotency_key: str = "") -> None:
    """Zero-amount ledger event (e.g. reservation released). Once-only."""
    uid = int(user_id)
    async with _store_lock:
        if _ledger_entry_exists(idempotency_key):
            return
        await _append_ledger_locked({
            "user_id": uid, "amount_inr": 0, "entry_type": entry_type,
            "order_ref": order_ref, "note": note,
            "balance_after": get_user_credit(uid),
            "idempotency_key": idempotency_key, "created_at": time.time(),
        })
        if _db_pool is None:
            _save_local_json()


async def _seed_opening_balances() -> None:
    """Make ledger history explain every existing balance. Idempotent."""
    sums: dict[int, int] = {}
    for e in _ledger_store:
        sums[int(e["user_id"])] = sums.get(int(e["user_id"]), 0) + int(e["amount_inr"])
    changed = False
    for uid, bal in list(_credits_store.items()):
        uid = int(uid)
        bal = int(bal)
        diff = bal - sums.get(uid, 0)
        if diff == 0:
            continue
        key = f"opening:{uid}:{bal}:{sums.get(uid, 0)}"
        if _ledger_entry_exists(key):
            continue
        async with _store_lock:
            if _ledger_entry_exists(key):
                continue
            await _append_ledger_locked({
                "user_id": uid, "amount_inr": diff,
                "entry_type": "opening_balance",
                "note": "Balance carried over when Tirupati Wallet started",
                "balance_after": bal, "idempotency_key": key,
                "created_at": time.time(),
            })
            changed = True
    if changed and _db_pool is None:
        _save_local_json()


def wallet_history(user_id: int, limit: int = 20) -> list[dict]:
    rows = [e for e in _ledger_store if int(e["user_id"]) == int(user_id)]
    rows.sort(key=lambda e: (float(e.get("created_at") or 0), int(e.get("id") or 0)),
              reverse=True)
    return rows[: max(1, int(limit))]


def wallet_liability() -> int:
    return sum(max(0, int(v)) for v in _credits_store.values())


def wallet_users_list(query: str = "") -> list[dict]:
    q = str(query or "").strip().lower().lstrip("@")
    rows = []
    uids = set(_users_store.keys()) | set(_credits_store.keys())
    for uid in uids:
        uid = int(uid)
        u = _users_store.get(uid) or _user_defaults({"user_id": uid})
        bal = get_user_credit(uid)
        reserved = get_reserved_credit(uid)
        hay = f"{u.get('name','')} {u.get('username','')} {uid}".lower()
        if q and q not in hay:
            continue
        rows.append({
            "user_id": uid, "name": u.get("name", ""),
            "username": u.get("username", ""),
            "username_history": u.get("username_history", []),
            "first_seen": u.get("first_seen", 0),
            "last_active": u.get("last_active", 0),
            "balance_inr": bal, "reserved_inr": reserved,
            "usable_inr": max(0, bal - reserved),
        })
    rows.sort(key=lambda r: (-r["balance_inr"], r["name"].lower()))
    return rows


def resolve_user_target(target: str) -> tuple[int, str]:
    """Resolve @username / numeric ID / order number / unique name.

    Returns (user_id, error). Username resolution uses only the bot's
    own directory and orders; Telegram cannot resolve arbitrary
    usernames for bots.
    """
    t = str(target or "").strip()
    if not t:
        return 0, "Give a username, user ID, or order number."
    if t.upper().startswith("TBD-"):
        od = find_order(t)
        if od:
            return int(od["buyer_id"]), ""
        return 0, f"No order found for {t}."
    if t.startswith("@") or not t.replace(" ", "").isdigit():
        uname = t.lstrip("@").lower()
        matches = []
        for uid, u in _users_store.items():
            names = [str(u.get("username") or "").lower()]
            names += [str(h).lower() for h in (u.get("username_history") or [])]
            if uname in names:
                matches.append(int(uid))
        if len(matches) == 1:
            return matches[0], ""
        if len(matches) > 1:
            return 0, "That username matches more than one customer. Use the user ID."
        # fall back to name search (unique only)
        name_matches = [
            int(uid) for uid, u in _users_store.items()
            if uname and uname in str(u.get("name") or "").lower()
        ]
        if len(name_matches) == 1:
            return name_matches[0], ""
        if len(name_matches) > 1:
            return 0, "That name matches more than one customer. Use @username or user ID."
        return 0, ("Customer not found. They must have started the bot or "
                   "ordered before, so the bot knows their username.")
    try:
        uid = int(t)
    except ValueError:
        return 0, "User ID must be a number."
    if uid <= 0:
        return 0, "User ID must be a positive number."
    return uid, ""


# --- Campaigns ---
def campaign_status(c: dict, now: float | None = None) -> str:
    now = float(now or time.time())
    if now > float(c.get("ends_at") or 0):
        return "ended"
    if c.get("paused"):
        return "paused"
    if now < float(c.get("starts_at") or 0):
        return "scheduled"
    return "live"


def _campaign_scope_matches(c: dict, source: str, item_id: str, cat: str) -> bool:
    scope = str(c.get("scope_type") or "all")
    val = str(c.get("scope_value") or "")
    if scope == "all":
        return True
    if scope == "category":
        return bool(cat) and cat == val.strip().lower()
    if scope == "items":
        wanted = {x.strip().lower() for x in val.split(",") if x.strip()}
        return f"{source}:{item_id}".lower() in wanted
    return False


def _order_cat(od: dict) -> str:
    cat = str(od.get("cat") or "")
    if cat:
        return cat
    cfg = _items_store.get((str(od.get("source") or ""), str(od.get("item_id") or "")))
    return str((cfg or {}).get("cat") or "")


def matching_cashback_campaign(od: dict) -> dict | None:
    return None  # Tirupati: no cashback, ever
def _matching_cashback_campaign_disabled(od: dict) -> dict | None:
    """Campaign covering this order, judged by ORDER date (IST window).

    Overlapping campaigns: highest % wins, earliest created breaks ties.
    """
    created = float(od.get("created_at") or 0)
    if not created:
        return None
    cands = []
    for c in _campaigns_store.values():
        if str(c.get("campaign_type")) != "cashback" or c.get("paused"):
            continue
        if not (float(c["starts_at"]) <= created <= float(c["ends_at"])):
            continue
        if not _campaign_scope_matches(c, str(od.get("source") or ""),
                                       str(od.get("item_id") or ""), _order_cat(od)):
            continue
        cands.append(c)
    if not cands:
        return None
    cands.sort(key=lambda c: (-float(c["value"]), float(c.get("created_at") or 0)))
    return cands[0]


def cashback_amount(amount_inr: int, pct: float) -> int:
    return int(max(0, int(amount_inr)) * float(pct) / 100.0 + 0.5)


def active_cashback_badge(source: str, item_id: str, cat: str) -> str:
    return ""  # Tirupati: no cashback
def _active_cashback_badge_disabled(source: str, item_id: str, cat: str) -> str:
    now = time.time()
    cands = []
    for c in _campaigns_store.values():
        if str(c.get("campaign_type")) != "cashback":
            continue
        if campaign_status(c, now) != "live":
            continue
        if _campaign_scope_matches(c, source, item_id, cat):
            cands.append(c)
    if not cands:
        return ""
    cands.sort(key=lambda c: (-float(c["value"]), float(c.get("created_at") or 0)))
    c = cands[0]
    pct = float(c["value"])
    pct_s = str(int(pct)) if pct == int(pct) else str(pct)
    till = datetime.fromtimestamp(float(c["ends_at"]), tz=IST).strftime("%d %b")
    return f"🎉 <b>{pct_s}% cashback in Tirupati Wallet</b> till {till}"


async def award_cashback_for_order(ref: str, bot=None) -> dict:
    """Credit campaign cashback once, on delivery. Order-date based."""
    async with _order_action_lock:
        od = _orders_store.get(ref)
        if not od or od.get("status") != "delivered":
            return {"ok": False, "cashback_inr": 0}
        if str(od.get("cashback_state") or "") in ("credited", "reversed"):
            return {"ok": True, "cashback_inr": int(od.get("cashback_inr") or 0),
                    "already": True}
        camp = matching_cashback_campaign(od)
        if not camp:
            return {"ok": False, "cashback_inr": 0}
        amount = cashback_amount(int(od.get("amount_inr") or 0), float(camp["value"]))
        if amount <= 0:
            return {"ok": False, "cashback_inr": 0}
        buyer_id = int(od["buyer_id"])
        # Credit first (idempotent), then mark the order. A crash between
        # the two retries safely without double-crediting.
        new_bal = await db_adjust_credit(
            buyer_id, amount, entry_type="cashback", order_ref=ref,
            campaign_id=str(camp["id"]),
            note=f"{camp.get('name') or 'Cashback'} cashback",
            idempotency_key=f"cashback:{ref}",
        )
        updated = dict(_orders_store.get(ref) or od)
        updated["cashback_inr"] = amount
        updated["cashback_campaign_id"] = str(camp["id"])
        updated["cashback_state"] = "credited"
        updated["updated_at"] = time.time()
        await db_upsert_order(updated)
        result = {"ok": True, "cashback_inr": amount, "new_balance": new_bal,
                  "buyer_id": buyer_id, "campaign": camp}
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is not None:
        try:
            await notify_bot.send_message(
                chat_id=result["buyer_id"],
                text=(
                    f"🎉 <b>Cashback added to your Tirupati Wallet!</b>\n"
                    f"Order: <code>{escape(ref)}</code>\n"
                    f"Cashback: <b>₹{result['cashback_inr']}</b>\n"
                    f"Tirupati Wallet balance: <b>₹{result['new_balance']}</b>\n\n"
                    "Use it on your next order — it never expires and works "
                    "on every plan. Tap <b>Tirupati Wallet</b> in the menu to see it."
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[make_btn("💳 Tirupati Wallet", callback_data="wallet", style="primary"),
                      make_btn("🛒 Browse Shop", callback_data="shop")]]
                ),
            )
        except Exception as err:
            log.warning("Cashback notify failed for %s: %s", ref, err)
    return result


async def _reverse_cashback_locked(od: dict) -> int:
    """Reverse credited cashback. Caller holds _order_action_lock."""
    if str(od.get("cashback_state") or "") != "credited":
        return 0
    amount = int(od.get("cashback_inr") or 0)
    if amount <= 0:
        return 0
    ref = str(od.get("ref") or "")
    before = get_user_credit(int(od["buyer_id"]))
    await db_adjust_credit(
        int(od["buyer_id"]), -amount, entry_type="cashback_reversal",
        order_ref=ref, campaign_id=str(od.get("cashback_campaign_id") or ""),
        note="Cashback reversed: order cancelled/refunded"
             + (f" (₹{amount - before} could not be recovered, balance was lower)"
                if before < amount else ""),
        idempotency_key=f"cashback_reversal:{ref}",
    )
    return amount


async def db_upsert_campaign(c: dict) -> dict:
    c = _campaign_defaults(dict(c))
    c["updated_at"] = time.time()
    if not c.get("created_at"):
        c["created_at"] = c["updated_at"]
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_campaigns (id, name, campaign_type, value,
                        starts_at, ends_at, scope_type, scope_value, announce,
                        announce_text, last_day_reminder, paused, announced_at,
                        last_day_sent_at, created_at, updated_at)
                    VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16)
                    ON CONFLICT (id) DO UPDATE SET
                        name=EXCLUDED.name, campaign_type=EXCLUDED.campaign_type,
                        value=EXCLUDED.value, starts_at=EXCLUDED.starts_at,
                        ends_at=EXCLUDED.ends_at, scope_type=EXCLUDED.scope_type,
                        scope_value=EXCLUDED.scope_value, announce=EXCLUDED.announce,
                        announce_text=EXCLUDED.announce_text,
                        last_day_reminder=EXCLUDED.last_day_reminder,
                        paused=EXCLUDED.paused, announced_at=EXCLUDED.announced_at,
                        last_day_sent_at=EXCLUDED.last_day_sent_at,
                        updated_at=EXCLUDED.updated_at
                    """,
                    c["id"], c["name"], c["campaign_type"], float(c["value"]),
                    float(c["starts_at"]), float(c["ends_at"]), c["scope_type"],
                    c["scope_value"], bool(c["announce"]), c["announce_text"],
                    bool(c["last_day_reminder"]), bool(c["paused"]),
                    float(c["announced_at"]), float(c["last_day_sent_at"]),
                    float(c["created_at"]), float(c["updated_at"]),
                )
        _campaigns_store[c["id"]] = c
        if _db_pool is None:
            _save_local_json()
    return c


async def db_delete_campaign(campaign_id: str) -> bool:
    async with _store_lock:
        if campaign_id not in _campaigns_store:
            return False
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute("DELETE FROM shop_campaigns WHERE id = $1", campaign_id)
        _campaigns_store.pop(campaign_id, None)
        if _db_pool is None:
            _save_local_json()
        return True


def campaign_results(c: dict) -> dict:
    orders = 0
    revenue = 0
    for od in _orders_store.values():
        created = float(od.get("created_at") or 0)
        if not (float(c["starts_at"]) <= created <= float(c["ends_at"])):
            continue
        if not _campaign_scope_matches(c, str(od.get("source") or ""),
                                       str(od.get("item_id") or ""), _order_cat(od)):
            continue
        if str(od.get("status") or "") in ("awaiting_payment", "cancelled",
                                           "rejected", "refunded"):
            continue
        orders += 1
        if od.get("status") == "delivered":
            revenue += int(od.get("amount_inr") or 0)
    cashback = sum(
        int(e["amount_inr"]) for e in _ledger_store
        if str(e.get("campaign_id") or "") == str(c["id"])
        and str(e.get("entry_type")) in ("cashback", "cashback_reversal")
    )
    return {"orders": orders, "revenue_inr": revenue, "cashback_issued_inr": cashback}


def serialize_campaign(c: dict) -> dict:
    row = dict(c)
    row["status"] = campaign_status(c)
    row["starts_ist"] = datetime.fromtimestamp(float(c["starts_at"]), tz=IST).strftime("%Y-%m-%dT%H:%M") if c.get("starts_at") else ""
    row["ends_ist"] = datetime.fromtimestamp(float(c["ends_at"]), tz=IST).strftime("%Y-%m-%dT%H:%M") if c.get("ends_at") else ""
    row.update(campaign_results(c))
    return row


async def check_campaign_announcements(bot=None) -> None:
    return  # Tirupati: no campaigns
async def _check_campaign_announcements_disabled(bot=None) -> None:
    """Post start / last-day channel announcements exactly once."""
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    target = get_channel_target()
    if notify_bot is None or target is None:
        return
    now = time.time()
    for c in list(_campaigns_store.values()):
        if not c.get("announce") or c.get("paused"):
            continue
        status = campaign_status(c, now)
        if status != "live":
            continue
        pct = float(c["value"])
        pct_s = str(int(pct)) if pct == int(pct) else str(pct)
        till = datetime.fromtimestamp(float(c["ends_at"]), tz=IST).strftime("%d %b %Y")
        jobs = []
        if not float(c.get("announced_at") or 0):
            jobs.append(("announced_at", False))
        if (c.get("last_day_reminder")
                and not float(c.get("last_day_sent_at") or 0)
                and 0 < float(c["ends_at"]) - now <= 86400):
            jobs.append(("last_day_sent_at", True))
        for field, is_last_day in jobs:
            # Claim first so a crash/retry can never double-post.
            claimed = dict(_campaigns_store.get(c["id"]) or c)
            if float(claimed.get(field) or 0):
                continue
            claimed[field] = now
            await db_upsert_campaign(claimed)
            custom = str(c.get("announce_text") or "").strip()
            if custom:
                text = escape(custom)
            elif is_last_day:
                text = (f"⏰ <b>Last day!</b> {escape(str(c.get('name') or 'Cashback offer'))}\n"
                        f"Get <b>{pct_s}% cashback in your Tirupati Wallet</b> on orders "
                        f"placed today. Offer ends {till}.")
            else:
                text = (f"🎉 <b>{escape(str(c.get('name') or 'Cashback offer'))}</b>\n"
                        f"Get <b>{pct_s}% cashback in your Tirupati Wallet</b> on every "
                        f"order till {till}. Cashback never expires and works on "
                        "your next order!")
            try:
                await notify_bot.send_message(
                    chat_id=target,
                    text=text + FULL_WIDTH_PAD,
                    parse_mode=ParseMode.HTML,
                    reply_markup=InlineKeyboardMarkup(
                        [[make_btn("🛒 Buy Now — Open Shop",
                                   url=bot_deep_link("shop"), style="success")]]
                    ),
                )
            except Exception as err:
                log.warning("Campaign announcement failed (%s): %s", c["id"], err)



async def allocate_order_ref() -> str:
    """Next TBD-YYYYMMDD-1001 number for today (IST), duplicate-safe."""
    day = _ist_day_str()
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "SELECT pg_advisory_xact_lock(hashtext($1))", f"tbd-order-{day}"
                    )
                    row = await conn.fetchrow(
                        "SELECT next_seq FROM shop_order_counters WHERE day = $1", day
                    )
                    seq = int(row["next_seq"]) if row else 1001
                    if not row:
                        refs = await conn.fetch(
                            "SELECT ref FROM shop_orders WHERE ref LIKE $1", f"TBD-{day}-%"
                        )
                        for r in refs:
                            parsed = _order_seq_of(str(r["ref"]))
                            if parsed:
                                seq = max(seq, parsed[1] + 1)
                    await conn.execute(
                        """
                        INSERT INTO shop_order_counters (day, next_seq) VALUES ($1, $2)
                        ON CONFLICT (day) DO UPDATE SET next_seq = EXCLUDED.next_seq
                        """,
                        day, seq + 1,
                    )
                    return _format_order_ref(day, seq)
        seq = 1001
        try:
            seq = max(seq, int(_settings_store.get(f"order_counter_{day}") or 1001))
        except (TypeError, ValueError):
            pass
        for od in _orders_store.values():
            parsed = _order_seq_of(str(od.get("ref") or ""))
            if parsed and parsed[0] == day:
                seq = max(seq, parsed[1] + 1)
        _settings_store[f"order_counter_{day}"] = str(seq + 1)
        try:
            _save_local_json()
        except OSError:
            pass
        return _format_order_ref(day, seq)


def search_orders(
    query: str = "",
    status: str = "",
    method: str = "",
    date_day: str = "",
    limit: int = 50,
    include_owner: bool = False,
) -> list[dict]:
    """Search loaded orders by number/tail/legacy ref/buyer/item + filters.

    Owner/test orders are hidden unless include_owner (panel toggle).
    """
    q = str(query or "").strip().lower()
    q_compact = q.replace(" ", "")
    rows = []
    for od in _orders_store.values():
        if not include_owner and is_owner_order(od):
            continue
        if status and str(od.get("status") or "") != status:
            continue
        if method and str(od.get("method") or "").upper() != method.upper():
            continue
        if date_day:
            day = _ist_day_str(float(od.get("created_at") or 0) or None)
            if day != date_day.replace("-", ""):
                continue
        if q:
            ref = str(od.get("ref") or "")
            legacy = str(od.get("legacy_ref") or "")
            parsed = _order_seq_of(ref)
            tail = str(parsed[1]) if parsed else ""
            hay = " ".join([
                ref.lower(), legacy.lower(),
                str(od.get("buyer_name") or "").lower(),
                str(od.get("buyer_username") or "").lower().lstrip("@"),
                str(od.get("buyer_id") or ""),
                str(od.get("item_name") or "").lower(),
            ])
            if not (
                q_compact in ref.lower()
                or (legacy and q_compact == legacy.lower())
                or (q.isdigit() and q == tail)
                or q in hay
            ):
                continue
        rows.append(od)
    rows.sort(key=lambda o: float(o.get("created_at") or 0), reverse=True)
    return rows[: max(1, int(limit))]


def find_order(query: str) -> dict | None:
    rows = search_orders(query, limit=5)
    q = str(query or "").strip().upper()
    for od in rows:
        if str(od.get("ref") or "").upper() == q:
            return od
    return rows[0] if len(rows) == 1 else None


async def confirm_payment(ref: str, via: str = "admin_manual") -> bool:
    """Single payment-confirmation gate.

    Today only the admin Approve tap calls this. A future payment
    gateway webhook will call the same gate, so everything after it
    (credit deduction, delivery, chat, reports) stays unchanged.
    Deducts reserved store credit exactly once.
    """
    async with _order_action_lock:
        od = _orders_store.get(ref)
        if not od or od.get("status") in FINAL_ORDER_STATUSES:
            return False
        if float(od.get("payment_confirmed_at") or 0) > 0:
            return True
        updated = dict(od)
        reserved = max(0, int(od.get("credit_reserved_inr") or 0))
        if od.get("credit_state") == "reserved" and reserved > 0:
            await db_adjust_credit(
                int(od["buyer_id"]), -reserved, entry_type="spend",
                order_ref=ref, note=f"Paid for {od.get('item_name') or 'order'}",
                idempotency_key=f"spend:{ref}",
            )
            updated["credit_state"] = "deducted"
        updated["payment_confirmed_at"] = time.time()
        updated["payment_confirmed_via"] = via
        updated["updated_at"] = time.time()
        await db_upsert_order(updated)
        return True


async def cancel_order_with_credit(
    ref: str, reason_code: str = "other", bot=None, notify_buyer: bool = True
) -> dict:
    """Close an order: cancelled by admin, full value back as store credit.

    Once-only and double-tap safe. Orders still awaiting payment close
    with no credit (nothing was paid) and any credit reservation is
    released. For paid orders the buyer ends up with the full order
    amount in credit: a not-yet-deducted reservation is released and
    only the remaining cash part is newly credited.
    """
    reason_code = reason_code if reason_code in CANCEL_REASONS else "other"
    async with _order_action_lock:
        od = _orders_store.get(ref)
        if not od:
            return {"ok": False, "error": "Order not found."}
        status = str(od.get("status") or "")
        if status in FINAL_ORDER_STATUSES:
            return {"ok": False, "error": f"Order already {status}."}
        if status not in CANCELLABLE_ORDER_STATUSES:
            return {"ok": False, "error": f"Order in status {status} cannot be cancelled."}
        buyer_id = int(od["buyer_id"])
        amount = max(0, int(od.get("amount_inr") or 0))
        reserved = max(0, int(od.get("credit_reserved_inr") or 0))
        issued = 0
        if status == "awaiting_payment":
            issued = 0
        elif od.get("credit_state") == "reserved":
            issued = max(0, amount - reserved)
        else:
            issued = amount
        await _reverse_cashback_locked(od)
        new_bal = get_user_credit(buyer_id)
        if issued > 0:
            new_bal = await db_adjust_credit(
                buyer_id, issued, entry_type="refund", order_ref=ref,
                note=f"Cancelled order refund ({CANCEL_REASONS[reason_code]})",
                idempotency_key=f"refund:{ref}",
            )
        if od.get("credit_state") == "reserved" and reserved > 0:
            await record_wallet_event(
                buyer_id, "reservation_release", order_ref=ref,
                note=f"Reserved ₹{reserved} released (order cancelled)",
                idempotency_key=f"release:{ref}",
            )
            new_bal = get_user_credit(buyer_id)
        updated = dict(od)
        updated["status"] = "cancelled" if status == "awaiting_payment" else "refunded"
        updated["chat_active"] = False
        updated["chat_stage"] = "cancelled"
        updated["cancel_reason"] = reason_code
        updated["credit_issued_inr"] = issued
        if od.get("credit_state") == "reserved":
            updated["credit_state"] = "released"
        updated["updated_at"] = time.time()
        await db_upsert_order(updated)
        result = {
            "ok": True, "ref": ref, "buyer_id": buyer_id, "amount_inr": amount,
            "credit_issued_inr": issued, "new_balance": new_bal,
            "reason": reason_code, "status": updated["status"],
            "item_name": str(od.get("item_name") or ""),
        }
    if notify_buyer and bot is not None and status != "awaiting_payment":
        try:
            await bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>Order Cancelled — Added to Tirupati Wallet</b>\n"
                    f"Order: <code>{escape(ref)}</code>\n"
                    f"Plan: <b>{escape(clip(result['item_name'], 100))}</b>\n"
                    f"Reason: {escape(CANCEL_REASONS[reason_code])}\n\n"
                    f"💳 Added to Tirupati Wallet: <b>₹{issued}</b>"
                    + (f" (your reserved credit was also released)" if reserved and od.get("credit_state") == "reserved" else "")
                    + f"\nTirupati Wallet balance: <b>₹{new_bal}</b>\n\n"
                    "You can use this Tirupati Wallet balance on your next order — it will be offered "
                    "automatically at payment. Contact support if you need help."
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(
                    [[make_btn("🛒 Browse Shop", callback_data="shop", style="primary")], contact_buttons()]
                ),
            )
        except Exception as err:
            log.warning("Could not notify buyer %s of cancellation: %s", buyer_id, err)
    return result


def get_setting(key: str, default: str = "") -> str:
    return _settings_store.get(key, default)


def get_bool_setting(key: str, default: bool = True) -> bool:
    val = _settings_store.get(key)
    if val is None or val == "":
        return default
    return val.lower() in ("1", "true", "yes", "on")


async def db_set_setting(key: str, val: str) -> None:
    sval = str(val)
    async with _store_lock:
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    """
                    INSERT INTO shop_settings (k, v) VALUES ($1, $2)
                    ON CONFLICT (k) DO UPDATE SET v = EXCLUDED.v
                    """,
                    key,
                    sval,
                )
        _settings_store[key] = sval
        if _db_pool is None:
            _save_local_json()



# === UPDATE 3: renewal reminders, abandoned recovery, reviews,
# === buyer details, price-change posts, #nobtn, owner-order hiding ===
# All state lives in additive order/item/user fields + settings, so
# rolling back to bot_wallet_campaign.py simply ignores them.

RENEWAL_THRESHOLDS = (7, 3, 1)
DESCRIPTION_LIMIT = 4000
PRICE_POST_MIN_CHANGE_INR = 50


def is_owner_order(od: dict) -> bool:
    try:
        return int(od.get("buyer_id") or 0) == int(ADMIN_ID)
    except (TypeError, ValueError):
        return False


def parse_validity_days(text: str) -> int:
    """Parse '1M', '6M', '12m', '1Y', '2 Years', '1 Yr', '1 Month',
    '30 Days', '2 Weeks' into days (month=30, year=365). 0 = unknown."""
    t = str(text or "").strip().lower()
    if not t or "lifetime" in t or "life time" in t:
        return 0
    # First explicit duration in the text wins, so "12m ... Warranty 6H"
    # and "1Y (12 Months)" do not double-count.
    m = re.search(
        r"(\d+)\s*(years?|yrs?|y|months?|mons?|m|weeks?|w|days?|d)\b", t
    )
    if not m:
        return 0
    n = int(m.group(1))
    if n <= 0 or n > 600:
        return 0
    unit = m.group(2)
    if unit.startswith("y"):
        return n * 365
    if unit.startswith("m"):
        return n * 30
    if unit.startswith("w"):
        return n * 7
    return n


def item_validity_days(it: dict | None, fallback_name: str = "") -> int:
    """Panel validity_days override > validity text > item name."""
    if it:
        try:
            override = int(it.get("validity_days") or 0)
        except (TypeError, ValueError):
            override = 0
        if override > 0:
            return override
        days = parse_validity_days(str(it.get("validity") or ""))
        if days:
            return days
        return parse_validity_days(str(it.get("name") or fallback_name or ""))
    return parse_validity_days(fallback_name)


def compute_expiry(delivered_at: float, validity_days: int) -> float:
    if not delivered_at or not validity_days:
        return 0.0
    return float(delivered_at) + int(validity_days) * 86400


def _apply_expiry_on_delivery(updated: dict) -> None:
    it = _items_store.get((str(updated.get("source") or ""),
                            str(updated.get("item_id") or "")))
    days = item_validity_days(it, str(updated.get("item_name") or ""))
    if days:
        updated["validity_days"] = days
        updated["expires_at"] = compute_expiry(
            float(updated.get("delivered_at") or time.time()), days)


async def backfill_update3() -> int:
    """Idempotent startup backfill: expiry for already-delivered orders
    where validity is parseable, plus the review-prompt cutoff so old
    orders are never spammed for a review after the upgrade."""
    changed = 0
    if not get_setting("update3_review_cutoff"):
        try:
            await db_set_setting("update3_review_cutoff", str(time.time()))
        except Exception:
            _settings_store["update3_review_cutoff"] = str(time.time())
    for od in list(_orders_store.values()):
        if od.get("status") != "delivered":
            continue
        if float(od.get("expires_at") or 0) > 0:
            continue
        delivered_at = float(od.get("delivered_at") or od.get("created_at") or 0)
        if not delivered_at:
            continue
        it = _items_store.get((str(od.get("source") or ""),
                                str(od.get("item_id") or "")))
        days = item_validity_days(it, str(od.get("item_name") or ""))
        if not days:
            continue
        updated = dict(od)
        updated["validity_days"] = days
        updated["expires_at"] = compute_expiry(delivered_at, days)
        await db_upsert_order(updated)
        changed += 1
    if changed:
        log.info("Update 3: backfilled expiry for %s delivered orders", changed)
    return changed


def reminders_opted_out(user_id: int) -> bool:
    u = _users_store.get(int(user_id))
    return bool(u and u.get("reminders_opt_out"))


async def set_reminders_opt_out(user_id: int, opt_out: bool) -> None:
    uid = int(user_id)
    if uid not in _users_store:
        record_user(uid)
    _users_store[uid]["reminders_opt_out"] = bool(opt_out)
    await db_upsert_user(uid)


def reminders_toggle_btn(user_id: int):
    if reminders_opted_out(user_id):
        return make_btn("🔔 Turn Renewal Reminders ON", callback_data="remind_on")
    return make_btn("🔕 Turn Renewal Reminders OFF", callback_data="remind_off")


def renewal_threshold_due(od: dict, now: float | None = None) -> int | None:
    """Smallest 7/3/1 threshold now due and not yet sent, else None.

    If several thresholds are already passed (e.g. backfilled order),
    only the most urgent one is sent; the rest are marked sent too.
    """
    if od.get("status") != "delivered":
        return None
    expires_at = float(od.get("expires_at") or 0)
    if not expires_at:
        return None
    now = float(now or time.time())
    seconds_left = expires_at - now
    if seconds_left <= 0:
        return None
    sent = {x for x in str(od.get("renewal_sent") or "").split(",") if x}
    due = [t for t in RENEWAL_THRESHOLDS if seconds_left <= t * 86400]
    if not due:
        return None
    threshold = min(due)
    if str(threshold) in sent:
        return None
    return threshold


def build_renewal_text(od: dict, threshold: int) -> str:
    it = _items_store.get((str(od.get("source") or ""),
                            str(od.get("item_id") or "")))
    price = int((it or {}).get("price_inr") or od.get("amount_inr") or 0)
    expiry_s = datetime.fromtimestamp(
        float(od.get("expires_at") or 0), tz=IST).strftime("%d %b %Y")
    day_word = "day" if threshold == 1 else "days"
    return (
        f"⏰ <b>Your plan expires in {threshold} {day_word}!</b>\n\n"
        f"📦 Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n"
        f"📅 Expiry date: <b>{expiry_s}</b>\n"
        f"💰 Renewal price today: <b>₹{price}</b>\n"
        f"💳 Your Tirupati Wallet balance: <b>₹{get_user_credit(int(od.get('buyer_id') or 0))}</b>\n\n"
        "Tap <b>Renew Now</b> to continue without a break."
    )


async def check_renewal_reminders(bot=None, now: float | None = None) -> int:
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is None:
        return 0
    now = float(now or time.time())
    sent_count = 0
    for od in list(_orders_store.values()):
        threshold = renewal_threshold_due(od, now)
        if threshold is None:
            continue
        buyer_id = int(od.get("buyer_id") or 0)
        if not buyer_id or is_owner_order(od) or reminders_opted_out(buyer_id):
            continue
        # Claim every passed threshold first: once-only even on crash.
        claimed = dict(od)
        sent = {x for x in str(od.get("renewal_sent") or "").split(",") if x}
        sent.update(str(t) for t in RENEWAL_THRESHOLDS if t >= threshold)
        claimed["renewal_sent"] = ",".join(sorted(sent, key=int, reverse=True))
        claimed["updated_at"] = now
        await db_upsert_order(claimed)
        markup = InlineKeyboardMarkup([
            [make_btn("🔁 Renew Now",
                      callback_data=f"buy:{od.get('source')}:{od.get('item_id')}",
                      style="success")],
            [make_btn("🔕 Stop Renewal Reminders", callback_data="remind_off")],
        ])
        try:
            await notify_bot.send_message(
                chat_id=buyer_id, text=build_renewal_text(claimed, threshold),
                parse_mode=ParseMode.HTML, reply_markup=markup)
            sent_count += 1
        except Exception as err:
            log.warning("Renewal reminder failed for %s: %s", od.get("ref"), err)
    return sent_count


def upcoming_expiries(limit: int = 50, now: float | None = None) -> list[dict]:
    now = float(now or time.time())
    rows = []
    for od in _orders_store.values():
        if od.get("status") != "delivered" or is_owner_order(od):
            continue
        expires_at = float(od.get("expires_at") or 0)
        if not expires_at or expires_at < now - 86400:
            continue
        row = dict(od)
        row["days_left"] = max(0, int((expires_at - now) // 86400))
        rows.append(row)
    rows.sort(key=lambda o: float(o.get("expires_at") or 0))
    return rows[:limit]


# --- Abandoned checkout recovery ---
def abandoned_reminder_hours() -> float:
    try:
        return max(0.5, float(get_setting("abandoned_reminder_hours", "3") or 3))
    except (TypeError, ValueError):
        return 3.0


def abandoned_eligible(od: dict, now: float | None = None) -> bool:
    """One gentle nudge for orders stuck at awaiting_payment.

    'submitted' orders already have proof with the admin, so they are
    never nudged. Cap: not older than 7 days (no ancient-order spam).
    """
    now = float(now or time.time())
    if od.get("status") != "awaiting_payment":
        return False
    if float(od.get("abandoned_reminded_at") or 0) > 0:
        return False
    buyer_id = int(od.get("buyer_id") or 0)
    if not buyer_id or is_owner_order(od) or reminders_opted_out(buyer_id):
        return False
    created = float(od.get("created_at") or 0)
    if not created:
        return False
    age = now - created
    if age < abandoned_reminder_hours() * 3600 or age > 7 * 86400:
        return False
    # Max 1 recovery reminder per user per IST day.
    today = _ist_day_str(now)
    for other in _orders_store.values():
        if int(other.get("buyer_id") or 0) != buyer_id:
            continue
        reminded = float(other.get("abandoned_reminded_at") or 0)
        if reminded and _ist_day_str(reminded) == today:
            return False
    return True


async def check_abandoned_recovery(bot=None, now: float | None = None) -> int:
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is None:
        return 0
    now = float(now or time.time())
    sent_count = 0
    for od in list(_orders_store.values()):
        if not abandoned_eligible(od, now):
            continue
        claimed = dict(od)
        claimed["abandoned_reminded_at"] = now
        claimed["updated_at"] = now
        await db_upsert_order(claimed)
        markup = InlineKeyboardMarkup([
            [make_btn("💳 Complete My Payment",
                      callback_data=f"resume_pay:{od.get('ref')}", style="success")],
            [make_btn("🔕 Stop Reminders", callback_data="remind_off")],
        ])
        try:
            await notify_bot.send_message(
                chat_id=int(od["buyer_id"]),
                text=(
                    "👋 <b>Your order is still waiting!</b>\n\n"
                    f"📦 Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n"
                    f"💰 Amount: <b>₹{int(od.get('amount_inr') or 0)}</b>\n"
                    f"Order: <code>{escape(str(od.get('ref') or ''))}</code>\n\n"
                    "Tap below to reopen the payment screen and finish in "
                    "a minute. No hurry if you changed your mind — this is "
                    "the only reminder for this order."
                ),
                parse_mode=ParseMode.HTML, reply_markup=markup)
            sent_count += 1
        except Exception as err:
            log.warning("Abandoned reminder failed for %s: %s", od.get("ref"), err)
    return sent_count


# --- Post-delivery reviews ---
def review_prompt_eligible(od: dict, now: float | None = None) -> bool:
    return False  # Tirupati: reviews off
def _review_prompt_eligible_disabled(od: dict, now: float | None = None) -> bool:
    if od.get("status") != "delivered" or is_owner_order(od):
        return False
    if str(od.get("review_state") or "") not in ("", "pending"):
        return False
    if int(od.get("review_rating") or 0) > 0:
        return False
    try:
        cutoff = float(get_setting("update3_review_cutoff") or 0)
    except (TypeError, ValueError):
        cutoff = 0.0
    delivered_at = float(od.get("delivered_at") or 0)
    return bool(delivered_at and delivered_at >= cutoff)


async def check_review_prompts(bot=None, now: float | None = None) -> int:
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is None:
        return 0
    now = float(now or time.time())
    sent_count = 0
    for od in list(_orders_store.values()):
        # Delayed channel post for 4-5 star reviews whose buyer never
        # answered the optional text step (30-minute grace).
        if (str(od.get("review_state") or "") == "rated"
                and int(od.get("review_rating") or 0) >= 4
                and not float(od.get("review_posted_at") or 0)
                and now - float(od.get("review_at") or 0) > 1800):
            await maybe_post_review_to_channel(notify_bot, str(od.get("ref") or ""))
            continue
        if not review_prompt_eligible(od, now):
            continue
        claimed = dict(od)
        claimed["review_state"] = "asked"
        claimed["updated_at"] = now
        await db_upsert_order(claimed)
        ref = str(od.get("ref") or "")
        markup = InlineKeyboardMarkup([
            [make_btn(f"⭐{n}", callback_data=f"review:{ref}:{n}")
             for n in (1, 2, 3, 4, 5)],
            [make_btn("Skip", callback_data=f"review_skip:{ref}")],
        ])
        try:
            await notify_bot.send_message(
                chat_id=int(od["buyer_id"]),
                text=(
                    "🙏 <b>How was your experience?</b>\n\n"
                    f"📦 <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n"
                    "Tap a star rating — it takes 2 seconds and helps us a lot."
                ),
                parse_mode=ParseMode.HTML, reply_markup=markup)
            sent_count += 1
        except Exception as err:
            log.warning("Review prompt failed for %s: %s", ref, err)
    return sent_count


def review_first_name(od: dict) -> str:
    clean = re.sub(r"\s+", " ", str(od.get("buyer_name") or "").strip())
    first = clean.split(" ")[0] if clean else ""
    return clip(first, 20) if first else "Customer"


def review_channel_eligible(od: dict) -> bool:
    return bool(
        int(od.get("review_rating") or 0) >= 4
        and get_bool_setting("ch_review_posts", True)
        and not float(od.get("review_posted_at") or 0)
        and not is_owner_order(od)
        and get_channel_target() is not None
    )


def build_review_channel_text(od: dict) -> str:
    stars = "⭐" * int(od.get("review_rating") or 0)
    lines = [
        f"{stars} <b>Customer Review — {int(od.get('review_rating') or 0)}/5</b>",
        "",
        f"📦 <b>{escape(clip(str(od.get('item_name') or ''), 90))}</b>",
    ]
    text = str(od.get("review_text") or "").strip()
    if text:
        lines.append(f"“{escape(clip(text, 300))}”")
    lines.append(f"— {escape(review_first_name(od))} (verified buyer)")
    lines.append("\n<i>Trusted digital plans since 2020</i>")
    return "\n".join(lines) + FULL_WIDTH_PAD


async def maybe_post_review_to_channel(bot, ref: str) -> bool:
    od = _orders_store.get(ref)
    if not od or not review_channel_eligible(od):
        return False
    claimed = dict(od)
    claimed["review_posted_at"] = time.time()
    await db_upsert_order(claimed)
    markup = InlineKeyboardMarkup([[
        make_btn("🛒 Buy Now", url=item_deep_link(
            str(od.get("source") or "m"), str(od.get("item_id") or "")),
            style="success")]])
    try:
        await bot.send_message(
            chat_id=get_channel_target(),
            text=build_review_channel_text(claimed),
            parse_mode=ParseMode.HTML, reply_markup=markup)
        return True
    except Exception as err:
        log.warning("Review channel post failed for %s: %s", ref, err)
        return False


def reviews_list(limit: int = 50) -> list[dict]:
    rows = [dict(o) for o in _orders_store.values()
            if int(o.get("review_rating") or 0) > 0]
    rows.sort(key=lambda o: float(o.get("review_at") or 0), reverse=True)
    return rows[:limit]


# --- Buyer details collection (never OTP / password) ---
def validate_email(raw: str) -> str:
    val = str(raw or "").strip().lower()
    if len(val) > 120 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", val):
        return ""
    return val


def validate_indian_mobile(raw: str) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and digits[0] in "6789":
        return digits
    return ""


def validate_buyer_detail(needs: str, raw: str) -> tuple[str, str]:
    """Returns (kind, cleaned) where kind is email/mobile, or ('','')."""
    if needs == "email":
        val = validate_email(raw)
        return ("email", val) if val else ("", "")
    if needs == "mobile":
        val = validate_indian_mobile(raw)
        return ("mobile", val) if val else ("", "")
    if needs == "email_or_mobile":
        val = validate_email(raw)
        if val:
            return ("email", val)
        val = validate_indian_mobile(raw)
        if val:
            return ("mobile", val)
    return ("", "")


def buyer_details_prompt_text(needs: str, ref: str, item_name: str) -> str:
    what = {"email": "your <b>Email ID</b>",
            "mobile": "your <b>10-digit Mobile Number</b>",
            "email_or_mobile": "your <b>Email ID or 10-digit Mobile Number</b>",
            }.get(needs, "your details")
    return (
        f"<b>One quick detail needed</b> (Ref: <code>{escape(ref)}</code>)\n"
        f"Plan: <b>{escape(clip(item_name, 100))}</b>\n\n"
        f"Please reply with {what} for activation.\n"
        "<i>Your payment is already submitted — this does not delay "
        "approval. Never share an OTP or password here.</i>"
    )


def buyer_details_line(od: dict) -> str:
    """Admin-facing details line for approval / order cards."""
    email = str(od.get("buyer_email") or "").strip()
    mobile = str(od.get("buyer_mobile") or "").strip()
    legacy = str(od.get("buyer_details") or "").strip()
    if email or mobile:
        bits = []
        if email:
            bits.append(f"Email: <code>{escape(email)}</code>")
        if mobile:
            bits.append(f"Mobile: <code>{escape(mobile)}</code>")
        return "Details: " + " · ".join(bits)
    state = str(od.get("details_state") or "none")
    needs = str(od.get("details_needed") or "none")
    if state == "pending" and needs != "none":
        label = {"email": "email", "mobile": "mobile number",
                 "email_or_mobile": "email / mobile"}.get(needs, needs)
        return (f"Details: ⏳ pending ({escape(label)}) — "
                "you can approve now, details will follow here")
    if state == "skipped":
        return "Details: skipped by buyer"
    if legacy and legacy != "Not provided":
        return f"Details: <code>{escape(clip(legacy, 220))}</code>"
    return ""


async def maybe_prompt_buyer_details(context, user_id: int, order: dict) -> bool:
    """After proof is submitted. Non-blocking: approval never waits."""
    ref = str(order.get("ref") or "")
    od = _orders_store.get(ref) or {}
    needs = str(od.get("details_needed") or order.get("needs_details") or "none")
    if needs not in NEEDS_DETAILS_VALUES or needs == "none":
        return False
    if str(od.get("details_state") or "") == "received":
        return False
    context.user_data["awaiting_buyer_details"] = {"ref": ref, "needs": needs}
    markup = InlineKeyboardMarkup([[
        make_btn("Skip for Now", callback_data=f"bdet_skip:{ref}")]])
    try:
        await context.bot.send_message(
            chat_id=int(user_id),
            text=buyer_details_prompt_text(
                needs, ref, str(od.get("item_name") or order.get("name") or "")),
            parse_mode=ParseMode.HTML, reply_markup=markup)
        return True
    except Exception as err:
        log.warning("Buyer details prompt failed for %s: %s", ref, err)
        return False


# --- Price-change channel posts (manual panel edits only) ---
def price_change_eligible(old_price: int, new_price: int, item: dict,
                          manual: bool = True,
                          now: float | None = None) -> bool:
    if not manual:
        return False
    if not get_bool_setting("ch_price_posts", True):
        return False
    if abs(int(new_price) - int(old_price)) < PRICE_POST_MIN_CHANGE_INR:
        return False
    if not item.get("in_stock", True) or not item.get("enabled", True):
        return False
    if get_channel_target() is None:
        return False
    now = float(now or time.time())
    posted = float(item.get("price_posted_at") or 0)
    if posted and _ist_day_str(posted) == _ist_day_str(now):
        return False
    return True


def build_price_change_text(item: dict, old_price: int, new_price: int) -> str:
    name = escape(clip(str(item.get("name") or ""), 100))
    if new_price < old_price:
        return (
            f"🔥 <b>PRICE SLASHED!</b>\n\n📦 <b>{name}</b>\n"
            f"💰 <s>₹{int(old_price)}</s> → <b>₹{int(new_price)}</b> "
            f"(you save ₹{int(old_price) - int(new_price)})\n\n"
            "👇 Tap <b>Buy Now</b> to grab this price!"
        )
    return (
        f"📈 <b>PRICE REVISED</b>\n\n📦 <b>{name}</b>\n"
        f"💰 <s>₹{int(old_price)}</s> → <b>₹{int(new_price)}</b>\n\n"
        "👇 Tap <b>Buy Now</b> to order at the latest price."
    )


async def maybe_post_price_change(bot, old_price: int, item: dict,
                                  manual: bool = True) -> bool:
    new_price = int(item.get("price_inr") or 0)
    if bot is None or not price_change_eligible(old_price, new_price, item, manual):
        return False
    # Claim today's slot first (cooldown), then post.
    claimed = dict(item)
    claimed["price_posted_at"] = time.time()
    await db_upsert_item(claimed)
    markup = InlineKeyboardMarkup([[
        make_btn(f"🛒 Buy Now — ₹{new_price}", url=item_deep_link(
            str(item.get("source") or "m"), str(item.get("item_id") or "")),
            style="success")]])
    try:
        await bot.send_message(
            chat_id=get_channel_target(),
            text=build_price_change_text(item, old_price, new_price) + FULL_WIDTH_PAD,
            parse_mode=ParseMode.HTML, reply_markup=markup)
        return True
    except Exception as err:
        log.warning("Price-change post failed: %s", err)
        return False


# --- #nobtn handling ---
def has_nobtn(text: str) -> bool:
    return bool(re.search(r"#nobtn\b", str(text or ""), flags=re.IGNORECASE))


def strip_nobtn(text: str) -> str:
    cleaned = re.sub(r"#nobtn\b", "", str(text or ""), flags=re.IGNORECASE)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def _nobtn_remembered_ids() -> set[str]:
    raw = get_setting("nobtn_msg_ids", "")
    return {x for x in raw.split(",") if x}


async def _remember_nobtn_msg(chat_id, message_id) -> None:
    ids = _nobtn_remembered_ids()
    ids.add(f"{chat_id}:{message_id}")
    # Keep the list bounded; oldest entries are simply dropped.
    await db_set_setting("nobtn_msg_ids", ",".join(sorted(ids)[-200:]))


_album_msgs: dict[str, list[tuple]] = {}
_album_nobtn_groups: set[str] = set()


async def check_update3_reminders(bot=None) -> None:
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is None:
        return
    await check_renewal_reminders(notify_bot)
    await check_abandoned_recovery(notify_bot)
    await check_review_prompts(notify_bot)


# === LOCAL KEY STOCK VAULT (shop_stock) ===
def get_vault_stats(source: str, item_id: str) -> dict[str, int]:
    iid = str(item_id)
    avail = 0
    sold = 0
    for row in _stock_store:
        if row.get("source") == source and str(row.get("item_id")) == iid:
            if row.get("status") == "available":
                avail += 1
            else:
                sold += 1
    return {"avail": avail, "sold": sold, "total": avail + sold}


def get_vault_rows(source: str, item_id: str) -> tuple[list[dict], list[dict]]:
    iid = str(item_id)
    avail: list[dict] = []
    sold: list[dict] = []
    for row in _stock_store:
        if row.get("source") == source and str(row.get("item_id")) == iid:
            if row.get("status") == "available":
                avail.append(dict(row))
            else:
                sold.append(dict(row))
    avail.sort(key=lambda r: int(r.get("id") or 0))
    sold.sort(key=lambda r: float(r.get("sold_at") or 0), reverse=True)
    return avail, sold


async def _set_item_in_stock_unlocked(source: str, item_id: str, in_stock: bool) -> dict | None:
    cur = _items_store.get((source, str(item_id)))
    if not cur:
        return None
    updated = dict(cur)
    updated["in_stock"] = bool(in_stock)
    updated["updated_at"] = time.time()
    if _db_pool is not None:
        async with _db_pool.acquire() as conn:
            await conn.execute(
                "UPDATE shop_items SET in_stock = $1, updated_at = $2 WHERE source = $3 AND item_id = $4",
                updated["in_stock"],
                updated["updated_at"],
                source,
                str(item_id),
            )
    _items_store[(source, str(item_id))] = updated
    if _db_pool is None:
        _save_local_json()
    return updated


async def db_add_stock_keys(source: str, item_id: str, raw_text: str) -> dict:
    global _stock_next_id
    iid = str(item_id)
    candidates: list[str] = []
    seen_batch: set[str] = set()
    dup_in_batch = 0
    for line in (raw_text or "").splitlines():
        val = line.strip()
        if not val:
            continue
        if len(val) > 500:
            val = val[:500]
        if val in seen_batch:
            dup_in_batch += 1
            continue
        seen_batch.add(val)
        candidates.append(val)

    if not candidates:
        st = get_vault_stats(source, iid)
        return {"added": 0, "skipped_dups": dup_in_batch, "avail": st["avail"], "sold": st["sold"], "restocked_item": None}

    now = time.time()
    added_count = 0
    skipped_dups = dup_in_batch
    restocked_item = None

    async with _store_lock:
        existing_vals = {
            str(r.get("secret_value") or "").strip()
            for r in _stock_store
            if r.get("source") == source and str(r.get("item_id")) == iid
        }
        to_insert: list[str] = []
        for val in candidates:
            if val in existing_vals:
                skipped_dups += 1
            else:
                to_insert.append(val)

        if _db_pool is not None and to_insert:
            async with _db_pool.acquire() as conn:
                for val in to_insert:
                    row = await conn.fetchrow(
                        """
                        INSERT INTO shop_stock (source, item_id, secret_value, status, order_ref, buyer_id, added_at, sold_at)
                        VALUES ($1, $2, $3, 'available', '', 0, $4, 0)
                        ON CONFLICT (source, item_id, secret_value) DO NOTHING
                        RETURNING id, source, item_id, secret_value, status, order_ref, buyer_id, added_at, sold_at
                        """,
                        source,
                        iid,
                        val,
                        now,
                    )
                    if row is not None:
                        _stock_store.append(dict(row))
                        added_count += 1
                    else:
                        skipped_dups += 1
        elif to_insert:
            for val in to_insert:
                rec = {
                    "id": _stock_next_id,
                    "source": source,
                    "item_id": iid,
                    "secret_value": val,
                    "status": "available",
                    "order_ref": "",
                    "buyer_id": 0,
                    "added_at": now,
                    "sold_at": 0.0,
                }
                _stock_next_id += 1
                _stock_store.append(rec)
                added_count += 1

        if added_count > 0:
            cur_item = _items_store.get((source, iid))
            if cur_item and not cur_item.get("in_stock", True):
                updated = await _set_item_in_stock_unlocked(source, iid, True)
                if updated and updated.get("enabled", True):
                    restocked_item = updated
            elif _db_pool is None:
                _save_local_json()

    st = get_vault_stats(source, iid)
    return {
        "added": added_count,
        "skipped_dups": skipped_dups,
        "avail": st["avail"],
        "sold": st["sold"],
        "restocked_item": restocked_item,
    }


async def db_delete_stock_key(stock_id: int, source: str, item_id: str) -> tuple[bool, str]:
    iid = str(item_id)
    async with _store_lock:
        target_idx = None
        for idx, row in enumerate(_stock_store):
            if int(row.get("id") or 0) == int(stock_id) and row.get("source") == source and str(row.get("item_id")) == iid:
                target_idx = idx
                break
        if target_idx is None:
            return False, "Key not found."
        if _stock_store[target_idx].get("status") != "available":
            return False, "Cannot delete an already-sold key (kept for order history)."
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                res = await conn.execute(
                    "DELETE FROM shop_stock WHERE id = $1 AND source = $2 AND item_id = $3 AND status = 'available'",
                    int(stock_id),
                    source,
                    iid,
                )
                if res.endswith("0"):
                    return False, "Key already sold or deleted."
        _stock_store.pop(target_idx)
        st = get_vault_stats(source, iid)
        if st["total"] > 0 and st["avail"] == 0:
            await _set_item_in_stock_unlocked(source, iid, False)
        elif _db_pool is None:
            _save_local_json()
    return True, "Deleted."


async def db_claim_stock_key(source: str, item_id: str, order_ref: str, buyer_id: int) -> dict | None:
    iid = str(item_id)
    now = time.time()
    async with _store_lock:
        claimed: dict | None = None
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                async with conn.transaction():
                    row = await conn.fetchrow(
                        """
                        WITH picked AS (
                            SELECT id FROM shop_stock
                            WHERE source = $1 AND item_id = $2 AND status = 'available'
                            ORDER BY id ASC
                            LIMIT 1
                            FOR UPDATE SKIP LOCKED
                        )
                        UPDATE shop_stock s
                        SET status = 'sold', order_ref = $3, buyer_id = $4, sold_at = $5
                        FROM picked
                        WHERE s.id = picked.id
                        RETURNING s.id, s.source, s.item_id, s.secret_value, s.status, s.order_ref, s.buyer_id, s.added_at, s.sold_at
                        """,
                        source,
                        iid,
                        str(order_ref),
                        int(buyer_id),
                        now,
                    )
                    if row is None:
                        return None
                    claimed = dict(row)
            for idx, r in enumerate(_stock_store):
                if int(r.get("id") or 0) == int(claimed["id"]):
                    _stock_store[idx] = dict(claimed)
                    break
            else:
                _stock_store.append(dict(claimed))
        else:
            for r in sorted(_stock_store, key=lambda x: int(x.get("id") or 0)):
                if r.get("source") == source and str(r.get("item_id")) == iid and r.get("status") == "available":
                    r["status"] = "sold"
                    r["order_ref"] = str(order_ref)
                    r["buyer_id"] = int(buyer_id)
                    r["sold_at"] = now
                    claimed = dict(r)
                    break
            if claimed is None:
                return None

        st = get_vault_stats(source, iid)
        if st["total"] > 0 and st["avail"] == 0:
            await _set_item_in_stock_unlocked(source, iid, False)
        elif _db_pool is None:
            _save_local_json()
        return claimed


async def db_claim_stock_keys(source: str, item_id: str, order_ref: str,
                              buyer_id: int, quantity: int) -> list[dict]:
    """Claim quantity keys all-or-none; release all if short."""
    claimed: list[dict] = []
    for _ in range(max(1, int(quantity or 1))):
        row = await db_claim_stock_key(source, item_id, order_ref, buyer_id)
        if row is None:
            for r in claimed:
                await db_release_stock_key(int(r["id"]))
            return []
        claimed.append(row)
    return claimed


async def db_release_stock_key(stock_id: int) -> None:
    async with _store_lock:
        target = None
        for r in _stock_store:
            if int(r.get("id") or 0) == int(stock_id):
                target = r
                break
        if _db_pool is not None:
            async with _db_pool.acquire() as conn:
                await conn.execute(
                    "UPDATE shop_stock SET status = 'available', order_ref = '', buyer_id = 0, sold_at = 0 WHERE id = $1",
                    int(stock_id),
                )
        if target is not None:
            target["status"] = "available"
            target["order_ref"] = ""
            target["buyer_id"] = 0
            target["sold_at"] = 0.0
            await _set_item_in_stock_unlocked(target["source"], str(target["item_id"]), True)
        elif _db_pool is None:
            _save_local_json()


def get_buyer_orders(buyer_id: int, limit: int = 8) -> list[dict]:
    rows = [od for od in _orders_store.values() if int(od["buyer_id"]) == int(buyer_id)]
    rows.sort(key=lambda x: float(x.get("created_at") or 0), reverse=True)
    return rows[:limit]


# === GENERAL HELPERS ===
def get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None or _http_client.is_closed:
        _http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(10.0, connect=4.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
            headers={"Authorization": f"Bearer {RESELLER_API_KEY}"},
        )
    return _http_client


def get_tg_http_client() -> httpx.AsyncClient:
    global _tg_http_client
    if _tg_http_client is None or _tg_http_client.is_closed:
        _tg_http_client = httpx.AsyncClient(
            timeout=httpx.Timeout(12.0, connect=4.0),
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _tg_http_client


def get_user_lock(user_id: int) -> asyncio.Lock:
    lock = _user_locks.get(user_id)
    if lock is None:
        if len(_user_locks) > 5000:
            _user_locks.clear()
        lock = asyncio.Lock()
        _user_locks[user_id] = lock
    return lock


def fire_and_forget(coro) -> None:
    task = asyncio.create_task(coro)
    _bg_tasks.add(task)

    def _done(t: asyncio.Task) -> None:
        _bg_tasks.discard(t)
        if not t.cancelled():
            exc = t.exception()
            if exc:
                log.warning("Background task error: %s", exc)

    task.add_done_callback(_done)


def make_order_ref() -> str:
    # Legacy random refs are no longer issued; new orders use
    # allocate_order_ref() -> TBD-YYYYMMDD-1001. Kept for compatibility.
    return "TBD-" + "".join(secrets.choice(REF_ALPHABET) for _ in range(4))


def delivery_label(mode: str) -> str:
    return "Auto" if mode == "auto" else "Manual"


def clean_text(text: str) -> str:
    if not text:
        return ""
    safe_lines = [line for line in text.splitlines() if "qamify" not in line.lower()]
    return "\n".join(safe_lines).strip()


def clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _visible_len(html_text: str) -> int:
    return len(unescape(re.sub(r"<[^>]+>", "", html_text)))


def _extract_qamify_image_url(product: dict | None) -> str:
    if not isinstance(product, dict):
        return ""
    for key in (
        "image_url",
        "image",
        "photo_url",
        "photo",
        "thumbnail_url",
        "thumbnail",
        "cover_url",
        "icon_url",
        "media_url",
    ):
        val = product.get(key)
        if isinstance(val, str):
            s = val.strip()
            if s.startswith(("https://", "http://")) and len(s) <= 500 and not any(ch.isspace() for ch in s):
                return s
        elif isinstance(val, dict):
            nested = val.get("url") or val.get("src")
            if isinstance(nested, str):
                s = nested.strip()
                if s.startswith(("https://", "http://")) and len(s) <= 500 and not any(ch.isspace() for ch in s):
                    return s
    return ""


def _valid_image_ref(val: str) -> bool:
    if not val:
        return True
    if val.startswith(("https://", "http://")):
        return len(val) <= 500 and not any(ch.isspace() for ch in val)
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{10,300}", val))


def is_api_item(name: str) -> bool:
    return bool(re.search(r"\bapi\b", name, re.IGNORECASE))


def is_in_stock(product: dict) -> bool:
    if product.get("stock_unlimited"):
        return True
    stock = product.get("stock")
    return stock is not None and int(stock) > 0


def stock_count_text(product: dict) -> str:
    if product.get("stock_unlimited"):
        return "In stock"
    stock = product.get("stock")
    if stock is None or int(stock) <= 0:
        return "Out"
    val = int(stock)
    return "In stock" if val > 999 else f"{val} left"


def is_qamify_available(product: dict, item_cfg: dict) -> bool:
    if not item_cfg.get("in_stock", True):
        return False
    if not is_in_stock(product):
        return False
    if item_cfg.get("delivery", "auto") == "auto":
        if product.get("delivery_type", "auto") != "auto":
            return False
        if product.get("customer_input_fields"):
            return False
        if int(product.get("min_qty") or 1) > 1:
            return False
    return True


def find_qr_path() -> str | None:
    global _qr_path_cache, _qr_path_checked
    if _qr_path_checked:
        return _qr_path_cache
    wanted = {name.lower() for name in QR_IMAGE_FILES}
    dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    seen: set[str] = set()
    for base_dir in dirs:
        if base_dir in seen:
            continue
        seen.add(base_dir)
        try:
            for fname in os.listdir(base_dir):
                if fname.lower() in wanted:
                    full = os.path.join(base_dir, fname)
                    if os.path.isfile(full):
                        _qr_path_cache = full
                        _qr_path_checked = True
                        return full
        except OSError:
            continue
    _qr_path_checked = True
    _qr_path_cache = None
    return None


def _valid_button_url(url: str) -> bool:
    url = str(url or "").strip()
    if not url or any(ch.isspace() for ch in url):
        return False
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https", "tg") and bool(parsed.netloc or parsed.path)


def contact_buttons() -> list[InlineKeyboardButton]:
    # Tirupati support is Telegram only.
    buttons = []
    if _valid_button_url(SUPPORT_TG_URL):
        buttons.append(make_btn("Telegram Support", url=SUPPORT_TG_URL.strip(), style="primary"))
    # Never return an empty keyboard row (Telegram rejects those too).
    return buttons or [make_btn("Home", callback_data="home")]


async def send_buyer_delivery(bot, buyer_id: int, html_text: str, *, ref: str = "") -> None:
    """Send delivery HTML; on any failure retry once as plain text, no buttons.

    Raises only if both attempts fail, so callers can release vault keys /
    open manual chat only after the plain retry also fails.
    """
    rows = contact_buttons()
    markup = InlineKeyboardMarkup([rows]) if rows else None
    try:
        await bot.send_message(
            chat_id=buyer_id, text=html_text,
            parse_mode=ParseMode.HTML, reply_markup=markup)
        return
    except Exception as first_err:
        log.warning(
            "Buyer delivery send failed ref=%s buyer=%s: %s: %s; retrying plain text",
            ref, buyer_id, type(first_err).__name__, first_err)
    plain = unescape(re.sub(r"<[^>]+>", "", html_text))
    try:
        await bot.send_message(chat_id=buyer_id, text=plain)
    except Exception as retry_err:
        log.warning(
            "Buyer delivery plain retry failed ref=%s buyer=%s: %s: %s",
            ref, buyer_id, type(retry_err).__name__, retry_err)
        raise


def find_logo_path() -> str | None:
    global _logo_path_cache, _logo_path_checked
    if _logo_path_checked:
        return _logo_path_cache
    wanted = {name.lower() for name in LOGO_IMAGE_FILES}
    dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    seen: set[str] = set()
    for base_dir in dirs:
        if base_dir in seen:
            continue
        seen.add(base_dir)
        try:
            for fname in os.listdir(base_dir):
                if fname.lower() in wanted:
                    full = os.path.join(base_dir, fname)
                    if os.path.isfile(full):
                        _logo_path_cache = full
                        _logo_path_checked = True
                        return full
        except OSError:
            continue
    _logo_path_checked = True
    _logo_path_cache = None
    return None


def find_shop_banner_path() -> str | None:
    global _shop_banner_path_cache, _shop_banner_path_checked
    if _shop_banner_path_checked:
        return _shop_banner_path_cache
    wanted = {name.lower() for name in SHOP_BANNER_FILES}
    dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    seen: set[str] = set()
    for base_dir in dirs:
        if base_dir in seen:
            continue
        seen.add(base_dir)
        try:
            for fname in os.listdir(base_dir):
                if fname.lower() in wanted:
                    full = os.path.join(base_dir, fname)
                    if os.path.isfile(full):
                        _shop_banner_path_cache = full
                        _shop_banner_path_checked = True
                        return full
        except OSError:
            continue
    _shop_banner_path_checked = True
    _shop_banner_path_cache = None
    return None


def find_welcome_banner_path() -> str | None:
    global _welcome_banner_path_cache, _welcome_banner_path_checked
    if _welcome_banner_path_checked:
        return _welcome_banner_path_cache
    wanted = {name.lower() for name in WELCOME_BANNER_FILES}
    dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    seen: set[str] = set()
    for base_dir in dirs:
        if base_dir in seen:
            continue
        seen.add(base_dir)
        try:
            for fname in os.listdir(base_dir):
                if fname.lower() in wanted:
                    full = os.path.join(base_dir, fname)
                    if os.path.isfile(full):
                        _welcome_banner_path_cache = full
                        _welcome_banner_path_checked = True
                        return full
        except OSError:
            continue
    _welcome_banner_path_checked = True
    _welcome_banner_path_cache = None
    return None


def find_product_banner_path() -> str | None:
    global _product_banner_path_cache, _product_banner_path_checked
    if _product_banner_path_checked:
        return _product_banner_path_cache
    wanted = {name.lower() for name in PRODUCT_BANNER_FILES}
    dirs = [os.path.dirname(os.path.abspath(__file__)), os.getcwd()]
    seen: set[str] = set()
    for base_dir in dirs:
        if base_dir in seen:
            continue
        seen.add(base_dir)
        try:
            for fname in os.listdir(base_dir):
                if fname.lower() in wanted:
                    full = os.path.join(base_dir, fname)
                    if os.path.isfile(full):
                        _product_banner_path_cache = full
                        _product_banner_path_checked = True
                        return full
        except OSError:
            continue
    _product_banner_path_checked = True
    _product_banner_path_cache = None
    return None


def clear_flow_state_ud(ud: dict) -> None:
    ud.pop("awaiting_proof", None)
    ud.pop("awaiting_details", None)
    ud.pop("awaiting_search", None)
    ud.pop("awaiting_item_photo", None)
    ud.pop("awaiting_item_icon", None)
    ud.pop("awaiting_sharecard_photo", None)
    ud.pop("awaiting_shop_banner", None)
    ud.pop("awaiting_welcome_banner", None)
    ud.pop("awaiting_product_banner", None)
    ud.pop("awaiting_stock_keys", None)
    ud.pop("awaiting_final_delivery", None)
    ud.pop("awaiting_complete_proof", None)
    ud.pop("awaiting_outbound_login", None)
    ud.pop("awaiting_outbound_otp", None)
    ud.pop("awaiting_outbound_idpass", None)
    ud.pop("awaiting_custom_msg", None)
    ud.pop("awaiting_buyer_details", None)
    ud.pop("awaiting_review_text", None)
    ud.pop("awaiting_custom_qty", None)


def clear_flow_state(context: ContextTypes.DEFAULT_TYPE) -> None:
    clear_flow_state_ud(context.user_data)


async def cleanup_msg(bot, chat_id: int, msg_id: int, delete_msg: bool = False) -> None:
    try:
        if delete_msg:
            await bot.delete_message(chat_id=chat_id, message_id=msg_id)
        else:
            await bot.edit_message_reply_markup(
                chat_id=chat_id, message_id=msg_id, reply_markup=None
            )
    except TelegramError:
        if delete_msg:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=msg_id, reply_markup=None
                )
            except TelegramError:
                pass


def pop_checkout_target_ud(ud: dict) -> tuple[int, int] | None:
    chat_id = ud.pop("last_checkout_chat_id", None)
    msg_id = ud.pop("last_checkout_msg_id", None)
    if chat_id and msg_id:
        return int(chat_id), int(msg_id)
    return None


def remember_checkout_msg_ud(ud: dict, message) -> None:
    if message:
        ud["last_checkout_chat_id"] = message.chat_id
        ud["last_checkout_msg_id"] = message.message_id


def pop_checkout_target(context: ContextTypes.DEFAULT_TYPE) -> tuple[int, int] | None:
    return pop_checkout_target_ud(context.user_data)


def remember_checkout_msg(context: ContextTypes.DEFAULT_TYPE, message) -> None:
    remember_checkout_msg_ud(context.user_data, message)




# === DEEP LINKS, CHANNEL AUTO-POSTS & DAILY SALES ACCOUNTING ===
def bot_deep_link(payload: str = "shop") -> str:
    uname = (_bot_username or BOT_USERNAME).lstrip("@")
    return f"https://t.me/{uname}?start={payload}"


def item_deep_link(source: str, item_id: str) -> str:
    return bot_deep_link(f"buy_{source}_{item_id}")


def item_webapp_url(source: str, item_id: str, ver: int = 0) -> str:
    base = f"{_external_url}/item/{source}/{item_id}"
    return f"{base}?v={int(ver)}" if ver else base


def verify_tg_init_data(init_data: str) -> dict | None:
    if not init_data or len(init_data) > 8192:
        return None
    try:
        pairs = urllib.parse.parse_qsl(init_data, keep_blank_values=True)
    except Exception:
        return None
    data_map: dict[str, str] = {}
    received_hash = ""
    for k, v in pairs:
        if k == "hash":
            received_hash = v
        else:
            data_map[k] = v
    if not received_hash or "auth_date" not in data_map or "user" not in data_map:
        return None
    try:
        auth_ts = int(data_map["auth_date"])
    except ValueError:
        return None
    now_ts = int(time.time())
    if auth_ts < now_ts - 86400 or auth_ts > now_ts + 300:
        return None
    check_str = "\n".join(f"{k}={data_map[k]}" for k in sorted(data_map.keys()))
    secret_key = hmac.new(b"WebAppData", BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    expected = hmac.new(secret_key, check_str.encode("utf-8"), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, received_hash):
        return None
    try:
        user = json.loads(data_map["user"])
        if not isinstance(user, dict) or not isinstance(user.get("id"), int) or user["id"] <= 0:
            return None
        return user
    except Exception:
        return None


def get_channel_target() -> int | str | None:
    raw = CHANNEL_ID.strip()
    if not raw:
        return None
    if raw.lstrip("-").isdigit():
        return int(raw)
    return raw if raw.startswith("@") else f"@{raw}"


def is_target_channel(chat) -> bool:
    target = get_channel_target()
    if target is None or chat is None:
        return False
    if isinstance(target, int):
        return int(chat.id) == target
    uname = f"@{chat.username}" if getattr(chat, "username", None) else ""
    return bool(uname and uname.lower() == target.lower())


def mask_buyer_name(name: str) -> str:
    clean = re.sub(r"\s+", " ", (name or "").strip())
    if not clean:
        return "Customer"
    first = clean.split(" ")[0]
    if len(first) <= 2:
        return first[0] + "***"
    return f"{first[0]}{'*' * min(4, len(first) - 2)}{first[-1]}"


def build_share_caption(info: dict, heading: str = "") -> str:
    lines: list[str] = []
    if heading:
        lines.append(f"<b>{escape(heading)}</b>")
    lines.append(f"<b>{escape(info['name'])}</b>")

    meta = f"💰 <b>₹{info['price_inr']}</b> · ⚡ {delivery_label(info['delivery'])}"
    spec_val = (
        str(info.get("devices") or "").strip()
        or str(info.get("validity") or "").strip()
        or str(info.get("account_type") or "").strip()
    )
    if spec_val:
        meta += f" · 📱 {escape(clip(spec_val, 36))}"
    lines.append(meta)

    raw_desc = str(info.get("desc") or "").strip()
    if raw_desc:
        # Split by newline or sentence boundary (period followed by space)
        pts: list[str] = []
        for ln in raw_desc.splitlines():
            for seg in re.split(r"(?<=\.)\s+", ln.strip()):
                s = re.sub(r"^(?:[•\-*·🔹•]+\s*)+", "", seg).strip().rstrip(".")
                if s:
                    pts.append(s)
        if pts:
            for p in pts[:6]:
                lines.append(f"• {escape(clip(p, 80))}")
        else:
            lines.append("• Active digital plan")
    else:
        lines.append("• Active digital plan")
        lines.append("• Ready for delivery")

    lines.append("👇 Tap <b>Buy Now</b> below to order")
    return "\n".join(lines)


async def send_item_share_card(
    bot,
    chat_id: int | str,
    info: dict,
    heading: str = "",
) -> bool:
    caption = build_share_caption(info, heading=heading)
    url = item_deep_link(info["source"], info["id"])
    markup = InlineKeyboardMarkup(
        [[make_btn(f"🛒 Buy Now — ₹{info['price_inr']}", url=url, style="success")]]
    )
    photo_src = str(info.get("image_url") or "").strip()
    if photo_src:
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=photo_src,
                caption=caption[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            return True
        except TelegramError as err:
            log.warning("Share/channel photo failed for %s:%s: %s", info["source"], info["id"], err)
    try:
        await bot.send_message(
            chat_id=chat_id,
            text=caption + FULL_WIDTH_PAD,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        return True
    except TelegramError as err:
        log.warning("Share/channel text failed for %s:%s: %s", info["source"], info["id"], err)
        return False


async def post_order_to_channel(
    bot,
    source: str,
    item_id: str,
    item_name: str,
    amount_inr: int,
    delivery: str,
    buyer_name: str,
) -> None:
    if DEMO_MODE or not get_bool_setting("ch_auto_orders", True):
        return
    target = get_channel_target()
    if target is None:
        return
    masked = mask_buyer_name(buyer_name)
    text = (
        "✅ <b>Order Delivered!</b>\n\n"
        f"📦 <b>{escape(clip(item_name, 90))}</b>\n"
        f"💰 Price: <b>₹{int(amount_inr)}</b> · ⚡ {delivery_label(delivery)}\n"
        f"👤 Buyer: {escape(masked)}\n\n"
        "<i>Wholesale prices · Instant delivery · Tirupati Bulk Digital</i>"
        f"{FULL_WIDTH_PAD}"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                make_btn(
                    f"🛒 Buy Now — ₹{int(amount_inr)}",
                    url=item_deep_link(source, item_id),
                    style="success",
                )
            ]
        ]
    )
    try:
        await bot.send_message(
            chat_id=target, text=text, parse_mode=ParseMode.HTML, reply_markup=markup
        )
    except Exception as err:
        log.warning("Could not post delivered order to channel: %s", err)


async def post_restock_to_channel(bot, items: list[dict]) -> None:
    if not items or not get_bool_setting("ch_auto_restock", True):
        return
    target = get_channel_target()
    if target is None:
        return
    if len(items) == 1:
        it = items[0]
        info = resolve_item_from_cache(it["source"], str(it["item_id"]))
        if info:
            await send_item_share_card(bot, target, info, heading="🔔 Back in Stock!")
            return
    lines = ["🔔 <b>Back in Stock on Tirupati Bulk Digital!</b>\n"]
    for it in items[:12]:
        lines.append(f"• <b>{escape(clip(it['name'], 44))}</b> — ₹{int(it['price_inr'])}")
    if len(items) > 12:
        lines.append(f"<i>...and {len(items) - 12} more plans</i>")
    lines.append("\n👇 Tap <b>Buy Now</b> to grab yours before stock runs out.")
    markup = InlineKeyboardMarkup(
        [[make_btn("🛒 Buy Now — Open Shop", url=bot_deep_link("shop"), style="success")]]
    )
    try:
        await bot.send_message(
            chat_id=target,
            text="\n".join(lines) + FULL_WIDTH_PAD,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
    except Exception as err:
        log.warning("Could not post restock alert to channel: %s", err)


def _period_bounds_ist(period: str) -> tuple[str, float, float]:
    now = datetime.now(IST)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "yesterday":
        s = today_start - timedelta(days=1)
        e = today_start
        return f"Yesterday ({s.strftime('%d %b')})", s.timestamp(), e.timestamp()
    if period == "7d":
        s = today_start - timedelta(days=6)
        return "Last 7 Days", s.timestamp(), now.timestamp() + 1
    if period == "month":
        s = today_start.replace(day=1)
        return f"This Month ({now.strftime('%b %Y')})", s.timestamp(), now.timestamp() + 1
    if period == "all":
        return "All Time (Recent 500)", 0.0, now.timestamp() + 1
    return f"Today ({today_start.strftime('%d %b %Y')})", today_start.timestamp(), now.timestamp() + 1


def build_sales_report(period: str = "today") -> tuple[str, InlineKeyboardMarkup]:
    title, start_ts, end_ts = _period_bounds_ist(period)
    orders = [
        od
        for od in _orders_store.values()
        if not od.get("demo_mode")
        and not is_owner_order(od)
        and start_ts <= float(od.get("created_at") or 0.0) < end_ts
    ]

    delivered = [o for o in orders if o.get("status") == "delivered"]
    pending = [o for o in orders if o.get("status") in ("submitted", "approved", "api_error")]
    rejected = [o for o in orders if o.get("status") == "rejected"]

    rev_inr = sum(int(o.get("amount_inr") or 0) for o in delivered)
    upi_orders = [o for o in delivered if str(o.get("method") or "UPI").upper() == "UPI"]
    usdt_orders = [o for o in delivered if str(o.get("method") or "").upper() == "USDT"]
    upi_inr = sum(int(o.get("amount_inr") or 0) for o in upi_orders)
    usdt_inr = sum(int(o.get("amount_inr") or 0) for o in usdt_orders)

    total_cost_inr = Decimal("0")
    total_q_usd = Decimal("0")
    missing_cost_count = 0
    item_tally: dict[str, list[int]] = {}

    for o in delivered:
        nm = str(o.get("item_name") or o.get("item_id"))
        rec = item_tally.setdefault(nm, [0, 0])
        rec[0] += 1
        rec[1] += int(o.get("amount_inr") or 0)

        src = str(o.get("source") or "")
        iid = str(o.get("item_id") or "")
        if src == "q":
            c_usd = str(o.get("cost_usd") or "").strip()
            try:
                if c_usd and c_usd not in ("?", "DEMO"):
                    d_usd = Decimal(c_usd)
                    total_q_usd += d_usd
                    total_cost_inr += d_usd * USD_INR_RATE
                else:
                    missing_cost_count += 1
            except InvalidOperation:
                missing_cost_count += 1
        else:
            cfg = _items_store.get((src, iid))
            c_inr = int((cfg or {}).get("cost_inr") or 0)
            if c_inr > 0:
                total_cost_inr += Decimal(c_inr)
            else:
                missing_cost_count += 1

    net_profit = Decimal(rev_inr) - total_cost_inr

    lines = [
        f"<b>📊 Sales &amp; Accounting — {escape(title)}</b>",
        "<i>All times in IST · Demo orders excluded</i>\n",
        f"• Delivered Orders: <b>{len(delivered)}</b>",
        f"• Pending / Open: <b>{len(pending)}</b>  ·  Rejected: <b>{len(rejected)}</b>",
        f"• Total Revenue: <b>₹{rev_inr:,}</b>",
        f"  └ UPI: ₹{upi_inr:,} ({len(upi_orders)}) · USDT: ₹{usdt_inr:,} ({len(usdt_orders)})",
        f"• Est. Cost: <b>₹{total_cost_inr:,.0f}</b>"
        + (f" (Qamify ${total_q_usd:.2f})" if total_q_usd > 0 else ""),
        f"• Est. Net Profit: <b>₹{net_profit:,.0f}</b>",
    ]
    if missing_cost_count > 0:
        lines.append(
            f"<i>({missing_cost_count} order(s) had no cost set — add Cost INR on Own Items in Tirupati Admin for exact profit)</i>"
        )

    if item_tally:
        top = sorted(item_tally.items(), key=lambda kv: (-kv[1][1], -kv[1][0]))[:5]
        lines.append("\n<b>Top Plans:</b>")
        for nm, (cnt, amt) in top:
            lines.append(f"• {escape(clip(nm, 30))} × {cnt} — <b>₹{amt:,}</b>")

    markup = InlineKeyboardMarkup(
        [
            [
                make_btn("Today", callback_data="sales:today", style="primary" if period == "today" else None),
                make_btn("Yesterday", callback_data="sales:yesterday", style="primary" if period == "yesterday" else None),
            ],
            [
                make_btn("7 Days", callback_data="sales:7d", style="primary" if period == "7d" else None),
                make_btn("This Month", callback_data="sales:month", style="primary" if period == "month" else None),
            ],
            [make_btn("🔄 Refresh", callback_data=f"sales:{period}", style="success")],
        ]
    )
    return "\n".join(lines) + FULL_WIDTH_PAD, markup


async def maybe_post_daily_price_list(bot=None) -> bool:
    """Once/day morning IST wholesale price list to channel."""
    if not get_bool_setting("ch_daily_price_list", True):
        return False
    target = get_channel_target()
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if target is None or notify_bot is None:
        return False
    now = datetime.now(IST)
    if now.hour < 9:
        return False
    today_key = now.strftime("%Y-%m-%d")
    if get_setting("last_daily_price_list_date") == today_key:
        return False
    if not _catalog_cache:
        try:
            await fetch_catalog()
        except Exception:
            pass
    text = build_category_catalog_text()
    if "No in-stock" in text:
        return False
    # Claim first: once-only even if send fails (no double posts).
    await db_set_setting("last_daily_price_list_date", today_key)
    markup = InlineKeyboardMarkup([
        [make_btn("🛒 Buy Now — Open Shop", url=bot_deep_link("shop"), style="success")]
    ])
    try:
        await notify_bot.send_message(chat_id=target, text=text,
                                      parse_mode=ParseMode.HTML, reply_markup=markup)
        return True
    except Exception as err:
        log.warning("Daily price list post failed: %s", err)
        return False


async def _nightly_sales_loop() -> None:
    while True:
        await asyncio.sleep(55)
        try:
            await check_campaign_announcements()
        except Exception as err:
            log.warning("Campaign announcement check error: %s", err)
        try:
            await check_binance_payments()
        except Exception as err:
            log.warning("Binance check error: %s", err)
        try:
            await maybe_post_daily_price_list()
        except Exception as err:
            log.warning("Daily price list check error: %s", err)
        try:
            await check_bep20_payments()
        except Exception as err:
            log.warning("BEP20 check error: %s", err)
        try:
            await check_update3_reminders()
        except Exception as err:
            log.warning("Update 3 reminder check error: %s", err)
        try:
            now = datetime.now(IST)
            if now.hour == 23 and now.minute >= 55:
                today_key = now.strftime("%Y-%m-%d")
                if get_setting("last_nightly_date") != today_key and _bot_app_ref is not None:
                    await db_set_setting("last_nightly_date", today_key)
                    text, markup = build_sales_report("today")
                    await _bot_app_ref.bot.send_message(
                        chat_id=ADMIN_ID,
                        text="🌙 <b>End-of-Day Report</b>\n\n" + text,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
        except Exception as err:
            log.warning("Nightly sales loop error: %s", err)


# === QAMIFY SYNC & PROACTIVE CHANGE ALERTS ===
def _build_qamify_snapshot(catalog: list[dict]) -> dict[int, dict]:
    snap: dict[int, dict] = {}
    for p in catalog:
        pid = int(p.get("id") or 0)
        if pid <= 0:
            continue
        snap[pid] = {
            "name": str(p.get("name") or f"ID {pid}"),
            "unit_price": str(p.get("unit_price") or ""),
            "in_stock": is_in_stock(p),
        }
    return snap


async def _notify_qamify_changes(old_snap: dict[int, dict], new_snap: dict[int, dict]) -> None:
    if not old_snap or _bot_app_ref is None:
        return
    alerts: list[str] = []
    restocked_items: list[dict] = []
    saved_q = {int(it["item_id"]): it for it in _items_store.values() if it["source"] == "q"}

    # 1. Price & stock changes on saved shop items
    for pid, it in saved_q.items():
        old_p = old_snap.get(pid)
        new_p = new_snap.get(pid)
        short = escape(clip(it["short_label"], 26))
        if old_p and not new_p:
            alerts.append(f"• <b>Removed from Qamify:</b> {short} (ID {pid}) → marked Out")
            continue
        if new_p and not old_p:
            alerts.append(f"• <b>Returned to Qamify:</b> {short} (ID {pid})")
            continue
        if not old_p or not new_p:
            continue
        if old_p["in_stock"] and not new_p["in_stock"]:
            alerts.append(f"• <b>Out of stock:</b> {short} (ID {pid})")
        elif not old_p["in_stock"] and new_p["in_stock"]:
            alerts.append(f"• <b>Back in stock:</b> {short} (ID {pid})")
            if it.get("enabled", True) and it.get("in_stock", True):
                restocked_items.append(it)
        if old_p["unit_price"] != new_p["unit_price"]:
            flag = ""
            try:
                cost_inr = Decimal(new_p["unit_price"]) * USD_INR_RATE
                sell_inr = Decimal(it["price_inr"])
                profit = sell_inr - cost_inr
                pct = int((profit / sell_inr) * 100) if sell_inr > 0 else 0
                if profit <= 0:
                    flag = f" [LOSS: ₹{profit:.0f}]"
                elif profit < Decimal("30") or pct < 20:
                    flag = f" [LOW: +₹{profit:.0f} / {pct}%]"
            except Exception:
                pass
            alerts.append(
                f"• <b>Cost changed:</b> {short} (ID {pid}) "
                f"${escape(old_p['unit_price'])} → <b>${escape(new_p['unit_price'])}</b>{escape(flag)}"
            )

    # 2. Brand-new in-stock products added by Qamify
    new_added = []
    for pid, p in new_snap.items():
        if pid in old_snap or pid in saved_q or pid in TEST_PRODUCT_IDS:
            continue
        if is_api_item(p["name"]) or not p["in_stock"]:
            continue
        new_added.append(f"• ID {pid}: {escape(clip(p['name'], 40))} (${escape(p['unit_price'])})")
    if new_added:
        alerts.append("\n<b>New on Qamify (import in Tirupati Admin):</b>")
        alerts.extend(new_added[:8])
        if len(new_added) > 8:
            alerts.append(f"<i>...and {len(new_added) - 8} more</i>")

    if restocked_items and _bot_app_ref is not None:
        fire_and_forget(post_restock_to_channel(_bot_app_ref.bot, restocked_items))
    if not alerts:
        return
    text = "<b>Qamify Catalog Update</b>\n" + "\n".join(alerts[:25])
    try:
        await _bot_app_ref.bot.send_message(
            chat_id=ADMIN_ID, text=text[:3800], parse_mode=ParseMode.HTML
        )
    except Exception as err:
        log.warning("Could not send Qamify change alert: %s", err)


async def _refresh_catalog_now(check_alerts: bool = False) -> list[dict]:
    global _catalog_cache, _catalog_fetched_at, _qamify_snapshot
    if _refresh_lock.locked():
        return _catalog_cache
    async with _refresh_lock:
        res = await get_http_client().get(f"{QAMIFY_BASE_URL}/v1/products")
        res.raise_for_status()
        raw_products = res.json().get("products") or []
        new_catalog = [p for p in raw_products if isinstance(p, dict)]
        new_snap = _build_qamify_snapshot(new_catalog)
        old_snap = _qamify_snapshot
        _catalog_cache = new_catalog
        _catalog_fetched_at = time.time()
        _qamify_snapshot = new_snap
        if check_alerts and old_snap:
            fire_and_forget(_notify_qamify_changes(old_snap, new_snap))
        return _catalog_cache


async def _safe_bg_refresh(check_alerts: bool = False) -> None:
    try:
        await _refresh_catalog_now(check_alerts=check_alerts)
    except Exception as err:
        log.warning("Background Qamify refresh failed: %s", err)


async def _catalog_bg_loop() -> None:
    await _safe_bg_refresh(check_alerts=False)
    while True:
        await asyncio.sleep(BG_REFRESH_SECONDS)
        await _safe_bg_refresh(check_alerts=True)


async def fetch_catalog(force_refresh: bool = False) -> list[dict]:
    now = time.time()
    if not force_refresh and _catalog_cache:
        if (now - _catalog_fetched_at) >= CACHE_TTL_SECONDS and not _refresh_lock.locked():
            fire_and_forget(_safe_bg_refresh(check_alerts=True))
        return _catalog_cache
    try:
        return await _refresh_catalog_now(check_alerts=False)
    except Exception:
        if _catalog_cache:
            return _catalog_cache
        raise


def find_product(catalog: list[dict], product_id: int) -> dict | None:
    for p in catalog:
        if int(p.get("id") or 0) == product_id:
            return p
    return None


# === CATALOG BUILDERS (reading strictly from live RAM store) ===
def get_all_catalog_entries(catalog: list[dict]) -> list[dict]:
    by_id = {int(p.get("id") or 0): p for p in catalog}
    entries: list[dict] = []

    for it in list(_items_store.values()):
        if not it.get("enabled", True):
            continue
        if int(it.get("price_inr") or 0) <= 0:
            continue  # wholesale price not set yet: never sellable
        source = it["source"]
        item_id = str(it["item_id"])
        cat = it["cat"] if it["cat"] in CATEGORIES else "ott"
        gkey = it.get("group_key") or ""

        if source == "m":
            vst = get_vault_stats("m", item_id)
            if vst["total"] > 0:
                available = vst["avail"] > 0
                stock_label = f"{vst['avail']} left" if available else "Out"
                eff_delivery = "auto" if available else it.get("delivery", "manual")
            else:
                available = bool(it.get("in_stock", True))
                stock_label = "Available" if available else "Out"
                eff_delivery = it.get("delivery", "manual")
            full_name = str(it["name"]).strip()
        else:
            pid = int(item_id)
            if pid in TEST_PRODUCT_IDS:
                continue
            prod = by_id.get(pid)
            full_name = str(it["name"]).strip()
            if prod is None:
                available = False
                stock_label = "Out"
            else:
                available = is_qamify_available(prod, it)
                stock_label = stock_count_text(prod) if available else "Out"
            eff_delivery = it.get("delivery", "auto")

        entries.append(
            {
                "source": source,
                "id": item_id,
                "cat": cat,
                "group": gkey if gkey in _groups_store else None,
                "name": full_name,
                "short": str(it.get("short_label") or full_name).strip(),
                "price_inr": int(it["price_inr"]),
                "delivery": eff_delivery,
                "in_stock": available,
                "stock_label": stock_label,
                "icon_id": it.get("icon_id") or None,
                "sort_order": int(it.get("sort_order", 50)),
                "updated_at": int(it.get("updated_at") or 0),
            }
        )
    return entries


def build_single_item_btn(entry: dict) -> InlineKeyboardButton:
    short = clip(entry["short"], 34)
    if entry["in_stock"]:
        label = f"{short} · ₹{entry['price_inr']} · {entry['stock_label']}"
        cb = f"buy:{entry['source']}:{entry['id']}"
        return make_btn(label, callback_data=cb, style="success", icon_id=entry.get("icon_id"), wide=True)
    label = f"{short} · ₹{entry['price_inr']} · Sold out"
    cb = f"oos:{entry['source']}:{entry['id']}"
    return make_btn(label, callback_data=cb, style="danger", icon_id=entry.get("icon_id"), wide=True)


def build_group_btn(group_key: str, members: list[dict]) -> InlineKeyboardButton:
    meta = _groups_store[group_key]
    prices = [m["price_inr"] for m in members]
    min_p, max_p = min(prices), max(prices)
    price_range = f"₹{min_p}" if min_p == max_p else f"₹{min_p}–₹{max_p}"
    any_stock = any(m["in_stock"] for m in members)
    if any_stock:
        label = f"{meta['label']} ▸ {len(members)} Plans · {price_range}"
        style = "primary"
    else:
        label = f"{meta['label']} ▸ {len(members)} Plans · Out"
        style = "danger"
    return make_btn(
        label,
        callback_data=f"grp:{meta['cat']}:{group_key}",
        style=style,
        icon_id=meta.get("icon_id") or None,
        wide=True,
    )


def get_category_rows(catalog: list[dict], cat: str) -> list[InlineKeyboardButton]:
    items = [e for e in get_all_catalog_entries(catalog) if e["cat"] == cat]
    groups: dict[str, list[dict]] = {}
    singles: list[dict] = []
    for e in items:
        gkey = e.get("group")
        if gkey and gkey in _groups_store and _groups_store[gkey]["cat"] == cat:
            groups.setdefault(gkey, []).append(e)
        else:
            singles.append(e)

    buttons: list[InlineKeyboardButton] = []
    for gkey in sorted(
        groups.keys(), key=lambda k: (int(_groups_store[k].get("sort_order", 50)), k)
    ):
        members = groups[gkey]
        if len(members) > 1:
            buttons.append(build_group_btn(gkey, members))
        else:
            buttons.append(build_single_item_btn(members[0]))

    singles.sort(key=lambda e: (not e["in_stock"], e["sort_order"], e["price_inr"]))
    for e in singles:
        buttons.append(build_single_item_btn(e))
    return buttons


def get_flat_rows(catalog: list[dict]) -> list[InlineKeyboardButton]:
    """All sellable items as one flat Qamify-style list (no categories).

    Grouped items collapse into one expandable group button. Sorted
    in-stock first, then sort_order, then price.
    """
    entries = get_all_catalog_entries(catalog)
    groups: dict[str, list[dict]] = {}
    singles: list[dict] = []
    for e in entries:
        gkey = e.get("group")
        if gkey and gkey in _groups_store:
            groups.setdefault(gkey, []).append(e)
        else:
            singles.append(e)

    keyed: list[tuple[int, int, int, str, InlineKeyboardButton]] = []
    for gkey, members in groups.items():
        if len(members) > 1:
            meta = _groups_store[gkey]
            keyed.append((
                0 if any(m["in_stock"] for m in members) else 1,
                int(meta.get("sort_order", 50)),
                min(m["price_inr"] for m in members),
                str(meta.get("label") or gkey).lower(),
                build_group_btn(gkey, members),
            ))
        else:
            e = members[0]
            keyed.append((0 if e["in_stock"] else 1, e["sort_order"],
                          e["price_inr"], e["short"].lower(),
                          build_single_item_btn(e)))
    for e in singles:
        keyed.append((0 if e["in_stock"] else 1, e["sort_order"],
                      e["price_inr"], e["short"].lower(),
                      build_single_item_btn(e)))
    keyed.sort(key=lambda t: t[:4])
    return [t[4] for t in keyed]


def get_category_counts(catalog: list[dict]) -> dict[str, int]:
    counts = {cat: 0 for cat in CAT_ORDER}
    for entry in get_all_catalog_entries(catalog):
        if entry["in_stock"] and entry["cat"] in counts:
            counts[entry["cat"]] += 1
    return counts


def live_campaign_strip() -> str:
    return ""  # Tirupati: no campaigns
def _live_campaign_strip_disabled() -> str:
    now = time.time()
    strips = []
    for c in _campaigns_store.values():
        if campaign_status(c, now) != "live":
            continue
        pct = float(c.get("value") or 0)
        pct_s = str(int(pct)) if pct == int(pct) else str(pct)
        till = datetime.fromtimestamp(float(c["ends_at"]), tz=IST).strftime("%d %b")
        strips.append(
            f"🎉 <b>{escape(str(c.get('name') or 'Cashback offer'))}:</b> "
            f"{pct_s}% cashback in Tirupati Wallet till {till}")
    return "\n".join(strips[:2])


def _utility_rows(user_id: int = 0) -> list[list[InlineKeyboardButton]]:
    wallet_label = (f"💳 Tirupati Wallet · ₹{get_user_credit(user_id)}"
                    if user_id else "💳 Tirupati Wallet")
    return [
        [make_btn("🔍 Search Plans", callback_data="search_prompt",
                  style="primary", wide=True)],
        [make_btn(wallet_label, callback_data="wallet",
                  style="success", wide=True)],
        [make_btn("📦 My Orders", callback_data="orders"),
         make_btn("👤 Profile", callback_data="profile")],
        [make_btn("❓ How to Order", callback_data="help"),
         make_btn("🆘 Support", callback_data="support")],
    ]


def build_flat_list_view(
    catalog: list[dict] | None = None,
    page: int = 0,
    user_id: int = 0,
    first_name: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    """Home / shop: banner caption + ALL items listed flat (Qamify style)."""
    if catalog is None:
        catalog = _catalog_cache
    entries = get_all_catalog_entries(catalog)
    in_stock_total = sum(1 for e in entries if e["in_stock"])
    all_btns = get_flat_rows(catalog)
    total = len(all_btns)
    total_pages = max(1, (total + ITEMS_PER_PAGE - 1) // ITEMS_PER_PAGE)
    page = max(0, min(int(page or 0), total_pages - 1))

    demo_tag = " · <b>TEST MODE</b>" if DEMO_MODE else ""
    greeting = f"👋 Hi {escape(clip(first_name, 20))}!\n" if first_name else ""
    page_txt = f" · Page {page + 1}/{total_pages}" if total_pages > 1 else ""
    welcome = (
        "🙏 <b>Welcome to Tirupati Bulk Digital</b>" + demo_tag + "\n\n"
        "Your one-stop wholesale platform for digital subscriptions.\n\n"
        "• OTT Subscriptions\n"
        "• AI Tools\n"
        "• Software\n"
        "• Music &amp; Streaming\n"
        "• And much more\n\n"
        "Wholesale prices. Instant delivery. Stock ready when you are.\n\n"
        "Tap a product below to see today's rates 👇"
    )
    if total:
        body = f"<i>{in_stock_total} plans in stock</i>{page_txt}"
    else:
        body = "<i>No products available right now. Please check back soon.</i>"
    text = f"{greeting}{welcome}\n{body}{FULL_WIDTH_PAD}"

    rows: list[list[InlineKeyboardButton]] = [
        [b] for b in all_btns[page * ITEMS_PER_PAGE:(page + 1) * ITEMS_PER_PAGE]
    ]
    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []
        if page > 0:
            nav_row.append(make_btn("◀ Prev", callback_data=f"flat:{page - 1}"))
        nav_row.append(make_btn(f"{page + 1}/{total_pages}",
                                callback_data=f"refresh:flat:{page}"))
        if page < total_pages - 1:
            nav_row.append(make_btn("Next ▶", callback_data=f"flat:{page + 1}"))
        rows.append(nav_row)
    rows.extend(_utility_rows(user_id))
    return text, InlineKeyboardMarkup(rows)


def build_home_view(catalog: list[dict] | None = None, user_id: int = 0,
                    first_name: str = "",
                    page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    return build_flat_list_view(catalog, page=page, user_id=user_id,
                                first_name=first_name)


def build_shop_view(catalog: list[dict] | None = None, user_id: int = 0,
                    first_name: str = "",
                    page: int = 0) -> tuple[str, InlineKeyboardMarkup]:
    return build_flat_list_view(catalog, page=page, user_id=user_id,
                                first_name=first_name)


async def send_shop_screen(
    bot,
    chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int = 0,
    first_name: str = "",
) -> None:
    get_cached_counts()  # trigger catalog refresh if stale
    caption, markup = build_shop_view(_catalog_cache, user_id=user_id,
                                      first_name=first_name)
    saved_fid = get_setting("shop_banner_photo_id").strip()
    sent = None

    if saved_fid:
        try:
            sent = await bot.send_photo(
                chat_id=chat_id,
                photo=saved_fid,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        except TelegramError as err:
            log.warning("Saved shop banner failed: %s", err)
            sent = None

    if sent is None:
        cached_file_fid = context.bot_data.get("shop_banner_file_id")
        if cached_file_fid:
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=cached_file_fid,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
            except TelegramError:
                context.bot_data.pop("shop_banner_file_id", None)

    if sent is None:
        banner_path = find_shop_banner_path()
        if banner_path:
            try:
                with open(banner_path, "rb") as bf:
                    sent = await bot.send_photo(
                        chat_id=chat_id,
                        photo=bf,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
                if sent and sent.photo:
                    context.bot_data["shop_banner_file_id"] = sent.photo[-1].file_id
            except Exception as err:
                log.warning("Local shop banner send failed: %s", err)
                sent = None

    if sent is None and SHOP_BANNER_URL.startswith(("https://", "http://")):
        try:
            sent = await bot.send_photo(
                chat_id=chat_id,
                photo=SHOP_BANNER_URL,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            if sent and sent.photo:
                context.bot_data["shop_banner_file_id"] = sent.photo[-1].file_id
        except TelegramError as err:
            log.warning("SHOP_BANNER_URL send failed: %s", err)
            sent = None

    if sent is None:
        await bot.send_message(
            chat_id=chat_id,
            text=caption + FULL_WIDTH_PAD,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )


async def send_welcome_screen(
    bot,
    chat_id: int,
    context: ContextTypes.DEFAULT_TYPE,
    user_id: int = 0,
    first_name: str = "",
) -> None:
    get_cached_counts()  # trigger catalog refresh if stale
    caption, markup = build_home_view(_catalog_cache, user_id=user_id,
                                      first_name=first_name)
    saved_fid = get_setting("welcome_banner_photo_id").strip()
    sent = None

    if saved_fid:
        try:
            sent = await bot.send_photo(
                chat_id=chat_id,
                photo=saved_fid,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        except TelegramError as err:
            log.warning("Saved welcome banner failed: %s", err)
            sent = None

    if sent is None:
        cached_file_fid = context.bot_data.get("welcome_banner_file_id")
        if cached_file_fid:
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=cached_file_fid,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )
            except TelegramError:
                context.bot_data.pop("welcome_banner_file_id", None)

    if sent is None:
        banner_path = find_welcome_banner_path()
        if banner_path:
            try:
                with open(banner_path, "rb") as bf:
                    sent = await bot.send_photo(
                        chat_id=chat_id,
                        photo=bf,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=markup,
                    )
                if sent and sent.photo:
                    context.bot_data["welcome_banner_file_id"] = sent.photo[-1].file_id
            except Exception as err:
                log.warning("Local welcome banner send failed: %s", err)
                sent = None

    if sent is None and WELCOME_BANNER_URL.startswith(("https://", "http://")):
        try:
            sent = await bot.send_photo(
                chat_id=chat_id,
                photo=WELCOME_BANNER_URL,
                caption=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            if sent and sent.photo:
                context.bot_data["welcome_banner_file_id"] = sent.photo[-1].file_id
        except TelegramError as err:
            log.warning("WELCOME_BANNER_URL send failed: %s", err)
            sent = None

    if sent is None:
        await bot.send_message(
            chat_id=chat_id,
            text=caption + FULL_WIDTH_PAD,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )


def build_category_view(
    catalog: list[dict], cat: str = "", page: int = 0,
    user_id: int = 0, first_name: str = "",
) -> tuple[str, InlineKeyboardMarkup]:
    """Legacy entry point: categories removed, always the flat list."""
    return build_flat_list_view(catalog, page=page, user_id=user_id,
                                first_name=first_name)


def build_group_view(
    catalog: list[dict], cat: str, group_key: str
) -> tuple[str, InlineKeyboardMarkup]:
    meta = _groups_store.get(group_key)
    if not meta:
        return build_category_view(catalog, cat, 0)
    members = [
        e
        for e in get_all_catalog_entries(catalog)
        if e.get("group") == group_key
    ]
    members.sort(key=lambda e: (not e["in_stock"], e["sort_order"], e["price_inr"]))

    rows: list[list[InlineKeyboardButton]] = [
        [build_single_item_btn(e)] for e in members
    ]
    rows.append([make_btn("🔄 Refresh", callback_data=f"grp:{cat}:{group_key}", style="primary", wide=True)])
    rows.append([make_btn("◀ Back to Products", callback_data="flat:0", style="danger", wide=True)])
    text = (
        f"<b>{escape(meta['label'])}</b> · {len(members)} Plans\n"
        "<i>Green = in stock · Red = sold out</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


def build_search_results_view(
    keyword: str, matches: list[dict]
) -> tuple[str, InlineKeyboardMarkup]:
    safe_kw = escape(clip(keyword, 40))
    if not matches:
        text = (
            f"<b>Search:</b> {safe_kw}\n"
            "No plans matched. Try <code>prime</code>, <code>sony</code>, "
            "<code>vpn</code>, or <code>spotify</code>."
            f"{FULL_WIDTH_PAD}"
        )
        markup = InlineKeyboardMarkup(
            [
                [make_btn("🔍 Search Again", callback_data="search_prompt", style="primary")],
                [make_btn("◀ Back to Products", callback_data="flat:0", style="danger")],
            ]
        )
        return text, markup

    matches.sort(key=lambda e: (not e["in_stock"], e["price_inr"]))
    shown = matches[:MAX_SEARCH_RESULTS]
    rows: list[list[InlineKeyboardButton]] = [[build_single_item_btn(e)] for e in shown]
    rows.append([make_btn("🔍 New Search", callback_data="search_prompt", style="primary")])
    rows.append([make_btn("◀ Back to Products", callback_data="flat:0", style="danger", wide=True)])
    extra = f" (showing {MAX_SEARCH_RESULTS})" if len(matches) > MAX_SEARCH_RESULTS else ""
    text = f"<b>Search: \"{safe_kw}\"</b> · {len(matches)} found{extra}{FULL_WIDTH_PAD}"
    return text, InlineKeyboardMarkup(rows)


def build_profile_html(user) -> str:
    name = clip(user.full_name or "Customer", 18)
    uname = clip(f"@{user.username}" if user.username else "Not set", 18)
    uid = str(user.id)

    def row(label: str, val: str) -> str:
        return f"{label:<9}: {val}"

    table = "\n".join(
        [
            row("Name", name),
            row("Username", uname),
            row("User ID", uid),
            row("Payment", "Pay-per-order"),
            row("Methods", "UPI / Binance"),
            row("Tirupati Wallet", f"₹{get_user_credit(user.id)}"),
            row("Usable", f"₹{get_available_credit(user.id)}"),
        ]
    )
    return (
        "<b>Your Tirupati Bulk Digital Profile</b>\n"
        f"<pre>{escape(table)}</pre>\n"
        f"User ID: <code>{uid}</code>"
    )


def build_orders_text(buyer_id: int) -> str:
    orders = get_buyer_orders(buyer_id, limit=8)
    if not orders:
        return (
            "<b>Your Orders</b>\n\n"
            "You haven't placed an order yet.\n"
            "Tap <b>Shop</b> below to browse available plans."
        )
    status_labels = {
        "awaiting_payment": "Awaiting Payment",
        "submitted": "Pending Verification",
        "approved": "Preparing Delivery",
        "delivered": "Delivered",
        "rejected": "Not Verified",
        "refunded": "Cancelled — Tirupati Wallet Added",
        "cancelled": "Cancelled",
        "prebooked": "Pre-Booked",
        "api_error": "Manual Check",
    }
    open_chats = get_open_chats_for_buyer(buyer_id)
    lines = ["<b>Your Recent Orders</b>\n"]
    if open_chats:
        lines.append(f"💬 <i>Active chat: <code>{escape(open_chats[0]['ref'])}</code> — your replies go here.</i>\n")
    for od in orders:
        if od.get("status") == "approved" and od.get("chat_active"):
            st = "Chat Open (In Progress)"
        else:
            st = status_labels.get(od.get("status", ""), od.get("status", "Pending"))
        lines.append(
            f"• <code>{escape(od['ref'])}</code> — <b>{escape(clip(od['item_name'], 36))}</b>\n"
            f"  ₹{od['amount_inr']} ({escape(od['method'])}) · <i>{escape(st)}</i>"
        )
    lines.append("\n<i>Share your order number (e.g. TBD-20261231-1001) with support if you need help.</i>")
    return "\n".join(lines)


def build_support_html() -> str:
    return (
        "<b>Tirupati Bulk Digital Support</b>\n\n"
        "Telegram: @JayShriKrishna1\n\n"
        "Share your Order Number (<code>TBD-20261231-1001</code>) or User ID if you need help."
    )


def build_help_text() -> str:
    return (
        "<b>How to Order on Tirupati Bulk Digital</b>\n\n"
        "1. Tap /shop (or /search) and pick a plan.\n"
        "2. Check the product photo &amp; description, then pick <b>UPI (ID + QR)</b> or <b>USDT (Binance Pay)</b>.\n"
        "3. Pay, tap <b>I Have Paid</b>, and send your screenshot or UTR / Order ID.\n"
        "4. Once payment is approved, we'll ask for any needed details right in this chat.\n"
        "5. After activation, you'll receive confirmation right here!"
    )


def build_product_preview_html(info: dict, max_visible: int = 960) -> str:
    price_part = f"💰 <b>₹{info['price_inr']}</b>"
    if info.get("usdt"):
        price_part += f" ({escape(info['usdt'])} USDT)"
    deliv_part = f"⚡ {delivery_label(info['delivery'])}"
    stock_part = f" · 📦 {escape(info['stock_text'])}" if info.get("stock_text") else ""
    stock_part += f" · 🛒 Sold {int(info.get('sold_count') or 0)}"

    head_lines = [
        f"<b>{escape(info['name'])}</b>",
        f"{price_part} · {deliv_part}{stock_part}",
    ]
    meta_bits = []
    if info.get("validity"):
        meta_bits.append(f"Validity: <b>{escape(info['validity'])}</b>")
    if info.get("account_type"):
        meta_bits.append(f"Account: <b>{escape(info['account_type'])}</b>")
    if info.get("devices"):
        meta_bits.append(f"Devices: <b>{escape(info['devices'])}</b>")
    if meta_bits:
        head_lines.append(" · ".join(meta_bits))
    if info.get("warranty"):
        head_lines.append(f"🛡️ Warranty: <b>{escape(info['warranty'])}</b>")
    _badge = active_cashback_badge(str(info.get("source") or ""), str(info.get("id") or ""),
                                   str(info.get("cat") or ""))
    if _badge:
        head_lines.append(_badge)

    desc = str(info.get("desc") or "").strip()
    if not desc:
        return "\n".join(head_lines)

    composed = "\n".join(head_lines) + f"\n\n<blockquote expandable>{escape(desc)}</blockquote>"
    if _visible_len(composed) <= max_visible:
        return composed

    base_len = _visible_len("\n".join(head_lines)) + 16
    budget = max(60, max_visible - base_len)
    trimmed = clip(desc, budget)
    if not trimmed:
        return "\n".join(head_lines)
    return "\n".join(head_lines) + f"\n\n<blockquote expandable>{escape(trimmed)}</blockquote>"


def _item_sold_count(source: str, item_id: str) -> int:
    cnt = 0
    for od in _orders_store.values():
        if (
            od.get("source") == source
            and str(od.get("item_id")) == str(item_id)
            and od.get("status") == "delivered"
            and not od.get("demo_mode")
        ):
            cnt += order_quantity(od)
    return cnt


def format_desc_bullets_lines(desc: str) -> list[str]:
    raw = str(desc or "").strip()
    if not raw:
        return []
    lines: list[str] = []
    for ln in raw.splitlines():
        s = ln.strip()
        if not s:
            continue
        s = re.sub(r"^(?:[•\-*·]\s+)+", "", s).strip()
        if s:
            lines.append(s)
    return lines


def format_desc_bullets_text(desc: str) -> str:
    pts = format_desc_bullets_lines(desc)
    return "\n".join(f"• {p}" for p in pts)


def build_product_rich_message(
    info: dict,
    photo_override: str | None = None,
    include_photo: bool = True,
) -> dict:
    parts: list[str] = []
    media: list[dict] = []

    photo_src = (
        (photo_override if photo_override is not None else str(info.get("image_url") or "")).strip()
        if include_photo
        else ""
    )
    if photo_src:
        parts.append('<img src="tg://photo?id=prod_img">')
        media.append(
            {
                "id": "prod_img",
                "media": {"type": "photo", "media": photo_src},
            }
        )

    parts.append(f"<h3>{escape(info['name'])}</h3>")

    price_val = f"<b>₹{info['price_inr']}</b>"
    if info.get("usdt"):
        price_val += f" ({escape(info['usdt'])} USDT)"

    stock_val = escape(info["stock_text"]) if info.get("stock_text") else "In stock"
    deliv_val = "Automatic" if info["delivery"] == "auto" else "Manual"

    # Sold row shown (resellers asked); blank optional rows omitted
    rows_html = [
        f"<tr><td>🏷️ Price</td><td>{price_val}</td></tr>",
        f"<tr><td>📦 In stock</td><td>{stock_val}</td></tr>",
    ]
    if info.get("validity"):
        rows_html.append(f"<tr><td>📅 Validity</td><td>{escape(info['validity'])}</td></tr>")
    if info.get("account_type"):
        rows_html.append(f"<tr><td>🔑 Account Type</td><td><b>{escape(info['account_type'])}</b></td></tr>")
    if info.get("devices"):
        rows_html.append(f"<tr><td>📱 Devices / Quality</td><td>{escape(info['devices'])}</td></tr>")
    rows_html.append(f"<tr><td>✅ Delivery</td><td>{deliv_val}</td></tr>")
    rows_html.append(f"<tr><td>🛒 Sold</td><td>{int(info.get('sold_count') or 0)}</td></tr>")
    if info.get("warranty"):
        rows_html.append(f"<tr><td>🛡️ Warranty</td><td>{escape(info['warranty'])}</td></tr>")

    parts.append("<table>" + "".join(rows_html) + "</table>")

    # Collapsed "About this product" dropdown (NO Bulk Discounts, NO email/phone, NO refund line, NO hint)
    desc = str(info.get("desc") or "").strip()
    about_blocks: list[str] = []
    pts = format_desc_bullets_lines(desc)
    if pts:
        about_blocks.append("<ul>" + "".join(f"<li>{escape(p)}</li>" for p in pts) + "</ul>")
    else:
        about_blocks.append(
            "<p>Delivered directly in this chat after payment verification.</p>"
        )

    parts.append(
        "<details>"
        "<summary>📄 About this product</summary>"
        + "".join(about_blocks)
        + "</details>"
    )
    parts.append("<p>👇 Choose quantity below to order</p>")

    rich_msg: dict = {"html": "".join(parts)}
    if media:
        rich_msg["media"] = media
    return rich_msg


async def send_rich_product_card_debug(
    chat_id: int,
    info: dict,
    markup: InlineKeyboardMarkup,
) -> tuple[bool, list[dict]]:
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendRichMessage"
    photo_src = str(info.get("image_url") or "").strip()
    attempts: list[tuple[str, str | None, bool]] = []
    if photo_src:
        attempts.append(("direct_media", photo_src, True))
        if not photo_src.startswith(("https://", "http://")) and _external_url.startswith("https://"):
            ver = int(info.get("updated_at") or 0)
            proxy_url = f"{_external_url}/webapp/img/{info['source']}/{info['id']}?v={ver}"
            attempts.append(("proxy_url_media", proxy_url, True))
    attempts.append(("no_media", None, False))

    diag: list[dict] = []
    for label, media_ref, inc_photo in attempts:
        payload = {
            "chat_id": chat_id,
            "rich_message": build_product_rich_message(
                info, photo_override=media_ref, include_photo=inc_photo
            ),
            "reply_markup": markup.to_dict(),
        }
        try:
            res = await get_tg_http_client().post(url, json=payload)
            try:
                body = res.json()
            except Exception:
                body = {"raw": res.text[:280]}
            ok = bool(res.status_code == 200 and isinstance(body, dict) and body.get("ok"))
            entry = {
                "attempt": label,
                "http": res.status_code,
                "ok": ok,
                "detail": "ok" if ok else str(body.get("description") or body)[:260],
            }
            diag.append(entry)
            if ok:
                return True, diag
            log.warning(
                "sendRichMessage failed (%s) for %s:%s -> HTTP %s %s",
                label,
                info["source"],
                info["id"],
                res.status_code,
                entry["detail"],
            )
        except Exception as err:
            entry = {"attempt": label, "http": 0, "ok": False, "detail": str(err)[:260]}
            diag.append(entry)
            log.warning(
                "sendRichMessage error (%s) for %s:%s: %s",
                label,
                info["source"],
                info["id"],
                err,
            )
    return False, diag


async def send_rich_product_card(
    chat_id: int,
    info: dict,
    markup: InlineKeyboardMarkup,
) -> bool:
    ok, _ = await send_rich_product_card_debug(chat_id, info, markup)
    return ok


async def edit_or_reply(
    query,
    text: str,
    markup: InlineKeyboardMarkup | None = None,
    parse_mode: str | None = ParseMode.HTML,
) -> None:
    if query.message and (query.message.photo or not query.message.text):
        sent = await query.message.reply_text(
            text, reply_markup=markup, parse_mode=parse_mode
        )
        fire_and_forget(
            cleanup_msg(query.get_bot(), query.message.chat_id, query.message.message_id, True)
        )
        return sent
    try:
        await query.edit_message_text(
            text, reply_markup=markup, parse_mode=parse_mode
        )
    except BadRequest as err:
        if "message is not modified" not in str(err).lower():
            await query.message.reply_text(
                text, reply_markup=markup, parse_mode=parse_mode
            )


def resolve_item_from_cache(source: str, item_id: str) -> dict | None:
    it = _items_store.get((source, str(item_id)))
    if not it or not it.get("enabled", True):
        return None
    if int(it.get("price_inr") or 0) <= 0:
        return None  # wholesale price not set yet
    cat = it["cat"] if it["cat"] in CATEGORIES else "ott"
    gkey = it.get("group_key") or ""
    custom_desc = str(it.get("description") or "").strip()
    custom_img = str(it.get("image_url") or "").strip()

    if source == "m":
        vst = get_vault_stats("m", item_id)
        if vst["total"] > 0:
            if vst["avail"] <= 0:
                return None
            stock_txt = f"{vst['avail']} left"
            eff_delivery = "auto"
        else:
            if not it.get("in_stock", True):
                return None
            stock_txt = "Available"
            eff_delivery = it.get("delivery", "manual")
        return {
            "source": "m",
            "id": str(item_id),
            "name": str(it["name"]).strip(),
            "price_inr": int(it["price_inr"]),
            "usdt": str(it.get("usdt_price") or "").strip(),
            "cat": cat,
            "group": gkey if gkey in _groups_store else None,
            "delivery": eff_delivery,
            "stock_text": stock_txt,
            "vault_avail": vst["avail"],
            "vault_total": vst["total"],
            "stock_max": vst["avail"] if vst["total"] > 0 else None,
            "sold_count": _item_sold_count("m", str(item_id)),
            "warranty": str(it.get("warranty") or "").strip(),
            "validity": str(it.get("validity") or "").strip(),
            "account_type": str(it.get("account_type") or "").strip(),
            "devices": str(it.get("devices") or "").strip(),
            "desc": clip(custom_desc, DESCRIPTION_LIMIT),
            "delivery_instructions": str(it.get("delivery_instructions") or "").strip(),
            "image_url": custom_img,
            "details_prompt": str(it.get("details_prompt") or DEFAULT_DETAILS_PROMPT).strip(),
            "needs_details": str(it.get("needs_details") or "none"),
            "validity_days": item_validity_days(it),
            "usd_cost": "",
            "product": None,
            "in_stock": True,
            "updated_at": int(it.get("updated_at") or 0),
        }

    product_id = int(item_id)
    product = find_product(_catalog_cache, product_id)
    if not product or not is_qamify_available(product, it):
        return None
    fallback_desc = clean_text(str(product.get("description") or ""))
    warranty = str(it.get("warranty") or "").strip() or (
        str(product.get("warranty_period") or "").strip()
        if product.get("has_warranty")
        else ""
    )
    q_img = _extract_qamify_image_url(product)
    return {
        "source": "q",
        "id": str(product_id),
        "name": str(it["name"]).strip(),
        "price_inr": int(it["price_inr"]),
        "usdt": str(it.get("usdt_price") or "").strip(),
        "cat": cat,
        "group": gkey if gkey in _groups_store else None,
        "delivery": it.get("delivery", "auto"),
        "stock_text": stock_count_text(product),
        "vault_avail": 0,
        "vault_total": 0,
        "stock_max": (None if product.get("stock_unlimited") else int(product.get("stock") or 0)),
        "sold_count": _item_sold_count("q", str(product_id)),
        "warranty": warranty,
        "validity": str(it.get("validity") or "").strip(),
        "account_type": str(it.get("account_type") or "").strip(),
        "devices": str(it.get("devices") or "").strip(),
        "desc": clip(custom_desc or fallback_desc, DESCRIPTION_LIMIT),
        "delivery_instructions": str(it.get("delivery_instructions") or "").strip(),
        "image_url": custom_img or q_img,
        "details_prompt": str(it.get("details_prompt") or DEFAULT_DETAILS_PROMPT).strip(),
        "needs_details": str(it.get("needs_details") or "none"),
        "validity_days": item_validity_days(it),
        "usd_cost": str(product.get("unit_price") or "?"),
        "product": product,
        "in_stock": True,
        "updated_at": int(it.get("updated_at") or 0),
    }


async def resolve_item(source: str, item_id: str) -> dict | None:
    if source == "q" and not _catalog_cache:
        await fetch_catalog()
    elif source == "q" and (time.time() - _catalog_fetched_at) >= CACHE_TTL_SECONDS:
        fire_and_forget(_safe_bg_refresh(check_alerts=True))
    return resolve_item_from_cache(source, item_id)


def get_cached_counts() -> dict[str, int]:
    if not _catalog_cache:
        fire_and_forget(_safe_bg_refresh(check_alerts=False))
    elif (time.time() - _catalog_fetched_at) >= CACHE_TTL_SECONDS:
        fire_and_forget(_safe_bg_refresh(check_alerts=True))
    return get_category_counts(_catalog_cache)


async def send_chunks(update: Update, lines: list[str], parse_mode: str | None = None) -> None:
    if not update.message:
        return
    chunk = ""
    for line in lines:
        if len(chunk) + len(line) + 1 > 3500:
            await update.message.reply_text(chunk, parse_mode=parse_mode)
            chunk = line
        else:
            chunk = f"{chunk}\n{line}" if chunk else line
    if chunk:
        await update.message.reply_text(chunk, parse_mode=parse_mode)


# === PUBLIC COMMANDS ===
def approx_usdt_text(price_inr: int) -> str:
    """Approx USDT for an INR price at the current rate (ceiling to cents,
    matching the plain 2-decimal amount shown at checkout)."""
    try:
        rate = usdt_inr_rate()
    except Exception:
        rate = USD_INR_RATE if USD_INR_RATE > 0 else Decimal("100")
    amt = (Decimal(int(price_inr)) / rate).quantize(
        Decimal("0.01"), rounding="ROUND_CEILING")
    return format(amt, "f")  # always 2dp: 0.40 / 0.25



def clamp_quantity(info: dict, quantity) -> int:
    try:
        q = int(quantity or 1)
    except (TypeError, ValueError):
        q = 1
    q = max(1, q)
    stock_max = info.get("stock_max")
    if stock_max is not None:
        q = min(q, max(1, int(stock_max)))
    return q


def build_confirm_view(info: dict, quantity: int, user_id: int = 0):
    """Confirm Purchase: qty/unit/total/wallet, then payment options.
    No API balance, no CC. Same unit price any quantity (no bulk tiers)."""
    quantity = clamp_quantity(info, quantity)
    unit = int(info["price_inr"])
    total = unit * quantity
    wallet_bal = get_user_credit(user_id) if user_id else 0
    wallet_usable = get_available_credit(user_id) if user_id else 0
    source, item_id = info["source"], info["id"]
    lines = [
        "<b>🧾 Confirm Purchase</b>",
        f"Plan: <b>{escape(clip(str(info['name']), 100))}</b>",
        f"Quantity: <b>{quantity}</b>",
        f"Unit price: <b>₹{unit}</b> ({approx_usdt_text(unit)} USDT)",
        f"Total: <b>₹{total}</b> ({approx_usdt_text(total)} USDT)",
        f"💳 Tirupati Wallet: <b>₹{wallet_bal}</b>",
    ]
    if wallet_usable < total:
        lines.append(
            f"<i>Wallet short by ₹{total - wallet_usable} — top up or pay "
            "by Binance Pay / BEP20 / UPI below.</i>")
    lines.append("\nChoose payment method:")
    wallet_btn = (
        make_btn("💳 Wallet", callback_data=f"pay:wallet:{source}:{item_id}:{quantity}",
                 style="success")
        if wallet_usable >= total else
        make_btn("💳 Wallet", callback_data="wallet"))
    rows = [
        [make_btn("🟡 Binance Pay",
                  callback_data=f"pay:binance:{source}:{item_id}:{quantity}",
                  style="primary"),
         make_btn("🔶 USDT BEP20",
                  callback_data=f"pay:bep20:{source}:{item_id}:{quantity}",
                  style="primary")],
        [make_btn("🇮🇳 UPI",
                  callback_data=f"pay:upi:{source}:{item_id}:{quantity}",
                  style="success"),
         wallet_btn],
        [make_btn("✏️ Change Qty", callback_data=f"buy:{source}:{item_id}"),
         make_btn("❌ Cancel", callback_data="flat:0", style="danger")],
    ]
    return "\n".join(lines) + FULL_WIDTH_PAD, InlineKeyboardMarkup(rows)


def build_product_markup(
    info: dict,
    is_admin_user: bool = False,
    include_popup_btn: bool = False,
    user_id: int = 0,
) -> InlineKeyboardMarkup:
    source = info["source"]
    item_id = info["id"]
    cat = info["cat"]
    gkey = info.get("group")
    back_cb = f"grp:{cat}:{gkey}" if gkey and gkey in _groups_store else "flat:0"
    back_label = (
        f"◀ {_groups_store[gkey]['label']}"
        if gkey and gkey in _groups_store
        else "◀ Back to Products"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if include_popup_btn and _external_url.startswith("https://"):
        ver = int(info.get("updated_at") or 0)
        rows.append(
            [
                make_btn(
                    "📋 View Details & Buy",
                    web_app=WebAppInfo(url=item_webapp_url(source, item_id, ver)),
                    style="primary",
                )
            ]
        )
    if len(str(info.get("desc") or "")) > 350:
        rows.append([make_btn("📋 View Details",
                              callback_data=f"vdesc:{source}:{item_id}")])
    # Quantity selection before payment: 1 / 2 / 5 / All + Custom.
    # Same unit price any quantity — no bulk discounts.
    stock_max = info.get("stock_max")
    qty_row = []
    for qv in (1, 2, 5):
        if stock_max is None or int(stock_max) >= qv:
            qty_row.append(make_btn(
                str(qv), callback_data=f"qty:{source}:{item_id}:{qv}",
                style="primary"))
    if stock_max is not None and int(stock_max) > 1:
        qty_row.append(make_btn(
            f"All ({int(stock_max)})",
            callback_data=f"qty:{source}:{item_id}:all", style="success"))
    if qty_row:
        rows.append([make_btn("Select Quantity:", callback_data=f"buy:{source}:{item_id}")])
        rows.append(qty_row)
    rows.append([make_btn("✏️ Custom Quantity",
                          callback_data=f"qtycust:{source}:{item_id}", wide=True)])
    # Wallet always visible, even at ₹0, so resellers discover top-up.
    _wallet_bal = get_user_credit(user_id) if user_id else 0
    rows.append([make_btn(
        f"💳 Tirupati Wallet · ₹{_wallet_bal}",
        callback_data="wallet", style="primary", wide=True)])
    rows.append([make_btn(back_label, callback_data=back_cb, style="danger")])
    if is_admin_user:
        admin_row = [make_btn("📤 Share Card", callback_data=f"sh_item:{source}:{item_id}")]
        if get_channel_target() is not None:
            admin_row.append(
                make_btn("📢 Post to Channel", callback_data=f"ch_post:{source}:{item_id}")
            )
        rows.append(admin_row)
    return InlineKeyboardMarkup(rows)


def build_product_fallback_caption(info: dict) -> str:
    """Telegram photo caption: preview only, always <=1024 visible chars.
    Full description (up to 4000) is on View Details / the Mini App."""
    price_part = f"💰 <b>₹{info['price_inr']}</b>"
    if info.get("usdt"):
        price_part += f" ({escape(info['usdt'])} USDT)"
    deliv_part = f"⚡ {delivery_label(info['delivery'])}"
    stock_part = f" · 📦 {escape(info['stock_text'])}" if info.get("stock_text") else ""
    stock_part += f" · 🛒 Sold {int(info.get('sold_count') or 0)}"
    lines = [
        f"<b>{escape(clip(str(info['name']), 120))}</b>",
        f"{price_part} · {deliv_part}{stock_part}",
    ]
    if info.get("validity") or info.get("account_type"):
        bits = [escape(clip(str(x), 60)) for x in (info.get("validity"), info.get("account_type")) if x]
        lines.append(" · ".join(bits))
    _badge = active_cashback_badge(str(info.get("source") or ""), str(info.get("id") or ""),
                                   str(info.get("cat") or ""))
    if _badge:
        lines.append(_badge)
    desc = str(info.get("desc") or "").strip()
    if desc:
        head_len = _visible_len("\n".join(lines))
        budget = max(0, 1000 - head_len - 60)
        preview = clip(format_desc_bullets_text(desc), budget) if budget > 40 else ""
        if preview:
            lines.append(f"\n{escape(preview)}")
        if len(desc) > len(preview):
            lines.append("\n<i>Tap <b>View Details</b> below for the full description.</i>")
    caption = "\n".join(lines)
    # Final safety net for unusually long names/badges.
    while _visible_len(caption) > 1024 and len(lines) > 2:
        lines.pop()
        caption = "\n".join(lines)
    return caption

async def send_product_card(
    bot,
    chat_id: int,
    info: dict,
    context: ContextTypes.DEFAULT_TYPE,
    is_admin_user: bool = False,
    user_id: int = 0,
) -> None:
    # Private chats: chat_id is the buyer's user id, so wallet balance
    # can be shown even when callers do not pass user_id explicitly.
    if not user_id and isinstance(chat_id, int) and chat_id > 0:
        user_id = chat_id
    source = info["source"]
    item_id = info["id"]

    # 1. Primary view: Qamify-style native in-chat Rich Message (7-row table, collapsed About)
    rich_markup = build_product_markup(info, is_admin_user=is_admin_user, include_popup_btn=False, user_id=user_id)
    rich_ok = await send_rich_product_card(chat_id, info, rich_markup)
    if rich_ok:
        return

    # 2. Fallback: Clean photo + concise header + Mini App popup button (no clunky pink quote box)
    fallback_markup = build_product_markup(info, is_admin_user=is_admin_user, include_popup_btn=True, user_id=user_id)
    caption = build_product_fallback_caption(info)
    sent = None
    photo_src = str(info.get("image_url") or "").strip()
    if not photo_src:
        photo_src = get_setting("product_banner_photo_id").strip() or PRODUCT_BANNER_URL
    if photo_src:
        is_url = photo_src.startswith(("https://", "http://"))
        photo_cache = context.bot_data.setdefault("prod_photo_cache", {})
        if is_url:
            cached_fid = photo_cache.get(photo_src)
            if cached_fid:
                try:
                    sent = await bot.send_photo(
                        chat_id=chat_id,
                        photo=cached_fid,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=fallback_markup,
                    )
                except TelegramError:
                    photo_cache.pop(photo_src, None)
        if sent is None:
            try:
                sent = await bot.send_photo(
                    chat_id=chat_id,
                    photo=photo_src,
                    caption=caption,
                    parse_mode=ParseMode.HTML,
                    reply_markup=fallback_markup,
                )
                if is_url and sent and sent.photo:
                    if len(photo_cache) > 500:
                        photo_cache.clear()
                    photo_cache[photo_src] = sent.photo[-1].file_id
            except TelegramError as err:
                log.warning("Failed sending product photo for %s:%s: %s", source, item_id, err)
                sent = None

    if sent is None:
        pbanner_path = find_product_banner_path()
        if pbanner_path:
            try:
                with open(pbanner_path, "rb") as bf:
                    sent = await bot.send_photo(
                        chat_id=chat_id,
                        photo=bf,
                        caption=caption,
                        parse_mode=ParseMode.HTML,
                        reply_markup=fallback_markup,
                    )
            except Exception as err:
                log.warning("Local product banner fallback failed: %s", err)
                sent = None

    if sent is None:
        await bot.send_message(
            chat_id=chat_id,
            text=caption + FULL_WIDTH_PAD,
            parse_mode=ParseMode.HTML,
            reply_markup=fallback_markup,
        )


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    record_user_from_tg(update.effective_user)
    async with get_user_lock(update.effective_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)

    arg = context.args[0].strip() if context.args else ""
    if arg == "shop":
        await send_shop_screen(context.bot, update.message.chat_id, context,
                           user_id=update.effective_user.id,
                           first_name=(update.effective_user.first_name or ""))
    elif arg.startswith("buy_"):
        parts = arg.split("_", 2)
        if len(parts) == 3 and parts[1] in ("q", "m"):
            src, iid = parts[1], parts[2]
            info = None
            try:
                info = await resolve_item(src, iid)
            except Exception:
                info = None
            if info:
                await send_product_card(
                    context.bot,
                    update.message.chat_id,
                    info,
                    context,
                    is_admin_user=(update.effective_user.id == ADMIN_ID),
                    user_id=update.effective_user.id,
                )
            else:
                markup = InlineKeyboardMarkup(
                    [[make_btn("🛒 Browse Available Plans", callback_data="shop", style="primary")]]
                )
                await update.message.reply_text(
                    "Sorry, this plan is currently out of stock or unavailable.\n"
                    "Tap below to browse all live plans." + FULL_WIDTH_PAD,
                    reply_markup=markup,
                    parse_mode=ParseMode.HTML,
                )
        else:
            get_cached_counts()
            text, markup = build_home_view(
                _catalog_cache, user_id=update.effective_user.id,
                first_name=(update.effective_user.first_name or ""))
            await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)
    else:
        await send_welcome_screen(context.bot, update.message.chat_id, context, user_id=update.effective_user.id, first_name=(update.effective_user.first_name or ''))

    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def cmd_shop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    async with get_user_lock(update.effective_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)
    await send_shop_screen(context.bot, update.message.chat_id, context,
                           user_id=update.effective_user.id,
                           first_name=(update.effective_user.first_name or ""))
    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def cmd_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    keyword = " ".join(context.args).strip() if context.args else ""
    async with get_user_lock(update.effective_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)
        if not keyword:
            context.user_data["awaiting_search"] = True
    if not keyword:
        await update.message.reply_text(
            "<b>Search Tirupati Bulk Digital</b>\n"
            "Reply with a keyword (e.g. <code>prime</code>, <code>hotstar</code>, <code>zee5</code>).",
            parse_mode=ParseMode.HTML,
        )
    else:
        await run_search_reply(update, keyword)
    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def run_search_reply(update: Update, keyword: str) -> None:
    if not _catalog_cache:
        try:
            await fetch_catalog()
        except Exception:
            pass
    elif (time.time() - _catalog_fetched_at) >= CACHE_TTL_SECONDS:
        fire_and_forget(_safe_bg_refresh(check_alerts=True))
    terms = keyword.lower().split()
    matches = [
        e
        for e in get_all_catalog_entries(_catalog_cache)
        if all(t in f"{e['name']} {e['short']}".lower() for t in terms)
    ]
    text, markup = build_search_results_view(keyword, matches)
    await update.message.reply_text(text, reply_markup=markup, parse_mode=ParseMode.HTML)


def build_wallet_text(user_id: int) -> str:
    bal = get_user_credit(user_id)
    reserved = get_reserved_credit(user_id)
    usable = max(0, bal - reserved)
    lines = [
        "<b>💳 Your Tirupati Wallet</b>",
        f"Balance: <b>₹{bal}</b>",
        f"Usable now: <b>₹{usable}</b>"
        + (f" · Reserved on pending orders: <b>₹{reserved}</b>" if reserved else ""),
        "",
        "<i>Tirupati Wallet money never expires and works on every order. "
        "Pay part from wallet and part by UPI/USDT, or pay fully from "
        "wallet when your balance covers the plan. Top up with crypto "
        "below — credited automatically. Refunds land here too.</i>",
    ]
    hist = wallet_history(user_id, limit=20)
    if hist:
        lines.append("\n<b>Recent activity</b>")
        for e in hist:
            dt = datetime.fromtimestamp(float(e["created_at"]), tz=IST).strftime("%d %b")
            amt = int(e["amount_inr"])
            sign = f"+₹{amt}" if amt > 0 else (f"-₹{abs(amt)}" if amt < 0 else "₹0")
            label = LEDGER_LABELS.get(str(e["entry_type"]), str(e["entry_type"]))
            ref = f" · <code>{escape(str(e['order_ref']))}</code>" if e.get("order_ref") else ""
            lines.append(f"• {dt} — {escape(label)}: <b>{sign}</b>{ref} "
                         f"(balance ₹{int(e['balance_after'])})")
    else:
        lines.append("\n<i>No wallet activity yet. Crypto top-ups and refunds "
                     "will appear here.</i>")
    return "\n".join(lines)


async def cmd_wallet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    record_user_from_tg(update.effective_user)
    markup = wallet_topup_markup()
    await update.message.reply_text(
        build_wallet_text(update.effective_user.id),
        parse_mode=ParseMode.HTML, reply_markup=markup,
    )


async def cmd_profile(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    markup = InlineKeyboardMarkup(
        [[make_btn("💳 Tirupati Wallet", callback_data="wallet", style="primary")],
         [reminders_toggle_btn(update.effective_user.id)],
         [make_btn("Home", callback_data="home")]]
    )
    await update.message.reply_text(
        build_profile_html(update.effective_user),
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


async def cmd_orders(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.effective_user:
        return
    markup = InlineKeyboardMarkup(
        [[make_btn("Shop", callback_data="shop", style="primary")], contact_buttons()]
    )
    await update.message.reply_text(
        build_orders_text(update.effective_user.id),
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


async def cmd_support(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    markup = InlineKeyboardMarkup([contact_buttons(), [make_btn("Home", callback_data="home")]])
    await update.message.reply_text(
        build_support_html(), parse_mode=ParseMode.HTML, reply_markup=markup
    )


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    markup = InlineKeyboardMarkup(
        [[make_btn("Browse Shop", callback_data="shop", style="primary")], contact_buttons()]
    )
    await update.message.reply_text(
        build_help_text(), parse_mode=ParseMode.HTML, reply_markup=markup
    )


# === ADMIN COMMANDS ===
def is_admin(update: Update) -> bool:
    return bool(update.effective_user and update.effective_user.id == ADMIN_ID)


async def cmd_panel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    url = f"{_external_url}/admin"
    db_status = "Permanent PostgreSQL" if _storage_mode == "postgres" else "Temporary local file (add DATABASE_URL)"
    pw_status = "Set" if ADMIN_PASS else "NOT SET (add ADMIN_PASS on Render)"
    markup = InlineKeyboardMarkup([[make_btn("Open Admin App", url=url, style="primary")]])
    await update.message.reply_text(
        "<b>Tirupati Bulk Digital Admin App</b>\n"
        f"Storage: <b>{escape(db_status)}</b>\n"
        f"Password: <b>{escape(pw_status)}</b>\n\n"
        "Open it in Chrome and tap <b>Menu → Add to Home screen</b> to keep it like a permanent phone app.",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )


# === INTERACTIVE /setphoto BUTTON PICKER ===
def build_setphoto_cat_view() -> tuple[str, InlineKeyboardMarkup]:
    rows: list[list[InlineKeyboardButton]] = []
    for cat in CAT_ORDER:
        items = [it for it in _items_store.values() if it["cat"] == cat]
        with_img = sum(1 for it in items if it.get("image_url"))
        rows.append(
            [
                make_btn(
                    f"{CATEGORIES[cat]['label']} ({with_img}/{len(items)} photos)",
                    callback_data=f"sp_cat:{cat}:0",
                    style="primary",
                )
            ]
        )
    text = (
        "<b>Set Product Preview Photo</b>\n"
        "Pick a category below to choose a product (no need to type IDs).\n\n"
        "<i>You can also use <code>/setphoto &lt;ID&gt;</code> directly.</i>"
    )
    return text, InlineKeyboardMarkup(rows)


def build_setphoto_items_view(cat: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    items = sorted(
        (it for it in _items_store.values() if it["cat"] == cat),
        key=lambda x: (x.get("group_key") or "zzz", int(x.get("sort_order", 50)), x["name"].lower()),
    )
    per_page = 10
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = items[page * per_page : (page + 1) * per_page]

    rows: list[list[InlineKeyboardButton]] = []
    for it in chunk:
        has_img = bool(it.get("image_url"))
        prefix = "[IMG] " if has_img else ""
        label = f"{prefix}{clip(it['short_label'] or it['name'], 26)} · ₹{it['price_inr']}"
        rows.append(
            [
                make_btn(
                    label,
                    callback_data=f"sp_pick:{it['source']}:{it['item_id']}",
                    style="success" if has_img else None,
                )
            ]
        )

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(make_btn("◀ Prev", callback_data=f"sp_cat:{cat}:{page - 1}"))
        nav.append(make_btn(f"{page + 1}/{total_pages}", callback_data=f"sp_cat:{cat}:{page}"))
        if page < total_pages - 1:
            nav.append(make_btn("Next ▶", callback_data=f"sp_cat:{cat}:{page + 1}"))
        rows.append(nav)
    rows.append([make_btn("◀ Categories", callback_data="sp_home")])

    text = (
        f"<b>Set Photo — {escape(CATEGORIES[cat]['label'])}</b>\n"
        "<i>Green = photo already set. Tap any item to set or replace its photo.</i>"
    )
    return text, InlineKeyboardMarkup(rows)


async def cmd_setphoto(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    args = context.args or []
    if not args:
        text, markup = build_setphoto_cat_view()
        await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        return

    raw_id = args[0].strip()
    target = None
    if raw_id.isdigit():
        target = _items_store.get(("q", str(int(raw_id)))) or _items_store.get(("m", raw_id))
    else:
        target = _items_store.get(("m", raw_id)) or _items_store.get(("q", raw_id))

    if not target:
        await update.message.reply_text(
            f"Item ID <code>{escape(raw_id)}</code> not found. Tap /setphoto with no ID to pick from buttons.",
            parse_mode=ParseMode.HTML,
        )
        return

    if len(args) >= 2 and args[1].strip().lower() in ("clear", "remove", "delete", "none"):
        updated = dict(target)
        updated["image_url"] = ""
        updated["updated_at"] = time.time()
        await db_upsert_item(updated)
        context.user_data.pop("awaiting_item_photo", None)
        await update.message.reply_text(
            f"Removed custom photo from <b>{escape(updated['name'])}</b> ({escape(_storage_mode)}).",
            parse_mode=ParseMode.HTML,
        )
        return

    clear_flow_state(context)
    context.user_data["awaiting_item_photo"] = {
        "source": target["source"],
        "item_id": str(target["item_id"]),
        "name": str(target["name"]),
    }
    await update.message.reply_text(
        f"Send the preview photo for <b>{escape(target['name'])}</b> "
        f"(<code>{escape(str(target['item_id']))}</code>) right here now.\n\n"
        "<i>Send it as a normal photo (not a file). Send /start to cancel.</i>",
        parse_mode=ParseMode.HTML,
    )


async def handle_setphoto_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return

    data = query.data
    if data == "sp_home":
        context.user_data.pop("awaiting_item_photo", None)
        text, markup = build_setphoto_cat_view()
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data.startswith("sp_cat:"):
        _, cat, page_s = data.split(":", 2)
        context.user_data.pop("awaiting_item_photo", None)
        text, markup = build_setphoto_items_view(cat, int(page_s))
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data.startswith("sp_clear:"):
        _, src, item_id = data.split(":", 2)
        cur = _items_store.get((src, item_id))
        if not cur:
            await query.answer("Item not found.", show_alert=True)
            return
        updated = dict(cur)
        updated["image_url"] = ""
        updated["updated_at"] = time.time()
        await db_upsert_item(updated)
        context.user_data.pop("awaiting_item_photo", None)
        text, markup = build_setphoto_items_view(updated["cat"], 0)
        await asyncio.gather(
            query.answer("Photo removed!"),
            edit_or_reply(query, text, markup),
        )
        return

    if data.startswith("sp_pick:"):
        _, src, item_id = data.split(":", 2)
        cur = _items_store.get((src, item_id))
        if not cur:
            await query.answer("Item not found.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_item_photo"] = {
            "source": src,
            "item_id": item_id,
            "name": str(cur["name"]),
        }
        rows: list[list[InlineKeyboardButton]] = []
        if cur.get("image_url"):
            rows.append(
                [
                    make_btn(
                        "Remove Current Photo",
                        callback_data=f"sp_clear:{src}:{item_id}",
                        style="danger",
                    )
                ]
            )
        rows.append([make_btn("◀ Back", callback_data=f"sp_cat:{cur['cat']}:0")])
        text = (
            f"<b>Send Photo Now</b>\n"
            f"Item: <b>{escape(cur['name'])}</b> (<code>{escape(item_id)}</code>)\n\n"
            "Send the image from your gallery as a normal <b>photo</b> (not a file)."
        )
        await asyncio.gather(
            query.answer(),
            edit_or_reply(query, text, InlineKeyboardMarkup(rows)),
        )


# === INTERACTIVE /seticon BUTTON PICKER (Custom Emoji or Standard Emoji) ===
def build_seticon_home_view() -> tuple[str, InlineKeyboardMarkup]:
    rows: list[list[InlineKeyboardButton]] = []
    g_total = len(_groups_store)
    g_with = sum(1 for g in _groups_store.values() if g.get("icon_id"))
    rows.append(
        [
            make_btn(
                f"Multi-Plan Groups ({g_with}/{g_total} icons)",
                callback_data="si_grp",
                style="primary",
            )
        ]
    )
    for cat in CAT_ORDER:
        items = [it for it in _items_store.values() if it["cat"] == cat]
        with_ic = sum(1 for it in items if it.get("icon_id"))
        rows.append(
            [
                make_btn(
                    f"{CATEGORIES[cat]['label']} ({with_ic}/{len(items)} icons)",
                    callback_data=f"si_cat:{cat}:0",
                    style="primary",
                )
            ]
        )
    text = (
        "<b>Set Button Brand Icon</b>\n"
        "Pick a group or category below, then send any <b>Telegram Custom Emoji</b> "
        "(brand logo) or normal emoji.\n\n"
        "<i>Note: Telegram displays custom emoji icons on buttons if your bot owner "
        "account has Telegram Premium (or a Fragment username). Standard emojis work on all accounts.</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


def build_seticon_groups_view() -> tuple[str, InlineKeyboardMarkup]:
    groups = sorted(
        _groups_store.values(),
        key=lambda g: (g["cat"], int(g.get("sort_order", 50)), g["label"].lower()),
    )
    rows: list[list[InlineKeyboardButton]] = []
    for g in groups:
        has_ic = bool(g.get("icon_id"))
        prefix = "[ICON] " if has_ic else ""
        rows.append(
            [
                make_btn(
                    f"{prefix}{g['label']} ({g['cat'].upper()})",
                    callback_data=f"si_gpick:{g['group_key']}",
                    style="success" if has_ic else None,
                    icon_id=g.get("icon_id") or None,
                )
            ]
        )
    rows.append([make_btn("◀ Back", callback_data="si_home", style="danger")])
    text = (
        "<b>Set Icon — Multi-Plan Groups</b>\n"
        "<i>Green = icon already set. Tap any group to set or replace its icon.</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


def build_seticon_items_view(cat: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    items = sorted(
        (it for it in _items_store.values() if it["cat"] == cat),
        key=lambda x: (x.get("group_key") or "zzz", int(x.get("sort_order", 50)), x["name"].lower()),
    )
    per_page = 12
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = items[page * per_page : (page + 1) * per_page]

    rows: list[list[InlineKeyboardButton]] = []
    for it in chunk:
        has_ic = bool(it.get("icon_id"))
        prefix = "[ICON] " if has_ic else ""
        label = f"{prefix}{clip(it['short_label'] or it['name'], 26)} · ₹{it['price_inr']}"
        rows.append(
            [
                make_btn(
                    label,
                    callback_data=f"si_pick:{it['source']}:{it['item_id']}",
                    style="success" if has_ic else None,
                    icon_id=it.get("icon_id") or None,
                )
            ]
        )

    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(make_btn("◀ Prev", callback_data=f"si_cat:{cat}:{page - 1}"))
        nav.append(make_btn(f"{page + 1}/{total_pages}", callback_data=f"si_cat:{cat}:{page}"))
        if page < total_pages - 1:
            nav.append(make_btn("Next ▶", callback_data=f"si_cat:{cat}:{page + 1}"))
        rows.append(nav)
    rows.append([make_btn("◀ Back", callback_data="si_home", style="danger")])

    text = (
        f"<b>Set Icon — {escape(CATEGORIES[cat]['label'])}</b>\n"
        "<i>Green = icon already set. Tap any item to set or replace its icon.</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


async def cmd_seticon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    text, markup = build_seticon_home_view()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_seticon_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return

    data = query.data
    if data == "si_home":
        context.user_data.pop("awaiting_item_icon", None)
        text, markup = build_seticon_home_view()
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data == "si_grp":
        context.user_data.pop("awaiting_item_icon", None)
        text, markup = build_seticon_groups_view()
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data.startswith("si_cat:"):
        _, cat, page_s = data.split(":", 2)
        context.user_data.pop("awaiting_item_icon", None)
        text, markup = build_seticon_items_view(cat, int(page_s))
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data.startswith("si_gclear:"):
        gkey = data.split(":", 1)[1]
        cur = _groups_store.get(gkey)
        if not cur:
            await query.answer("Group not found.", show_alert=True)
            return
        updated = dict(cur)
        updated["icon_id"] = ""
        await db_upsert_group(updated)
        context.user_data.pop("awaiting_item_icon", None)
        text, markup = build_seticon_groups_view()
        await asyncio.gather(query.answer("Icon removed!"), edit_or_reply(query, text, markup))
        return

    if data.startswith("si_clear:"):
        _, src, item_id = data.split(":", 2)
        cur = _items_store.get((src, item_id))
        if not cur:
            await query.answer("Item not found.", show_alert=True)
            return
        updated = dict(cur)
        updated["icon_id"] = ""
        updated["updated_at"] = time.time()
        await db_upsert_item(updated)
        context.user_data.pop("awaiting_item_icon", None)
        text, markup = build_seticon_items_view(updated["cat"], 0)
        await asyncio.gather(query.answer("Icon removed!"), edit_or_reply(query, text, markup))
        return

    if data.startswith("si_gpick:"):
        gkey = data.split(":", 1)[1]
        cur = _groups_store.get(gkey)
        if not cur:
            await query.answer("Group not found.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_item_icon"] = {
            "kind": "group",
            "group_key": gkey,
            "name": str(cur["label"]),
        }
        rows: list[list[InlineKeyboardButton]] = []
        if cur.get("icon_id"):
            rows.append(
                [make_btn("Remove Current Icon", callback_data=f"si_gclear:{gkey}", style="danger")]
            )
        rows.append([make_btn("◀ Back", callback_data="si_grp")])
        text = (
            f"<b>Send Icon Now</b>\n"
            f"Group: <b>{escape(cur['label'])}</b>\n\n"
            "Send any <b>Telegram Custom Emoji</b> (brand logo) or a normal emoji right here."
        )
        await asyncio.gather(query.answer(), edit_or_reply(query, text, InlineKeyboardMarkup(rows)))
        return

    if data.startswith("si_pick:"):
        _, src, item_id = data.split(":", 2)
        cur = _items_store.get((src, item_id))
        if not cur:
            await query.answer("Item not found.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_item_icon"] = {
            "kind": "item",
            "source": src,
            "item_id": item_id,
            "cat": cur["cat"],
            "name": str(cur["name"]),
        }
        rows = []
        if cur.get("icon_id"):
            rows.append(
                [make_btn("Remove Current Icon", callback_data=f"si_clear:{src}:{item_id}", style="danger")]
            )
        rows.append([make_btn("◀ Back", callback_data=f"si_cat:{cur['cat']}:0")])
        text = (
            f"<b>Send Icon Now</b>\n"
            f"Item: <b>{escape(cur['name'])}</b> (<code>{escape(item_id)}</code>)\n\n"
            "Send any <b>Telegram Custom Emoji</b> (brand logo) or a normal emoji right here."
        )
        await asyncio.gather(query.answer(), edit_or_reply(query, text, InlineKeyboardMarkup(rows)))




# === ADMIN: /sales, /share, /sharecard, /channel ===
async def cmd_sales(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    text, markup = build_sales_report("today")
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_sales_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    period = query.data.split(":", 1)[1]
    text, markup = build_sales_report(period)
    await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))


def build_share_cat_view() -> tuple[str, InlineKeyboardMarkup]:
    rows: list[list[InlineKeyboardButton]] = [
        [make_btn("🪪 Main Shop Details Card", callback_data="sh_main", style="success")]
    ]
    for cat in CAT_ORDER:
        items = [it for it in _items_store.values() if it["cat"] == cat and it.get("enabled", True)]
        rows.append(
            [
                make_btn(
                    f"{CATEGORIES[cat]['label']} ({len(items)} plans)",
                    callback_data=f"sh_cat:{cat}:0",
                    style="primary",
                )
            ]
        )
    text = (
        "<b>📤 Forwardable Share Cards</b>\n"
        "Pick a plan (or your main Shop Details card) to generate a clean forwardable post "
        "with a permanent <b>🛒 Buy Now</b> button attached."
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


def build_share_items_view(cat: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    items = sorted(
        (it for it in _items_store.values() if it["cat"] == cat and it.get("enabled", True)),
        key=lambda x: (x.get("group_key") or "zzz", int(x.get("sort_order", 50)), x["name"].lower()),
    )
    per_page = 12
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = items[page * per_page : (page + 1) * per_page]

    rows: list[list[InlineKeyboardButton]] = []
    for it in chunk:
        label = f"{clip(it['short_label'] or it['name'], 28)} · ₹{it['price_inr']}"
        rows.append(
            [
                make_btn(
                    label,
                    callback_data=f"sh_item:{it['source']}:{it['item_id']}",
                    style="success" if it.get("in_stock", True) else "danger",
                )
            ]
        )
    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(make_btn("◀ Prev", callback_data=f"sh_cat:{cat}:{page - 1}"))
        nav.append(make_btn(f"{page + 1}/{total_pages}", callback_data=f"sh_cat:{cat}:{page}"))
        if page < total_pages - 1:
            nav.append(make_btn("Next ▶", callback_data=f"sh_cat:{cat}:{page + 1}"))
        rows.append(nav)
    rows.append([make_btn("◀ Back", callback_data="sh_home", style="danger")])
    text = (
        f"<b>📤 Share Card — {escape(CATEGORIES[cat]['label'])}</b>\n"
        "<i>Tap any plan to get its forwardable card with a direct Buy Now button.</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


async def send_main_sharecard(bot, chat_id: int) -> bool:
    fid = get_setting("sharecard_photo_id")
    if not fid:
        return False
    caption = (
        "<b>Tirupati Bulk Digital — Live OTT, AI &amp; Software Plans</b>\n"
        "👇 Tap <b>Buy Now</b> below to check live prices &amp; order in 30 seconds!"
    )
    markup = InlineKeyboardMarkup(
        [[make_btn("🛒 Buy Now — Open Shop", url=bot_deep_link("shop"), style="success")]]
    )
    try:
        await bot.send_photo(
            chat_id=chat_id,
            photo=fid,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        return True
    except TelegramError as err:
        log.warning("Could not send main sharecard: %s", err)
        return False


async def cmd_share(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    text, markup = build_share_cat_view()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def cmd_sharecard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    force_set = bool(context.args and context.args[0].strip().lower() in ("set", "new", "replace"))
    if not force_set and get_setting("sharecard_photo_id"):
        ok = await send_main_sharecard(context.bot, update.message.chat_id)
        if ok:
            ctrl = InlineKeyboardMarkup(
                [[make_btn("🔄 Replace Shop Details Photo", callback_data="sc_replace", style="primary")]]
            )
            await update.message.reply_text(
                "👆 Forward the card above to any new customer — the <b>Buy Now</b> button stays attached.",
                parse_mode=ParseMode.HTML,
                reply_markup=ctrl,
            )
            return

    context.user_data["awaiting_sharecard_photo"] = True
    await update.message.reply_text(
        "<b>Set Main Shop Details Card</b>\n"
        "Send your <b>Tirupati Bulk Digital Details photo</b> right here (turn on Telegram's <b>HD</b> toggle for crisp text).\n\n"
        "<i>I'll save it permanently and reply with a ready-to-forward card with a Buy Now button. Send /start to cancel.</i>",
        parse_mode=ParseMode.HTML,
    )


async def handle_share_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    data = query.data

    if data == "sh_home":
        text, markup = build_share_cat_view()
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data == "sh_main":
        if get_setting("sharecard_photo_id"):
            await query.answer("Sending Shop Details card...")
            await send_main_sharecard(context.bot, query.message.chat_id)
        else:
            clear_flow_state(context)
            context.user_data["awaiting_sharecard_photo"] = True
            await asyncio.gather(
                query.answer(),
                edit_or_reply(
                    query,
                    "<b>Set Main Shop Details Card</b>\n"
                    "No photo saved yet. Send your <b>Tirupati Bulk Digital Details photo</b> right here (with HD on).",
                ),
            )
        return

    if data == "sc_replace":
        clear_flow_state(context)
        context.user_data["awaiting_sharecard_photo"] = True
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                "Send the new <b>Shop Details photo</b> right here (with HD on). Send /start to cancel.",
                parse_mode=ParseMode.HTML,
            ),
        )
        return

    if data.startswith("sh_cat:"):
        _, cat, page_s = data.split(":", 2)
        text, markup = build_share_items_view(cat, int(page_s))
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data.startswith("sh_item:"):
        _, src, item_id = data.split(":", 2)
        info = await resolve_item(src, item_id)
        if not info:
            it = _items_store.get((src, item_id))
            if not it:
                await query.answer("Item not found.", show_alert=True)
                return
            info = {
                "source": src,
                "id": item_id,
                "name": str(it["name"]),
                "price_inr": int(it["price_inr"]),
                "usdt": str(it.get("usdt_price") or ""),
                "delivery": it.get("delivery", "manual"),
                "warranty": str(it.get("warranty") or ""),
                "desc": str(it.get("description") or ""),
                "image_url": str(it.get("image_url") or ""),
            }
        await query.answer("Forwardable card ready!")
        await send_item_share_card(context.bot, query.message.chat_id, info)
        return

    if data.startswith("ch_post:"):
        _, src, item_id = data.split(":", 2)
        target = get_channel_target()
        if target is None:
            await query.answer("Set CHANNEL_ID on Render first.", show_alert=True)
            return
        info = await resolve_item(src, item_id)
        if not info:
            await query.answer("Item is currently out of stock or hidden.", show_alert=True)
            return
        ok = await send_item_share_card(context.bot, target, info, heading="🔥 Featured Plan")
        await query.answer("Posted to channel!" if ok else "Failed — check bot admin rights in channel.", show_alert=not ok)


def build_channel_settings_view() -> tuple[str, InlineKeyboardMarkup]:
    target = get_channel_target()
    auto_btn = get_bool_setting("ch_auto_btn", True)
    auto_ord = get_bool_setting("ch_auto_orders", True)
    auto_rst = get_bool_setting("ch_auto_restock", True)
    auto_new = get_bool_setting("ch_auto_new_items", True)
    auto_review = get_bool_setting("ch_review_posts", True)
    auto_price = get_bool_setting("ch_price_posts", True)
    auto_daily = get_bool_setting("ch_daily_price_list", True)
    status = f"<code>{escape(str(target))}</code>" if target is not None else "<b>Not set</b> (add <code>CHANNEL_ID</code> on Render)"
    text = (
        "<b>📢 Channel Auto-Updates</b>\n"
        f"Connected Channel: {status}\n\n"
        f"• Auto <b>Buy Now</b> on manual posts: <b>{'ON' if auto_btn else 'OFF'}</b>\n"
        f"• Live delivered order alerts: <b>{'ON' if auto_ord else 'OFF'}</b>\n"
        f"• Batched restock alerts: <b>{'ON' if auto_rst else 'OFF'}</b>\n"
        f"• Auto-post new items: <b>{'ON' if auto_new else 'OFF'}</b>\n"
        f"• Post 4-5 star customer reviews: <b>{'ON' if auto_review else 'OFF'}</b>\n"
        f"• Price-change posts (manual panel edits only): <b>{'ON' if auto_price else 'OFF'}</b>\n"
        f"• Daily morning price list: <b>{'ON' if auto_daily else 'OFF'}</b>\n\n"
        "<i>Tip: Add <code>#nobtn</code> to any manual channel post if you want to skip the Buy Now button on that post.</i>"
        f"{FULL_WIDTH_PAD}"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                make_btn(
                    f"Auto Buy Now on Manual Posts: {'ON' if auto_btn else 'OFF'}",
                    callback_data="ch_tog:ch_auto_btn",
                    style="success" if auto_btn else "danger",
                )
            ],
            [
                make_btn(
                    f"Live Delivered Order Alerts: {'ON' if auto_ord else 'OFF'}",
                    callback_data="ch_tog:ch_auto_orders",
                    style="success" if auto_ord else "danger",
                )
            ],
            [
                make_btn(
                    f"Batched Restock Alerts: {'ON' if auto_rst else 'OFF'}",
                    callback_data="ch_tog:ch_auto_restock",
                    style="success" if auto_rst else "danger",
                )
            ],
            [
                make_btn(
                    f"Auto-Post New Items: {'ON' if auto_new else 'OFF'}",
                    callback_data="ch_tog:ch_auto_new_items",
                    style="success" if auto_new else "danger",
                )
            ],
            [
                make_btn(
                    f"Customer Review Posts: {'ON' if auto_review else 'OFF'}",
                    callback_data="ch_tog:ch_review_posts",
                    style="success" if auto_review else "danger",
                )
            ],
            [
                make_btn(
                    f"Price-Change Posts: {'ON' if auto_price else 'OFF'}",
                    callback_data="ch_tog:ch_price_posts",
                    style="success" if auto_price else "danger",
                )
            ],
            [
                make_btn(
                    f"Daily Price List: {'ON' if auto_daily else 'OFF'}",
                    callback_data="ch_tog:ch_daily_price_list",
                    style="success" if auto_daily else "danger",
                )
            ],
        ]
    )
    return text, markup



def build_category_catalog_text() -> str:
    """Admin price-list text: flat all-items list, no category headings."""
    entries = [e for e in get_all_catalog_entries(_catalog_cache)
               if e["in_stock"]]
    entries.sort(key=lambda e: (e["sort_order"], e["price_inr"],
                                e["short"].lower()))
    if not entries:
        return "No in-stock items available right now."
    lines = ["<b>🔥 Tirupati Bulk Digital — Live Price List</b>",
             "<i>All plans currently in stock · Bulk · Wholesale · Instant Delivery</i>",
             ""]
    for e in entries:
        lines.append(
            f"• <b>{escape(clip(e['name'], 42))}</b> · "
            f"<b>₹{e['price_inr']}</b> · {escape(e['stock_label'])}")
    lines.append("")
    lines.append("👇 Tap <b>Buy Now — Open Shop</b> below to order in @TirupatiBulkBot!")
    return "\n".join(lines)[:3900]


async def cmd_postcatalog(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    if not _catalog_cache:
        try:
            await fetch_catalog()
        except Exception:
            pass
    text = build_category_catalog_text()
    markup = InlineKeyboardMarkup([
        [make_btn("📢 Post to Channel", callback_data="pc_send", style="success")],
    ])
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_postcatalog_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    target = get_channel_target()
    if target is None:
        await query.answer("Set CHANNEL_ID on Render first.", show_alert=True)
        return
    text = build_category_catalog_text()
    ch_markup = InlineKeyboardMarkup([
        [make_btn("🛒 Buy Now — Open Shop", url=bot_deep_link("shop"), style="success")]
    ])
    try:
        await context.bot.send_message(chat_id=target, text=text, parse_mode=ParseMode.HTML, reply_markup=ch_markup)
        await query.answer("Catalog posted to channel!")
    except Exception as err:
        await query.answer(f"Failed: {err}", show_alert=True)


async def cmd_channel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    text, markup = build_channel_settings_view()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_channel_tog_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    key = query.data.split(":", 1)[1]
    if key not in ("ch_auto_btn", "ch_auto_orders", "ch_auto_restock",
                   "ch_auto_new_items", "ch_review_posts", "ch_price_posts", "ch_daily_price_list"):
        await query.answer()
        return
    cur = get_bool_setting(key, True)
    await db_set_setting(key, "0" if cur else "1")
    text, markup = build_channel_settings_view()
    await asyncio.gather(query.answer("Updated!"), edit_or_reply(query, text, markup))


async def _channel_post_common(update: Update, context: ContextTypes.DEFAULT_TYPE,
                               post, edited: bool = False) -> None:
    if not post or not is_target_channel(post.chat):
        return
    body = post.text or post.caption or ""
    group_id = str(getattr(post, "media_group_id", "") or "")
    msg_key = f"{post.chat_id}:{post.message_id}"
    if group_id:
        seen = _album_msgs.setdefault(group_id, [])
        if (post.chat_id, post.message_id) not in seen:
            seen.append((post.chat_id, post.message_id))
        if len(_album_msgs) > 100:
            _album_msgs.pop(next(iter(_album_msgs)), None)

    if has_nobtn(body) or (group_id and group_id in _album_nobtn_groups):
        # #nobtn present (originally or added by edit): no Buy button,
        # and strip the visible hashtag where Telegram allows editing.
        if group_id:
            _album_nobtn_groups.add(group_id)
        targets = list(_album_msgs.get(group_id, [])) if group_id else []
        if (post.chat_id, post.message_id) not in targets:
            targets.append((post.chat_id, post.message_id))
        for chat_id, message_id in targets:
            try:
                await context.bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=None)
            except TelegramError:
                pass  # no button there / not editable: nothing to remove
        if has_nobtn(body):
            await _remember_nobtn_msg(post.chat_id, post.message_id)
            cleaned = strip_nobtn(body)
            if cleaned != body.strip():
                try:
                    if post.text:
                        await context.bot.edit_message_text(
                            chat_id=post.chat_id, message_id=post.message_id,
                            text=cleaned)
                    elif post.caption:
                        await context.bot.edit_message_caption(
                            chat_id=post.chat_id, message_id=post.message_id,
                            caption=cleaned)
                except TelegramError as err:
                    log.warning("Could not strip #nobtn from channel post %s: %s",
                                post.message_id, err)
        return

    if msg_key in _nobtn_remembered_ids():
        return  # we stripped #nobtn ourselves; do not re-attach on our edit
    if edited:
        return  # edits never add a button; only remove (handled above)
    if not get_bool_setting("ch_auto_btn", True):
        return
    if post.reply_markup:
        return
    if group_id and not post.caption:
        return  # album: button goes on the captioned item only
    markup = InlineKeyboardMarkup(
        [[make_btn("🛒 Buy Now", url=bot_deep_link("shop"), style="success")]]
    )
    try:
        await context.bot.edit_message_reply_markup(
            chat_id=post.chat_id,
            message_id=post.message_id,
            reply_markup=markup,
        )
    except TelegramError as err:
        log.warning("Could not attach Buy Now button to channel post %s: %s", post.message_id, err)


async def handle_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _channel_post_common(update, context, update.channel_post, edited=False)


async def handle_edited_channel_post(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _channel_post_common(update, context, update.edited_channel_post, edited=True)



# === ADMIN: /setshopbanner, /addstock, /testrich ===
async def cmd_setshopbanner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    if context.args and context.args[0].strip().lower() in ("clear", "remove", "delete", "none"):
        await db_set_setting("shop_banner_photo_id", "")
        context.bot_data.pop("shop_banner_file_id", None)
        await update.message.reply_text(
            "Cleared saved <b>/shop</b> header banner. Default repo file or text layout will be used.",
            parse_mode=ParseMode.HTML,
        )
        return
    context.user_data["awaiting_shop_banner"] = True
    await update.message.reply_text(
        "<b>Set /shop Categories Header Banner</b>\n"
        "Send your standalone <b>16:9 Shop Categories banner photo</b> right here "
        "(turn on Telegram's <b>HD</b> toggle for crisp text).\n\n"
        "<i>I'll save it permanently and show a live /shop preview. Use <code>/setshopbanner clear</code> to remove it, or /start to cancel.</i>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_setwelcomebanner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    if context.args and context.args[0].strip().lower() in ("clear", "remove", "delete", "none"):
        await db_set_setting("welcome_banner_photo_id", "")
        context.bot_data.pop("welcome_banner_file_id", None)
        await update.message.reply_text(
            "Cleared saved <b>/start</b> welcome banner. Default repo file or text layout will be used.",
            parse_mode=ParseMode.HTML,
        )
        return
    context.user_data["awaiting_welcome_banner"] = True
    await update.message.reply_text(
        "<b>Set /start Welcome Header Banner</b>\n"
        "Send your standalone <b>16:9 Welcome banner photo</b> right here "
        "(turn on Telegram's <b>HD</b> toggle for crisp text).\n\n"
        "<i>I'll save it permanently and show a live /start preview. Use <code>/setwelcomebanner clear</code> to remove it, or /start to cancel.</i>",
        parse_mode=ParseMode.HTML,
    )


async def cmd_setproductbanner(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    if context.args and context.args[0].strip().lower() in ("clear", "remove", "delete", "none"):
        await db_set_setting("product_banner_photo_id", "")
        await update.message.reply_text(
            "Cleared saved default <b>Product Description</b> banner.",
            parse_mode=ParseMode.HTML,
        )
        return
    context.user_data["awaiting_product_banner"] = True
    await update.message.reply_text(
        "<b>Set Default Product Description Banner</b>\n"
        "Send your standalone <b>16:9 Product Description banner photo</b> right here "
        "(turn on Telegram's <b>HD</b> toggle for crisp text).\n\n"
        "<i>Used automatically on any product without its own custom photo. Use <code>/setproductbanner clear</code> to remove it, or /start to cancel.</i>",
        parse_mode=ParseMode.HTML,
    )


def build_addstock_cat_view() -> tuple[str, InlineKeyboardMarkup]:
    rows: list[list[InlineKeyboardButton]] = []
    for cat in CAT_ORDER:
        own_items = [it for it in _items_store.values() if it["source"] == "m" and it["cat"] == cat]
        stocked_cnt = sum(1 for it in own_items if get_vault_stats("m", it["item_id"])["avail"] > 0)
        rows.append(
            [
                make_btn(
                    f"{CATEGORIES[cat]['label']} ({stocked_cnt}/{len(own_items)} with keys)",
                    callback_data=f"as_cat:{cat}:0",
                    style="primary",
                )
            ]
        )
    text = (
        "<b>🔑 Key Stock Vault — Add Keys</b>\n"
        "Pick a category to select one of your <b>Own Items</b> and paste keys/codes (1 line = 1 key).\n\n"
        "<i>As soon as you approve an order, the bot auto-delivers 1 unused key and decrements stock!</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


def build_addstock_items_view(cat: str, page: int) -> tuple[str, InlineKeyboardMarkup]:
    items = sorted(
        (it for it in _items_store.values() if it["source"] == "m" and it["cat"] == cat),
        key=lambda x: (x.get("group_key") or "zzz", int(x.get("sort_order", 50)), x["name"].lower()),
    )
    per_page = 12
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    page = max(0, min(page, total_pages - 1))
    chunk = items[page * per_page : (page + 1) * per_page]

    rows: list[list[InlineKeyboardButton]] = []
    for it in chunk:
        vst = get_vault_stats("m", it["item_id"])
        tag = f"[{vst['avail']} keys]" if vst["total"] > 0 else "[Manual]"
        label = f"{tag} {clip(it['short_label'] or it['name'], 24)}"
        rows.append(
            [
                make_btn(
                    label,
                    callback_data=f"as_pick:m:{it['item_id']}",
                    style="success" if vst["avail"] > 0 else ("danger" if vst["total"] > 0 else None),
                )
            ]
        )
    if total_pages > 1:
        nav: list[InlineKeyboardButton] = []
        if page > 0:
            nav.append(make_btn("◀ Prev", callback_data=f"as_cat:{cat}:{page - 1}"))
        nav.append(make_btn(f"{page + 1}/{total_pages}", callback_data=f"as_cat:{cat}:{page}"))
        if page < total_pages - 1:
            nav.append(make_btn("Next ▶", callback_data=f"as_cat:{cat}:{page + 1}"))
        rows.append(nav)
    rows.append([make_btn("◀ Back", callback_data="as_home", style="danger")])
    text = (
        f"<b>🔑 Add Keys — {escape(CATEGORIES[cat]['label'])}</b>\n"
        "<i>Green = keys ready · Red = vault empty (0 left) · Plain = manual item</i>\n"
        "<i>Need a brand-new item like Windows 11 Pro? Add it in /panel first, then upload keys here.</i>"
        f"{FULL_WIDTH_PAD}"
    )
    return text, InlineKeyboardMarkup(rows)


async def cmd_addstock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    if context.args:
        raw_id = context.args[0].strip()
        cur = _items_store.get(("m", raw_id))
        if not cur:
            await update.message.reply_text(
                f"Own Item <code>{escape(raw_id)}</code> not found. Run /addstock with no ID to pick from buttons.",
                parse_mode=ParseMode.HTML,
            )
            return
        vst = get_vault_stats("m", raw_id)
        context.user_data["awaiting_stock_keys"] = {
            "source": "m",
            "item_id": raw_id,
            "name": str(cur["name"]),
        }
        await update.message.reply_text(
            f"<b>🔑 Paste Keys for {escape(cur['name'])}</b>\n"
            f"Current vault: <b>{vst['avail']} unused</b> · {vst['sold']} sold\n\n"
            "Paste one or more keys/codes right here (<b>1 line = 1 key</b>). "
            "Duplicates (unused or sold) are skipped automatically.\n"
            "<i>Send /start to cancel.</i>",
            parse_mode=ParseMode.HTML,
        )
        return
    text, markup = build_addstock_cat_view()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def handle_addstock_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    data = query.data
    if data == "as_home":
        context.user_data.pop("awaiting_stock_keys", None)
        text, markup = build_addstock_cat_view()
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return
    if data.startswith("as_cat:"):
        _, cat, page_s = data.split(":", 2)
        context.user_data.pop("awaiting_stock_keys", None)
        text, markup = build_addstock_items_view(cat, int(page_s))
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return
    if data.startswith("as_pick:"):
        _, src, item_id = data.split(":", 2)
        cur = _items_store.get((src, item_id))
        if not cur:
            await query.answer("Item not found.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_stock_keys"] = {
            "source": src,
            "item_id": item_id,
            "name": str(cur["name"]),
        }
        vst = get_vault_stats(src, item_id)
        markup = InlineKeyboardMarkup(
            [[make_btn("◀ Cancel", callback_data=f"as_cat:{cur['cat']}:0", style="danger")]]
        )
        text = (
            f"<b>🔑 Paste Keys for {escape(cur['name'])}</b>\n"
            f"Current vault: <b>{vst['avail']} unused</b> · {vst['sold']} sold\n\n"
            "Reply right here with one or more keys/codes (<b>1 line = 1 key</b>).\n"
            "<i>Duplicates against unused &amp; sold keys are automatically skipped.</i>"
        )
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))


async def cmd_testrich(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    if not _catalog_cache:
        try:
            await fetch_catalog()
        except Exception:
            pass
    target_info = None
    if context.args:
        raw_id = context.args[0].strip()
        if raw_id.isdigit():
            target_info = resolve_item_from_cache("q", str(int(raw_id))) or resolve_item_from_cache("m", raw_id)
        else:
            target_info = resolve_item_from_cache("m", raw_id) or resolve_item_from_cache("q", raw_id)
    if target_info is None:
        for it in sorted(_items_store.values(), key=lambda x: (not bool(x.get("image_url")), x["source"], x["name"])):
            if not it.get("enabled", True):
                continue
            cand = resolve_item_from_cache(it["source"], str(it["item_id"]))
            if cand:
                target_info = cand
                break
    if target_info is None:
        await update.message.reply_text("No available item found to test.")
        return

    photo_src = str(target_info.get("image_url") or "").strip()
    photo_kind = (
        "none" if not photo_src else ("https_url" if photo_src.startswith(("https://", "http://")) else "tg_file_id")
    )
    markup = build_product_markup(target_info, is_admin_user=True, include_popup_btn=False, user_id=ADMIN_ID)
    ok, diag = await send_rich_product_card_debug(update.message.chat_id, target_info, markup)

    lines = [
        f"<b>/testrich Diagnostic</b> — {'✅ SUCCESS' if ok else '❌ FAILED (will use Mini App fallback)'}",
        f"Item: <b>{escape(target_info['name'])}</b> (<code>{escape(target_info['source'])}:{escape(target_info['id'])}</code>)",
        f"Photo type: <code>{photo_kind}</code>",
        "",
    ]
    for d in diag:
        mark = "✅" if d["ok"] else "❌"
        lines.append(f"{mark} <b>{escape(d['attempt'])}</b> (HTTP {d['http']}): <code>{escape(d['detail'])}</code>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)




# === TWO-WAY MANUAL ORDER CHAT RELAY (/chats, Send Final Login/Key, 2-Tap Complete) ===
def _age_text(ts: float) -> str:
    if not ts:
        return "just now"
    secs = max(0, int(time.time() - float(ts)))
    if secs < 60:
        return f"{secs}s ago"
    mins = secs // 60
    if mins < 60:
        return f"{mins}m ago"
    hrs = mins // 60
    if hrs < 24:
        return f"{hrs}h {mins % 60}m ago"
    return f"{hrs // 24}d ago"


def _stage_label(stage: str) -> str:
    labels = {
        "need_contact": "Send Login or Ask Details",
        "login_sent": "Login Sent — Ready to Send OTP",
        "otp_sent": "OTP Sent — Ready to Complete",
        "waiting_contact": "Waiting for Email / Number",
        "waiting_email": "Waiting for Email ID",
        "waiting_phone": "Waiting for Mobile Number",
        "need_auth": "Got Contact — Ask OTP",
        "cancelled": "Cancelled & Wallet Added",
        "waiting_otp": "Waiting for OTP",
        "waiting_pass": "Waiting for Password",
        "ready_complete": "Ready to Activate & Complete",
        "completed": "Completed",
    }
    return labels.get(stage or "need_contact", "In Progress")


def order_chat_admin_markup(ref: str, stage: str = "need_contact") -> InlineKeyboardMarkup:
    """Exact layout asked by Tirupati Bulk Digital:
    Row1 Ask Email/Number | Ask OTP
    Row2 Send Email/Number | Send OTP
    Row3 Send ID & Password
    Row4 Custom Message
    then Complete, then Cancel & Wallet.
    """
    return InlineKeyboardMarkup(
        [
            [
                make_btn("Ask Email/Number", callback_data=f"chat_ask_contact:{ref}", style="primary"),
                make_btn("Ask OTP", callback_data=f"chat_ask_otp:{ref}", style="primary"),
            ],
            [
                make_btn("Send Email/Number", callback_data=f"chat_send_login:{ref}", style="primary"),
                make_btn("Send OTP", callback_data=f"chat_send_otp:{ref}", style="primary"),
            ],
            [make_btn("Send ID & Password", callback_data=f"chat_send_idpass:{ref}", style="primary")],
            [make_btn("Custom Message", callback_data=f"chat_custom_msg:{ref}")],
            [make_btn("Complete", callback_data=f"chat_complete:{ref}", style="success")],
            [make_btn("Cancel & Wallet", callback_data=f"chat_cancel_ord_ask:{ref}", style="danger")],
        ]
    )

def build_chat_card_text(od: dict, heading: str = "Order Chat Open") -> str:
    tag = "[DEMO] " if od.get("demo_mode", DEMO_MODE) else ""
    buyer_lbl = escape(clip(str(od.get("buyer_name") or "Customer"), 40))
    uname = str(od.get("buyer_username") or "").strip()
    uname_part = f" ({escape(uname)})" if uname else ""
    stage = str(od.get("chat_stage") or "need_contact")
    return (
        f"<b>{tag}💬 {escape(heading)}</b>\n"
        f"Ref: <code>{escape(od['ref'])}</code>\n"
        f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 120))}</b>\n"
        f"Buyer: {buyer_lbl}{uname_part}\n"
        f"Buyer ID: <code>{int(od['buyer_id'])}</code>\n"
        f"Step: <b>{escape(_stage_label(stage))}</b>\n"
        f"Last activity: {_age_text(float(od.get('updated_at') or od.get('created_at') or 0))}\n"
        + ((buyer_details_line(od) + "\n") if buyer_details_line(od) else "")
        + "\n<i>Tap a quick button below — or swipe-reply to chat freely. "
        "Tap Complete (Done) to close; a screenshot is optional.</i>"
    )


async def send_order_chat_card(
    context: ContextTypes.DEFAULT_TYPE,
    buyer_id: int,
    ref: str,
    name: str,
    details: str,
    heading: str = "Order Chat Open",
) -> None:
    od = _orders_store.get(ref) or {
        "ref": ref,
        "buyer_id": buyer_id,
        "buyer_name": "Customer",
        "buyer_username": "",
        "item_name": name,
        "buyer_details": details,
        "demo_mode": DEMO_MODE,
        "created_at": time.time(),
        "updated_at": time.time(),
    }
    if details and details != "Not provided":
        od = dict(od)
        od["buyer_details"] = details
    text = build_chat_card_text(od, heading=heading)
    sent = await context.bot.send_message(
        chat_id=ADMIN_ID,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=order_chat_admin_markup(ref, str(od.get("chat_stage") or "need_contact")),
    )
    context.bot_data.setdefault("manual_deliveries", {})[sent.message_id] = {
        "buyer_id": int(buyer_id),
        "ref": ref,
        "name": name,
    }


def build_chats_list_view() -> tuple[str, InlineKeyboardMarkup]:
    open_chats = get_all_open_chats()
    if not open_chats:
        text = (
            "<b>💬 Open Manual Order Chats</b>\n\n"
            "No active manual order chats right now.\n"
            "<i>Chats open automatically when you approve a manual (non-vault) order.</i>"
            f"{FULL_WIDTH_PAD}"
        )
        return text, InlineKeyboardMarkup([[make_btn("🔄 Refresh", callback_data="chat_list", style="primary")]])

    lines = [
        f"<b>💬 Open Manual Order Chats ({len(open_chats)})</b>\n",
        "<i>Tap any order below to open its controls, send final login/key, or confirm completion.</i>\n",
    ]
    rows: list[list[InlineKeyboardButton]] = []
    for od in open_chats[:20]:
        age = _age_text(float(od.get("updated_at") or od.get("created_at") or 0))
        bname = clip(str(od.get("buyer_name") or "Buyer"), 16)
        pname = clip(str(od.get("item_name") or "Plan"), 20)
        lines.append(
            f"• <code>{escape(od['ref'])}</code> — <b>{escape(pname)}</b> · {escape(bname)} (<i>{age}</i>)"
        )
        rows.append(
            [
                make_btn(
                    f"{od['ref']} · {pname} · {bname}",
                    callback_data=f"chat_view:{od['ref']}",
                    style="primary",
                )
            ]
        )
    if len(open_chats) > 20:
        lines.append(f"\n<i>...and {len(open_chats) - 20} more open chats</i>")
    rows.append([make_btn("🔄 Refresh", callback_data="chat_list", style="success")])
    return "\n".join(lines) + FULL_WIDTH_PAD, InlineKeyboardMarkup(rows)


async def cmd_chats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    clear_flow_state(context)
    text, markup = build_chats_list_view()
    await update.message.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)


async def _relay_buyer_msg_to_admin(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    od: dict,
    open_chats: list[dict],
) -> None:
    msg = update.message
    ref = od["ref"]
    buyer_id = int(od["buyer_id"])
    name = str(od.get("item_name") or "Your order")
    user = update.effective_user
    buyer_lbl = escape(clip(user.full_name or user.first_name or str(od.get("buyer_name") or "Customer"), 40))
    uname = f" (@{escape(user.username)})" if user.username else ""

    cur_stage = str(od.get("chat_stage") or "need_contact")
    if cur_stage in ("waiting_contact", "waiting_email", "waiting_phone"):
        next_stage = "need_auth"
        step_note = "Received Email / Number — tap Ask OTP below" if cur_stage == "waiting_contact" else ("Received Email ID" if cur_stage == "waiting_email" else "Received Mobile Number")
    elif cur_stage in ("waiting_otp", "waiting_pass"):
        next_stage = "ready_complete"
        step_note = "Received OTP" if cur_stage == "waiting_otp" else "Received Password"
    else:
        next_stage = cur_stage
        step_note = ""

    stage_line = f"\nStep: <b>{escape(step_note)}</b>" if step_note else ""
    header = (
        f"💬 <b>Buyer Message</b> · Ref: <code>{escape(ref)}</code>\n"
        f"Plan: <b>{escape(clip(name, 80))}</b>\n"
        f"Buyer: {buyer_lbl}{uname} · Buyer ID: <code>{buyer_id}</code>"
        f"{stage_line}"
    )
    markup = order_chat_admin_markup(ref, next_stage)

    try:
        if msg.photo:
            cap = (msg.caption or "").strip()
            full_cap = (header + (f"\n\n{escape(cap)}" if cap else ""))[:1000]
            sent = await context.bot.send_photo(
                chat_id=ADMIN_ID,
                photo=msg.photo[-1].file_id,
                caption=full_cap,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        elif msg.document:
            cap = (msg.caption or "").strip()
            full_cap = (header + (f"\n\n{escape(cap)}" if cap else ""))[:1000]
            sent = await context.bot.send_document(
                chat_id=ADMIN_ID,
                document=msg.document.file_id,
                caption=full_cap,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        elif msg.video:
            cap = (msg.caption or "").strip()
            full_cap = (header + (f"\n\n{escape(cap)}" if cap else ""))[:1000]
            sent = await context.bot.send_video(
                chat_id=ADMIN_ID,
                video=msg.video.file_id,
                caption=full_cap,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        elif msg.voice:
            cap = (msg.caption or "").strip()
            full_cap = (header + (f"\n\n{escape(cap)}" if cap else ""))[:1000]
            sent = await context.bot.send_voice(
                chat_id=ADMIN_ID,
                voice=msg.voice.file_id,
                caption=full_cap,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        else:
            body = clip(msg.text or "", 3000)
            copy_block = f"<code>{escape(body)}</code>" if len(body) <= 120 and "\n" not in body else f"<pre>{escape(body)}</pre>"
            sent = await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=f"{header}\n\n{copy_block}",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        context.bot_data.setdefault("manual_deliveries", {})[sent.message_id] = {
            "buyer_id": buyer_id,
            "ref": ref,
            "name": name,
        }
        if next_stage != cur_stage:
            await db_set_chat_stage(ref, next_stage)
        else:
            await db_touch_order(ref)
    except Exception as err:
        log.warning("Failed relaying buyer message for %s: %s", ref, err)
        await msg.reply_text("Could not send your message right now. Please try again or contact @JayShriKrishna1.")
        return

    ack_rows: list[list[InlineKeyboardButton]] = []
    if len(open_chats) > 1:
        switch_row = [
            make_btn(
                f"Switch to {c['ref']}",
                callback_data=f"bc_pick:{c['ref']}",
                style="primary",
            )
            for c in open_chats
            if c["ref"] != ref
        ][:2]
        if switch_row:
            ack_rows.append(switch_row)
    ack_markup = InlineKeyboardMarkup(ack_rows) if ack_rows else None
    ack_text = (
        f"✅ Received! We'll send the next step shortly (Ref: <code>{escape(ref)}</code>)."
        if step_note
        else f"✅ Sent to support (Ref: <code>{escape(ref)}</code>). Reply anytime until complete."
    )
    await msg.reply_text(
        ack_text,
        parse_mode=ParseMode.HTML,
        reply_markup=ack_markup,
    )


async def handle_admin_final_delivery(
    update: Update, context: ContextTypes.DEFAULT_TYPE, target: dict
) -> None:
    buyer_id = int(target["buyer_id"])
    ref = str(target["ref"])
    name = str(target["name"])
    msg = update.message

    od = _orders_store.get(ref)
    if od and od.get("status") == "delivered":
        await msg.reply_text(
            f"⚠️ Order <code>{escape(ref)}</code> is already marked complete.",
            parse_mode=ParseMode.HTML,
        )
        return

    header = (
        f"<b>📦 Delivery Details</b>\n"
        f"Ref: <code>{escape(ref)}</code>\n"
        f"Plan: <b>{escape(clip(name, 120))}</b>"
    )
    footer = (
        "\n\n<i>Reply right here if you need an OTP or any help. "
        "We'll mark this order complete once you're all set!</i>"
    )
    markup = InlineKeyboardMarkup([contact_buttons()])

    try:
        if msg.photo:
            body = clip(msg.caption or "", 500)
            caption = header + (f"\n\n{escape(body)}" if body else "") + footer
            await context.bot.send_photo(
                chat_id=buyer_id,
                photo=msg.photo[-1].file_id,
                caption=caption[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        elif msg.document:
            body = clip(msg.caption or "", 500)
            caption = header + (f"\n\n{escape(body)}" if body else "") + footer
            await context.bot.send_document(
                chat_id=buyer_id,
                document=msg.document.file_id,
                caption=caption[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        elif msg.video:
            body = clip(msg.caption or "", 500)
            caption = header + (f"\n\n{escape(body)}" if body else "") + footer
            await context.bot.send_video(
                chat_id=buyer_id,
                video=msg.video.file_id,
                caption=caption[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        elif msg.voice:
            await context.bot.send_voice(
                chat_id=buyer_id,
                voice=msg.voice.file_id,
                caption=(header + footer)[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
        else:
            body = clip(msg.text or "", 2800)
            text = f"{header}\n\n<pre>{escape(body)}</pre>{footer}"
            await context.bot.send_message(
                chat_id=buyer_id,
                text=text,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )

        await db_touch_order(ref)
        await msg.reply_text(
            f"📦 Final login/key sent to buyer for <code>{escape(ref)}</code>.\n"
            "<i>Order is STILL OPEN — tap below once you're ready to confirm completion.</i>",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [
                    [make_btn("Complete", callback_data=f"chat_complete:{ref}", style="success")],
                    [make_btn("📦 Send Another Login / Key", callback_data=f"chat_final:{ref}", style="primary")],
                ]
            ),
        )
    except Exception as err:
        await msg.reply_text(f"Sending final delivery failed for buyer {buyer_id}: {err}")




async def finalize_order_completion(
    context: ContextTypes.DEFAULT_TYPE,
    ref: str,
    admin_msg=None,
    custom_note: str = "",
    photo_id: str | None = None,
    doc_id: str | None = None,
    video_id: str | None = None,
    reply_target=None,
) -> None:
    od = _orders_store.get(ref)
    if not od:
        if reply_target:
            await reply_target.reply_text("Order not found.")
        return
    if od.get("status") == "delivered":
        if reply_target:
            await reply_target.reply_text(
                f"⚠️ Order <code>{escape(ref)}</code> is already marked complete.",
                parse_mode=ParseMode.HTML,
            )
        return

    context.user_data.pop("awaiting_final_delivery", None)
    context.user_data.pop("awaiting_complete_proof", None)
    await db_update_order_status(ref, "delivered", delivered=True, chat_active=False, chat_stage="completed")

    buyer_id = int(od["buyer_id"])
    name = str(od.get("item_name") or "Your plan")
    if _bot_app_ref is not None:
        try:
            bud = _bot_app_ref.user_data.get(buyer_id)
            if isinstance(bud, dict) and bud.get("active_chat_ref") == ref:
                bud.pop("active_chat_ref", None)
        except Exception:
            pass

    note_clean = (custom_note or "").strip()
    note_line = f"\n\n<b>{escape(clip(note_clean, 450))}</b>" if note_clean else ""
    base_text = (
        f"<b>✅ Order Completed!</b>\n"
        f"Ref: <code>{escape(ref)}</code>\n"
        f"Plan: <b>{escape(clip(name, 120))}</b>"
        f"{note_line}\n\n"
        "Thank you for ordering with Tirupati Bulk Digital! This order chat is now closed."
    )
    buyer_markup = InlineKeyboardMarkup(
        [
            [make_btn("🛒 Browse Shop", callback_data="shop", style="primary")],
            contact_buttons(),
        ]
    )
    buyer_err = ""
    try:
        if photo_id:
            await context.bot.send_photo(
                chat_id=buyer_id,
                photo=photo_id,
                caption=base_text[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=buyer_markup,
            )
        elif doc_id:
            await context.bot.send_document(
                chat_id=buyer_id,
                document=doc_id,
                caption=base_text[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=buyer_markup,
            )
        elif video_id:
            await context.bot.send_video(
                chat_id=buyer_id,
                video=video_id,
                caption=base_text[:1000],
                parse_mode=ParseMode.HTML,
                reply_markup=buyer_markup,
            )
        else:
            await context.bot.send_message(
                chat_id=buyer_id,
                text=base_text,
                parse_mode=ParseMode.HTML,
                reply_markup=buyer_markup,
            )
    except Exception as err:
        buyer_err = f"\n<i>(Could not notify buyer: {escape(str(err)[:120])})</i>"

    fire_and_forget(
        post_order_to_channel(
            context.bot,
            od["source"],
            od["item_id"],
            name,
            int(od.get("amount_inr") or 0),
            od.get("delivery", "manual"),
            str(od.get("buyer_name") or ""),
        )
    )
    summary = (
        f"✅ <b>Order Completed &amp; Closed</b>\n"
        f"Ref: <code>{escape(ref)}</code> · Plan: <b>{escape(clip(name, 100))}</b>\n"
        f"Buyer ID: <code>{buyer_id}</code>{buyer_err}"
    )
    if admin_msg is not None:
        await admin_msg.reply_text(summary, parse_mode=ParseMode.HTML)
    elif reply_target is not None:
        await reply_target.reply_text(summary, parse_mode=ParseMode.HTML)


async def handle_admin_complete_order(
    update: Update, context: ContextTypes.DEFAULT_TYPE, target: dict
) -> None:
    msg = update.message
    ref = str(target["ref"])
    await finalize_order_completion(
        context,
        ref,
        admin_msg=msg,
        custom_note=(msg.caption or msg.text or "").strip(),
        photo_id=msg.photo[-1].file_id if msg.photo else None,
        doc_id=msg.document.file_id if msg.document else None,
        video_id=msg.video.file_id if msg.video else None,
    )


async def handle_chat_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data

    if data.startswith("bc_pick:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or int(od.get("buyer_id") or 0) != query.from_user.id or not od.get("chat_active") or od.get("status") != "approved":
            await query.answer("That order chat is no longer open.", show_alert=True)
            return
        context.user_data["active_chat_ref"] = ref
        await asyncio.gather(
            query.answer(f"Switched to {ref}"),
            edit_or_reply(
                query,
                f"Active chat switched to <b>{escape(ref)}</b> ({escape(clip(str(od.get('item_name') or ''), 50))}).\n"
                "Send your next message, OTP, or screenshot right here.",
            ),
        )
        return

    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return

    if data == "chat_list":
        text, markup = build_chats_list_view()
        await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
        return

    if data.startswith("chat_view:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od:
            await query.answer("Order not found.", show_alert=True)
            return
        if not od.get("chat_active") or od.get("status") != "approved":
            await query.answer(f"Order {ref} is already {od.get('status')}.", show_alert=True)
            text, markup = build_chats_list_view()
            await edit_or_reply(query, text, markup)
            return
        text = build_chat_card_text(od, heading="Order Chat Open")
        cur_mk = order_chat_admin_markup(ref, str(od.get("chat_stage") or "need_contact"))
        rows = list(cur_mk.inline_keyboard) + [[make_btn("◀ All Open Chats", callback_data="chat_list")]]
        await asyncio.gather(query.answer(), edit_or_reply(query, text, InlineKeyboardMarkup(rows)))
        return

    if data.startswith(("chat_ask_contact:", "chat_ask_email:", "chat_ask_phone:", "chat_ask_otp:", "chat_ask_pass:")):
        act_key, ref = data.split(":", 1)
        od = _orders_store.get(ref)
        if not od or od.get("status") == "delivered":
            await query.answer("Order already completed or not found.", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return

        prompts = {
            "chat_ask_contact": (
                "waiting_contact",
                f"📧/📱 <b>Email ID or Mobile Number Needed</b> (Ref: <code>{escape(ref)}</code>)\n\n"
                "Please reply with <b>either</b> your <b>Email ID</b> or <b>Mobile Number</b> for activation.",
                f"📧/📱 Asked buyer for <b>Email ID / Mobile Number</b> (<code>{escape(ref)}</code>). Waiting for reply...",
            ),
            "chat_ask_email": (
                "waiting_email",
                f"📧 <b>Email ID Needed</b> (Ref: <code>{escape(ref)}</code>)\n\n"
                "Please reply with your <b>Email ID</b> for activation.",
                f"📧 Asked buyer for <b>Email ID</b> (<code>{escape(ref)}</code>). Waiting for reply...",
            ),
            "chat_ask_phone": (
                "waiting_phone",
                f"📱 <b>Mobile Number Needed</b> (Ref: <code>{escape(ref)}</code>)\n\n"
                "Please reply with your <b>Mobile Number</b> for activation.",
                f"📱 Asked buyer for <b>Mobile Number</b> (<code>{escape(ref)}</code>). Waiting for reply...",
            ),
            "chat_ask_otp": (
                "waiting_otp",
                f"🔢 <b>OTP Needed</b> (Ref: <code>{escape(ref)}</code>)\n\n"
                "Please reply with the <b>OTP</b> you receive right now to complete activation.",
                f"🔢 Asked buyer for <b>OTP</b> (<code>{escape(ref)}</code>). Waiting for reply...",
            ),
            "chat_ask_pass": (
                "waiting_pass",
                f"🔑 <b>Password Needed</b> (Ref: <code>{escape(ref)}</code>)\n\n"
                "Please reply with your account <b>Password</b> so we can complete activation.",
                f"🔑 Asked buyer for <b>Password</b> (<code>{escape(ref)}</code>). Waiting for reply...",
            ),
        }
        new_stage, buyer_text, admin_ack = prompts[act_key]
        buyer_id = int(od["buyer_id"])
        try:
            await context.bot.send_message(
                chat_id=buyer_id,
                text=buyer_text,
                parse_mode=ParseMode.HTML,
            )
        except Exception as err:
            await query.answer(f"Could not message buyer: {err}", show_alert=True)
            return

        await db_set_chat_stage(ref, new_stage)
        # Keep the buyer's active chat pointed at this order so their reply routes straight back
        if _bot_app_ref is not None:
            try:
                _bot_app_ref.user_data[buyer_id]["active_chat_ref"] = ref
            except Exception:
                pass
        await asyncio.gather(
            query.answer("Sent to buyer!"),
            query.message.reply_text(
                admin_ack,
                parse_mode=ParseMode.HTML,
                reply_markup=order_chat_admin_markup(ref, new_stage),
            ),
        )
        return

    if data.startswith("chat_complete:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or od.get("status") == "delivered":
            await query.answer("Order already completed or not found.", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_complete_proof"] = {
            "ref": ref,
            "buyer_id": int(od["buyer_id"]),
            "name": str(od.get("item_name") or "Your order"),
        }
        markup = InlineKeyboardMarkup(
            [
                [make_btn('✅ Send Default "Done" & Complete', callback_data=f"chat_done_now:{ref}", style="success")],
                [make_btn("↩️ Keep Chat Open", callback_data=f"chat_cancel_complete:{ref}", style="danger")],
            ]
        )
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                f"<b>✅ Complete Order — <code>{escape(ref)}</code></b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n\n"
                "Tap <b>Done</b> below to close this order.\n"
                "<i>A completion screenshot is optional — send one here only "
                "if you want the buyer to receive it. It is never forced.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
        )
        return

    if data.startswith("chat_cancel_complete:"):
        ref = data.split(":", 1)[1]
        context.user_data.pop("awaiting_complete_proof", None)
        od = _orders_store.get(ref) or {}
        await asyncio.gather(
            query.answer("Chat kept open"),
            edit_or_reply(
                query,
                f"💬 Order <code>{escape(ref)}</code> kept open.",
                order_chat_admin_markup(ref, str(od.get("chat_stage") or "ready_complete")),
            ),
        )
        return

    if data.startswith("chat_done_now:"):
        ref = data.split(":", 1)[1]
        await query.answer("Completing order...")
        await finalize_order_completion(
            context,
            ref,
            custom_note="Done! Your plan is now active.",
            reply_target=query.message,
        )
        return

    if data.startswith("chat_send_login:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or od.get("status") == "delivered":
            await query.answer("Order already completed or not found.", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_outbound_login"] = {
            "ref": ref,
            "buyer_id": int(od["buyer_id"]),
            "name": str(od.get("item_name") or "Your order"),
        }
        markup = InlineKeyboardMarkup(
            [[make_btn("Cancel", callback_data=f"chat_cancel_out:{ref}", style="danger")]]
        )
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                f"<b>📤 Send Login (Email / Number) — <code>{escape(ref)}</code></b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n\n"
                "Send the shared <b>email ID or mobile number</b> right here.\n"
                "<i>The buyer will receive it in a tap-to-copy card — and the chat stays open so you can send the OTP next.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
        )
        return

    if data.startswith("chat_send_otp:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or od.get("status") == "delivered":
            await query.answer("Order already completed or not found.", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_outbound_otp"] = {
            "ref": ref,
            "buyer_id": int(od["buyer_id"]),
            "name": str(od.get("item_name") or "Your order"),
        }
        markup = InlineKeyboardMarkup(
            [[make_btn("Cancel", callback_data=f"chat_cancel_out:{ref}", style="danger")]]
        )
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                f"<b>🔢 Send OTP — <code>{escape(ref)}</code></b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n\n"
                "Type the <b>OTP code</b> right here.\n"
                "<i>Sent immediately to the buyer in a tap-to-copy box — chat stays open in case they need another OTP.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
        )
        return

    if data.startswith(("chat_send_idpass:", "chat_custom_msg:")):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or od.get("status") == "delivered":
            await query.answer("Order already completed or not found.", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return
        clear_flow_state(context)
        markup = InlineKeyboardMarkup(
            [[make_btn("Cancel", callback_data=f"chat_cancel_out:{ref}", style="danger")]]
        )
        if data.startswith("chat_send_idpass:"):
            context.user_data["awaiting_outbound_idpass"] = {
                "ref": ref, "buyer_id": int(od["buyer_id"]),
                "name": str(od.get("item_name") or "Your order"), "step": "id",
            }
            prompt = (
                f"<b>Send ID &amp; Password — <code>{escape(ref)}</code></b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n\n"
                "Step 1 of 2: send the <b>ID</b> (email / username / number) here.\n"
                "<i>Then I will ask for the password and send both together. "
                "The password is relayed only — never stored.</i>"
            )
        else:
            context.user_data["awaiting_custom_msg"] = {
                "ref": ref, "buyer_id": int(od["buyer_id"]),
                "name": str(od.get("item_name") or "Your order"),
            }
            prompt = (
                f"<b>Custom Message — <code>{escape(ref)}</code></b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n\n"
                "Type your message here and I will relay it to the buyer "
                "in this order chat."
            )
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(prompt, parse_mode=ParseMode.HTML,
                                     reply_markup=markup),
        )
        return

    if data.startswith("chat_cancel_out:"):
        ref = data.split(":", 1)[1]
        context.user_data.pop("awaiting_outbound_login", None)
        context.user_data.pop("awaiting_outbound_otp", None)
        context.user_data.pop("awaiting_outbound_idpass", None)
        context.user_data.pop("awaiting_custom_msg", None)
        od = _orders_store.get(ref) or {}
        await asyncio.gather(
            query.answer("Cancelled"),
            edit_or_reply(
                query,
                f"Cancelled for <code>{escape(ref)}</code>. Chat stays open.",
                order_chat_admin_markup(ref, str(od.get("chat_stage") or "need_contact")),
            ),
        )
        return

    if data.startswith("chat_final:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or od.get("status") == "delivered":
            await query.answer("Order already completed or not found.", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return
        clear_flow_state(context)
        context.user_data["awaiting_final_delivery"] = {
            "ref": ref,
            "buyer_id": int(od["buyer_id"]),
            "name": str(od.get("item_name") or "Your order"),
        }
        markup = InlineKeyboardMarkup(
            [[make_btn("Cancel", callback_data=f"chat_cancel_final:{ref}", style="danger")]]
        )
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                f"<b>📦 Send Final Login / Key — <code>{escape(ref)}</code></b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n\n"
                "Send the credentials, activation link, code, or screenshot/file right here.\n"
                "<i>It will be sent in a tap-to-copy card — and the order will stay open until you confirm completion.</i>",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
        )
        return

    if data.startswith("chat_cancel_final:"):
        ref = data.split(":", 1)[1]
        context.user_data.pop("awaiting_final_delivery", None)
        od = _orders_store.get(ref) or {}
        await asyncio.gather(
            query.answer("Cancelled"),
            edit_or_reply(
                query,
                f"Cancelled sending final login/key for <code>{escape(ref)}</code>. Chat stays open.",
                order_chat_admin_markup(ref, str(od.get("chat_stage") or "need_contact")),
            ),
        )
        return

    if data.startswith("chat_done_ask:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od:
            await query.answer("Order not found.", show_alert=True)
            return
        if od.get("status") == "delivered":
            await query.answer("Already completed!", show_alert=True)
            return
        if od.get("status") == "rejected":
            await query.answer("Order was rejected.", show_alert=True)
            return
        markup = InlineKeyboardMarkup(
            [
                [make_btn("✅ Yes, Complete Order", callback_data=f"chat_done_ok:{ref}", style="success")],
                [make_btn("↩️ Keep Chat Open", callback_data=f"chat_keep:{ref}", style="danger")],
            ]
        )
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                f"<b>Confirm Order Completion?</b>\n"
                f"Ref: <code>{escape(ref)}</code>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 100))}</b>\n"
                f"Buyer ID: <code>{int(od['buyer_id'])}</code>\n\n"
                "Confirming will:\n"
                "• Close the live chat with the buyer\n"
                "• Mark the order <b>Delivered</b> (counted in /sales)\n"
                "• Send the buyer a completion receipt\n"
                "• Post to your channel (if enabled)",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
        )
        return

    if data.startswith("chat_keep:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref) or {}
        await asyncio.gather(
            query.answer("Chat kept open"),
            edit_or_reply(
                query,
                f"💬 Order <code>{escape(ref)}</code> kept open. Tap a button or swipe-reply to continue.",
                order_chat_admin_markup(ref, str(od.get("chat_stage") or "need_contact")),
            ),
        )
        return

    if data.startswith("chat_cancel_ord_ask:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od:
            await query.answer("Order not found.", show_alert=True)
            return
        if od.get("status") in FINAL_ORDER_STATUSES:
            await query.answer(f"Order already {od.get('status')}.", show_alert=True)
            return
        rows = [
            [make_btn(label, callback_data=f"ordcr:{ref}:{code}")]
            for code, label in CANCEL_REASONS.items()
        ]
        rows.append([make_btn("↩️ Keep Order Open", callback_data=f"ordv:{ref}", style="primary")])
        await asyncio.gather(
            query.answer(),
            query.message.reply_text(
                f"<b>Cancel order <code>{escape(ref)}</code> — pick a reason:</b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 90))}</b> · "
                f"₹{int(od.get('amount_inr') or 0)} · Buyer <code>{int(od.get('buyer_id') or 0)}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup(rows),
            ),
        )
        return

    if data.startswith("chat_cancel_ord_ok:"):
        ref = data.split(":", 1)[1]
        result = await cancel_order_with_credit(ref, "other", bot=context.bot)
        if not result.get("ok"):
            await query.answer(str(result.get("error") or "Could not cancel."), show_alert=True)
            return
        await asyncio.gather(
            query.answer("Cancelled & credited!"),
            edit_or_reply(
                query,
                f"✅ <b>Order Cancelled & Wallet Added</b>\n"
                f"Order: <code>{escape(ref)}</code>\n"
                f"Added to Tirupati Wallet: <b>₹{int(result['credit_issued_inr'])}</b> · "
                f"Buyer balance: <b>₹{int(result['new_balance'])}</b>",
            ),
        )
        return

    if data.startswith("chat_done_ok:"):
        ref = data.split(":", 1)[1]
        await query.answer("Order completed!")
        await finalize_order_completion(context, ref, reply_target=query.message)


async def cmd_products(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    try:
        catalog = await fetch_catalog(force_refresh=True)
        by_id = {int(p.get("id") or 0): p for p in catalog}
        lines = [f"Storage: {_storage_mode.upper()} | Total saved: {len(_items_store)}", "\n=== YOUR OWN ITEMS ==="]
        for it in sorted(
            (v for v in _items_store.values() if v["source"] == "m"),
            key=lambda x: (x["cat"], x["sort_order"], x["item_id"]),
        ):
            st = "HIDDEN" if not it.get("enabled", True) else ("IN" if it.get("in_stock", True) else "OUT")
            pic = " [IMG]" if it.get("image_url") else ""
            lines.append(f"[OWN:{it['cat'].upper()}:{st}]{pic} {it['item_id']} | {it['name']} | ₹{it['price_inr']}")

        lines.append("\n=== SAVED QAMIFY ITEMS ===")
        for it in sorted(
            (v for v in _items_store.values() if v["source"] == "q"),
            key=lambda x: (x["cat"], int(x["item_id"])),
        ):
            pid = int(it["item_id"])
            prod = by_id.get(pid)
            usd = prod.get("unit_price", "?") if prod else "?"
            stk = stock_count_text(prod) if prod else "Missing"
            if not it.get("enabled", True):
                st = "HIDDEN"
            elif prod and is_qamify_available(prod, it):
                st = "GREEN"
            else:
                st = "RED-OUT"
            pic = " [IMG]" if (it.get("image_url") or _extract_qamify_image_url(prod)) else ""
            lines.append(f"[{st}:{it['cat'].upper()}:{it['delivery'].upper()}]{pic} {pid} | {it['name']} | ${usd} -> ₹{it['price_inr']} | {stk}")
        await send_chunks(update, lines)
    except Exception as err:
        await update.message.reply_text(f"Error fetching products: {err}")


async def cmd_balance(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    url = f"{QAMIFY_BASE_URL}{QAMIFY_BALANCE_PATH}"
    last_bal = context.bot_data.get("last_balance")
    try:
        res = await get_http_client().get(url)
        if res.status_code == 200:
            data = res.json()
            bal = None
            for candidate in (
                data.get("balance"),
                data.get("wallet"),
                data.get("usd_balance"),
                (data.get("data") or {}).get("balance")
                if isinstance(data.get("data"), dict)
                else None,
            ):
                if candidate is not None:
                    bal = str(candidate)
                    break
            if bal is not None:
                context.bot_data["last_balance"] = bal
                await update.message.reply_text(
                    f"<b>Qamify Wallet Balance</b>\nBalance: <b>${escape(bal)}</b>\n"
                    f"Endpoint: <code>{escape(QAMIFY_BALANCE_PATH)}</code>",
                    parse_mode=ParseMode.HTML,
                )
                return
            await update.message.reply_text(
                f"HTTP 200 from <code>{escape(QAMIFY_BALANCE_PATH)}</code>:\n"
                f"<pre>{escape(str(data)[:1200])}</pre>",
                parse_mode=ParseMode.HTML,
            )
            return

        fallback = (
            f"\nLast seen from a live order: <b>${escape(str(last_bal))}</b>"
            if last_bal
            else "\nNo live order balance recorded since last restart."
        )
        await update.message.reply_text(
            f"<b>Could not read Qamify balance</b> (HTTP {res.status_code} on "
            f"<code>{escape(QAMIFY_BALANCE_PATH)}</code>).\n"
            "Set <code>QAMIFY_BALANCE_PATH</code> on Render if Qamify uses another path."
            f"{fallback}",
            parse_mode=ParseMode.HTML,
        )
    except Exception as err:
        fallback = f"\nLast seen balance: <b>${escape(str(last_bal))}</b>" if last_bal else ""
        await update.message.reply_text(
            f"Balance check error: {escape(str(err)[:300])}{fallback}",
            parse_mode=ParseMode.HTML,
        )


async def cmd_addcredit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Add/deduct Tirupati Wallet by @username, user ID, or order number.

    Always shows a confirm screen first (name/@username/ID/balance),
    because usernames can be mistyped or changed.
    """
    if not is_admin(update) or not update.message:
        return
    args = context.args or []
    if len(args) < 2:
        await update.message.reply_text(
            "Usage: <code>/addcredit @username 200</code>\n"
            "or <code>/addcredit 123456789 200</code>\n"
            "or <code>/addcredit TBD-20261231-1001 200</code> (credits that order's buyer)\n"
            "Use a negative amount to deduct.",
            parse_mode=ParseMode.HTML,
        )
        return
    try:
        amt = int(str(args[-1]).strip())
    except ValueError:
        await update.message.reply_text("Amount must be a whole number (last value).")
        return
    if amt == 0:
        await update.message.reply_text("Amount cannot be 0.")
        return
    target = " ".join(args[:-1]).strip()
    uid, err = resolve_user_target(target)
    if err:
        await update.message.reply_text(escape(err), parse_mode=ParseMode.HTML)
        return
    u = _users_store.get(uid) or {}
    name = str(u.get("name") or "Customer")
    uname = f"@{u['username']}" if u.get("username") else "no username"
    bal = get_user_credit(uid)
    token = secrets.token_hex(4)
    pending = context.user_data.setdefault("pending_addcredit", {})
    pending[token] = {"uid": uid, "amt": amt, "expires": time.time() + 600}
    verb = "Add" if amt > 0 else "Deduct"
    await update.message.reply_text(
        f"<b>Confirm Tirupati Wallet change</b>\n"
        f"{verb}: <b>₹{abs(amt)}</b>\n"
        f"Customer: <b>{escape(clip(name, 50))}</b> ({escape(uname)})\n"
        f"User ID: <code>{uid}</code>\n"
        f"Current balance: <b>₹{bal}</b> → <b>₹{max(0, bal + amt)}</b>",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([[
            make_btn("✅ Confirm", callback_data=f"addcr_ok:{token}", style="success"),
            make_btn("Cancel", callback_data=f"addcr_no:{token}", style="danger"),
        ]]),
    )


async def handle_addcredit_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    action, _, token = (query.data or "").partition(":")
    pending = context.user_data.get("pending_addcredit") or {}
    item = pending.pop(token, None)
    if not item or float(item.get("expires") or 0) < time.time():
        await query.answer("This confirm expired. Run /addcredit again.", show_alert=True)
        return
    if action == "addcr_no":
        await asyncio.gather(
            query.answer("Cancelled."),
            edit_or_reply(query, "Tirupati Wallet change cancelled. Nothing was changed."),
        )
        return
    uid = int(item["uid"])
    amt = int(item["amt"])
    new_bal = await db_adjust_credit(
        uid, amt,
        entry_type="admin_add" if amt > 0 else "admin_deduct",
        note="Manual adjustment by admin",
        idempotency_key=f"addcredit:{token}",
    )
    u = _users_store.get(uid) or {}
    await asyncio.gather(
        query.answer("Done."),
        edit_or_reply(
            query,
            f"✅ Tirupati Wallet updated for <b>{escape(clip(str(u.get('name') or 'Customer'), 50))}</b> "
            f"(<code>{uid}</code>): <b>{'+' if amt > 0 else ''}{amt} INR</b>\n"
            f"New balance: <b>₹{new_bal}</b>",
        ),
    )
    try:
        await context.bot.send_message(
            chat_id=uid,
            text=(
                f"💳 <b>Tirupati Wallet Update</b>\n"
                f"{'Added' if amt > 0 else 'Deducted'}: <b>₹{abs(amt)}</b>\n"
                f"Your Tirupati Wallet balance: <b>₹{new_bal}</b>\n"
                "<i>It never expires and works on every order.</i>"
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup(
                [[make_btn("💳 Tirupati Wallet", callback_data="wallet", style="primary")]]
            ),
        )
    except Exception:
        pass


async def cmd_credits(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    rows = [r for r in wallet_users_list() if r["balance_inr"] > 0]
    total = wallet_liability()
    lines = [
        "<b>💳 Tirupati Wallet Balances</b>",
        f"Total outstanding (your liability): <b>₹{total}</b> "
        f"across <b>{len(rows)}</b> customer(s)",
        "",
    ]
    if not rows:
        lines.append("No customer holds Tirupati Wallet balance right now.")
    for r in rows[:20]:
        uname = f"@{r['username']}" if r["username"] else f"ID {r['user_id']}"
        lines.append(
            f"• <b>{escape(clip(r['name'] or 'Customer', 30))}</b> ({escape(uname)}) — "
            f"<b>₹{r['balance_inr']}</b>"
            + (f" (usable ₹{r['usable_inr']}, reserved ₹{r['reserved_inr']})"
               if r["reserved_inr"] else "")
        )
    if len(rows) > 20:
        lines.append(f"<i>...and {len(rows) - 20} more. Full list in the admin panel → Users / Wallet.</i>")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_user(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    target = " ".join(context.args or []).strip()
    if not target:
        await update.message.reply_text(
            "Usage: <code>/user @username</code> or <code>/user 123456789</code>",
            parse_mode=ParseMode.HTML,
        )
        return
    uid, err = resolve_user_target(target)
    if err:
        await update.message.reply_text(escape(err), parse_mode=ParseMode.HTML)
        return
    u = _users_store.get(uid) or {}
    orders = [o for o in _orders_store.values() if int(o.get("buyer_id") or 0) == uid]
    orders.sort(key=lambda o: float(o.get("created_at") or 0), reverse=True)
    delivered = [o for o in orders if o.get("status") == "delivered"]
    spent = sum(int(o.get("amount_inr") or 0) for o in delivered)
    uname = f"@{u['username']}" if u.get("username") else "no username"
    hist_names = [h for h in (u.get("username_history") or [])
                  if h.lower() != str(u.get("username") or "").lower()]
    lines = [
        f"<b>👤 {escape(clip(str(u.get('name') or 'Customer'), 50))}</b> ({escape(uname)})",
        f"User ID: <code>{uid}</code>",
    ]
    if hist_names:
        lines.append("Past usernames: " + ", ".join("@" + escape(h) for h in hist_names[:5]))
    if u.get("first_seen"):
        lines.append("First seen: " + datetime.fromtimestamp(
            float(u["first_seen"]), tz=IST).strftime("%d %b %Y"))
    if u.get("last_active"):
        lines.append("Last active: " + datetime.fromtimestamp(
            float(u["last_active"]), tz=IST).strftime("%d %b %Y, %I:%M %p IST"))
    lines += [
        f"💳 Tirupati Wallet: <b>₹{get_user_credit(uid)}</b> "
        f"(usable ₹{get_available_credit(uid)}, reserved ₹{get_reserved_credit(uid)})",
        f"Orders: <b>{len(orders)}</b> · Delivered: <b>{len(delivered)}</b> · "
        f"Total spent: <b>₹{spent}</b>",
    ]
    if orders:
        lines.append("\n<b>Recent orders</b>")
        for o in orders[:5]:
            lines.append(
                f"• <code>{escape(str(o['ref']))}</code> — "
                f"{escape(clip(str(o.get('item_name') or ''), 34))} · "
                f"₹{int(o.get('amount_inr') or 0)} · {escape(str(o.get('status') or ''))}"
            )
    hist = wallet_history(uid, limit=5)
    if hist:
        lines.append("\n<b>Recent wallet activity</b>")
        for e in hist:
            amt = int(e["amount_inr"])
            sign = f"+₹{amt}" if amt > 0 else (f"-₹{abs(amt)}" if amt < 0 else "₹0")
            label = LEDGER_LABELS.get(str(e["entry_type"]), str(e["entry_type"]))
            lines.append(f"• {escape(label)}: <b>{sign}</b> (balance ₹{int(e['balance_after'])})")
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


def build_admin_order_text(od: dict) -> str:
    created = float(od.get("created_at") or 0)
    dt_s = (
        datetime.fromtimestamp(created, tz=IST).strftime("%d %b %Y, %I:%M %p IST")
        if created else "-"
    )
    uname = str(od.get("buyer_username") or "").strip() or "No username"
    lines = [
        f"<b>🧾 Order <code>{escape(str(od.get('ref') or ''))}</code></b>",
        f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 110))}</b> ({delivery_label(str(od.get('delivery') or 'manual'))})",
        f"Status: <b>{escape(str(od.get('status') or ''))}</b>"
        + (" · chat open" if od.get("chat_active") else ""),
        f"Quantity: <b>{order_quantity(od)}</b>"
        + (f" × ₹{int(od.get('unit_price_inr') or 0)}" if int(od.get('unit_price_inr') or 0) else ""),
        f"Amount: <b>₹{int(od.get('amount_inr') or 0)}</b> · {escape(str(od.get('method') or 'UPI'))}"
        + (f" / {escape(str(od.get('usdt_price')))} USDT" if od.get("usdt_price") else ""),
        f"Buyer: {escape(clip(str(od.get('buyer_name') or 'Customer'), 50))} ({escape(uname)})",
        f"Buyer ID: <code>{int(od.get('buyer_id') or 0)}</code>",
        f"Placed: {escape(dt_s)}",
    ]
    reserved = int(od.get("credit_reserved_inr") or 0)
    if reserved:
        lines.append(
            f"Tirupati Wallet reserved: <b>₹{reserved}</b> ({escape(str(od.get('credit_state') or 'reserved'))})"
        )
    if int(od.get("credit_issued_inr") or 0):
        lines.append(f"Tirupati Wallet issued on cancel: <b>₹{int(od['credit_issued_inr'])}</b>")
    if od.get("cancel_reason"):
        lines.append(
            f"Cancel reason: {escape(CANCEL_REASONS.get(str(od['cancel_reason']), str(od['cancel_reason'])))}"
        )
    if od.get("proof_note"):
        lines.append(f"Proof: {escape(clip(str(od['proof_note']), 220))}")
    _details = buyer_details_line(od)
    if _details:
        lines.append(_details)
    if float(od.get("expires_at") or 0) > 0:
        lines.append("Expires: <b>" + datetime.fromtimestamp(
            float(od["expires_at"]), tz=IST).strftime("%d %b %Y") + "</b>")
    if int(od.get("review_rating") or 0) > 0:
        lines.append(f"Review: {'⭐' * int(od['review_rating'])}"
                     + (f" — {escape(clip(str(od.get('review_text') or ''), 200))}"
                        if od.get("review_text") else ""))
    if od.get("cost_usd"):
        lines.append(f"Supplier cost: ${escape(str(od['cost_usd']))}")
    return "\n".join(lines)


def admin_order_markup(od: dict) -> InlineKeyboardMarkup:
    ref = str(od.get("ref") or "")
    status = str(od.get("status") or "")
    rows: list[list[InlineKeyboardButton]] = []
    if status == "submitted":
        rows.append([
            make_btn("✅ Approve", callback_data=f"ok:{od.get('source')}:{od.get('buyer_id')}:{od.get('item_id')}:{ref}", style="success"),
            make_btn("Reject", callback_data=f"no:{od.get('source')}:{od.get('buyer_id')}:{od.get('item_id')}:{ref}", style="danger"),
        ])
    if status == "api_error":
        rows.append([
            make_btn("Retry API", callback_data=f"re:q:{od.get('buyer_id')}:{od.get('item_id')}:{ref}", style="primary"),
            make_btn("Fulfill Manually", callback_data=f"man_fb:q:{od.get('buyer_id')}:{od.get('item_id')}:{ref}", style="success"),
        ])
    if status == "approved" and od.get("chat_active"):
        rows.append([make_btn("💬 Open Order Chat", callback_data=f"chat_view:{ref}", style="primary")])
    if status in CANCELLABLE_ORDER_STATUSES:
        label = "❌ Cancel Order" if status == "awaiting_payment" else "❌ Cancel & Wallet"
        rows.append([make_btn(label, callback_data=f"ordcx:{ref}", style="danger")])
    return InlineKeyboardMarkup(rows)


async def cmd_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    query = " ".join(context.args or []).strip()
    if not query:
        await update.message.reply_text(
            "Usage: <code>/order 1001</code> or <code>/order TBD-20261230-1001</code>\n"
            "You can also search by buyer name, username, buyer ID or plan name.",
            parse_mode=ParseMode.HTML,
        )
        return
    rows = search_orders(query, limit=10)
    if not rows:
        await update.message.reply_text(f"No order found for <code>{escape(query)}</code>.", parse_mode=ParseMode.HTML)
        return
    exact = [o for o in rows if str(o.get("ref") or "").upper() == query.upper()]
    if len(rows) == 1 or exact:
        od = exact[0] if exact else rows[0]
        await update.message.reply_text(
            build_admin_order_text(od), parse_mode=ParseMode.HTML,
            reply_markup=admin_order_markup(od),
        )
        return
    lines = [f"<b>{len(rows)} orders match</b> <code>{escape(query)}</code> — tap one:\n"]
    buttons = []
    for od in rows:
        lines.append(
            f"• <code>{escape(str(od['ref']))}</code> — {escape(clip(str(od.get('item_name') or ''), 34))} "
            f"· ₹{int(od.get('amount_inr') or 0)} · {escape(str(od.get('status') or ''))}"
        )
        buttons.append([make_btn(str(od["ref"]), callback_data=f"ordv:{od['ref']}", style="primary")])
    await update.message.reply_text(
        "\n".join(lines), parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup(buttons),
    )


async def handle_order_admin_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return
    data = query.data or ""
    action, _, rest = data.partition(":")
    if action == "ordv":
        od = _orders_store.get(rest)
        if not od:
            await query.answer("Order not found.", show_alert=True)
            return
        await asyncio.gather(
            query.answer(),
            edit_or_reply(query, build_admin_order_text(od), admin_order_markup(od)),
        )
        return
    if action == "ordcx":
        od = _orders_store.get(rest)
        if not od:
            await query.answer("Order not found.", show_alert=True)
            return
        if str(od.get("status") or "") in FINAL_ORDER_STATUSES:
            await query.answer(f"Order already {od.get('status')}.", show_alert=True)
            return
        rows = [
            [make_btn(label, callback_data=f"ordcr:{rest}:{code}")]
            for code, label in CANCEL_REASONS.items()
        ]
        rows.append([make_btn("↩️ Keep Order Open", callback_data=f"ordv:{rest}", style="primary")])
        await asyncio.gather(
            query.answer(),
            edit_or_reply(
                query,
                f"<b>Cancel order <code>{escape(rest)}</code> — pick a reason:</b>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 90))}</b> · "
                f"₹{int(od.get('amount_inr') or 0)} · Buyer <code>{int(od.get('buyer_id') or 0)}</code>",
                InlineKeyboardMarkup(rows),
            ),
        )
        return
    if action == "ordcr":
        ref, _, code = rest.rpartition(":")
        od = _orders_store.get(ref)
        if not od:
            await query.answer("Order not found.", show_alert=True)
            return
        status = str(od.get("status") or "")
        amount = int(od.get("amount_inr") or 0)
        reserved = int(od.get("credit_reserved_inr") or 0)
        warnings = []
        if status == "awaiting_payment":
            credit_line = "No payment was submitted, so <b>no credit</b> will be added."
            if reserved:
                credit_line += f" The reserved ₹{reserved} credit will be released."
        elif od.get("credit_state") == "reserved" and reserved:
            credit_line = (
                f"Buyer gets full value back: reserved ₹{reserved} released + "
                f"<b>₹{max(0, amount - reserved)} new credit</b>."
            )
        else:
            credit_line = f"Buyer will receive <b>₹{amount} in Tirupati Wallet</b>."
        if str(od.get("source") or "") == "q" and status in ("approved", "api_error"):
            warnings.append(
                "⚠️ Supplier may already have charged your Qamify wallet for this order. "
                "Cancelling refunds the buyer in credit, but that supplier cost may not come back."
            )
        if status == "prebooked":
            warnings.append("⚠️ Only cancel with credit if you have actually received this pre-booking payment.")
        if status == "submitted":
            warnings.append("⚠️ Only cancel with credit if payment was actually received.")
        warn_block = ("\n\n" + "\n".join(warnings)) if warnings else ""
        markup = InlineKeyboardMarkup([
            [make_btn("✅ Confirm Cancel", callback_data=f"ordok:{ref}:{code}", style="danger")],
            [make_btn("↩️ Keep Order Open", callback_data=f"ordv:{ref}", style="primary")],
        ])
        await asyncio.gather(
            query.answer(),
            edit_or_reply(
                query,
                f"<b>Confirm cancellation?</b>\n"
                f"Order: <code>{escape(ref)}</code>\n"
                f"Plan: <b>{escape(clip(str(od.get('item_name') or ''), 90))}</b>\n"
                f"Buyer: {escape(clip(str(od.get('buyer_name') or 'Customer'), 40))} "
                f"(<code>{int(od.get('buyer_id') or 0)}</code>)\n"
                f"Reason: {escape(CANCEL_REASONS.get(code, code))}\n"
                f"{credit_line}{warn_block}",
                markup,
            ),
        )
        return
    if action == "ordok":
        ref, _, code = rest.rpartition(":")
        result = await cancel_order_with_credit(ref, code, bot=context.bot)
        if not result.get("ok"):
            await query.answer(str(result.get("error") or "Could not cancel."), show_alert=True)
            return
        await asyncio.gather(
            query.answer("Order cancelled."),
            edit_or_reply(
                query,
                f"✅ <b>Order Cancelled</b>\n"
                f"Order: <code>{escape(ref)}</code>\n"
                f"Reason: {escape(CANCEL_REASONS.get(code, code))}\n"
                f"Added to Tirupati Wallet: <b>₹{int(result['credit_issued_inr'])}</b> · "
                f"Buyer balance: <b>₹{int(result['new_balance'])}</b>",
            ),
        )
        return


async def cmd_prebooks(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    pre = [o for o in _orders_store.values()
           if o.get("status") == "prebooked" and not is_owner_order(o)]
    pre.sort(key=lambda x: float(x.get("created_at") or 0))
    if not pre:
        await update.message.reply_text("No paid pre-bookings waiting right now.")
        return
    lines = [f"<b>⏳ Paid Pre-Bookings ({len(pre)})</b>\n"]
    for o in pre[:20]:
        lines.append(
            f"• <code>{escape(o['ref'])}</code> — <b>{escape(clip(str(o.get('item_name') or ''), 32))}</b> "
            f"· ₹{o.get('amount_inr', 0)} · Buyer <code>{o.get('buyer_id')}</code>"
        )
    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


async def cmd_costcheck(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_admin(update) or not update.message:
        return
    try:
        catalog = await fetch_catalog(force_refresh=True)
    except Exception as err:
        await update.message.reply_text(f"Error fetching Qamify catalog: {err}")
        return

    by_id = {int(p.get("id") or 0): p for p in catalog}
    flagged: list[str] = []
    healthy: list[str] = []
    missing: list[str] = []
    saved_q_ids: set[int] = set()

    for it in _items_store.values():
        if it["source"] != "q":
            continue
        pid = int(it["item_id"])
        saved_q_ids.add(pid)
        prod = by_id.get(pid)
        if not prod:
            missing.append(f"• ID {pid} ({it['name']}) — not returned by Qamify")
            continue
        sell_inr = Decimal(it["price_inr"])
        try:
            cost_usd = Decimal(str(prod.get("unit_price") or "0"))
        except InvalidOperation:
            flagged.append(f"• ID {pid} | {it['name']} — bad USD cost")
            continue
        cost_inr = (cost_usd * USD_INR_RATE).quantize(Decimal("0.01"))
        profit = (sell_inr - cost_inr).quantize(Decimal("0.01"))
        pct = int((profit / sell_inr) * 100) if sell_inr > 0 else 0
        line = (
            f"ID {pid} | {clip(it['short_label'], 22)} | "
            f"${cost_usd} (~₹{cost_inr:.0f}) -> ₹{sell_inr} | "
            f"{'+' if profit >= 0 else ''}₹{profit:.0f} ({pct}%)"
        )
        if profit <= 0:
            flagged.append(f"LOSS: {line}")
        elif profit < Decimal("30") or pct < 20:
            flagged.append(f"LOW: {line}")
        else:
            healthy.append(f"OK: {line}")

    unpriced = [
        f"• ID {int(p.get('id') or 0)} | {p.get('name')} | ${p.get('unit_price')}"
        for p in catalog
        if int(p.get("id") or 0) not in saved_q_ids
        and int(p.get("id") or 0) not in TEST_PRODUCT_IDS
        and not is_api_item(str(p.get("name") or ""))
        and is_in_stock(p)
    ]

    lines = [f"Cost Check (ref: $1 = ₹{USD_INR_RATE})"]
    if flagged:
        lines += ["\n--- CHECK THESE FIRST ---"] + flagged
    if missing:
        lines += ["\n--- MISSING FROM API ---"] + missing
    if healthy:
        lines += ["\n--- HEALTHY MARGIN ---"] + healthy
    if unpriced:
        lines += [f"\n--- IN-STOCK UNADDED ({len(unpriced)}) ---"] + unpriced[:15]
    await send_chunks(update, lines)


# === CALLBACKS ===
async def handle_oos(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, source, item_id = query.data.split(":", 2)
    it = _items_store.get((source, str(item_id)))
    if not it or not it.get("enabled", True):
        await query.answer("This plan is unavailable right now.", show_alert=True)
        return
    name = str(it["name"]).strip()
    price = int(it["price_inr"])
    bal = get_user_credit(query.from_user.id)
    credit_note = f"\n💳 Your Tirupati Wallet: <b>₹{bal}</b>" if bal > 0 else ""
    text = (
        f"<b>⏳ Currently Out of Stock — Pre-Book Available</b>\n\n"
        f"Plan: <b>{escape(name)}</b>\n"
        f"Price: <b>₹{price}</b>{credit_note}\n\n"
        "You can pre-book and pay now to reserve your spot in the FIFO queue. "
        "It will be delivered soon. For any further queries, you can get in touch with @JayShriKrishna1 on Telegram."
    )
    rows = [
        [make_btn(f"⏳ Pre-Book & Pay ₹{price} (UPI)", callback_data=f"prebook:upi:{source}:{item_id}", style="primary")],
        [make_btn("Pre-Book with USDT", callback_data=f"prebook:usdt:{source}:{item_id}")],
    ]
    _avail_credit = get_available_credit(query.from_user.id)
    if _avail_credit > 0:
        rows.append([make_btn(
            f"💳 Pre-Book with Tirupati Wallet ₹{min(_avail_credit, price)}",
            callback_data=f"prebook:credit:{source}:{item_id}", style="success",
        )])
    rows.append([make_btn("🏠 Back to Shop", callback_data="shop")])
    await asyncio.gather(query.answer(), edit_or_reply(query, text, InlineKeyboardMarkup(rows)))


async def handle_prebook_pay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _, method, source, item_id = query.data.split(":", 3)
    it = _items_store.get((source, str(item_id)))
    if not it:
        await query.answer("Plan not found.", show_alert=True)
        return
    ref = await allocate_order_ref()
    price = int(it["price_inr"])
    user = query.from_user
    credit_inr = 0
    payable_inr = price
    method_label = method.upper()
    if method == "credit":
        credit_inr = min(get_available_credit(user.id), price)
        if credit_inr <= 0:
            await query.answer("No Tirupati Wallet balance available.", show_alert=True)
            return
        payable_inr = price - credit_inr
        method_label = "CREDIT" if payable_inr == 0 else "UPI+CREDIT"
    await db_upsert_order({
        "ref": ref,
        "buyer_id": user.id,
        "buyer_name": user.full_name or user.first_name or "Customer",
        "buyer_username": f"@{user.username}" if user.username else "",
        "source": source,
        "item_id": str(item_id),
        "item_name": str(it["name"]),
        "delivery": "manual",
        "amount_inr": price,
        "usdt_price": str(it.get("usdt_price") or ""),
        "method": method_label,
        "status": "prebooked",
        "proof_note": f"Pre-book initiated via {method_label}",
        "credit_reserved_inr": credit_inr,
        "credit_state": "reserved" if credit_inr else "",
        "buyer_details": "",
        "cost_usd": "",
        "warranty": str(it.get("warranty") or ""),
        "demo_mode": DEMO_MODE,
        "cat": str(it.get("cat") or ""),
    })
    if method == "credit" and payable_inr == 0:
        pay_line = f"💳 Tirupati Wallet reserved: <b>₹{credit_inr}</b> (deducted when we approve your pre-booking). No payment needed now."
    elif method == "credit":
        pay_line = (
            f"💳 Tirupati Wallet reserved: <b>₹{credit_inr}</b>\n"
            f"Balance to pay: <b>₹{payable_inr}</b> via UPI:\n<code>{escape(UPI_ID)}</code>"
        )
    elif method == "upi":
        pay_line = f"UPI ID (tap to copy):\n<code>{escape(UPI_ID)}</code>"
    else:
        pay_line = f"Binance Pay ID (tap to copy):\n<code>{escape(BINANCE_PAY_ID)}</code>"
    buyer_txt = (
        f"<b>⏳ Pre-Booking Reserved — Ref <code>{escape(ref)}</code></b>\n"
        f"Plan: <b>{escape(str(it['name']))}</b>\n"
        f"Amount: <b>₹{price}</b> ({method_label})\n\n"
        f"{pay_line}\n\n"
        "It will be delivered soon. For any further queries, you can get in touch with @JayShriKrishna1 on Telegram."
    )
    await asyncio.gather(
        query.answer("Pre-booking reserved!"),
        edit_or_reply(query, buyer_txt, InlineKeyboardMarkup([contact_buttons(), [make_btn("🏠 Shop", callback_data="shop")]])),
    )
    try:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=(
                f"<b>⏳ New Pre-Booking</b>\n"
                f"Ref: <code>{escape(ref)}</code>\n"
                f"Plan: <b>{escape(str(it['name']))}</b> · ₹{price} ({method_label})\n"
                f"Buyer: {escape(user.full_name or 'Customer')} (<code>{user.id}</code>)"
            ),
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[make_btn("❌ Cancel & Wallet", callback_data=f"chat_cancel_ord_ask:{ref}", style="danger")]]),
        )
    except Exception:
        pass


async def handle_menu_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    record_user_from_tg(query.from_user)
    key = query.data
    async with get_user_lock(query.from_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)
        if key == "search_prompt":
            context.user_data["awaiting_search"] = True

    if key == "shop":
        chat_id = query.message.chat_id if query.message else query.from_user.id
        old_msg_id = query.message.message_id if query.message else None
        fire_and_forget(query.answer())
        await send_shop_screen(context.bot, chat_id, context,
                               user_id=query.from_user.id,
                               first_name=(query.from_user.first_name or ""))
        if old_msg_id:
            fire_and_forget(cleanup_msg(context.bot, chat_id, old_msg_id, True))
        if old_target and old_target[1] != old_msg_id:
            fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))
        return

    if key == "home":
        get_cached_counts()
        text, markup = build_home_view(
            _catalog_cache, user_id=query.from_user.id,
            first_name=(query.from_user.first_name or ""))
    elif key == "search_prompt":
        text = (
            "<b>Search Tirupati Bulk Digital</b>\n"
            "Reply with a keyword (e.g. <code>prime</code>, <code>hotstar</code>, <code>zee5</code>)."
        )
        markup = InlineKeyboardMarkup([[make_btn("◀ Back to Products", callback_data="flat:0")]])
    elif key == "profile":
        text = build_profile_html(query.from_user)
        markup = InlineKeyboardMarkup(
            [[make_btn("💳 Tirupati Wallet", callback_data="wallet", style="primary")],
             [reminders_toggle_btn(query.from_user.id)],
             [make_btn("Home", callback_data="home")]]
        )
    elif key == "wallet":
        text = build_wallet_text(query.from_user.id)
        markup = wallet_topup_markup()
    elif key == "orders":
        text = build_orders_text(query.from_user.id)
        markup = InlineKeyboardMarkup(
            [
                [make_btn("Shop", callback_data="shop", style="primary")],
                contact_buttons(),
                [make_btn("Home", callback_data="home")],
            ]
        )
    elif key == "support":
        text = build_support_html()
        markup = InlineKeyboardMarkup([contact_buttons(), [make_btn("Home", callback_data="home")]])
    else:
        text = build_help_text()
        markup = InlineKeyboardMarkup(
            [
                [make_btn("Browse Shop", callback_data="shop", style="primary")],
                contact_buttons(),
                [make_btn("Home", callback_data="home")],
            ]
        )

    await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def handle_flat_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Flat all-items list pagination/refresh.

    Legacy cat:<cat>:<page> and refresh:<cat> callbacks from old
    messages gracefully land on the flat list.
    """
    query = update.callback_query
    record_user_from_tg(query.from_user)
    async with get_user_lock(query.from_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)

    data = query.data or ""
    page = 0
    is_refresh = data.startswith("refresh:")
    if data.startswith("flat:"):
        page = int(data.split(":", 1)[1] or 0)
    elif data.startswith("refresh:flat:"):
        page = int(data.rsplit(":", 1)[1] or 0)
    elif data.startswith("cat:"):
        page = int(data.rsplit(":", 1)[1] or 0)

    if is_refresh:
        fire_and_forget(query.answer("Refreshing stock..."))
        try:
            catalog = await fetch_catalog(force_refresh=True)
        except Exception:
            catalog = _catalog_cache
    else:
        if not _catalog_cache:
            try:
                await fetch_catalog()
            except Exception:
                pass
        elif (time.time() - _catalog_fetched_at) >= CACHE_TTL_SECONDS:
            fire_and_forget(_safe_bg_refresh(check_alerts=True))
        catalog = _catalog_cache
        fire_and_forget(query.answer())

    text, markup = build_flat_list_view(
        catalog, page=page, user_id=query.from_user.id,
        first_name=(query.from_user.first_name or ""))
    await edit_or_reply(query, text, markup)

    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


# Backwards-compatible alias
handle_category = handle_flat_list


async def handle_group(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    async with get_user_lock(query.from_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)

    _, cat, group_key = query.data.split(":", 2)
    if not _catalog_cache:
        try:
            await fetch_catalog()
        except Exception:
            pass
    elif (time.time() - _catalog_fetched_at) >= CACHE_TTL_SECONDS:
        fire_and_forget(_safe_bg_refresh(check_alerts=True))
    text, markup = build_group_view(_catalog_cache, cat, group_key)
    await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))
    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def handle_buy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    record_user_from_tg(query.from_user)
    _, source, item_id = query.data.split(":", 2)

    try:
        info = await resolve_item(source, item_id)
    except Exception:
        await query.answer("Could not check stock right now. Try /shop.", show_alert=True)
        return

    if not info:
        await query.answer(
            "Sorry, that plan is unavailable right now. Tap /shop to see live plans.",
            show_alert=True,
        )
        return

    fire_and_forget(query.answer())

    async with get_user_lock(query.from_user.id):
        clear_flow_state(context)
        old_target = pop_checkout_target(context)

    prev_msg_id = query.message.message_id if query.message else None
    prev_chat_id = query.message.chat_id if query.message else query.from_user.id
    await send_product_card(
        context.bot,
        prev_chat_id,
        info,
        context,
        is_admin_user=(query.from_user.id == ADMIN_ID),
        user_id=query.from_user.id,
    )
    if prev_msg_id:
        fire_and_forget(cleanup_msg(context.bot, prev_chat_id, prev_msg_id, True))
    if old_target and old_target[1] != prev_msg_id:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))



async def handle_quantity_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    record_user_from_tg(query.from_user)
    parts = (query.data or "").split(":")
    # qty:source:item:1|2|5|all  or  qtycust:source:item
    if parts[0] == "qtycust":
        _, source, item_id = parts[:3]
        info = await resolve_item(source, item_id)
        if not info:
            await query.answer("That plan is unavailable right now.", show_alert=True)
            return
        async with get_user_lock(query.from_user.id):
            clear_flow_state(context)
            context.user_data["awaiting_custom_qty"] = {
                "source": source, "item_id": item_id}
        stock_line = (f" Available: <b>{int(info['stock_max'])}</b>."
                      if info.get("stock_max") is not None else "")
        await asyncio.gather(
            query.answer(),
            edit_or_reply(
                query,
                f"<b>Custom Quantity — {escape(clip(str(info['name']), 80))}</b>\n"
                f"Unit price: <b>₹{int(info['price_inr'])}</b> "
                f"({approx_usdt_text(int(info['price_inr']))} USDT).{stock_line}\n\n"
                "Reply with the quantity you want (example: <code>10</code>).",
                InlineKeyboardMarkup([[
                    make_btn("◀ Back", callback_data=f"buy:{source}:{item_id}",
                             style="danger")]])))
        return
    _, source, item_id, qv = parts[:4]
    info = await resolve_item(source, item_id)
    if not info:
        await query.answer("That plan just went out of stock.", show_alert=True)
        return
    if qv == "all":
        if info.get("stock_max") is None:
            await query.answer("Stock is not counted for this plan — use Custom Quantity.",
                               show_alert=True)
            return
        quantity = int(info["stock_max"])
    else:
        quantity = int(qv)
        if info.get("stock_max") is not None and quantity > int(info["stock_max"]):
            await query.answer(f"Only {int(info['stock_max'])} in stock.",
                               show_alert=True)
            return
    text, markup = build_confirm_view(info, quantity, user_id=query.from_user.id)
    await asyncio.gather(query.answer(), edit_or_reply(query, text, markup))


def upi_qr_payload(payable_inr: int, ref: str) -> str:
    """Dynamic UPI QR payload: exact payable amount + order ref as note."""
    params = urllib.parse.urlencode({
        "pa": UPI_ID,
        "pn": "Tirupati Bulk Digital",
        "am": f"{int(payable_inr):.2f}",
        "cu": "INR",
        "tn": str(ref),
    })
    return f"upi://pay?{params}"


def build_payment_markup(method: str, ref: str, source: str, item_id: str,
                         quantity: int, price_inr: int, full_credit: bool,
                         credit_rows: list, back_label: str,
                         back_cb: str,
                         binance_intent: dict | None = None) -> InlineKeyboardMarkup:
    """Payment-screen keyboard. Every element of `rows` is one button row
    (a list of buttons) — conditional rows are appended, never spliced
    inside another row (that nesting crashed Binance Pay in v4)."""
    rows: list[list[InlineKeyboardButton]] = list(credit_rows)
    if back_label.startswith("◀"):
        back_label = "◀ Back"
    if method == "binance" and binance_intent and not full_credit:
        # Qamify-style Binance Pay screen.
        share_link = str(binance_intent.get("share_link") or "")
        memo = str(binance_intent.get("memo") or "")
        if share_link:
            rows.append([make_btn(
                "📱 Open in Binance app & pay", url=share_link,
                style="success", wide=True)])
        copy_row = []
        if BINANCE_PAY_ID:
            copy_row.append(make_btn(
                "📋 Copy ID", copy_text=BINANCE_PAY_ID,
                style="primary"))
        if memo:
            copy_row.append(make_btn(
                "📋 Copy Memo", copy_text=memo, style="primary"))
        if copy_row:
            rows.append(copy_row)
        rows.append([
            make_btn("Submit ID", callback_data=f"paid:{ref}",
                     style="success"),
            make_btn("🔄 Change Payment",
                     callback_data=f"qty:{source}:{item_id}:{quantity}",
                     style="primary"),
        ])
        rows.append([make_btn("🔄 Check Payment",
                              callback_data=f"cryptock:{ref}",
                              style="success")])
        rows.append([
            make_btn("Switch UPI",
                     callback_data=f"pay:upi:{source}:{item_id}:{quantity}",
                     style="primary"),
            make_btn("Switch BEP20",
                     callback_data=f"pay:bep20:{source}:{item_id}:{quantity}",
                     style="primary"),
        ])
        rows.append([
            make_btn(back_label, callback_data=back_cb),
            make_btn("❌ Cancel", callback_data="cancel_order",
                     style="danger"),
        ])
        return InlineKeyboardMarkup(rows)
    if full_credit:
        rows.append([make_btn(
            f"💳 Pay Full ₹{price_inr} with Tirupati Wallet",
            callback_data=f"creditpay:{ref}", style="success")])
    elif method == "upi":
        rows.append([make_btn("I Have Paid", callback_data=f"paid:{ref}",
                              style="success")])
    else:
        rows.append([make_btn("🔄 Check Payment",
                              callback_data=f"cryptock:{ref}", style="success")])
        rows.append([make_btn("I Have Paid (manual check)",
                              callback_data=f"paid:{ref}")])
    if method == "upi":
        rows.append([
            make_btn("Switch Binance",
                     callback_data=f"pay:binance:{source}:{item_id}:{quantity}",
                     style="primary"),
            make_btn("Cancel", callback_data="cancel_order", style="danger"),
        ])
    else:
        rows.append([
            make_btn("Switch UPI",
                     callback_data=f"pay:upi:{source}:{item_id}:{quantity}",
                     style="primary"),
            make_btn(
                "Switch BEP20" if method == "binance" else "Switch Binance",
                callback_data=f"pay:{'bep20' if method == 'binance' else 'binance'}:{source}:{item_id}:{quantity}",
                style="primary"),
            make_btn("Cancel", callback_data="cancel_order", style="danger"),
        ])
    rows.append([make_btn(back_label, callback_data=back_cb)])
    return InlineKeyboardMarkup(rows)


async def initiate_payment(
    bot,
    bot_data: dict,
    user_data: dict,
    user_id: int,
    chat_id: int,
    method: str,
    source: str,
    item_id: str,
    src_msg_id: int | None = None,
    use_credit: bool | None = None,
    quantity: int = 1,
) -> tuple[bool, str]:
    method = method.lower()
    if method == "usdt":
        method = "binance"
    if method not in ("upi", "binance", "bep20", "wallet"):
        return False, "Unsupported payment method."
    if method == "bep20" and not BEP20_USDT_ADDRESS:
        return False, "BEP20 payments are not set up yet. Use Binance Pay or UPI."
    try:
        info = await resolve_item(source, item_id)
    except Exception:
        return False, "Could not check stock right now. Try /shop."
    if not info:
        return False, "Sorry, that plan just went out of stock. Tap /shop to see live plans."

    quantity = max(1, int(quantity or 1))
    if info.get("stock_max") is not None and quantity > int(info["stock_max"]):
        return False, f"Only {int(info['stock_max'])} in stock. Choose a lower quantity."
    unit_price_inr = int(info["price_inr"])
    price_inr = unit_price_inr * quantity
    method_label = {"upi": "UPI", "binance": "BINANCE",
                    "bep20": "BEP20", "wallet": "WALLET"}[method]
    async with get_user_lock(user_id):
        old_target = pop_checkout_target_ud(user_data)
        prev_awaiting = dict(user_data.get("awaiting_proof") or {})
        clear_flow_state_ud(user_data)
        ref = str(user_data.get("current_ref") or "")
        existing = _orders_store.get(ref) if ref else None
        same_order = bool(
            existing
            and existing.get("status") == "awaiting_payment"
            and str(existing.get("source")) == source
            and str(existing.get("item_id")) == str(item_id)
            and int(existing.get("buyer_id") or 0) == int(user_id)
        )
        if ref and existing and existing.get("status") == "awaiting_payment" and not same_order:
            # Buyer moved to a different plan: close the unpaid order so
            # every order reaches closure and its credit reservation frees up.
            await cancel_order_with_credit(ref, "other", notify_buyer=False)
            ref = ""
            existing = None
        if not same_order:
            ref = await allocate_order_ref()
            existing = None
        if use_credit is None:
            use_credit = bool(prev_awaiting.get("credit_inr")) if same_order else False
        available = get_available_credit(user_id, exclude_ref=ref)
        if method == "wallet":
            use_credit = True
            if available < price_inr:
                return False, (f"Wallet short: balance ₹{available}, "
                               f"total ₹{price_inr}. Top up or choose another method.")
        # Amount/method changed on reused order: kill old crypto intents
        # so an old amount can never settle the new total.
        if existing and (int(existing.get("amount_inr") or 0) != price_inr
                         or str(existing.get("method") or "") != method_label):
            await cancel_crypto_intents_for_ref(ref)
        credit_inr = min(available, price_inr) if use_credit else 0
        payable_inr = price_inr - credit_inr
        user_data["current_ref"] = ref
        user_data["awaiting_proof"] = {
            "ref": ref,
            "source": source,
            "id": item_id,
            "name": info["name"],
            "cat": info["cat"],
            "delivery": info["delivery"],
            "total_inr": price_inr,
            "quantity": quantity,
            "unit_price_inr": unit_price_inr,
            "credit_inr": credit_inr,
            "payable_inr": payable_inr,
            "usdt": info["usdt"],
            "warranty": info["warranty"],
            "method": method_label,
            "details_prompt": info["details_prompt"],
            "needs_details": info.get("needs_details") or "none",
            "marked_paid": False,
        }
        # Persist the order now (awaiting payment) so numbering, credit
        # reservation and admin search cover it from placement.
        await db_upsert_order({
            "ref": ref,
            "buyer_id": user_id,
            "buyer_name": str((existing or {}).get("buyer_name") or ""),
            "buyer_username": str((existing or {}).get("buyer_username") or ""),
            "source": source,
            "item_id": str(item_id),
            "item_name": info["name"],
            "delivery": info["delivery"],
            "amount_inr": price_inr,
            "quantity": quantity,
            "unit_price_inr": unit_price_inr,
            "usdt_price": info["usdt"],
            "method": method_label,
            "status": "awaiting_payment",
            "proof_note": "",
            "buyer_details": str((existing or {}).get("buyer_details") or ""),
            "details_needed": info.get("needs_details") or "none",
            "details_state": (
                str((existing or {}).get("details_state") or "")
                if str((existing or {}).get("details_state") or "") == "received"
                else ("pending" if (info.get("needs_details") or "none") != "none"
                      else "none")),
            "buyer_email": str((existing or {}).get("buyer_email") or ""),
            "buyer_mobile": str((existing or {}).get("buyer_mobile") or ""),
            "cost_usd": "",
            "warranty": info["warranty"],
            "demo_mode": DEMO_MODE,
            "credit_reserved_inr": credit_inr,
            "credit_state": "reserved" if credit_inr else "",
            "cat": info["cat"],
            "created_at": float((existing or {}).get("created_at") or 0),
        })
    credit_balance = get_user_credit(user_id)
    credit_available = get_available_credit(user_id, exclude_ref=ref)
    _cb_badge = active_cashback_badge(source, str(item_id), str(info.get("cat") or ""))
    _cb_line = f"{_cb_badge} on this order\n" if _cb_badge else ""
    if credit_inr:
        credit_line = (
            f"💳 Tirupati Wallet applied: <b>-₹{credit_inr}</b> (reserved, deducted on approval)\n"
            f"To pay now: <b>₹{payable_inr}</b>\n"
        )
    elif credit_available > 0:
        credit_line = f"💳 Tirupati Wallet available: <b>₹{credit_available}</b> — tap below to use it.\n"
    else:
        credit_line = ("💳 Tirupati Wallet: <b>₹0</b> — top up with crypto "
                       "from the Wallet menu for instant checkout next time.\n")
    credit_rows = []
    if method == "wallet":
        pass
    elif credit_inr:
        credit_rows.append([make_btn(
            f"Remove Tirupati Wallet (-₹{credit_inr})",
            callback_data=f"paycredit:off:{method}:{source}:{item_id}:{quantity}",
        )])
    elif credit_available > 0:
        credit_rows.append([make_btn(
            f"💳 Use Tirupati Wallet ₹{min(credit_available, price_inr)}",
            callback_data=f"paycredit:on:{method}:{source}:{item_id}:{quantity}",
            style="primary",
        )])
    full_credit = bool(credit_inr and payable_inr == 0)

    safe_name = escape(clip(info["name"], 120))
    cat = info["cat"]
    gkey = info.get("group")
    back_cb = f"grp:{cat}:{gkey}" if gkey and gkey in _groups_store else "flat:0"
    back_label = (
        f"◀ {_groups_store[gkey]['label']}"
        if gkey and gkey in _groups_store
        else "◀ Back to Products"
    )
    switching_same_msg = bool(
        old_target and src_msg_id and old_target[1] == src_msg_id
    )

    if method == "upi":
        markup = build_payment_markup(
            method, ref, source, item_id, quantity, price_inr, full_credit,
            credit_rows, back_label, back_cb)
        caption = (
            "<b>UPI Payment</b>\n"
            f"Ref: <code>{ref}</code>\n"
            f"Plan: <b>{safe_name}</b> ({delivery_label(info['delivery'])})\n"
            f"Quantity: <b>{quantity}</b> × ₹{unit_price_inr}\n"
            f"Amount: <b>₹{price_inr}</b>\n"
            f"{_cb_line}"
            f"{credit_line}\n"
            + ("" if full_credit else f"UPI ID (tap to copy):\n<code>{escape(UPI_ID)}</code>\n\n")
            + (
                "Tap <b>Pay with Tirupati Wallet</b> below. No screenshot needed — "
                "we will approve and deliver right here."
                if full_credit else
                "Pay via QR or UPI ID, then tap <b>I Have Paid</b> below "
                "(or reply directly here with your screenshot / UTR)."
            )
        )
        sent = None
        if not full_credit and payable_inr > 0:
            if not UPI_ID:
                log.warning("UPI QR skipped: UPI_ID env not set")
            else:
                # Dynamic QR with exact payable amount (after wallet part-pay).
                qr_png = make_qr_png(upi_qr_payload(payable_inr, ref))
                if qr_png:
                    try:
                        sent = await bot.send_photo(
                            chat_id=chat_id,
                            photo=io.BytesIO(qr_png),
                            caption=caption[:1000],
                            parse_mode=ParseMode.HTML,
                            reply_markup=markup,
                        )
                    except Exception as err:
                        log.warning("UPI QR send failed, text fallback: %s", err)
                        sent = None
                else:
                    log.warning("UPI QR generation unavailable, text fallback")
        if sent is None:
            sent = await bot.send_message(
                chat_id=chat_id,
                text=caption,
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
    else:
        # Crypto auto-verify: exact unique USDT amount for payable part.
        crypto_intent = None
        if not full_credit and payable_inr > 0:
            crypto_intent = await create_crypto_intent(
                "order", user_id, payable_inr, ref=ref,
                network=("bep20" if method == "bep20" else "binance"))
        markup = build_payment_markup(
            method, ref, source, item_id, quantity, price_inr, full_credit,
            credit_rows, back_label, back_cb,
            binance_intent=crypto_intent if method == "binance" else None)
        if method == "binance" and crypto_intent and not full_credit:
            msg = build_binance_pay_caption(
                crypto_intent, ref=ref, plan_name=safe_name,
                quantity=quantity, unit_price_inr=unit_price_inr,
                price_inr=price_inr, credit_line=credit_line,
                credit_inr=credit_inr)
            sent = await send_binance_screen(
                bot, chat_id, crypto_intent, markup, msg,
                build_binance_rich_html(
                    crypto_intent, ref=ref, plan_name=safe_name,
                    quantity=quantity, unit_price_inr=unit_price_inr))
        else:
            if full_credit:
                amount_line = f"Amount: <b>₹{price_inr}</b>"
            elif crypto_intent:
                _now_ist = datetime.now(IST).strftime("%d %b %I:%M %p")
                amount_line = (
                    f"Order Value: <b>₹{price_inr}</b>\n"
                    + (credit_line if credit_inr else "")
                    + f"Pay: <code>{format_plain_usdt(intent_plain_amount(crypto_intent))}</code> <b>USDT</b>\n"
                    f"<i>Rate ₹{crypto_intent['rate']}/USDT · {_now_ist} IST. "
                    "Simple amount — memo / sole pending payment identifies it. "
                    "Verified &amp; delivered automatically, usually within a minute.</i>"
                )
            else:
                amount_line = f"Amount: <b>₹{payable_inr}</b>"
            _crypto_title = ("USDT Payment (BEP20 · BNB Smart Chain)"
                             if method == "bep20" else "USDT Payment (Binance Pay)")
            msg = (
                f"<b>{_crypto_title}</b>\n"
                f"Ref: <code>{ref}</code>\n"
                f"Plan: <b>{safe_name}</b> ({delivery_label(info['delivery'])})\n"
                f"Quantity: <b>{quantity}</b> × ₹{unit_price_inr}\n"
                f"{amount_line}\n"
                + ("" if credit_inr else credit_line)
                + _cb_line
                + "\n"
                + ("" if full_credit else (
                    f"BEP20 USDT address (tap to copy):\n<code>{escape(BEP20_USDT_ADDRESS)}</code>\n"
                    "⚠️ <b>Network: BNB Smart Chain (BEP20) ONLY.</b> "
                    "Wrong network = funds lost.\n\n"
                    if method == "bep20" else
                    f"Binance Pay ID (tap to copy):\n<code>{escape(BINANCE_PAY_ID)}</code>\n\n"))
                + (
                    "Tap <b>Pay with Tirupati Wallet</b> below. No screenshot needed — "
                    "we will approve and deliver right here."
                    if full_credit else
                    ("Send the USDT amount above on <b>BEP20</b> (scan QR or copy "
                     "address). Delivery is automatic after confirmations. "
                     "If it takes over 5 minutes, tap <b>I Have Paid</b> for a manual check."
                     if method == "bep20" else
                     "Open Binance app → Pay → Send → paste Pay ID + amount + memo "
                     "amount above (or scan QR). Delivery is automatic. "
                     "If it takes over 5 minutes, tap <b>I Have Paid</b> "
                     "for a manual check.")
                )
            )
            sent = None
            if crypto_intent and not full_credit:
                qr_png = make_qr_png(crypto_qr_payload(crypto_intent))
                if qr_png:
                    try:
                        sent = await bot.send_photo(
                            chat_id=chat_id, photo=io.BytesIO(qr_png),
                            caption=msg[:1000], parse_mode=ParseMode.HTML,
                            reply_markup=markup)
                    except Exception as err:
                        log.warning("Crypto QR send failed: %s", err)
                        sent = None
            if sent is None:
                sent = await bot.send_message(
                    chat_id=chat_id,
                    text=msg,
                    parse_mode=ParseMode.HTML,
                    reply_markup=markup,
                )

    async with get_user_lock(user_id):
        if user_data.get("current_ref") == ref:
            remember_checkout_msg_ud(user_data, sent)

    if old_target:
        fire_and_forget(
            cleanup_msg(
                bot,
                old_target[0],
                old_target[1],
                delete_msg=switching_same_msg,
            )
        )
    elif src_msg_id:
        fire_and_forget(cleanup_msg(bot, chat_id, src_msg_id, False))
    return True, "OK"


async def handle_pay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    record_user_from_tg(query.from_user)
    parts = query.data.split(":")
    _, method, source, item_id = parts[:4]
    quantity = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 1
    src_msg_id = query.message.message_id if query.message else None
    chat_id = query.message.chat_id if query.message else query.from_user.id
    ok, err_msg = await initiate_payment(
        context.bot,
        context.bot_data,
        context.user_data,
        query.from_user.id,
        chat_id,
        method,
        source,
        item_id,
        src_msg_id=src_msg_id,
        quantity=quantity,
    )
    if ok:
        fire_and_forget(query.answer())
    else:
        await query.answer(err_msg, show_alert=True)


async def handle_pay_credit_toggle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    _parts = query.data.split(":")
    _, on_off, method, source, item_id = _parts[:5]
    _qty = int(_parts[5]) if len(_parts) > 5 and _parts[5].isdigit() else 1
    src_msg_id = query.message.message_id if query.message else None
    chat_id = query.message.chat_id if query.message else query.from_user.id
    ok, err_msg = await initiate_payment(
        context.bot, context.bot_data, context.user_data,
        query.from_user.id, chat_id, method, source, item_id,
        src_msg_id=src_msg_id, use_credit=(on_off == "on"), quantity=_qty,
    )
    if ok:
        fire_and_forget(query.answer())
    else:
        await query.answer(err_msg, show_alert=True)


async def handle_credit_pay(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Full store-credit payment: no proof needed, admin approval still applies."""
    query = update.callback_query
    ref = query.data.split(":", 1)[1]
    async with get_user_lock(query.from_user.id):
        awaiting = context.user_data.get("awaiting_proof")
        if not awaiting or awaiting.get("ref") != ref:
            await query.answer("This payment screen has expired. Tap /shop to start a new order.", show_alert=True)
            return
        if int(awaiting.get("payable_inr") or 0) != 0 or not int(awaiting.get("credit_inr") or 0):
            await query.answer("Tirupati Wallet does not cover the full amount on this order.", show_alert=True)
            return
        context.user_data.pop("awaiting_proof", None)
        context.user_data.pop("current_ref", None)
        old_target = pop_checkout_target(context)
        order = dict(awaiting)
        order["method"] = "CREDIT"
        order["proof_note"] = f"Paid fully with Tirupati Wallet ₹{int(order['credit_inr'])} (no screenshot needed)"
        order["proof_photo_id"] = None
        order["proof_doc_id"] = None
    markup = InlineKeyboardMarkup([contact_buttons()])
    await asyncio.gather(
        query.answer("Order submitted!"),
        edit_or_reply(
            query,
            f"<b>✅ Order Submitted — Paid with Tirupati Wallet</b>\n"
            f"Order: <code>{escape(ref)}</code>\n"
            f"Plan: <b>{escape(order['name'])}</b> · ₹{int(order['total_inr'])} credit\n\n"
            "We're approving your order now and will deliver right here shortly!",
            markup,
        ),
        send_order_to_admin(context, query.from_user, order, ""),
    )
    await maybe_prompt_buyer_details(context, query.from_user.id, order)
    if old_target and (not query.message or old_target[1] != query.message.message_id):
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def handle_i_have_paid(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    ref = query.data.split(":", 1)[1]

    async with get_user_lock(query.from_user.id):
        awaiting = context.user_data.get("awaiting_proof")
        if not awaiting or awaiting.get("ref") != ref:
            await query.answer(
                "This payment screen has expired. Tap /shop to start a new order.",
                show_alert=True,
            )
            return
        if awaiting.get("marked_paid"):
            await query.answer(
                "Please reply with your screenshot or UTR below.",
                show_alert=True,
            )
            return
        awaiting["marked_paid"] = True
        order_copy = dict(awaiting)
        old_target = pop_checkout_target(context)

    fire_and_forget(query.answer("Got it! Please send your proof."))
    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))
    elif query.message:
        fire_and_forget(
            cleanup_msg(context.bot, query.message.chat_id, query.message.message_id, False)
        )

    proof_word = "Binance Order ID" if order_copy["method"] == "USDT" else "UTR / Transaction ID"
    amount_line = (
        f"<b>{escape(order_copy['usdt'])} USDT</b>"
        if order_copy["method"] == "USDT" and order_copy.get("usdt")
        else f"<b>₹{order_copy['total_inr']}</b>"
    )
    markup = InlineKeyboardMarkup(
        [
            [
                make_btn(
                    "Submit Without Screenshot",
                    callback_data=f"noproof:{ref}",
                    style="primary",
                )
            ],
            [make_btn("Cancel", callback_data="cancel_order", style="danger")],
        ]
    )
    sent = await query.message.reply_text(
        f"<b>Payment Marked Paid — Ref <code>{escape(ref)}</code></b>\n"
        f"Plan: <b>{escape(clip(order_copy['name'], 120))}</b> · Amount: {amount_line}\n\n"
        f"Reply right here with your <b>payment screenshot</b> or <b>{proof_word}</b> "
        "so we can verify and deliver quickly.\n"
        "<i>Paid from another phone? Tap Submit Without Screenshot below.</i>",
        parse_mode=ParseMode.HTML,
        reply_markup=markup,
    )
    async with get_user_lock(query.from_user.id):
        if context.user_data.get("current_ref") == ref:
            remember_checkout_msg(context, sent)


async def handle_no_proof(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    ref = query.data.split(":", 1)[1]

    async with get_user_lock(query.from_user.id):
        awaiting = context.user_data.get("awaiting_proof")
        if not awaiting or awaiting.get("ref") != ref:
            await query.answer(
                "This payment screen has expired or was already submitted.",
                show_alert=True,
            )
            return
        context.user_data.pop("awaiting_proof", None)
        old_target = pop_checkout_target(context)
        order = dict(awaiting)
        order["proof_note"] = "Customer tapped 'I Have Paid' (no screenshot/UTR attached)"
        order["proof_photo_id"] = None
        order["proof_doc_id"] = None
        context.user_data.pop("current_ref", None)

    next_line = (
        "We're verifying your payment now. Once approved, we'll continue right here to activate your plan!"
        if order["delivery"] == "manual"
        else "We're verifying your payment now and will deliver your order right here shortly!"
    )
    markup = InlineKeyboardMarkup([contact_buttons()])
    await asyncio.gather(
        query.answer("Payment submitted!"),
        edit_or_reply(
            query,
            f"<b>✅ Payment Proof Submitted</b>\n"
            f"Ref: <code>{escape(order['ref'])}</code>\n"
            f"Plan: <b>{escape(order['name'])}</b>\n\n"
            f"{next_line}",
            markup,
        ),
        send_order_to_admin(context, query.from_user, order, ""),
    )
    await maybe_prompt_buyer_details(context, query.from_user.id, order)
    if old_target and (not query.message or old_target[1] != query.message.message_id):
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def handle_cancel_order(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    async with get_user_lock(query.from_user.id):
        clear_flow_state(context)
        _ref = str(context.user_data.pop("current_ref", None) or "")
        old_target = pop_checkout_target(context)
    if _ref:
        _od = _orders_store.get(_ref)
        if _od and _od.get("status") == "awaiting_payment":
            await cancel_order_with_credit(_ref, "changed_mind", notify_buyer=False)
    markup = InlineKeyboardMarkup(
        [
            [make_btn("Back to Shop", callback_data="shop", style="primary")],
            [make_btn("Home", callback_data="home")],
        ]
    )
    await asyncio.gather(
        query.answer("Order cancelled"),
        edit_or_reply(query, "Order cancelled. Nothing was submitted.", markup),
    )
    if old_target and (not query.message or old_target[1] != query.message.message_id):
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


async def send_order_to_admin(
    context: ContextTypes.DEFAULT_TYPE,
    user,
    order: dict,
    buyer_details: str,
) -> None:
    source = order["source"]
    item_id = str(order["id"])
    ref = order["ref"]
    delivery = order["delivery"]
    name = order["name"]

    vault_st = get_vault_stats("m", item_id) if source == "m" else {"avail": 0, "sold": 0, "total": 0}
    if source == "m":
        usd_cost = ""
        if vault_st["avail"] > 0:
            cost_line = f"Vault stock: {vault_st['avail']} left (auto key delivery)"
        elif vault_st["total"] > 0:
            cost_line = "Vault stock: 0 left (manual fallback needed)"
        else:
            cost_line = "Own item (manual fulfillment)"
    else:
        product = find_product(_catalog_cache, int(item_id))
        usd_cost = str(product.get("unit_price") or "?") if product else "?"
        cost_line = f"Qamify cost now: ${usd_cost} (ID {item_id})"

    # Save permanently in PostgreSQL / local JSON
    await db_upsert_order(
        {
            "ref": ref,
            "buyer_id": user.id,
            "buyer_name": user.full_name or user.first_name or "Customer",
            "buyer_username": f"@{user.username}" if user.username else "",
            "source": source,
            "item_id": item_id,
            "item_name": name,
            "delivery": delivery,
            "amount_inr": order["total_inr"],
            "quantity": int(order.get("quantity") or 1),
            "unit_price_inr": int(order.get("unit_price_inr") or 0),
            "usdt_price": order.get("usdt") or "",
            "method": order["method"],
            "status": "submitted",
            "proof_note": order.get("proof_note") or "",
            "buyer_details": buyer_details or "",
            "cost_usd": usd_cost,
            "warranty": order.get("warranty") or "",
            "demo_mode": DEMO_MODE,
            "credit_reserved_inr": int(order.get("credit_inr") or 0),
            "credit_state": "reserved" if int(order.get("credit_inr") or 0) else "",
            "cat": order.get("cat") or "",
            "details_needed": order.get("needs_details") or "none",
            "details_state": (
                "received" if buyer_details and buyer_details not in (
                    "Not provided", "Not provided (skipped)")
                else ("skipped" if buyer_details == "Not provided (skipped)"
                      else ("pending" if (order.get("needs_details") or "none") != "none"
                            else "none"))),
        }
    )

    pay_line = f"{order['method']} | ₹{order['total_inr']}"
    if int(order.get("credit_inr") or 0):
        pay_line += (
            f" (credit ₹{int(order['credit_inr'])} reserved, "
            f"to pay ₹{int(order.get('payable_inr') or 0)})"
        )
    if order["method"] in ("USDT", "BINANCE", "BEP20") and order.get("usdt"):
        pay_line += f" / {order['usdt']} USDT"

    approve_label = (
        "Approve & Send Key"
        if (source == "m" and vault_st["avail"] > 0)
        else ("Approve (Manual)" if delivery == "manual" else "Approve & Send")
    )
    username = f"@{user.username}" if user.username else "No username"
    tag = "[DEMO] " if DEMO_MODE else ""

    lines = [
        f"<b>{tag}New Order Request</b>",
        f"Ref: <code>{escape(ref)}</code>",
        f"Plan: <b>{escape(clip(name, 120))}</b> ({delivery_label(delivery)})",
        f"Quantity: <b>{int(order.get('quantity') or 1)}</b> × ₹{int(order.get('unit_price_inr') or 0)}",
        f"Payment: {escape(pay_line)}",
        escape(cost_line),
        f"Buyer: {escape(clip(user.first_name or 'Customer', 40))} ({escape(username)})",
        f"Buyer ID: <code>{user.id}</code>",
        f"Proof: {escape(clip(order['proof_note'], 220))}",
    ]
    _saved = _orders_store.get(ref) or {}
    _details_line = buyer_details_line(_saved)
    if _details_line:
        lines.append(_details_line)
    elif buyer_details:
        lines.append(f"Details: <code>{escape(clip(buyer_details, 250))}</code>")

    admin_text = "\n".join(lines)
    admin_buttons = InlineKeyboardMarkup(
        [
            [
                make_btn(
                    approve_label,
                    callback_data=f"ok:{source}:{user.id}:{item_id}:{ref}",
                    style="success",
                ),
                make_btn(
                    "Reject",
                    callback_data=f"no:{source}:{user.id}:{item_id}:{ref}",
                    style="danger",
                ),
            ],
            [make_btn("❌ Cancel & Wallet", callback_data=f"ordcx:{ref}", style="danger")],
        ]
    )

    if order.get("proof_photo_id"):
        await context.bot.send_photo(
            chat_id=ADMIN_ID,
            photo=order["proof_photo_id"],
            caption=admin_text[:1000],
            parse_mode=ParseMode.HTML,
            reply_markup=admin_buttons,
        )
    elif order.get("proof_doc_id"):
        await context.bot.send_document(
            chat_id=ADMIN_ID,
            document=order["proof_doc_id"],
            caption=admin_text[:1000],
            parse_mode=ParseMode.HTML,
            reply_markup=admin_buttons,
        )
    else:
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=admin_text,
            parse_mode=ParseMode.HTML,
            reply_markup=admin_buttons,
        )


async def handle_update3_cb(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Renewal opt-out, resume payment, reviews, buyer-details, View Details."""
    query = update.callback_query
    data = query.data or ""
    user_id = query.from_user.id
    record_user_from_tg(query.from_user)

    if data in ("remind_off", "remind_on"):
        await set_reminders_opt_out(user_id, data == "remind_off")
        await query.answer(
            "Renewal reminders OFF. Turn them back on from Profile / Tirupati Wallet."
            if data == "remind_off" else "Renewal reminders ON.",
            show_alert=True)
        return

    if data.startswith("resume_pay:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or int(od.get("buyer_id") or 0) != user_id:
            await query.answer("Order not found.", show_alert=True)
            return
        if od.get("status") != "awaiting_payment":
            await query.answer(
                f"This order is already {od.get('status')}.", show_alert=True)
            return
        method = "usdt" if str(od.get("method") or "").upper() == "USDT" else "upi"
        async with get_user_lock(user_id):
            context.user_data["current_ref"] = ref
        await query.answer()
        ok, err_msg = await initiate_payment(
            context.bot, context.bot_data, context.user_data, user_id,
            query.message.chat_id if query.message else user_id,
            method, str(od.get("source") or "m"), str(od.get("item_id") or ""))
        if not ok:
            await context.bot.send_message(chat_id=user_id, text=err_msg)
        return

    if data.startswith("vdesc:"):
        _, source, item_id = data.split(":", 2)
        info = resolve_item_from_cache(source, item_id)
        if not info:
            # Out-of-stock items still deserve their full description.
            it = _items_store.get((source, item_id))
            desc = str((it or {}).get("description") or "").strip()
            name = str((it or {}).get("name") or "Plan")
        else:
            desc = str(info.get("desc") or "").strip()
            name = str(info.get("name") or "Plan")
        await query.answer()
        if not desc:
            await context.bot.send_message(
                chat_id=user_id, text="No detailed description for this plan yet.")
            return
        header = f"<b>{escape(clip(name, 120))} — Full Details</b>\n\n"
        body = escape(desc[:DESCRIPTION_LIMIT])
        # Escaped text can exceed one Telegram message; send in chunks.
        chunks = [body[i:i + 3400] for i in range(0, len(body), 3400)] or [""]
        for idx, chunk in enumerate(chunks):
            await context.bot.send_message(
                chat_id=user_id,
                text=(header + chunk) if idx == 0 else chunk,
                parse_mode=ParseMode.HTML)
        return

    if data.startswith("bdet_skip:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if od and int(od.get("buyer_id") or 0) == user_id:
            context.user_data.pop("awaiting_buyer_details", None)
            if str(od.get("details_state") or "") == "pending":
                updated = dict(od)
                updated["details_state"] = "skipped"
                updated["updated_at"] = time.time()
                await db_upsert_order(updated)
        await asyncio.gather(
            query.answer("Skipped"),
            edit_or_reply(query, "No problem — we will ask in the order chat "
                                 "if the detail is needed."))
        return

    if data.startswith("bdet_fix:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if not od or int(od.get("buyer_id") or 0) != user_id:
            await query.answer("Order not found.", show_alert=True)
            return
        needs = str(od.get("details_needed") or "none")
        if needs == "none":
            await query.answer("No detail needed for this plan.", show_alert=True)
            return
        context.user_data["awaiting_buyer_details"] = {"ref": ref, "needs": needs}
        await asyncio.gather(
            query.answer(),
            context.bot.send_message(
                chat_id=user_id,
                text=buyer_details_prompt_text(
                    needs, ref, str(od.get("item_name") or "")),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[
                    make_btn("Skip for Now", callback_data=f"bdet_skip:{ref}")]])))
        return

    if data.startswith("review_skip:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        if od and int(od.get("buyer_id") or 0) == user_id \
                and not int(od.get("review_rating") or 0):
            updated = dict(od)
            updated["review_state"] = "skipped"
            updated["updated_at"] = time.time()
            await db_upsert_order(updated)
        await asyncio.gather(
            query.answer("Skipped"),
            edit_or_reply(query, "No problem — thank you for ordering with Tirupati Bulk Digital!"))
        return

    if data.startswith("review_text_skip:"):
        ref = data.split(":", 1)[1]
        od = _orders_store.get(ref)
        context.user_data.pop("awaiting_review_text", None)
        if od and int(od.get("buyer_id") or 0) == user_id:
            updated = dict(od)
            updated["review_state"] = "done"
            updated["updated_at"] = time.time()
            await db_upsert_order(updated)
            await maybe_post_review_to_channel(context.bot, ref)
        await asyncio.gather(
            query.answer(),
            edit_or_reply(query, "🙏 Thank you for your rating!"))
        return

    if data.startswith("review:"):
        _, ref, rating_s = data.split(":", 2)
        od = _orders_store.get(ref)
        if not od or int(od.get("buyer_id") or 0) != user_id:
            await query.answer("Order not found.", show_alert=True)
            return
        if int(od.get("review_rating") or 0) > 0:
            await query.answer("You already rated this order. Thank you!",
                               show_alert=True)
            return
        rating = max(1, min(5, int(rating_s)))
        updated = dict(od)
        updated["review_rating"] = rating
        updated["review_state"] = "rated"
        updated["review_at"] = time.time()
        updated["updated_at"] = time.time()
        await db_upsert_order(updated)
        context.user_data["awaiting_review_text"] = ref
        await asyncio.gather(
            query.answer(f"Thanks for {rating} stars!"),
            edit_or_reply(
                query,
                f"{'⭐' * rating} <b>Thank you!</b>\n"
                "Want to add a line about your experience? "
                "Reply here, or tap Skip.",
                InlineKeyboardMarkup([[
                    make_btn("Skip", callback_data=f"review_text_skip:{ref}")]])))
        return


async def handle_skip_details(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    async with get_user_lock(query.from_user.id):
        order = context.user_data.pop("awaiting_details", None)
        if not order:
            await query.answer("Already submitted.")
            return
        context.user_data.pop("current_ref", None)
        old_target = pop_checkout_target(context)

    markup = InlineKeyboardMarkup([contact_buttons()])
    await asyncio.gather(
        query.answer(),
        edit_or_reply(
            query,
            f"<b>Order Submitted</b>\n"
            f"Ref: <code>{escape(order['ref'])}</code>\n"
            f"Plan: {escape(order['name'])}\n\n"
            "Your payment proof is being verified now. We'll deliver right here!",
            markup,
        ),
        send_order_to_admin(context, query.from_user, order, "Not provided (skipped)"),
    )
    if old_target and (not query.message or old_target[1] != query.message.message_id):
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))


# === ADMIN REPLY-TO-DELIVER ===
def parse_delivery_target(
    replied_msg, manual_deliveries: dict[int, dict]
) -> dict | None:
    saved = manual_deliveries.get(replied_msg.message_id)
    if saved:
        return saved
    raw = (replied_msg.text or replied_msg.caption or "").strip()
    if not raw:
        return None
    if not any(
        marker in raw
        for marker in (
            "Order Chat Open",
            "Payment Approved",
            "Buyer Message",
            "Asked buyer for",
            "Complete Order",
            "Ready to Deliver",
            "Manual check needed",
            "API ERROR",
            "Send Final Login",
        )
    ):
        return None
    buyer_match = re.search(r"Buyer ID:\s*(\d+)", raw)
    ref_match = re.search(r"Ref:\s*(SB-[A-Z0-9]+(?:-[A-Z0-9]+)*)", raw)
    if ref_match:
        ref = ref_match.group(1)
        od = _orders_store.get(ref)
        if od:
            return {
                "buyer_id": int(od["buyer_id"]),
                "ref": ref,
                "name": str(od.get("item_name") or "Your Tirupati Bulk Digital plan"),
            }
    if not buyer_match:
        return None
    plan_match = re.search(r"Plan:\s*(.+)", raw)
    return {
        "buyer_id": int(buyer_match.group(1)),
        "ref": ref_match.group(1) if ref_match else "TBD-ORDER",
        "name": plan_match.group(1).strip() if plan_match else "Your Tirupati Bulk Digital plan",
    }


async def handle_admin_reply_delivery(
    update: Update, context: ContextTypes.DEFAULT_TYPE, target: dict
) -> None:
    buyer_id = int(target["buyer_id"])
    ref = str(target["ref"])
    msg = update.message

    od = _orders_store.get(ref)
    if od and od.get("status") == "delivered":
        await msg.reply_text(
            f"⚠️ Order <code>{escape(ref)}</code> is already completed and closed. Nothing was sent.",
            parse_mode=ParseMode.HTML,
        )
        return
    if od and od.get("status") == "rejected":
        await msg.reply_text(
            f"⚠️ Order <code>{escape(ref)}</code> was rejected. Nothing was sent.",
            parse_mode=ParseMode.HTML,
        )
        return

    header = f"💬 <b>Support (Ref: <code>{escape(ref)}</code>)</b>"
    try:
        if msg.photo:
            body = clip(msg.caption or "", 850)
            caption = (header + (f"\n{escape(body)}" if body else ""))[:1000]
            await context.bot.send_photo(
                chat_id=buyer_id,
                photo=msg.photo[-1].file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        elif msg.document:
            body = clip(msg.caption or "", 850)
            caption = (header + (f"\n{escape(body)}" if body else ""))[:1000]
            await context.bot.send_document(
                chat_id=buyer_id,
                document=msg.document.file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        elif msg.video:
            body = clip(msg.caption or "", 850)
            caption = (header + (f"\n{escape(body)}" if body else ""))[:1000]
            await context.bot.send_video(
                chat_id=buyer_id,
                video=msg.video.file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        elif msg.voice:
            body = clip(msg.caption or "", 850)
            caption = (header + (f"\n{escape(body)}" if body else ""))[:1000]
            await context.bot.send_voice(
                chat_id=buyer_id,
                voice=msg.voice.file_id,
                caption=caption,
                parse_mode=ParseMode.HTML,
            )
        else:
            body = clip(msg.text or "", 3000)
            await context.bot.send_message(
                chat_id=buyer_id,
                text=f"{header}\n{escape(body)}",
                parse_mode=ParseMode.HTML,
            )

        await db_touch_order(ref)
        cur_stage = str((od or {}).get("chat_stage") or "need_contact")
        await msg.reply_text(
            f"📤 Sent to buyer (<code>{escape(ref)}</code>). Chat stays open until you complete the order.",
            parse_mode=ParseMode.HTML,
            reply_markup=order_chat_admin_markup(ref, cur_stage),
        )
    except Exception as err:
        await msg.reply_text(f"Message failed for buyer {buyer_id}: {err}")


# === ALL NON-COMMAND MESSAGES ===
async def handle_incoming_message(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    msg = update.message
    if not msg or not update.effective_user:
        return
    record_user_from_tg(update.effective_user)

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_complete_proof"):
        pending_comp = context.user_data.pop("awaiting_complete_proof")
        await handle_admin_complete_order(update, context, pending_comp)
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_outbound_login"):
        pending_login = context.user_data.pop("awaiting_outbound_login")
        buyer_id = int(pending_login["buyer_id"])
        ref = str(pending_login["ref"])
        body = clip((msg.text or msg.caption or "").strip(), 1500)
        if not body:
            context.user_data["awaiting_outbound_login"] = pending_login
            await msg.reply_text("Please send the email ID or mobile number as text.")
            return
        try:
            await context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>📤 Login Details (Ref: <code>{escape(ref)}</code>)</b>\n\n"
                    f"<pre>{escape(body)}</pre>\n\n"
                    "<i>Enter this on the app and reply here as soon as it asks for the OTP!</i>"
                ),
                parse_mode=ParseMode.HTML,
            )
            await db_set_chat_stage(ref, "login_sent")
            await msg.reply_text(
                f"📤 Sent login details to buyer (<code>{escape(ref)}</code>). Tap <b>🔢 Send OTP</b> when they request the code.",
                parse_mode=ParseMode.HTML,
                reply_markup=order_chat_admin_markup(ref, "login_sent"),
            )
        except Exception as err:
            await msg.reply_text(f"Could not send login details: {err}")
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_outbound_otp"):
        pending_otp = context.user_data.pop("awaiting_outbound_otp")
        buyer_id = int(pending_otp["buyer_id"])
        ref = str(pending_otp["ref"])
        body = clip((msg.text or msg.caption or "").strip(), 400)
        if not body:
            context.user_data["awaiting_outbound_otp"] = pending_otp
            await msg.reply_text("Please send the OTP code as text.")
            return
        try:
            await context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>🔢 Your OTP (Ref: <code>{escape(ref)}</code>)</b>\n\n"
                    f"<pre>{escape(body)}</pre>\n\n"
                    "<i>Reply here if you need another OTP or once you're logged in!</i>"
                ),
                parse_mode=ParseMode.HTML,
            )
            await db_set_chat_stage(ref, "otp_sent")
            await msg.reply_text(
                f"🔢 Sent OTP to buyer (<code>{escape(ref)}</code>). Chat stays open until you complete the order.",
                parse_mode=ParseMode.HTML,
                reply_markup=order_chat_admin_markup(ref, "otp_sent"),
            )
        except Exception as err:
            await msg.reply_text(f"Could not send OTP: {err}")
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_outbound_idpass"):
        pending = context.user_data.get("awaiting_outbound_idpass")
        ref = str(pending["ref"])
        buyer_id = int(pending["buyer_id"])
        body = clip((msg.text or msg.caption or "").strip(), 500)
        if not body:
            await msg.reply_text("Please send it as text.")
            return
        if pending.get("step") == "id":
            pending["login_id"] = body
            pending["step"] = "password"
            await msg.reply_text(
                "Step 2 of 2: now send the <b>password</b> here.\n"
                "<i>It is relayed to the buyer only and never stored.</i>",
                parse_mode=ParseMode.HTML)
            return
        login_id = str(pending.get("login_id") or "")
        context.user_data.pop("awaiting_outbound_idpass", None)
        try:
            await context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>🔑 Your Login Details</b> (Ref: <code>{escape(ref)}</code>)\n"
                    f"Plan: <b>{escape(clip(str(pending.get('name') or ''), 100))}</b>\n\n"
                    f"ID: <code>{escape(login_id)}</code>\n"
                    f"Password: <code>{escape(body)}</code>\n\n"
                    "<i>Tap to copy. Reply here if you need an OTP or any help.</i>"
                ),
                parse_mode=ParseMode.HTML)
            await db_set_chat_stage(ref, "login_sent")
            await msg.reply_text(
                f"🔑 Sent ID &amp; Password to buyer (<code>{escape(ref)}</code>). "
                "Password was not stored.",
                parse_mode=ParseMode.HTML,
                reply_markup=order_chat_admin_markup(ref, "login_sent"))
        except Exception as err:
            await msg.reply_text(f"Could not send login details: {err}")
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_custom_msg"):
        pending = context.user_data.pop("awaiting_custom_msg")
        ref = str(pending["ref"])
        buyer_id = int(pending["buyer_id"])
        body = clip((msg.text or msg.caption or "").strip(), 3000)
        if not body:
            context.user_data["awaiting_custom_msg"] = pending
            await msg.reply_text("Please type your message as text.")
            return
        try:
            await context.bot.send_message(
                chat_id=buyer_id,
                text=(f"💬 <b>Message from Tirupati Bulk Digital</b> "
                      f"(Ref: <code>{escape(ref)}</code>)\n\n{escape(body)}"),
                parse_mode=ParseMode.HTML)
            await db_touch_order(ref)
            await msg.reply_text(
                f"💬 Custom message sent to buyer (<code>{escape(ref)}</code>).",
                parse_mode=ParseMode.HTML,
                reply_markup=order_chat_admin_markup(ref))
        except Exception as err:
            await msg.reply_text(f"Could not send message: {err}")
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_final_delivery"):
        pending_final = context.user_data.pop("awaiting_final_delivery")
        await handle_admin_final_delivery(update, context, pending_final)
        return

    if update.effective_user.id == ADMIN_ID and msg.reply_to_message:
        manual_deliveries = context.bot_data.setdefault("manual_deliveries", {})
        target = parse_delivery_target(msg.reply_to_message, manual_deliveries)
        if target:
            await handle_admin_reply_delivery(update, context, target)
            return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_welcome_banner"):
        if msg.photo:
            fid = msg.photo[-1].file_id
            context.user_data.pop("awaiting_welcome_banner", None)
            await db_set_setting("welcome_banner_photo_id", fid)
            context.bot_data.pop("welcome_banner_file_id", None)
            await msg.reply_text(
                "Saved permanently! Here is your live <b>/start</b> preview:",
                parse_mode=ParseMode.HTML,
            )
            await send_welcome_screen(context.bot, msg.chat_id, context, user_id=update.effective_user.id, first_name=(update.effective_user.first_name or ''))
            return
        await msg.reply_text(
            "Please send your 16:9 Welcome banner as a normal <b>photo</b> (with HD on), or send /start to cancel.",
            parse_mode=ParseMode.HTML,
        )
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_product_banner"):
        if msg.photo:
            fid = msg.photo[-1].file_id
            context.user_data.pop("awaiting_product_banner", None)
            await db_set_setting("product_banner_photo_id", fid)
            await msg.reply_text(
                "Saved permanently! Any product without its own photo will now display this <b>16:9 Product Description</b> banner.",
                parse_mode=ParseMode.HTML,
            )
            return
        await msg.reply_text(
            "Please send your 16:9 Product Description banner as a normal <b>photo</b> (with HD on), or send /start to cancel.",
            parse_mode=ParseMode.HTML,
        )
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_shop_banner"):
        if msg.photo:
            fid = msg.photo[-1].file_id
            context.user_data.pop("awaiting_shop_banner", None)
            await db_set_setting("shop_banner_photo_id", fid)
            context.bot_data.pop("shop_banner_file_id", None)
            await msg.reply_text(
                "Saved permanently! Here is your live <b>/shop</b> preview:",
                parse_mode=ParseMode.HTML,
            )
            await send_shop_screen(context.bot, msg.chat_id, context)
            return
        await msg.reply_text(
            "Please send your 16:9 Shop Categories banner as a normal <b>photo</b> (with HD on), or send /start to cancel.",
            parse_mode=ParseMode.HTML,
        )
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_stock_keys"):
        pending = context.user_data.get("awaiting_stock_keys")
        raw_text = (msg.text or "").strip()
        if not raw_text:
            await msg.reply_text(
                "Please paste one or more keys/codes as plain text (<b>1 line = 1 key</b>), or send /start to cancel.",
                parse_mode=ParseMode.HTML,
            )
            return
        context.user_data.pop("awaiting_stock_keys", None)
        res = await db_add_stock_keys(pending["source"], pending["item_id"], raw_text)
        if res.get("restocked_item"):
            fire_and_forget(post_restock_to_channel(context.bot, [res["restocked_item"]]))
        restock_note = "\n🔔 Item flipped back to <b>In Stock</b> automatically." if res.get("restocked_item") else ""
        markup = InlineKeyboardMarkup(
            [[make_btn("Add More Keys", callback_data=f"as_pick:{pending['source']}:{pending['item_id']}", style="primary")]]
        )
        await msg.reply_text(
            f"<b>🔑 Vault Updated — {escape(pending['name'])}</b>\n"
            f"• Added: <b>{res['added']}</b> new key(s)\n"
            f"• Skipped duplicates: <b>{res['skipped_dups']}</b>\n"
            f"• Available now: <b>{res['avail']} left</b> ({res['sold']} sold)"
            f"{restock_note}",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_sharecard_photo"):
        if msg.photo:
            fid = msg.photo[-1].file_id
            context.user_data.pop("awaiting_sharecard_photo", None)
            await db_set_setting("sharecard_photo_id", fid)
            await send_main_sharecard(context.bot, msg.chat_id)
            ctrl = InlineKeyboardMarkup(
                [[make_btn("🔄 Replace Shop Details Photo", callback_data="sc_replace", style="primary")]]
            )
            await msg.reply_text(
                "Saved permanently! 👆 Forward the card above to any new customer — the <b>Buy Now</b> button stays attached.",
                parse_mode=ParseMode.HTML,
                reply_markup=ctrl,
            )
            return
        await msg.reply_text(
            "Please send your Shop Details image as a normal <b>photo</b> (with HD on), or send /start to cancel.",
            parse_mode=ParseMode.HTML,
        )
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_item_icon"):
        pending = context.user_data.get("awaiting_item_icon")
        captured_icon = ""
        if msg.entities:
            for ent in msg.entities:
                if ent.type == "custom_emoji" and getattr(ent, "custom_emoji_id", None):
                    captured_icon = str(ent.custom_emoji_id).strip()
                    break
        if not captured_icon and msg.text:
            raw_t = msg.text.strip()
            if raw_t.isdigit() and 10 <= len(raw_t) <= 30:
                captured_icon = raw_t
            elif 1 <= len(raw_t) <= 8:
                captured_icon = raw_t

        if not captured_icon:
            await msg.reply_text(
                "Please send a <b>Telegram Custom Emoji</b> (brand logo), a normal emoji (like 🎬), "
                "or a numeric Custom Emoji ID — or send /start to cancel.",
                parse_mode=ParseMode.HTML,
            )
            return

        context.user_data.pop("awaiting_item_icon", None)
        if pending.get("kind") == "group":
            cur = _groups_store.get(pending["group_key"])
            if not cur:
                await msg.reply_text("Group no longer exists.")
                return
            updated = dict(cur)
            updated["icon_id"] = captured_icon
            await db_upsert_group(updated)
            markup = InlineKeyboardMarkup(
                [[make_btn("Set Another Group Icon", callback_data="si_grp", style="primary", icon_id=captured_icon)]]
            )
            await msg.reply_text(
                f"Saved icon for group <b>{escape(updated['label'])}</b> ({escape(_storage_mode)})!\n"
                f"Icon value: <code>{escape(captured_icon)}</code>",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            return

        cur = _items_store.get((pending["source"], pending["item_id"]))
        if not cur:
            await msg.reply_text("Item no longer exists in your catalog.")
            return
        updated = dict(cur)
        updated["icon_id"] = captured_icon
        updated["updated_at"] = time.time()
        await db_upsert_item(updated)
        markup = InlineKeyboardMarkup(
            [[make_btn("Set Another Icon", callback_data=f"si_cat:{updated['cat']}:0", style="primary", icon_id=captured_icon)]]
        )
        await msg.reply_text(
            f"Saved icon for <b>{escape(updated['name'])}</b> ({escape(_storage_mode)})!\n"
            f"Icon value: <code>{escape(captured_icon)}</code>",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        return

    if update.effective_user.id == ADMIN_ID and context.user_data.get("awaiting_item_photo"):
        pending = context.user_data.get("awaiting_item_photo")
        if msg.photo:
            fid = msg.photo[-1].file_id
            context.user_data.pop("awaiting_item_photo", None)
            cur = _items_store.get((pending["source"], pending["item_id"]))
            if not cur:
                await msg.reply_text("Item no longer exists in your catalog.")
                return
            updated = dict(cur)
            updated["image_url"] = fid
            updated["updated_at"] = time.time()
            await db_upsert_item(updated)
            markup = InlineKeyboardMarkup(
                [
                    [
                        make_btn(
                            "Set Another Photo",
                            callback_data=f"sp_cat:{updated['cat']}:0",
                            style="primary",
                        )
                    ]
                ]
            )
            await msg.reply_text(
                f"Saved preview photo for <b>{escape(updated['name'])}</b> ({escape(_storage_mode)})!\n"
                "Open /shop and tap this item to preview it.",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            )
            return
        await msg.reply_text(
            "Please send the image as a normal <b>photo</b> (not as a file/document), or send /start to cancel.",
            parse_mode=ParseMode.HTML,
        )
        return

    uid = update.effective_user.id
    async with get_user_lock(uid):
        if context.user_data.get("awaiting_custom_qty") and msg.text:
            pending_qty = context.user_data.get("awaiting_custom_qty")
            raw_qty = msg.text.strip()
            if raw_qty.isdigit() and int(raw_qty) >= 1:
                context.user_data.pop("awaiting_custom_qty", None)
                mode = "custom_qty_done"
                payload = (pending_qty, int(raw_qty))
            else:
                mode = "custom_qty_invalid"
                payload = pending_qty
            old_target = None
        elif context.user_data.get("awaiting_search") and msg.text:
            context.user_data.pop("awaiting_search", None)
            mode = "search"
            payload = msg.text.strip()
            old_target = None
        elif context.user_data.get("awaiting_details"):
            pending_details = context.user_data.pop("awaiting_details")
            details_text = (msg.text or msg.caption or "").strip()
            if not details_text:
                context.user_data["awaiting_details"] = pending_details
                mode = "need_text"
                payload = None
                old_target = None
            else:
                context.user_data.pop("current_ref", None)
                old_target = pop_checkout_target(context)
                mode = "details_done"
                payload = (pending_details, details_text)
        elif context.user_data.get("awaiting_buyer_details") and msg.text:
            pending_bd = context.user_data.get("awaiting_buyer_details")
            kind, cleaned = validate_buyer_detail(
                str(pending_bd.get("needs") or "none"), msg.text.strip())
            if not kind:
                mode = "details_invalid"
                payload = pending_bd
                old_target = None
            else:
                context.user_data.pop("awaiting_buyer_details", None)
                mode = "buyer_details_done"
                payload = (pending_bd, kind, cleaned)
                old_target = None
        elif context.user_data.get("awaiting_review_text") and msg.text:
            review_ref = context.user_data.pop("awaiting_review_text")
            mode = "review_text_done"
            payload = (review_ref, clip(msg.text.strip(), 500))
            old_target = None
        elif context.user_data.get("awaiting_topup_order_id") and msg.text:
            context.user_data.pop("awaiting_topup_order_id", None)
            mode = "topup_id_done"
            payload = clip(msg.text.strip(), 200)
            old_target = None
        elif context.user_data.get("awaiting_proof"):
            awaiting = context.user_data.pop("awaiting_proof")
            old_target = pop_checkout_target(context)
            proof_note = msg.text or msg.caption or (
                "(Payment screenshot attached)"
                if msg.photo
                else "(Payment file attached)"
                if msg.document
                else "(Attachment)"
            )
            order = dict(awaiting)
            order["proof_note"] = proof_note
            order["proof_photo_id"] = msg.photo[-1].file_id if msg.photo else None
            order["proof_doc_id"] = msg.document.file_id if msg.document else None
            context.user_data.pop("current_ref", None)
            mode = "auto_proof"
            payload = order
        else:
            mode = "fallback"
            payload = None
            old_target = None

    if old_target:
        fire_and_forget(cleanup_msg(context.bot, old_target[0], old_target[1], False))

    if mode == "custom_qty_invalid":
        await msg.reply_text(
            "Please reply with a whole number quantity (example: 10), "
            "or tap Back on the product screen.")
        return

    if mode == "custom_qty_done":
        pending_qty, quantity = payload
        info = await resolve_item(pending_qty["source"], pending_qty["item_id"])
        if not info:
            await msg.reply_text("That plan is unavailable right now. Tap /shop.")
            return
        if info.get("stock_max") is not None and quantity > int(info["stock_max"]):
            await msg.reply_text(
                f"Only {int(info['stock_max'])} in stock. "
                "Tap the product again and choose a lower quantity.")
            return
        text, markup = build_confirm_view(info, quantity, user_id=uid)
        await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)
        return

    if mode == "search":
        await run_search_reply(update, payload)
        return

    if mode == "need_text":
        await msg.reply_text(
            "Please reply with text (your email ID or phone number), or tap Skip above."
        )
        return

    if mode == "details_done":
        pending_details, details_text = payload
        markup = InlineKeyboardMarkup([contact_buttons()])
        await asyncio.gather(
            msg.reply_text(
                f"<b>Order Submitted</b>\n"
                f"Ref: <code>{escape(pending_details['ref'])}</code>\n"
                f"Plan: {escape(pending_details['name'])}\n"
                f"Details received: <code>{escape(clip(details_text, 200))}</code>\n\n"
                "Your payment proof is being verified now. We'll deliver right here!",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
            send_order_to_admin(
                context, update.effective_user, pending_details, details_text
            ),
        )
        return

    if mode == "details_invalid":
        needs = str(payload.get("needs") or "none")
        what = {"email": "a valid Email ID (e.g. name@gmail.com)",
                "mobile": "a valid 10-digit Indian Mobile Number",
                "email_or_mobile": "a valid Email ID or 10-digit Mobile Number",
                }.get(needs, "valid details")
        await msg.reply_text(
            f"That does not look like {what}. Please try again, "
            "or tap Skip for Now above. Approval is not blocked.")
        return

    if mode == "buyer_details_done":
        pending_bd, kind, cleaned = payload
        ref = str(pending_bd.get("ref") or "")
        od = _orders_store.get(ref)
        if od:
            updated = dict(od)
            updated["buyer_email" if kind == "email" else "buyer_mobile"] = cleaned
            updated["details_state"] = "received"
            updated["buyer_details"] = cleaned
            updated["updated_at"] = time.time()
            await db_upsert_order(updated)
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=("<b>📩 Buyer details received</b>\n"
                          + build_admin_order_text(updated)),
                    parse_mode=ParseMode.HTML,
                    reply_markup=admin_order_markup(updated))
            except Exception as err:
                log.warning("Details admin notify failed for %s: %s", ref, err)
        await msg.reply_text(
            f"✅ Saved: <code>{escape(cleaned)}</code>\n"
            "Wrong detail? Tap Correct below and send it again.",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[
                make_btn("✏️ Correct Detail", callback_data=f"bdet_fix:{ref}")]]))
        return

    if mode == "review_text_done":
        review_ref, review_text = payload
        od = _orders_store.get(review_ref)
        if od and int(od.get("review_rating") or 0) > 0:
            updated = dict(od)
            updated["review_text"] = review_text
            updated["review_state"] = "done"
            updated["updated_at"] = time.time()
            await db_upsert_order(updated)
            await maybe_post_review_to_channel(context.bot, review_ref)
        await msg.reply_text("🙏 Thank you for your review!")
        return

    if mode == "ask_details":
        order = payload
        markup = InlineKeyboardMarkup(
            [
                [
                    make_btn(
                        "Skip — Send Order Now",
                        callback_data=f"skip_det:{order['ref']}",
                        style="primary",
                    )
                ],
                [make_btn("Cancel", callback_data="cancel_order", style="danger")],
            ]
        )
        sent = await msg.reply_text(
            f"<b>Payment Proof Received — Step 2 of 2</b>\n"
            f"Ref: <code>{escape(order['ref'])}</code>\n"
            f"Plan: <b>{escape(order['name'])}</b>\n\n"
            f"{escape(order['details_prompt'])}",
            parse_mode=ParseMode.HTML,
            reply_markup=markup,
        )
        async with get_user_lock(uid):
            if context.user_data.get("current_ref") == order["ref"]:
                remember_checkout_msg(context, sent)
        return

    if mode == "topup_id_done":
        await msg.reply_text(
            "✅ Binance Order ID received. Verifying your top-up — wallet "
            "credit lands automatically once matched.")
        try:
            await context.bot.send_message(
                chat_id=ADMIN_ID,
                text=("<b>💳 Top-up Binance Order ID submitted</b>\n"
                      f"Buyer: <code>{uid}</code>\n"
                      f"Order ID: <code>{escape(str(payload))}</code>\n"
                      "Check Binance Pay history; credit wallet manually "
                      "if auto-match missed it."),
                parse_mode=ParseMode.HTML)
        except Exception:
            pass
        fire_and_forget(check_binance_payments(context.bot))
        return

    if mode == "auto_proof":
        order = payload
        next_line = (
            "We're verifying your payment now. Once approved, we'll continue right here to activate your plan!"
            if order["delivery"] == "manual"
            else "We're verifying your payment now and will deliver your order right here shortly!"
        )
        markup = InlineKeyboardMarkup([contact_buttons()])
        await asyncio.gather(
            msg.reply_text(
                f"<b>✅ Payment Proof Received</b>\n"
                f"Ref: <code>{escape(order['ref'])}</code>\n"
                f"Plan: <b>{escape(order['name'])}</b>\n\n"
                f"{next_line}",
                parse_mode=ParseMode.HTML,
                reply_markup=markup,
            ),
            send_order_to_admin(context, update.effective_user, order, ""),
        )
        await maybe_prompt_buyer_details(context, uid, order)
        return

    # Route regular buyer messages to admin when an approved manual order chat is open
    if uid != ADMIN_ID:
        open_chats = get_open_chats_for_buyer(uid)
        if open_chats:
            active_ref = context.user_data.get("active_chat_ref")
            chosen = next((c for c in open_chats if c["ref"] == active_ref), open_chats[0])
            context.user_data["active_chat_ref"] = chosen["ref"]
            await _relay_buyer_msg_to_admin(update, context, chosen, open_chats)
            return
        pending_sub = get_pending_submitted_for_buyer(uid)
        if pending_sub:
            od = pending_sub[0]
            await msg.reply_text(
                f"Your order <code>{escape(od['ref'])}</code> (<b>{escape(clip(str(od.get('item_name') or ''), 60))}</b>) "
                "is awaiting payment verification.\n"
                "Once approved, live order chat will open right here!",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([contact_buttons()]),
            )
            return

    markup = InlineKeyboardMarkup(
        [
            [
                make_btn("Browse Shop", callback_data="shop", style="primary"),
                make_btn("Search", callback_data="search_prompt"),
            ],
            contact_buttons(),
        ]
    )
    await msg.reply_text(
        "No active checkout right now.\n"
        "Tap /shop to browse plans, /search to find one quickly, or /help for instructions.",
        reply_markup=markup,
    )


# === QAMIFY ORDER CALL & ADMIN ACTIONS ===
async def call_supplier_api(product_id: int, order_key: str, quantity: int = 1) -> tuple[bool, dict | str]:
    if DEMO_MODE:
        return True, {
            "status": "completed",
            "code": "DEMO",
            "cost": "0.00",
            "balance": "DEMO",
            "items": [f"DEMO-ORDER-{order_key}-{product_id}-{i + 1}"
                      for i in range(max(1, int(quantity or 1)))],
            "instructions": "",
        }

    headers = {
        "Idempotency-Key": order_key,
        "Content-Type": "application/json",
    }
    payload = {"product_id": int(product_id), "qty": max(1, int(quantity or 1))}

    try:
        res = await get_http_client().post(
            f"{QAMIFY_BASE_URL}/v1/orders",
            headers=headers,
            json=payload,
            timeout=20.0,
        )
        if res.status_code >= 400:
            return False, f"HTTP {res.status_code}: {res.text[:900]}"

        data = res.json()
        if not data.get("ok"):
            return False, str(data)[:900]

        order = data.get("order") or {}
        raw_items = order.get("items") or []
        items = [
            str(it.get("content", "")).strip()
            for it in raw_items
            if isinstance(it, dict) and str(it.get("content", "")).strip()
        ]
        return True, {
            "status": str(order.get("status", "unknown")),
            "code": str(order.get("code", "")),
            "cost": str(order.get("total", "?")),
            "balance": str(data.get("balance", "?")),
            "items": items,
            "instructions": str(order.get("instructions") or "").strip(),
        }
    except Exception as err:
        return False, str(err)


async def send_ready_to_deliver_card(
    context: ContextTypes.DEFAULT_TYPE,
    buyer_id: int,
    ref: str,
    name: str,
    details: str,
    heading: str = "Order Chat Open",
) -> None:
    await send_order_chat_card(context, buyer_id, ref, name, details, heading=heading)


async def run_qamify_fulfillment(
    context: ContextTypes.DEFAULT_TYPE,
    buyer_id: int,
    product_id: int,
    ref: str,
) -> None:
    in_flight = context.bot_data.setdefault("in_flight_orders", set())
    if ref in in_flight:
        return
    in_flight.add(ref)
    try:
        tag = "[DEMO] " if DEMO_MODE else ""
        product = find_product(_catalog_cache, product_id)
        item_cfg = _items_store.get(("q", str(product_id)))
        name = (
            str(item_cfg["name"]).strip()
            if item_cfg
            else (str(product.get("name") or f"ID {product_id}").strip() if product else f"ID {product_id}")
        )

        fire_and_forget(
            context.bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"Ordering <b>{escape(name)}</b> (ID {product_id}) "
                    f"for buyer <code>{buyer_id}</code> · Ref: <code>{escape(ref)}</code>..."
                ),
                parse_mode=ParseMode.HTML,
            )
        )
        order_key = f"tbd-{ref}-{buyer_id}"
        quantity = order_quantity(_orders_store.get(ref))
        ok, result = await call_supplier_api(product_id, order_key, quantity=quantity)

        if ok and isinstance(result, dict):
            items = result["items"]
            status = result["status"]
            if not DEMO_MODE and result["balance"] not in ("?", "DEMO"):
                context.bot_data["last_balance"] = result["balance"]

            raw_notes = result["instructions"] or (
                str(product.get("instructions") or "").strip() if product else ""
            )
            safe_notes = clean_text(raw_notes)

            if status == "completed" and items and len(items) >= quantity:
                await db_update_order_status(
                    ref, "delivered", cost_usd=result["cost"], delivered=True
                )
                od = _orders_store.get(ref)
                if od:
                    fire_and_forget(
                        post_order_to_channel(
                            context.bot,
                            od["source"],
                            od["item_id"],
                            od["item_name"],
                            int(od.get("amount_inr") or 0),
                            od.get("delivery", "auto"),
                            od.get("buyer_name", ""),
                        )
                    )
                delivered = "\n\n".join(
                    f"{i + 1}. {it}" if quantity > 1 else it
                    for i, it in enumerate(items[:quantity]))[:3500]
                notes_block = (
                    f"\n\n<b>Instructions:</b>\n<blockquote>{escape(clip(safe_notes, 700))}</blockquote>"
                    if safe_notes
                    else ""
                )
                buyer_msg = (
                    f"<b>Your Tirupati Bulk Digital order is ready!</b>\n"
                    f"Ref: <code>{escape(ref)}</code>\n"
                    f"Plan: <b>{escape(name)}</b> · Qty: <b>{quantity}</b>\n\n"
                    f"<b>Details (tap to copy):</b>\n<pre>{escape(delivered)}</pre>"
                    f"{notes_block}\n\n"
                    "Thanks for ordering with Tirupati Bulk Digital!"
                )
                admin_msg = (
                    f"<b>{tag}Delivered</b> to <code>{buyer_id}</code>\n"
                    f"Ref: <code>{escape(ref)}</code> | Code: <code>{escape(result['code'])}</code>\n"
                    f"Plan: {escape(name)}\n"
                    f"Cost: <b>${escape(result['cost'])}</b> | Wallet left: <b>${escape(result['balance'])}</b>\n\n"
                    f"<pre>{escape(delivered[:1800])}</pre>"
                    + (
                        f"\nRaw instructions:\n{escape(clip(raw_notes, 450))}"
                        if raw_notes
                        else ""
                    )
                )
                await asyncio.gather(
                    send_buyer_delivery(context.bot, buyer_id, buyer_msg, ref=ref),
                    context.bot.send_message(
                        chat_id=ADMIN_ID, text=admin_msg, parse_mode=ParseMode.HTML
                    ),
                )
            else:
                await db_update_order_status(ref, "approved", cost_usd=result["cost"], chat_active=True, chat_stage="need_contact")
                await asyncio.gather(
                    context.bot.send_message(
                        chat_id=buyer_id,
                        text=(
                            f"<b>✅ Payment Approved — Order Chat Open</b>\n"
                            f"Ref: <code>{escape(ref)}</code>\n"
                            f"Plan: <b>{escape(name)}</b>\n\n"
                            "We are preparing your delivery details and will send them shortly. "
                            "<b>You can reply directly in this chat</b> with any questions until your order is complete."
                        ),
                        parse_mode=ParseMode.HTML,
                        reply_markup=InlineKeyboardMarkup([contact_buttons()]),
                    ),
                    send_order_chat_card(
                        context,
                        buyer_id,
                        ref,
                        name,
                        f"API status={status} | Code={result['code']} | Cost=${result['cost']} | Wallet=${result['balance']}",
                        heading="Order Chat Open (Manual Check)",
                    ),
                )

            if not DEMO_MODE:
                try:
                    bal = Decimal(result["balance"])
                    if bal < LOW_BALANCE_USD:
                        fire_and_forget(
                            context.bot.send_message(
                                chat_id=ADMIN_ID,
                                text=(
                                    f"<b>Low Wallet Alert</b>\n"
                                    f"Qamify balance is now <b>${escape(result['balance'])}</b> "
                                    f"(below ${LOW_BALANCE_USD}). Please top up soon."
                                ),
                                parse_mode=ParseMode.HTML,
                            )
                        )
                except Exception:
                    pass
            return

        await db_update_order_status(ref, "api_error")
        err_markup = InlineKeyboardMarkup(
            [
                [
                    make_btn(
                        "Retry API",
                        callback_data=f"re:q:{buyer_id}:{product_id}:{ref}",
                        style="primary",
                    ),
                    make_btn(
                        "Fulfill Manually",
                        callback_data=f"man_fb:q:{buyer_id}:{product_id}:{ref}",
                        style="success",
                    ),
                ],
                [make_btn("❌ Cancel & Wallet", callback_data=f"ordcx:{ref}", style="danger")],
            ]
        )
        _, sent = await asyncio.gather(
            context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>Payment Confirmed</b>\n"
                    f"Ref: <code>{escape(ref)}</code>\n"
                    f"Plan: <b>{escape(name)}</b>\n\n"
                    "Delivery needs a quick manual check. We'll send it shortly!"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([contact_buttons()]),
            ),
            context.bot.send_message(
                chat_id=ADMIN_ID,
                text=(
                    f"<b>API ERROR</b>\n"
                    f"Ref: <code>{escape(ref)}</code>\n"
                    f"Plan: {escape(name)}\n"
                    f"Buyer ID: <code>{buyer_id}</code>\n"
                    f"Error: <code>{escape(clip(str(result), 600))}</code>"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=err_markup,
            ),
        )
        context.bot_data.setdefault("manual_deliveries", {})[sent.message_id] = {
            "buyer_id": buyer_id,
            "ref": ref,
            "name": name,
        }
    finally:
        in_flight.discard(ref)


async def handle_admin_action(
    update: Update, context: ContextTypes.DEFAULT_TYPE
) -> None:
    query = update.callback_query
    if query.from_user.id != ADMIN_ID:
        await query.answer("Not authorized.", show_alert=True)
        return

    action, source, buyer_id_str, item_id, ref = query.data.split(":", 4)
    buyer_id = int(buyer_id_str)

    saved_order = _orders_store.get(ref)
    if action in ("ok", "no"):
        if saved_order and saved_order.get("status") in (
            "approved", "delivered", "rejected", "refunded", "cancelled", "api_error",
        ):
            await query.answer("Already handled.", show_alert=True)
            return
        decided = context.bot_data.setdefault("decided_refs", set())
        if ref in decided:
            await query.answer("Already handled.", show_alert=True)
            return
        decided.add(ref)

    if action == "re":
        in_flight = context.bot_data.setdefault("in_flight_orders", set())
        if ref in in_flight:
            await query.answer("Retry already running...", show_alert=True)
            return
        fire_and_forget(query.answer("Retrying..."))
        if query.message:
            fire_and_forget(
                cleanup_msg(context.bot, query.message.chat_id, query.message.message_id, False)
            )
        fire_and_forget(run_qamify_fulfillment(context, buyer_id, int(item_id), ref))
        return

    fire_and_forget(query.answer())
    if query.message:
        fire_and_forget(
            cleanup_msg(context.bot, query.message.chat_id, query.message.message_id, False)
        )

    item_cfg = _items_store.get((source, str(item_id)))
    name = (
        str(item_cfg["name"]).strip()
        if item_cfg
        else (saved_order["item_name"] if saved_order else item_id)
    )
    if source == "m":
        is_manual = True
    elif saved_order and saved_order.get("delivery"):
        is_manual = saved_order["delivery"] == "manual"
    else:
        is_manual = (item_cfg.get("delivery", "auto") == "manual") if item_cfg else False

    if action == "man_fb":
        await db_update_order_status(ref, "approved", chat_active=True, chat_stage="need_contact")
        details = (
            saved_order.get("buyer_details")
            if saved_order and saved_order.get("buyer_details")
            else "Fulfilling failed API order manually"
        )
        await asyncio.gather(
            context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>✅ Payment Approved — Order Chat Open</b>\n"
                    f"Ref: <code>{escape(ref)}</code>\n"
                    f"Plan: <b>{escape(name)}</b>\n\n"
                    "Our team is fulfilling your order manually. <b>Reply directly in this chat</b> if needed until your order is complete!"
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([contact_buttons()]),
            ),
            send_order_chat_card(context, buyer_id, ref, name, details, heading="Order Chat Open (API Fallback)"),
        )
        return

    if action == "no":
        _cur = _orders_store.get(ref) or {}
        if _cur.get("credit_state") == "reserved":
            _upd = dict(_cur)
            _upd["credit_state"] = "released"
            _upd["status"] = "rejected"
            _upd["updated_at"] = time.time()
            await db_upsert_order(_upd)
            await record_wallet_event(
                int(_cur.get("buyer_id") or 0), "reservation_release",
                order_ref=ref, note="Reserved amount released (payment not verified)",
                idempotency_key=f"release:{ref}",
            )
        else:
            await db_update_order_status(ref, "rejected")
        await asyncio.gather(
            context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"We could not verify your payment for <b>{escape(name)}</b> "
                    f"(Ref: <code>{escape(ref)}</code>).\n"
                    "If you already paid, please contact support with your screenshot."
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([contact_buttons()]),
            ),
            context.bot.send_message(
                chat_id=ADMIN_ID,
                text=f"Rejected Ref <code>{escape(ref)}</code> (buyer <code>{buyer_id}</code>).",
                parse_mode=ParseMode.HTML,
            ),
        )
        return

    # Payment-confirmation gate: manual admin approval today; a future
    # gateway webhook opens this same gate. Deducts reserved credit once.
    if not await confirm_payment(ref, via="admin_manual"):
        await context.bot.send_message(
            chat_id=ADMIN_ID,
            text=f"Order <code>{escape(ref)}</code> is already closed. Nothing was delivered.",
            parse_mode=ParseMode.HTML,
        )
        return

    if is_manual:
        # Check Local Key Stock Vault first for Own Items (atomic 1-key claim + rollback on send fail)
        if source == "m":
            vst_before = get_vault_stats("m", str(item_id))
            quantity = order_quantity(saved_order)
            if vst_before["avail"] >= quantity and vst_before["total"] > 0:
                claimed_rows = await db_claim_stock_keys(
                    "m", str(item_id), ref, buyer_id, quantity)
                if claimed_rows:
                    key_val = "\n".join(
                        f"{i + 1}. {r['secret_value']}" if quantity > 1
                        else str(r["secret_value"])
                        for i, r in enumerate(claimed_rows))
                    deliv_instr = str((item_cfg or {}).get("delivery_instructions") or "").strip()
                    instr_block = (
                        f"\n\n<b>Instructions:</b>\n<blockquote>{escape(clip(deliv_instr, 800))}</blockquote>"
                        if deliv_instr
                        else ""
                    )
                    buyer_msg = (
                        f"<b>Your Tirupati Bulk Digital order is ready!</b>\n"
                        f"Ref: <code>{escape(ref)}</code>\n"
                        f"Plan: <b>{escape(name)}</b>\n\n"
                        f"<b>Your Key / Code (tap to copy):</b>\n<pre>{escape(key_val)}</pre>"
                        f"{instr_block}\n\n"
                        "Thanks for ordering with Tirupati Bulk Digital!"
                    )
                    try:
                        await send_buyer_delivery(
                            context.bot, buyer_id, buyer_msg, ref=ref)
                    except Exception as send_err:
                        log.warning(
                            "Vault delivery failed ref=%s buyer=%s: %s: %s",
                            ref, buyer_id, type(send_err).__name__, send_err)
                        # Roll back keys so they are never lost
                        for _r in claimed_rows:
                            await db_release_stock_key(int(_r["id"]))
                        await db_update_order_status(ref, "approved", chat_active=True, chat_stage="need_contact")
                        await send_order_chat_card(
                            context,
                            buyer_id,
                            ref,
                            name,
                            f"Vault send failed ({send_err}). Key returned safely to vault stock!",
                            heading="Manual check needed",
                        )
                        return

                    await db_update_order_status(ref, "delivered", delivered=True)
                    od = _orders_store.get(ref)
                    if od:
                        fire_and_forget(
                            post_order_to_channel(
                                context.bot,
                                od["source"],
                                od["item_id"],
                                od["item_name"],
                                int(od.get("amount_inr") or 0),
                                "auto",
                                od.get("buyer_name", ""),
                            )
                        )
                    vst_after = get_vault_stats("m", str(item_id))
                    await context.bot.send_message(
                        chat_id=ADMIN_ID,
                        text=(
                            f"<b>✅ Vault Key Delivered</b> to <code>{buyer_id}</code>\n"
                            f"Ref: <code>{escape(ref)}</code>\n"
                            f"Plan: {escape(name)}\n"
                            f"Keys sent ({quantity}): <code>{escape(clip(key_val, 600))}</code>\n"
                            f"Vault left: <b>{vst_after['avail']}</b>"
                        ),
                        parse_mode=ParseMode.HTML,
                    )
                    if vst_after["avail"] == 0:
                        fire_and_forget(
                            context.bot.send_message(
                                chat_id=ADMIN_ID,
                                text=(
                                    f"🚨 <b>OUT OF STOCK — {escape(name)}</b>\n"
                                    "Vault is now at <b>0 keys</b> and marked Sold Out automatically. "
                                    "Tap /addstock to restock!"
                                ),
                                parse_mode=ParseMode.HTML,
                            )
                        )
                    elif vst_after["avail"] <= LOW_STOCK_THRESHOLD:
                        fire_and_forget(
                            context.bot.send_message(
                                chat_id=ADMIN_ID,
                                text=(
                                    f"⚠️ <b>Low Key Stock — {escape(name)}</b>\n"
                                    f"Only <b>{vst_after['avail']} key(s)</b> left in vault. "
                                    "Tap /addstock soon!"
                                ),
                                parse_mode=ParseMode.HTML,
                            )
                        )
                    return

        await db_update_order_status(ref, "approved", chat_active=True, chat_stage="need_contact")
        details = (
            saved_order.get("buyer_details")
            if saved_order and saved_order.get("buyer_details")
            else "Not provided"
        )
        heading_txt = "Payment Approved — Choose First Step"
        if source == "m" and get_vault_stats("m", str(item_id))["total"] > 0:
            heading_txt = "Order Chat Open (Vault at 0)"
        await asyncio.gather(
            context.bot.send_message(
                chat_id=buyer_id,
                text=(
                    f"<b>✅ Payment Approved!</b>\n"
                    f"Ref: <code>{escape(ref)}</code>\n"
                    f"Plan: <b>{escape(name)}</b>\n\n"
                    "Your payment is verified! Please stay in this chat — we'll ask for the required details right here to activate your plan."
                ),
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([contact_buttons()]),
            ),
            send_order_chat_card(context, buyer_id, ref, name, details, heading=heading_txt),
        )
        return

    await db_update_order_status(ref, "approved")
    fire_and_forget(run_qamify_fulfillment(context, buyer_id, int(item_id), ref))



# === BINANCE AUTO-VERIFY (crypto) + WALLET TOP-UP ===
# UPI stays manual. Crypto: buyer pays the plain 2-decimal USDT
# amount shown (0.40 / 0.25, never exact-tail 0.4001); memo (Binance)
# or sole-pending amount (BEP20) identifies it. Bot polls Binance Pay +
# deposit history, matches amount+time window, then auto-delivers
# (order) or auto-credits wallet (top-up). Mismatch/underpay never
# auto-delivers: admin gets a review alert. Once-only via intent
# state + tx id + ledger idempotency keys.
from types import SimpleNamespace as _SimpleNamespace

CRYPTO_INTENT_TTL = 24 * 3600
_crypto_lock = asyncio.Lock()


def usdt_inr_rate() -> Decimal:
    try:
        r = Decimal(str(get_setting("usdt_inr_rate") or "").strip())
        if r > 0:
            return r
    except Exception:
        pass
    return USD_INR_RATE if USD_INR_RATE > 0 else Decimal("100")


def binance_unique_amount(payable_inr: int, rate: Decimal,
                          taken: set[str] | None = None) -> Decimal:
    """Plain 2-decimal USDT amount. No exact-tail (0.4001) ever:
    simple amounts like 0.40 / 0.25, identified by memo (Binance)
    or sole-pending amount (BEP20). `taken` ignored, kept for
    call-site compatibility."""
    return plain_usdt_amount(payable_inr, rate)


def _crypto_intents() -> list[dict]:
    try:
        data = json.loads(get_setting("crypto_intents_json") or "[]")
        return data if isinstance(data, list) else []
    except Exception:
        return []


async def _save_crypto_intents(intents: list[dict]) -> None:
    keep = [i for i in intents
            if time.time() - float(i.get("created_at") or 0) < 7 * 86400]
    await db_set_setting("crypto_intents_json", json.dumps(keep[-200:]))



BINANCE_INTENT_TTL = 30 * 60  # Qamify-style 30-minute payment window


def payment_api_configured() -> bool:
    return bool(PAYMENT_API_KEY and PAYMENT_API_SECRET)


def binance_receive_signature(secret: str, timestamp: int, nonce: str,
                              body_json: str) -> str:
    """Official Payment Assistant signing: HMAC-SHA512 of
    'timestamp\nnonce\nbody\n', uppercase hex."""
    payload = f"{timestamp}\n{nonce}\n{body_json}\n"
    return hmac.new(secret.encode(), payload.encode(),
                    hashlib.sha512).hexdigest().upper()


async def create_binance_receive_link(amount_usdt: str, memo: str) -> dict | None:
    """Create a Binance Pay receive link (uni-qr) via the official
    Payment Assistant API. Receive-only: POST createReceive with
    currency/amount/description(=memo). Returns
    {share_link, qr_image_url} or None on any failure (caller falls
    back to the plain-amount screen). Never calls payout endpoints."""
    if not payment_api_configured():
        return None
    body = {"currency": "USDT", "amount": str(amount_usdt),
            "description": memo}
    body_json = json.dumps(body)
    timestamp = int(time.time() * 1000)
    nonce = secrets.token_hex(16)
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "BinancePay-Timestamp": str(timestamp),
        "BinancePay-Nonce": nonce,
        "BinancePay-Certificate-SN": PAYMENT_API_KEY,
        "BinancePay-Signature": binance_receive_signature(
            PAYMENT_API_SECRET, timestamp, nonce, body_json),
    }
    try:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{PAYMENT_BASE_URL}/binancepay/openapi/user/c2c/createReceive",
                headers=headers, content=body_json)
        data = resp.json()
    except Exception as err:
        log.warning("Binance createReceive failed, plain-amount fallback: %s",
                    err)
        return None
    if not (isinstance(data, dict) and data.get("status") == "SUCCESS"
            and str(data.get("code")) == "000000"):
        log.warning("Binance createReceive rejected, plain-amount fallback: "
                    "code=%s msg=%s",
                    (data or {}).get("code") if isinstance(data, dict) else "?",
                    str((data or {}).get("errorMessage") or "")[:160]
                    if isinstance(data, dict) else "")
        return None
    inner = data.get("data") or {}
    share_link = str(inner.get("shareLink") or "")
    if not share_link:
        log.warning("Binance createReceive: no shareLink, fallback")
        return None
    return {"share_link": share_link,
            "qr_image_url": str(inner.get("qrImageUrl") or "")}


def plain_usdt_amount(payable_inr: int, rate: Decimal) -> Decimal:
    """Clean 2-dp USDT amount for receive links (₹40 @ ₹100 = 0.40)."""
    return (Decimal(int(payable_inr)) / rate).quantize(
        Decimal("0.01"), rounding="ROUND_CEILING")


def intent_plain_amount(intent: dict) -> Decimal:
    """Plain 2-dp amount for an intent, incl. stale exact-tail intents
    created before the plain-amount rule (0.4001 -> 0.40)."""
    raw = intent.get("plain_usdt_amount")
    if raw:
        try:
            return Decimal(str(raw)).quantize(Decimal("0.01"))
        except Exception:
            pass
    try:
        payable = int(intent.get("payable_inr") or 0)
        rate = Decimal(str(intent.get("rate") or "0"))
        if payable > 0 and rate > 0:
            return plain_usdt_amount(payable, rate)
    except Exception:
        pass
    try:
        return Decimal(str(intent.get("usdt_amount") or "0")).quantize(
            Decimal("0.01"), rounding="ROUND_DOWN")
    except Exception:
        return Decimal("0.00")


def format_plain_usdt(amount) -> str:
    return format(Decimal(str(amount)).quantize(Decimal("0.01")), "f")


def _amount_matches_plain(tx_amount: Decimal, plain: Decimal) -> bool:
    """Plain payment matches; stale exact-tail overpay (<1 cent over
    plain, e.g. 0.4001 for 0.40) also matches. Underpay never does."""
    return plain <= tx_amount < plain + Decimal("0.01")


def make_payment_memo(taken: set[str]) -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    for _ in range(200):
        memo = "".join(secrets.choice(alphabet) for _ in range(6))
        if memo not in taken:
            return memo
    return secrets.token_hex(3).upper()


def build_binance_pay_caption(intent: dict, ref: str = "",
                              plan_name: str = "", quantity: int = 1,
                              unit_price_inr: int = 0, price_inr: int = 0,
                              credit_line: str = "", credit_inr: int = 0,
                              topup_inr: int = 0) -> str:
    """Qamify-style Binance Pay caption: Amount/Memo/Pay ID/Expires table."""
    share_link = str(intent.get("share_link") or "")
    memo = str(intent.get("memo") or "")
    plain = format_plain_usdt(intent_plain_amount(intent))
    exact = plain
    lines = ["💳 <b>BINANCE PAY</b>"]
    if topup_inr:
        lines.append(f"Wallet top-up: <b>₹{topup_inr}</b>")
    elif plan_name:
        lines.append(f"Plan: <b>{plan_name}</b> · Qty: <b>{quantity}</b>"
                     + (f" × ₹{unit_price_inr}" if unit_price_inr else ""))
    if ref:
        lines.append(f"Ref: <code>{escape(ref)}</code>")
    if credit_inr:
        lines.append(credit_line.rstrip("\n"))
    shown_amount = plain
    _table = "\n".join([
        f"Amount    {shown_amount} USDT",
        f"Memo      {memo}",
        f"Pay ID    {BINANCE_PAY_ID}",
        "Expires   30 min",
    ])
    lines += ["", f"<pre>{escape(_table)}</pre>", ""]
    if share_link:
        lines += [
            "👉 Tap <b>Open in Binance app &amp; pay</b> — the amount and "
            "memo are already filled in. Just confirm.",
            "✅ Your order arrives here automatically.",
            "",
            "<i>Forgot the memo? Tap <b>Submit / Change ID</b> and send "
            "your Binance Order ID.</i>",
        ]
    else:
        lines += [
            "Open Binance app → Pay → Send → paste Pay ID, pay "
            f"<code>{escape(exact)}</code> <b>USDT</b> and add memo "
            f"<code>{escape(memo)}</code> as the note (or scan QR).",
            "✅ Verified &amp; delivered automatically, usually within a minute.",
            "",
            "<i>Paid already? Tap <b>Submit / Change ID</b> and send your "
            "Binance Order ID.</i>",
        ]
    return "\n".join(lines)


def build_binance_rich_html(intent: dict, ref: str = "",
                            plan_name: str = "", quantity: int = 1,
                            unit_price_inr: int = 0,
                            topup_inr: int = 0) -> str:
    """Qamify-style rich table grid for Binance Pay screen."""
    share_link = str(intent.get("share_link") or "")
    memo = str(intent.get("memo") or "")
    plain = format_plain_usdt(intent_plain_amount(intent))
    parts = ["<h3>💳 BINANCE PAY</h3>"]
    if topup_inr:
        parts.append(f"<p>Wallet top-up: <b>₹{topup_inr}</b></p>")
    elif plan_name:
        parts.append(
            f"<p>Plan: <b>{escape(plan_name)}</b> · Qty: <b>{quantity}</b>"
            + (f" × ₹{unit_price_inr}" if unit_price_inr else "") + "</p>")
    if ref:
        parts.append(f"<p>Ref: <code>{escape(ref)}</code></p>")
    parts.append(
        "<table>"
        f"<tr><td>Amount</td><td><b>{escape(plain)} USDT</b></td>"
        f"<td>Memo</td><td>{escape(memo)}</td></tr>"
        f"<tr><td>Pay ID</td><td>{escape(str(BINANCE_PAY_ID))}</td>"
        "<td>Expires</td><td>30 min</td></tr>"
        "</table>")
    if share_link:
        parts.append(
            "<p>👉 Tap <b>Open in Binance app &amp; pay</b> — the amount "
            "and memo are already filled in. Just confirm.</p>"
            "<p>✅ Your order arrives here automatically.</p>"
            "<p><i>Forgot the memo? Tap <b>Submit / Change ID</b> and "
            "send your Binance Order ID.</i></p>")
    else:
        parts.append(
            "<p>Open Binance app → Pay → Send → paste Pay ID, pay "
            f"<code>{escape(plain)}</code> <b>USDT</b> and add memo "
            f"<code>{escape(memo)}</code> as the note (or scan QR).</p>"
            "<p>✅ Verified &amp; delivered automatically, usually "
            "within a minute.</p>")
    return "".join(parts)


async def send_binance_screen(bot, chat_id: int, intent: dict, markup,
                              fallback_caption: str, rich_html: str):
    """QR + rich table grid in one message; monospace photo fallback.
    Uploads QR once to get a file_id for the rich media reference,
    deletes the upload, then sends rich. Any failure falls back to
    photo+caption, then plain text. Returns sent message-like object."""
    qr_payload = (str(intent.get("share_link") or "")
                  or crypto_qr_payload(intent))
    qr_png = make_qr_png(qr_payload, binance_logo=True)
    if qr_png:
        try:
            upload = await bot.send_photo(
                chat_id=chat_id, photo=io.BytesIO(qr_png))
            file_id = upload.photo[-1].file_id
            try:
                await bot.delete_message(chat_id=chat_id,
                                         message_id=upload.message_id)
            except Exception:
                pass
            rich_msg = {
                "html": '<img src="tg://photo?id=qr_img">' + rich_html,
                "media": [{"id": "qr_img",
                           "media": {"type": "photo", "media": file_id}}],
            }
            res = await get_tg_http_client().post(
                f"https://api.telegram.org/bot{BOT_TOKEN}/sendRichMessage",
                json={"chat_id": chat_id, "rich_message": rich_msg,
                      "reply_markup": markup.to_dict()})
            body = res.json()
            if res.status_code == 200 and body.get("ok"):
                result = body.get("result") or {}
                return _SimpleNamespace(
                    chat_id=chat_id,
                    message_id=int(result.get("message_id") or 0))
            log.warning("Binance rich table failed HTTP %s %s — photo fallback",
                        res.status_code,
                        str(body.get("description") or body)[:200])
        except Exception as err:
            log.warning("Binance rich screen failed: %s — photo fallback", err)
        try:
            return await bot.send_photo(
                chat_id=chat_id, photo=io.BytesIO(qr_png),
                caption=fallback_caption[:1000], parse_mode=ParseMode.HTML,
                reply_markup=markup)
        except Exception as err:
            log.warning("Binance QR send failed: %s", err)
    return await bot.send_message(
        chat_id=chat_id, text=fallback_caption,
        parse_mode=ParseMode.HTML, reply_markup=markup)


async def create_crypto_intent(kind: str, buyer_id: int, payable_inr: int,
                               ref: str = "", network: str = "binance") -> dict:
    async with _crypto_lock:
        intents = _crypto_intents()
        for i in intents:
            if (i.get("state") == "pending" and i.get("kind") == kind
                    and int(i.get("buyer_id") or 0) == int(buyer_id)
                    and str(i.get("network") or "binance") == network
                    and int(i.get("payable_inr") or 0) == int(payable_inr)
                    and str(i.get("ref") or "") == ref and ref
                    and float(i.get("expires_at") or 0) > time.time()):
                # Reuse unless receive-link upgrade is now possible.
                # Stale exact-tail intents are normalised to plain.
                if not (network == "binance" and payment_api_configured()
                        and not i.get("share_link")):
                    _plain = format_plain_usdt(intent_plain_amount(i))
                    if (str(i.get("usdt_amount")) != _plain
                            or str(i.get("plain_usdt_amount")) != _plain
                            or i.get("mode") == "exact"):
                        i["usdt_amount"] = _plain
                        i["plain_usdt_amount"] = _plain
                        if i.get("mode") == "exact":
                            i["mode"] = "plain"
                        await _save_crypto_intents(intents)
                    return i
                i["state"] = "cancelled"
        taken_memos = {str(i.get("memo")) for i in intents
                       if i.get("state") == "pending" and i.get("memo")}
        rate = usdt_inr_rate()
        plain = plain_usdt_amount(payable_inr, rate)
        amt = plain
        ttl = BINANCE_INTENT_TTL if network == "binance" else CRYPTO_INTENT_TTL
        intent = {
            "id": secrets.token_hex(6), "kind": kind,
            "buyer_id": int(buyer_id), "ref": ref,
            "payable_inr": int(payable_inr),
            "usdt_amount": format(amt, "f"),
            "plain_usdt_amount": format(plain, "f"),
            "memo": make_payment_memo(taken_memos),
            "share_link": "", "qr_image_url": "", "mode": "plain",
            "rate": str(rate), "created_at": time.time(),
            "expires_at": time.time() + ttl,
            "state": "pending", "tx_id": "", "review_tx": "",
            "network": network,
        }
        intents.append(intent)
        await _save_crypto_intents(intents)
        intent = dict(intent)
    # Receive-link upgrade outside the lock (HTTP must not block polling).
    if network == "binance" and payment_api_configured():
        link = await create_binance_receive_link(
            intent["plain_usdt_amount"], intent["memo"])
        if link:
            async with _crypto_lock:
                intents = _crypto_intents()
                for i in intents:
                    if i.get("id") == intent["id"] and i.get("state") == "pending":
                        i["share_link"] = link["share_link"]
                        i["qr_image_url"] = link["qr_image_url"]
                        i["mode"] = "receive_link"
                        intent = dict(i)
                        break
                await _save_crypto_intents(intents)
    return intent


def normalize_binance_txs(pay_data, deposit_data) -> list[dict]:
    """Normalise Binance Pay + deposit history into incoming USDT txs."""
    txs: list[dict] = []
    rows = []
    if isinstance(pay_data, dict):
        rows = pay_data.get("data") or []
    elif isinstance(pay_data, list):
        rows = pay_data
    for r in rows or []:
        try:
            amt = Decimal(str(r.get("amount") or "0"))
        except Exception:
            continue
        if amt <= 0:  # positive = income, negative = expenditure
            continue
        if str(r.get("currency") or "").upper() != "USDT":
            continue
        txs.append({
            "tx_id": str(r.get("transactionId") or ""),
            "amount": amt,
            "time_ms": int(r.get("transactionTime") or 0),
            "source": "binance_pay",
            "memo": str(r.get("note") or r.get("remark")
                        or r.get("description") or r.get("memo") or ""),
        })
    for r in deposit_data or []:
        try:
            amt = Decimal(str(r.get("amount") or "0"))
        except Exception:
            continue
        if amt <= 0 or int(r.get("status") or 0) != 1:  # 1 = success
            continue
        if str(r.get("coin") or "").upper() != "USDT":
            continue
        txs.append({
            "tx_id": str(r.get("txId") or r.get("id") or ""),
            "amount": amt,
            "time_ms": int(r.get("insertTime") or 0),
            "source": "deposit",
        })
    return [t for t in txs if t["tx_id"]]


def match_binance_tx(intent: dict, txs: list[dict],
                     used_tx_ids: set[str],
                     plain_unique: bool = False) -> tuple[str, dict | None]:
    """Return ('exact'|'review'|'none', tx).

    Plain 2-decimal amounts only. Auto-deliver on: (a) memo + plain
    amount (stale exact-tail overpay <1c also ok), or (b) plain amount
    when this is the ONLY pending intent for that amount on the network
    (BEP20 has no memo; Binance history may not expose the note).
    A plain payment against a stale 0.4001 intent is an exact match,
    never a mismatch alert. Memo with a truly wrong amount, or a near
    wrong amount, -> admin review, nothing auto-delivers. Ambiguous
    plain payment (multiple pending, no memo) is 'none', not review."""
    plain = intent_plain_amount(intent)
    memo = str(intent.get("memo") or "").strip().upper()
    created_ms = int(float(intent.get("created_at") or 0) * 1000) - 300_000
    expires_ms = int(float(intent.get("expires_at") or 0) * 1000)
    review = None
    for tx in txs:
        if tx["tx_id"] in used_tx_ids:
            continue
        if not (created_ms <= int(tx["time_ms"]) <= expires_ms):
            continue
        tx_memo = str(tx.get("memo") or "").strip().upper()
        if memo and tx_memo == memo:
            if _amount_matches_plain(tx["amount"], plain):
                return "exact", tx
            review = tx
            continue
        if tx_memo:
            continue
        if plain_unique and _amount_matches_plain(tx["amount"], plain):
            return "exact", tx
        if tx["amount"] == plain:
            continue
        if abs(tx["amount"] - plain) <= max(Decimal("0.05"),
                                            plain * Decimal("0.02")):
            review = review or tx
    return ("review", review) if review else ("none", None)

async def _binance_signed_get(path: str, params: dict):
    # Try read-only pair first, then payment pair: env pairing mistakes
    # (key from one API, secret from another) caused live 400s with no
    # delivery. Log status+body (never key/secret/signature) so the
    # exact Binance code (-2015 key/IP, -1022 signature) is visible.
    pairs = []
    for label, key, secret in (
            ("BINANCE_API", BINANCE_API_KEY, BINANCE_API_SECRET),
            ("PAYMENT_API", PAYMENT_API_KEY, PAYMENT_API_SECRET)):
        if key and secret and (key, secret) not in [(k, v) for _, k, v in pairs]:
            pairs.append((label, key, secret))
    if not pairs:
        log.warning("Binance history %s skipped: no API key/secret env pair set", path)
        return None
    last_err = None
    async with httpx.AsyncClient(timeout=15) as client:
        for label, key, secret in pairs:
            q = dict(params)
            q["timestamp"] = int(time.time() * 1000)
            q["recvWindow"] = 10000
            query = urllib.parse.urlencode(q)
            sig = hmac.new(secret.encode(), query.encode(),
                           hashlib.sha256).hexdigest()
            url = f"{BINANCE_API_BASE}{path}?{query}&signature={sig}"
            try:
                resp = await client.get(url, headers={"X-MBX-APIKEY": key})
            except Exception as err:
                last_err = err
                log.warning("Binance history %s via %s network error: %s",
                            path, label, type(err).__name__)
                continue
            if resp.status_code == 200:
                if label != "BINANCE_API":
                    log.warning("Binance history %s succeeded via %s pair — "
                                "check BINANCE_API_KEY/SECRET env pairing",
                                path, label)
                return resp.json()
            body = (resp.text or "")[:300].replace("\n", " ")
            log.warning("Binance history %s via %s failed: HTTP %s body=%s",
                        path, label, resp.status_code, body)
            last_err = RuntimeError(f"HTTP {resp.status_code} {body}")
    raise last_err or RuntimeError("Binance history fetch failed")


async def fetch_binance_txs(since_ms: int) -> list[dict]:
    now_ms = int(time.time() * 1000)
    pay_data = deposit_data = None
    try:
        pay_data = await _binance_signed_get(
            "/sapi/v1/pay/transactions",
            {"startTime": since_ms, "endTime": now_ms, "limit": 100})
    except Exception as err:
        log.warning("Binance Pay history fetch failed: %s", err)
    try:
        deposit_data = await _binance_signed_get(
            "/sapi/v1/capital/deposit/hisrec",
            {"coin": "USDT", "status": 1, "startTime": since_ms,
             "endTime": now_ms, "limit": 100})
    except Exception as err:
        log.warning("Binance deposit history fetch failed: %s", err)
    return normalize_binance_txs(pay_data, deposit_data)


async def _deliver_paid_order(bot, ref: str) -> None:
    """Deliver after payment gate opens (Binance auto path).
    Mirrors admin-approve delivery: vault key, manual chat, Qamify."""
    od = _orders_store.get(ref)
    if not od:
        return
    ctx = _SimpleNamespace(bot=bot, bot_data={}, user_data={})
    buyer_id = int(od["buyer_id"])
    source = str(od.get("source") or "m")
    item_id = str(od.get("item_id") or "")
    name = str(od.get("item_name") or item_id)
    item_cfg = _items_store.get((source, item_id))
    is_manual = str(od.get("delivery") or "manual") == "manual"
    if not is_manual and source == "q":
        await db_update_order_status(ref, "approved")
        fire_and_forget(run_qamify_fulfillment(ctx, buyer_id, int(item_id), ref))
        return
    quantity = order_quantity(od)
    if source == "m" and get_vault_stats("m", item_id)["avail"] >= quantity \
            and get_vault_stats("m", item_id)["total"] > 0:
        claimed_rows = await db_claim_stock_keys(
            "m", item_id, ref, buyer_id, quantity)
        if claimed_rows:
            key_val = "\n".join(
                f"{i + 1}. {r['secret_value']}" if quantity > 1
                else str(r["secret_value"])
                for i, r in enumerate(claimed_rows))
            buyer_msg = (
                f"<b>✅ Crypto payment verified — order ready!</b>\n"
                f"Ref: <code>{escape(ref)}</code>\n"
                f"Plan: <b>{escape(name)}</b> · Qty: <b>{quantity}</b>\n\n"
                f"<b>Your Key / Code (tap to copy):</b>\n"
                f"<pre>{escape(key_val)}</pre>\n\n"
                "Thanks for ordering with Tirupati Bulk Digital!")
            try:
                await send_buyer_delivery(bot, buyer_id, buyer_msg, ref=ref)
            except Exception as send_err:
                log.warning(
                    "Vault delivery failed ref=%s buyer=%s: %s: %s",
                    ref, buyer_id, type(send_err).__name__, send_err)
                for _r in claimed_rows:
                    await db_release_stock_key(int(_r["id"]))
                await db_update_order_status(ref, "approved", chat_active=True,
                                             chat_stage="need_contact")
                await send_order_chat_card(ctx, buyer_id, ref, name,
                                           "Vault send failed, key returned.",
                                           heading="Manual check needed")
                return
            await db_update_order_status(ref, "delivered", delivered=True)
            fire_and_forget(post_order_to_channel(
                bot, source, item_id, name,
                int(od.get("amount_inr") or 0), "auto",
                str(od.get("buyer_name") or "")))
            await bot.send_message(
                chat_id=ADMIN_ID,
                text=(f"<b>✅ Crypto auto-delivered</b> Ref <code>{escape(ref)}</code>\n"
                      f"Plan: {escape(name)} · Buyer <code>{buyer_id}</code>"),
                parse_mode=ParseMode.HTML)
            return
    await db_update_order_status(ref, "approved", chat_active=True,
                                 chat_stage="need_contact")
    await send_buyer_delivery(
        bot, buyer_id,
        f"<b>✅ Crypto payment verified!</b>\nRef: <code>{escape(ref)}</code>\n"
        f"Plan: <b>{escape(name)}</b>\n\nDelivery is starting right "
        "here in this chat. Stay tuned!",
        ref=ref)
    await send_order_chat_card(ctx, buyer_id, ref, name,
                               str(od.get("buyer_details") or "Not provided"),
                               heading="Crypto Paid — Deliver Now")


async def check_binance_payments(bot=None, txs: list[dict] | None = None) -> int:
    """Poll Binance and settle pending crypto intents. Returns settled."""
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is None:
        return 0
    async with _crypto_lock:
        intents = _crypto_intents()
        pending = [i for i in intents if i.get("state") == "pending"
                   and str(i.get("network") or "binance") != "bep20"
                   and float(i.get("expires_at") or 0) > time.time()]
        if not pending:
            return 0
        if txs is None:
            if not ((BINANCE_API_KEY and BINANCE_API_SECRET)
                    or (PAYMENT_API_KEY and PAYMENT_API_SECRET)):
                return 0
            since_ms = int(min(float(i["created_at"]) for i in pending) * 1000) - 300_000
            txs = await fetch_binance_txs(since_ms)
        used = {str(i.get("tx_id")) for i in intents if i.get("tx_id")}
        settled = 0
        changed = False
        plain_counts: dict[str, int] = {}
        for _i in pending:
            _p = format_plain_usdt(intent_plain_amount(_i))
            plain_counts[_p] = plain_counts.get(_p, 0) + 1
        # Two passes: settle every exact match first so a payment that
        # belongs to one intent never raises a mismatch alert on another.
        for _phase in ("exact", "review"):
            for intent in pending:
                if intent.get("state") != "pending":
                    continue
                _p = format_plain_usdt(intent_plain_amount(intent))
                verdict, tx = match_binance_tx(
                    intent, txs, used, plain_unique=plain_counts.get(_p, 0) == 1)
                if verdict != _phase:
                    continue
                if verdict == "exact" and tx:
                    intent["state"] = "matched"
                    intent["tx_id"] = tx["tx_id"]
                    used.add(tx["tx_id"])
                    changed = True
                    settled += 1
                    await _save_crypto_intents(intents)
                    buyer_id = int(intent["buyer_id"])
                    if intent.get("kind") == "topup":
                        new_bal = await db_adjust_credit(
                            buyer_id, int(intent["payable_inr"]),
                            entry_type="crypto_topup",
                            note=f"Crypto top-up {format_plain_usdt(intent_plain_amount(intent))} USDT ({intent.get('network', 'binance')})",
                            idempotency_key=f"topup:{tx['tx_id']}")
                        try:
                            await notify_bot.send_message(
                                chat_id=buyer_id,
                                text=(f"<b>✅ Wallet topped up!</b>\n"
                                      f"Added: <b>₹{int(intent['payable_inr'])}</b>\n"
                                      f"Tirupati Wallet balance: <b>₹{new_bal}</b>"),
                                parse_mode=ParseMode.HTML)
                        except Exception:
                            pass
                    else:
                        ref = str(intent.get("ref") or "")
                        if await confirm_payment(ref, via=f"{intent.get('network', 'binance')}_auto"):
                            await _deliver_paid_order(notify_bot, ref)
                elif verdict == "review" and tx and intent.get("review_tx") != tx["tx_id"]:
                    intent["review_tx"] = tx["tx_id"]
                    changed = True
                    try:
                        await notify_bot.send_message(
                            chat_id=ADMIN_ID,
                            text=("<b>⚠️ Crypto amount mismatch — review needed</b>\n"
                                  f"Kind: {escape(str(intent.get('kind')))} · "
                                  f"Ref: <code>{escape(str(intent.get('ref') or '-'))}</code>\n"
                                  f"Buyer: <code>{int(intent['buyer_id'])}</code>\n"
                                  f"Expected: <b>{format_plain_usdt(intent_plain_amount(intent))} USDT</b>\n"
                                  f"Received: <b>{tx['amount']} USDT</b>\n"
                                  "Nothing auto-delivered. Check the payment, then approve "
                                  "manually or ask buyer to pay the difference."),
                            parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
        if changed:
            await _save_crypto_intents(intents)
        return settled



async def cancel_crypto_intents_for_ref(ref: str) -> int:
    """Cancel pending intents for an order (amount/method changed)."""
    if not ref:
        return 0
    async with _crypto_lock:
        intents = _crypto_intents()
        n = 0
        for i in intents:
            if i.get("state") == "pending" and str(i.get("ref") or "") == ref:
                i["state"] = "cancelled"
                n += 1
        if n:
            await _save_crypto_intents(intents)
        return n


def crypto_qr_payload(intent: dict) -> str:
    amt = format_plain_usdt(intent_plain_amount(intent))
    if str(intent.get("network") or "binance") == "bep20":
        wei = int(Decimal(amt) * (Decimal(10) ** 18))
        return (f"ethereum:{BEP20_USDT_CONTRACT}@56/transfer"
                f"?address={BEP20_USDT_ADDRESS}&uint256={wei}")
    if intent.get("share_link"):
        return str(intent["share_link"])
    # Fallback (no Payment Assistant keys): Pay ID + plain amount + memo.
    memo = str(intent.get("memo") or "")
    return (f"Binance Pay ID: {BINANCE_PAY_ID}\nAmount: {amt} USDT"
            + (f"\nMemo: {memo}" if memo else ""))


def _png_encode_rgb(rows: list[bytearray], width: int, height: int) -> bytes:
    """Minimal pure-python PNG encoder (no Pillow dependency)."""
    import binascii
    import struct
    import zlib
    raw = b"".join(b"\x00" + bytes(r) for r in rows)
    def chunk(tag: bytes, data: bytes) -> bytes:
        return (struct.pack(">I", len(data)) + tag + data
                + struct.pack(">I", binascii.crc32(tag + data) & 0xFFFFFFFF))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr)
            + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b""))


def make_qr_png(payload: str, binance_logo: bool = False) -> bytes | None:
    """Big QR rendered pure-python from segno matrix; optional Binance
    logo centre drawn pixel-wise. No Pillow needed. Error level H
    keeps logo QR decodable."""
    try:
        import segno
    except ImportError:
        log.warning("segno not installed — QR skipped (add segno to requirements)")
        return None
    try:
        matrix = [bytes(r) for r in segno.make(payload, error="h").matrix]
        n = len(matrix)
        scale, border = 12, 2
        size = (n + border * 2) * scale
        black, white = (0, 0, 0), (255, 255, 255)
        rows: list[bytearray] = []
        for y in range(size):
            my = y // scale - border
            row = bytearray()
            for x in range(size):
                mx = x // scale - border
                dark = 0 <= my < n and 0 <= mx < n and matrix[my][mx]
                row += bytes(black if dark else white)
            rows.append(row)
        if binance_logo:
            patch = int(size * 0.22)
            x0 = y0 = (size - patch) // 2
            cx = cy = size // 2
            radius = patch // 6
            disc_r = patch // 2 - 4
            yellow = (240, 185, 11)
            def _in_diamond(px, py, dcx, dcy, dsize):
                return abs(px - dcx) + abs(py - dcy) <= dsize
            off, small = int(patch * 0.30), max(3, patch // 11)
            for y in range(y0, y0 + patch):
                for x in range(x0, x0 + patch):
                    # white rounded patch
                    qx = min(max(x, x0 + radius), x0 + patch - radius)
                    qy = min(max(y, y0 + radius), y0 + patch - radius)
                    if (x - qx) ** 2 + (y - qy) ** 2 > radius ** 2:
                        continue
                    color = white
                    if (x - cx) ** 2 + (y - cy) ** 2 <= disc_r ** 2:
                        color = black
                    if _in_diamond(x, y, cx, cy, patch // 5) or any(
                            _in_diamond(x, y, cx + dx, cy + dy, small)
                            for dx, dy in ((0, -off), (0, off), (-off, 0), (off, 0))):
                        color = yellow
                    rows[y][x * 3:x * 3 + 3] = bytes(color)
        return _png_encode_rgb(rows, size, size)
    except Exception as err:
        log.warning("QR generation failed: %s", err)
        return None


_TRANSFER_TOPIC = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


def _addr_topic(address: str) -> str:
    return "0x" + "0" * 24 + address.lower().replace("0x", "")


def normalize_bep20_logs(logs: list[dict], block_times: dict | None = None) -> list[dict]:
    txs = []
    for lg in logs or []:
        try:
            topics = lg.get("topics") or []
            if len(topics) < 3 or str(topics[0]).lower() != _TRANSFER_TOPIC:
                continue
            if str(topics[2]).lower() != _addr_topic(BEP20_USDT_ADDRESS):
                continue
            amt = Decimal(int(str(lg.get("data") or "0x0"), 16)) / (Decimal(10) ** 18)
            block_no = int(str(lg.get("blockNumber") or "0x0"), 16)
            ts = int((block_times or {}).get(block_no) or 0)
            txs.append({
                "tx_id": str(lg.get("transactionHash") or ""),
                "amount": amt,
                "time_ms": ts * 1000,
                "block": block_no,
                "source": "bep20",
            })
        except Exception:
            continue
    return [t for t in txs if t["tx_id"]]


async def _bsc_rpc(method: str, params: list):
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(BSC_RPC_URL, json={
            "jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(str(data["error"])[:200])
        return data.get("result") if isinstance(data, dict) else None


async def fetch_bep20_txs() -> list[dict]:
    if not BEP20_USDT_ADDRESS:
        return []
    latest = int(await _bsc_rpc("eth_blockNumber", []), 16)
    # Require ~3 confirmations; scan last ~6000 blocks (~5h at 3s/block).
    to_block = max(0, latest - 3)
    from_block = max(0, to_block - 6000)
    logs = await _bsc_rpc("eth_getLogs", [{
        "fromBlock": hex(from_block), "toBlock": hex(to_block),
        "address": BEP20_USDT_CONTRACT,
        "topics": [_TRANSFER_TOPIC, None, _addr_topic(BEP20_USDT_ADDRESS)],
    }]) or []
    block_times: dict[int, int] = {}
    for lg in logs:
        try:
            bn = int(str(lg.get("blockNumber") or "0x0"), 16)
        except Exception:
            continue
        if bn and bn not in block_times:
            try:
                blk = await _bsc_rpc("eth_getBlockByNumber", [hex(bn), False])
                block_times[bn] = int(str((blk or {}).get("timestamp") or "0x0"), 16)
            except Exception:
                block_times[bn] = 0
    return normalize_bep20_logs(logs, block_times)


async def check_bep20_payments(bot=None, txs: list[dict] | None = None) -> int:
    """Watch BEP20 USDT transfers; plain amount, sole-pending auto-delivers."""
    if not BEP20_USDT_ADDRESS:
        return 0
    notify_bot = bot or (_bot_app_ref.bot if _bot_app_ref is not None else None)
    if notify_bot is None:
        return 0
    async with _crypto_lock:
        intents = _crypto_intents()
        pending = [i for i in intents if i.get("state") == "pending"
                   and str(i.get("network") or "") == "bep20"
                   and float(i.get("expires_at") or 0) > time.time()]
        if not pending:
            return 0
        if txs is None:
            try:
                txs = await fetch_bep20_txs()
            except Exception as err:
                log.warning("BEP20 fetch failed: %s", err)
                return 0
        used = {str(i.get("tx_id")) for i in intents if i.get("tx_id")}
        settled = 0
        changed = False
        plain_counts: dict[str, int] = {}
        for _i in pending:
            _p = format_plain_usdt(intent_plain_amount(_i))
            plain_counts[_p] = plain_counts.get(_p, 0) + 1
        for _phase in ("exact", "review"):
            for intent in pending:
                if intent.get("state") != "pending":
                    continue
                _p = format_plain_usdt(intent_plain_amount(intent))
                verdict, tx = match_binance_tx(
                    intent, txs, used, plain_unique=plain_counts.get(_p, 0) == 1)
                if verdict != _phase:
                    continue
                if verdict == "exact" and tx:
                    intent["state"] = "matched"
                    intent["tx_id"] = tx["tx_id"]
                    used.add(tx["tx_id"])
                    changed = True
                    settled += 1
                    await _save_crypto_intents(intents)
                    buyer_id = int(intent["buyer_id"])
                    if intent.get("kind") == "topup":
                        new_bal = await db_adjust_credit(
                            buyer_id, int(intent["payable_inr"]),
                            entry_type="crypto_topup",
                            note=f"BEP20 top-up {format_plain_usdt(intent_plain_amount(intent))} USDT",
                            idempotency_key=f"topup:{tx['tx_id']}")
                        try:
                            await notify_bot.send_message(
                                chat_id=buyer_id,
                                text=(f"<b>✅ Wallet topped up!</b>\n"
                                      f"Added: <b>₹{int(intent['payable_inr'])}</b>\n"
                                      f"Tirupati Wallet balance: <b>₹{new_bal}</b>"),
                                parse_mode=ParseMode.HTML)
                        except Exception:
                            pass
                    else:
                        ref = str(intent.get("ref") or "")
                        if await confirm_payment(ref, via="bep20_auto"):
                            await _deliver_paid_order(notify_bot, ref)
                elif verdict == "review" and tx and intent.get("review_tx") != tx["tx_id"]:
                    intent["review_tx"] = tx["tx_id"]
                    changed = True
                    try:
                        await notify_bot.send_message(
                            chat_id=ADMIN_ID,
                            text=("<b>⚠️ BEP20 amount mismatch — review needed</b>\n"
                                  f"Ref: <code>{escape(str(intent.get('ref') or '-'))}</code>\n"
                                  f"Buyer: <code>{int(intent['buyer_id'])}</code>\n"
                                  f"Expected: <b>{format_plain_usdt(intent_plain_amount(intent))} USDT</b>\n"
                                  f"Received: <b>{tx['amount']} USDT</b>\n"
                                  "Nothing auto-delivered."),
                            parse_mode=ParseMode.HTML)
                    except Exception:
                        pass
        if changed:
            await _save_crypto_intents(intents)
        return settled


def wallet_topup_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [make_btn("➕ Top up ₹500 (crypto)", callback_data="topup:500", style="success"),
         make_btn("➕ ₹1,000", callback_data="topup:1000", style="success")],
        [make_btn("➕ ₹2,000", callback_data="topup:2000", style="success"),
         make_btn("➕ ₹5,000", callback_data="topup:5000", style="success")],
        [make_btn("🛒 Browse Shop", callback_data="shop", style="primary")],
        [make_btn("Home", callback_data="home")],
    ])


async def handle_topup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    record_user_from_tg(query.from_user)
    parts = (query.data or "").split(":")
    if len(parts) == 2:
        amount = int(parts[1])
        rows = [[make_btn("🟡 Binance Pay", callback_data=f"topup:binance:{amount}",
                          style="primary", wide=True)]]
        if BEP20_USDT_ADDRESS:
            rows.append([make_btn("🔶 USDT · BEP20",
                                  callback_data=f"topup:bep20:{amount}",
                                  style="primary", wide=True)])
        rows.append([make_btn("💳 Wallet", callback_data="wallet")])
        await asyncio.gather(
            query.answer(),
            edit_or_reply(
                query,
                f"<b>💳 Wallet Top-up ₹{amount}</b>\n\nChoose payment network:",
                InlineKeyboardMarkup(rows)))
        return
    network = parts[1] if parts[1] in ("binance", "bep20") else "binance"
    amount = int(parts[2])
    if network == "bep20" and not BEP20_USDT_ADDRESS:
        await query.answer("BEP20 is not set up yet.", show_alert=True)
        return
    intent = await create_crypto_intent(
        "topup", query.from_user.id, amount, network=network)
    if network == "binance":
        text = build_binance_pay_caption(intent, topup_inr=amount)
        rows = []
        if intent.get("share_link"):
            rows.append([make_btn(
                "📱 Open in Binance app & pay", url=intent["share_link"],
                style="success", wide=True)])
        copy_row = []
        if BINANCE_PAY_ID:
            copy_row.append(make_btn(
                "📋 Copy ID", copy_text=BINANCE_PAY_ID,
                style="primary"))
        if intent.get("memo"):
            copy_row.append(make_btn(
                "📋 Copy Memo", copy_text=str(intent["memo"]),
                style="primary"))
        if copy_row:
            rows.append(copy_row)
        rows.append([
            make_btn("Submit ID", callback_data="topupid",
                     style="success"),
            make_btn("🔄 Change Payment",
                     callback_data=f"topup:{amount}", style="primary"),
        ])
        rows.append([make_btn("🔄 Check Payment",
                              callback_data="cryptock:topup",
                              style="success")])
        rows.append([
            make_btn("◀ Back", callback_data="wallet"),
            make_btn("❌ Cancel", callback_data="wallet", style="danger"),
        ])
        markup = InlineKeyboardMarkup(rows)
        await query.answer()
        if query.message:
            await send_binance_screen(
                context.bot, query.message.chat_id, intent, markup, text,
                build_binance_rich_html(intent, topup_inr=amount))
            return
        await edit_or_reply(query, text, markup)
        return
    rate = intent["rate"]
    now_ist = datetime.now(IST).strftime("%d %b %I:%M %p")
    title = "BEP20 · BNB Smart Chain"
    dest = (
        f"BEP20 USDT address (tap to copy):\n<code>{escape(BEP20_USDT_ADDRESS)}</code>\n"
        "⚠️ <b>Network: BNB Smart Chain (BEP20) ONLY.</b> Wrong network = funds lost.\n\n")
    text = (
        f"<b>💳 Wallet Top-up ({title})</b>\n\n"
        f"Wallet credit: <b>₹{amount}</b>\n"
        f"Pay: <code>{format_plain_usdt(intent_plain_amount(intent))}</code> <b>USDT</b>\n"
        f"<i>Rate ₹{rate}/USDT · {now_ist} IST · simple 2-decimal amount.</i>\n\n"
        + dest
        + "Scan QR or copy address above. "
        + "Wallet is credited automatically "
          "within about a minute after confirmation. Valid 24 hours."
    )
    rows = []
    rows.append([make_btn("🔄 Check Payment", callback_data="cryptock:topup",
                          style="primary")])
    rows.append([make_btn("💳 Wallet", callback_data="wallet")])
    markup = InlineKeyboardMarkup(rows)
    qr_png = make_qr_png(crypto_qr_payload(intent))
    await query.answer()
    if qr_png and query.message:
        try:
            await context.bot.send_photo(
                chat_id=query.message.chat_id, photo=io.BytesIO(qr_png),
                caption=text[:1000], parse_mode=ParseMode.HTML,
                reply_markup=markup)
            return
        except Exception as err:
            log.warning("Topup QR send failed: %s", err)
    await edit_or_reply(query, text, markup)


async def handle_topup_submit_id(update: Update,
                                 context: ContextTypes.DEFAULT_TYPE) -> None:
    """Top-up 'Submit / Change ID': ask for Binance Order ID, alert admin."""
    query = update.callback_query
    context.user_data["awaiting_topup_order_id"] = True
    await query.answer()
    if query.message:
        await query.message.reply_text(
            "Reply right here with your <b>Binance Order ID</b> for this "
            "wallet top-up. We will verify and credit your Tirupati Wallet.",
            parse_mode=ParseMode.HTML)


async def handle_cryptock(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    # Answer callback ONCE immediately (Telegram rejects a second answer,
    # which made this button look dead after a long fetch). Result goes
    # as a normal message so buyer always sees an outcome.
    try:
        await query.answer("Checking payment…")
    except Exception:
        pass
    settled = 0
    failed = False
    try:
        settled = await check_binance_payments(context.bot)
    except Exception as err:
        failed = True
        log.warning("Check Payment Binance failed: %s", type(err).__name__)
    try:
        settled += await check_bep20_payments(context.bot)
    except Exception as err:
        failed = True
        log.warning("Check Payment BEP20 failed: %s", type(err).__name__)
    if settled:
        text = "✅ <b>Payment found and settled.</b> Delivery is on its way above."
    elif failed:
        text = ("⚠️ <b>Could not verify with Binance just now.</b>\n"
                "Your payment is safe if money reached us. Wait 1 minute and "
                "tap <b>Check Payment</b> again, or tap <b>Submit ID</b> / "
                "contact support with your Binance Order ID.")
    else:
        text = ("⏳ <b>Not seen yet.</b> Confirmation can take a minute — "
                "the bot keeps checking automatically. Tap <b>Check Payment</b> "
                "again shortly, or <b>Submit ID</b> if you already paid.")
    try:
        if query.message:
            await query.message.reply_text(text, parse_mode=ParseMode.HTML)
    except Exception as err:
        log.warning("Check Payment reply failed: %s", type(err).__name__)


async def cmd_setrate(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or update.effective_user.id != ADMIN_ID:
        return
    args = (update.message.text or "").split()
    if len(args) < 2:
        await update.message.reply_text(
            f"Current USDT rate: ₹{usdt_inr_rate()}/USDT\n"
            "Set with /setrate 100")
        return
    try:
        rate = Decimal(args[1])
        assert rate > 0
    except Exception:
        await update.message.reply_text("Usage: /setrate 100")
        return
    await db_set_setting("usdt_inr_rate", str(rate))
    await update.message.reply_text(f"✅ USDT rate set: ₹{rate}/USDT")


# === ADMIN WEB APP AUTH & API ===
def _session_secret() -> bytes:
    return hashlib.sha256(f"{ADMIN_PASS}:{WEBHOOK_SECRET}".encode("utf-8")).digest()


def _make_session_token() -> str:
    exp = int(time.time()) + SESSION_TTL_SECONDS
    sig = hmac.new(_session_secret(), str(exp).encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def _verify_session_token(token: str) -> bool:
    if not ADMIN_PASS or not token or "." not in token:
        return False
    exp_s, sig = token.split(".", 1)
    if not exp_s.isdigit() or int(exp_s) <= int(time.time()):
        return False
    expected = hmac.new(_session_secret(), exp_s.encode("utf-8"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _client_ip(request) -> str:
    fwd = request.headers.get("X-Forwarded-For", "")
    return fwd.split(",")[0].strip() if fwd else (request.remote_ip or "unknown")


def _rate_limited(ip: str) -> bool:
    now = time.time()
    recent = [t for t in _login_attempts.get(ip, []) if now - t < 600]
    _login_attempts[ip] = recent
    return len(recent) >= 8


def _record_failed_login(ip: str) -> None:
    now = time.time()
    recent = [t for t in _login_attempts.get(ip, []) if now - t < 600]
    recent.append(now)
    _login_attempts[ip] = recent


def _json_resp(handler: tornado.web.RequestHandler, status: int, data: dict) -> None:
    handler.set_status(status)
    handler.set_header("Content-Type", "application/json; charset=utf-8")
    handler.set_header("Cache-Control", "no-store")
    handler.write(json.dumps(data, ensure_ascii=False))


def _serialize_admin_state() -> dict:
    by_id = {int(p.get("id") or 0): p for p in _catalog_cache}
    items = []
    for it in sorted(
        _items_store.values(),
        key=lambda x: (x["cat"], x.get("group_key") or "zzz", int(x.get("sort_order", 50)), x["name"].lower()),
    ):
        row = _item_defaults(dict(it))
        if it["source"] == "q":
            prod = by_id.get(int(it["item_id"]))
            if prod:
                row["q_cost_usd"] = str(prod.get("unit_price") or "?")
                row["q_stock_text"] = stock_count_text(prod)
                row["q_available"] = is_qamify_available(prod, it)
                if not row["image_url"]:
                    row["q_image_url"] = _extract_qamify_image_url(prod)
            else:
                row["q_cost_usd"] = "?"
                row["q_stock_text"] = "Not in API" if _catalog_cache else "Loading..."
                row["q_available"] = bool(it.get("in_stock", True))
        else:
            vst = get_vault_stats("m", it["item_id"])
            row["q_cost_usd"] = ""
            row["vault_avail"] = vst["avail"]
            row["vault_sold"] = vst["sold"]
            row["vault_total"] = vst["total"]
            if vst["total"] > 0:
                row["q_available"] = vst["avail"] > 0
                row["q_stock_text"] = f"{vst['avail']} left" if vst["avail"] > 0 else "Out (0 keys)"
            else:
                row["q_stock_text"] = "Available" if it.get("in_stock", True) else "Out"
                row["q_available"] = bool(it.get("in_stock", True))
        items.append(row)

    groups = sorted(
        _groups_store.values(),
        key=lambda g: (g["cat"], int(g.get("sort_order", 50)), g["group_key"]),
    )
    recent_orders = []
    for _o in sorted(
        _orders_store.values(),
        key=lambda o: float(o.get("created_at") or 0),
        reverse=True,
    )[:1000]:
        _row = _order_defaults(dict(_o))
        _row["is_owner"] = is_owner_order(_o)
        recent_orders.append(_row)
    return {
        "ok": True,
        "storage_mode": _storage_mode,
        "demo_mode": DEMO_MODE,
        "usd_inr_rate": str(USD_INR_RATE),
        "upi_id": UPI_ID,
        "binance_pay_id": BINANCE_PAY_ID,
        "categories": [{"key": k, "label": CATEGORIES[k]["label"]} for k in CAT_ORDER],
        "groups": groups,
        "items": items,
        "orders_count": len([
            o for o in _orders_store.values()
            if get_bool_setting("panel_show_owner_orders", False)
            or not is_owner_order(o)]),
        "recent_orders": recent_orders,
        "catalog_synced_at": int(_catalog_fetched_at),
        "channel_connected": bool(get_channel_target() is not None),
        "campaigns": [serialize_campaign(c) for c in sorted(
            _campaigns_store.values(),
            key=lambda c: float(c.get("created_at") or 0), reverse=True)],
        "wallet_users": wallet_users_list(),
        "wallet_total_liability": wallet_liability(),
        "reviews": reviews_list(),
        "upcoming_expiries": upcoming_expiries(),
        "update3_settings": {
            "price_posts": get_bool_setting("ch_price_posts", True),
            "review_posts": get_bool_setting("ch_review_posts", True),
            "show_owner_orders": get_bool_setting("panel_show_owner_orders", False),
            "abandoned_hours": abandoned_reminder_hours(),
        },
    }


def _safe_validity_days(raw) -> int:
    try:
        return max(0, min(3650, int(raw or 0)))
    except (TypeError, ValueError):
        return 0


def _slugify(text: str, max_len: int = 20, allow_dash: bool = True) -> str:
    pat = r"[^a-z0-9_-]+" if allow_dash else r"[^a-z0-9_]+"
    s = re.sub(pat, "_", text.lower().strip()).strip("_-")
    return s[:max_len]


ADMIN_MANIFEST = json.dumps(
    {
        "name": "Tirupati Bulk Digital Admin",
        "short_name": "Tirupati Admin",
        "start_url": "/admin",
        "scope": "/admin",
        "display": "standalone",
        "background_color": "#0f172a",
        "theme_color": "#16a34a",
        "icons": [
            {
                "src": "/admin/icon.svg",
                "sizes": "any",
                "type": "image/svg+xml",
                "purpose": "any maskable",
            }
        ],
    }
)

ADMIN_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
    '<rect width="128" height="128" rx="28" fill="#16a34a"/>'
    '<text x="64" y="80" font-family="system-ui,sans-serif" font-size="56" '
    'font-weight="800" fill="#ffffff" text-anchor="middle">SB</text>'
    "</svg>"
)

ADMIN_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no">
<meta name="theme-color" content="#16a34a">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Tirupati Admin">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" href="/admin/icon.svg" type="image/svg+xml">
<title>Tirupati Bulk Digital Admin</title>
<style>
  :root{--bg:#f1f5f9;--card:#ffffff;--ink:#0f172a;--muted:#64748b;--line:#e2e8f0;--green:#16a34a;--green-bg:#dcfce7;--blue:#2563eb;--blue-bg:#dbeafe;--red:#dc2626;--red-bg:#fee2e2;--amber:#b45309;--amber-bg:#fef3c7;--r:14px}
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  body{margin:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;font-size:15px;line-height:1.4;padding-bottom:84px}
  header{position:sticky;top:0;z-index:20;background:#0f172a;color:#fff;padding:12px 14px;display:flex;align-items:center;justify-content:space-between;gap:8px;box-shadow:0 2px 8px rgba(0,0,0,.15)}
  .brand{display:flex;align-items:center;gap:9px;min-width:0}
  .logo{width:32px;height:32px;border-radius:9px;background:var(--green);display:grid;place-items:center;font-weight:800;font-size:14px;flex:none}
  .title{font-weight:700;font-size:15px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  .sub{font-size:11px;color:#94a3b8}
  .hdr-btns{display:flex;gap:6px;flex:none}
  button{font:inherit;border:0;border-radius:10px;padding:8px 12px;font-weight:600;cursor:pointer;transition:opacity .12s}
  button:active{opacity:.78}
  .btn-sm{padding:6px 10px;font-size:12px;border-radius:8px}
  .btn-dark{background:#1e293b;color:#fff}
  .btn-green{background:var(--green);color:#fff}
  .btn-blue{background:var(--blue);color:#fff}
  .btn-red{background:var(--red);color:#fff}
  .btn-soft{background:#e2e8f0;color:var(--ink)}
  .btn-outline{background:#fff;border:1px solid var(--line);color:var(--ink)}
  .wrap{max-width:760px;margin:0 auto;padding:12px}
  .banner{padding:10px 12px;border-radius:12px;font-size:13px;margin-bottom:10px;line-height:1.4}
  .b-warn{background:var(--amber-bg);color:var(--amber);border:1px solid #fde68a}
  .b-ok{background:var(--green-bg);color:#166534;border:1px solid #bbf7d0}
  .b-err{background:var(--red-bg);color:#991b1b;border:1px solid #fecaca}
  .stats{display:grid;grid-template-columns:repeat(4,1fr);gap:8px;margin-bottom:12px}
  .stat{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:10px 8px;text-align:center}
  .stat b{display:block;font-size:19px}
  .stat span{font-size:11px;color:var(--muted)}
  .actions{display:flex;gap:8px;margin-bottom:10px;flex-wrap:wrap}
  .actions button{flex:1;min-width:95px}
  .search{width:100%;padding:11px 13px;border:1px solid var(--line);border-radius:12px;background:#fff;font:inherit;margin-bottom:8px;outline:none}
  .search:focus{border-color:var(--blue)}
  .chips{display:flex;gap:6px;overflow-x:auto;padding-bottom:6px;margin-bottom:8px;scrollbar-width:none}
  .chips::-webkit-scrollbar{display:none}
  .chip{flex:none;background:#fff;border:1px solid var(--line);color:var(--muted);padding:6px 12px;border-radius:999px;font-size:13px;font-weight:600}
  .chip.on{background:#0f172a;color:#fff;border-color:#0f172a}
  .card{background:var(--card);border:1px solid var(--line);border-left:5px solid var(--green);border-radius:var(--r);padding:12px;margin-bottom:10px;box-shadow:0 1px 2px rgba(0,0,0,.04)}
  .card.out{border-left-color:var(--red)}
  .card.hid{border-left-color:#94a3b8;opacity:.75}
  .c-top{display:flex;justify-content:space-between;align-items:flex-start;gap:8px}
  .c-name{font-weight:700;font-size:15px}
  .c-full{font-size:12px;color:var(--muted);margin-top:2px}
  .price{font-weight:800;font-size:16px;white-space:nowrap;text-align:right}
  .price small{display:block;font-size:11px;font-weight:600;color:var(--blue)}
  .badges{display:flex;gap:5px;flex-wrap:wrap;margin:8px 0 6px}
  .badge{font-size:11px;font-weight:700;padding:3px 7px;border-radius:6px;background:#f1f5f9;color:#334155}
  .bg{background:var(--green-bg);color:#166534}
  .br{background:var(--red-bg);color:#991b1b}
  .bb{background:var(--blue-bg);color:#1d4ed8}
  .ba{background:var(--amber-bg);color:var(--amber)}
  .desc{font-size:13px;color:#334155;background:#f8fafc;border-left:3px solid #cbd5e1;padding:6px 9px;border-radius:6px;margin:6px 0 9px}
  .c-btns{display:flex;gap:6px;flex-wrap:wrap}
  .c-btns button{flex:1;padding:7px 8px;font-size:13px;min-width:74px}
  .login-box{max-width:380px;margin:48px auto;background:#fff;border:1px solid var(--line);border-radius:16px;padding:22px;box-shadow:0 8px 24px rgba(15,23,42,.08)}
  .login-box h2{margin:0 0 6px;font-size:20px}
  .login-box p{margin:0 0 14px;color:var(--muted);font-size:13px}
  .modal-bg{position:fixed;inset:0;background:rgba(15,23,42,.55);z-index:50;display:none;align-items:flex-end;justify-content:center}
  .modal-bg.open{display:flex}
  .modal{background:#fff;width:100%;max-width:640px;max-height:92vh;border-radius:20px 20px 0 0;overflow-y:auto;padding:16px 16px 26px}
  @media(min-width:680px){.modal-bg{align-items:center}.modal{border-radius:18px;max-height:88vh}}
  .m-hdr{display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;position:sticky;top:-16px;background:#fff;padding:4px 0 8px;border-bottom:1px solid var(--line)}
  .m-hdr h3{margin:0;font-size:17px}
  label{display:block;font-size:12px;font-weight:700;color:#334155;margin:10px 0 4px}
  input,select,textarea{width:100%;padding:10px 11px;border:1px solid #cbd5e1;border-radius:10px;font:inherit;background:#fff;outline:none}
  input:focus,select:focus,textarea:focus{border-color:var(--blue)}
  textarea{min-height:76px;resize:vertical}
  .row2{display:grid;grid-template-columns:1fr 1fr;gap:10px}
  .tog{display:flex;align-items:center;gap:8px;margin-top:10px;font-weight:600;font-size:14px}
  .tog input{width:20px;height:20px;accent-color:var(--green)}
  .hint{font-size:11px;color:var(--muted);margin-top:3px}
  .q-item{border:1px solid var(--line);border-radius:12px;padding:10px;margin-bottom:8px;display:flex;justify-content:space-between;align-items:center;gap:8px}
  .toast{position:fixed;bottom:18px;left:50%;transform:translateX(-50%);background:#0f172a;color:#fff;padding:10px 16px;border-radius:999px;font-size:13px;font-weight:600;z-index:80;display:none;box-shadow:0 4px 16px rgba(0,0,0,.25);max-width:92vw;text-align:center}
  .hide{display:none!important}
</style>
</head>
<body>

<header>
  <div class="brand">
    <div class="logo">SB</div>
    <div style="min-width:0">
      <div class="title">Tirupati Bulk Digital Admin</div>
      <div class="sub" id="hdrSub">Loading...</div>
    </div>
  </div>
  <div class="hdr-btns hide" id="hdrBtns">
    <button class="btn-dark btn-sm" id="btnRefresh">Refresh</button>
    <button class="btn-dark btn-sm" id="btnLogout">Out</button>
  </div>
</header>

<div id="lockedView" class="wrap hide">
  <div class="login-box">
    <h2>Admin App Locked</h2>
    <p>Add an environment variable named <b>ADMIN_PASS</b> on Render (use a strong password), wait for redeploy, then reopen this page.</p>
  </div>
</div>

<div id="loginView" class="wrap hide">
  <div class="login-box">
    <h2>Sign in to Tirupati Bulk Digital</h2>
    <p>Manage live products, photos, prices, descriptions, orders, and stock right from your phone.</p>
    <div id="loginErr" class="banner b-err hide"></div>
    <label for="pwInput">Admin Password</label>
    <input id="pwInput" type="password" placeholder="Enter ADMIN_PASS" autocomplete="current-password">
    <button class="btn-green" id="btnLogin" style="width:100%;margin-top:12px;padding:12px">Sign In</button>
  </div>
</div>

<div id="appView" class="wrap hide">
  <div id="storageBanner"></div>
  <div class="stats">
    <div class="stat"><b id="stTotal">0</b><span>Total</span></div>
    <div class="stat"><b id="stIn" style="color:var(--green)">0</b><span>In Stock</span></div>
    <div class="stat"><b id="stOut" style="color:var(--red)">0</b><span>Out</span></div>
    <div class="stat"><b id="stOrd" style="color:var(--blue)">0</b><span>Orders</span></div>
  </div>

  <div class="actions">
    <button class="btn-green" id="btnAdd">+ Add Item</button>
    <button class="btn-blue" id="btnQamify">Import Qamify</button>
    <button class="btn-outline" id="btnGroups">Groups</button>
    <button class="btn-outline" id="btnOrders">Orders</button>
    <button class="btn-outline" id="btnCampaigns" style="display:none">📣 Campaigns</button>
    <button class="btn-outline" id="btnUsers">👥 Users / Wallet</button>
    <button class="btn-outline" id="btnUpdate3">⭐ Reviews &amp; Expiries</button>
  </div>

  <input id="searchBox" class="search" type="search" placeholder="Search name, key, Qamify ID, or description...">
  <div class="chips" id="filterChips"></div>
  <div id="itemsList"></div>
</div>

<!-- Add / Edit Item Modal -->
<div class="modal-bg" id="itemModal">
  <div class="modal">
    <div class="m-hdr">
      <h3 id="itemModalTitle">Add Shop Item</h3>
      <button class="btn-soft btn-sm" data-close="itemModal">Close</button>
    </div>
    <div class="row2">
      <div>
        <label for="f_source">Source</label>
        <select id="f_source">
          <option value="m">Own Item (Manual)</option>
          <option value="q">Qamify Product (by ID)</option>
        </select>
      </div>
      <div>
        <label for="f_id" id="lbl_id">Item Key (short slug)</label>
        <input id="f_id" placeholder="e.g. netflix_4k_1m">
      </div>
    </div>
    <div class="hint" id="idHint">Lowercase letters, numbers, _ or - (max 20 chars). Auto-filled if left blank.</div>

    <label for="f_name">Full Product Name (shown before payment)</label>
    <input id="f_name" maxlength="120" placeholder="e.g. Netflix 4K Private 1 Month">

    <label for="f_short">Short Button Label (max 20 chars recommended)</label>
    <input id="f_short" maxlength="40" placeholder="e.g. Netflix 4K 1M">

    <div class="row2">
      <div>
        <label for="f_price">Sell Price (INR ₹)</label>
        <input id="f_price" type="number" min="1" max="100000" placeholder="e.g. 199">
      </div>
      <div>
        <label for="f_cost_inr">Landing Cost (INR ₹)</label>
        <input id="f_cost_inr" type="number" min="0" max="100000" placeholder="Auto-filled for Qamify">
      </div>
    </div>
    <div class="hint" id="marginPreview">Landing cost auto-calculates at $1 = ₹103 for Qamify items.</div>

    <label for="f_usdt">USDT Price (optional)</label>
    <input id="f_usdt" placeholder="e.g. 2.50">

    <div class="row2">
      <div>
        <label for="f_cat">Category</label>
        <select id="f_cat">
          <option value="ott">OTT Subscription</option>
          <option value="ai">AI Tools</option>
          <option value="software">Software</option>
        </select>
      </div>
      <div>
        <label for="f_delivery">Delivery Mode</label>
        <select id="f_delivery">
          <option value="manual">Manual (2-Way Chat)</option>
          <option value="vault">Own Automatic Delivery (Vault Keys)</option>
          <option value="auto">Auto (Qamify API)</option>
        </select>
      </div>
    </div>

    <div class="row2">
      <div>
        <label for="f_group">Multi-Plan Group (blue button)</label>
        <select id="f_group"></select>
      </div>
      <div>
        <label for="f_sort">Sort Order</label>
        <input id="f_sort" type="number" value="50">
      </div>
    </div>

    <div id="newGroupBox" class="hide" style="background:#f8fafc;padding:10px;border-radius:10px;border:1px solid var(--line);margin-top:8px">
      <div class="row2">
        <div>
          <label for="f_new_gkey" style="margin-top:0">New Group Key</label>
          <input id="f_new_gkey" placeholder="e.g. canva" maxlength="15">
        </div>
        <div>
          <label for="f_new_glabel" style="margin-top:0">Group Button Name</label>
          <input id="f_new_glabel" placeholder="e.g. Canva" maxlength="25">
        </div>
      </div>
    </div>

    <label for="f_image">Product Photo URL or Telegram file_id (optional)</label>
    <input id="f_image" maxlength="500" placeholder="https://... or tap /setphoto in Telegram">
    <div class="hint">Shown as a separate product photo card before payment. Easiest: tap /setphoto in Telegram.</div>

    <label for="f_icon">Button Icon (Custom Emoji ID or Emoji, optional)</label>
    <input id="f_icon" maxlength="40" placeholder="e.g. 5368324170671202286 or 🎬 (easiest: /seticon)">

    <div class="row2">
      <div>
        <label for="f_validity">Validity (popup table)</label>
        <input id="f_validity" maxlength="60" placeholder="e.g. 1 Month, 1 Year, Lifetime">
      </div>
      <div>
        <label for="f_account_type">Account Type (popup table)</label>
        <input id="f_account_type" maxlength="60" placeholder="e.g. Ready Account, Own Email">
      </div>
    </div>

    <div class="row2">
      <div>
        <label for="f_validity_days">Validity Days (renewal reminders; 0 = auto from validity/name)</label>
        <input id="f_validity_days" type="number" min="0" max="3650" placeholder="e.g. 30, 180, 365">
      </div>
      <div>
        <label for="f_needs_details">Buyer Detail Needed After Payment</label>
        <select id="f_needs_details">
          <option value="none">None (default)</option>
          <option value="email">Email ID</option>
          <option value="mobile">Mobile Number</option>
          <option value="email_or_mobile">Email or Mobile</option>
        </select>
      </div>
    </div>

    <div class="row2">
      <div>
        <label for="f_devices">Devices / Quality (popup table)</label>
        <input id="f_devices" maxlength="80" placeholder="e.g. 1 Device · 4K, 1 PC">
      </div>
      <div>
        <label for="f_warranty">Warranty (optional)</label>
        <input id="f_warranty" maxlength="100" placeholder="e.g. 6 Hours, Full Validity">
      </div>
    </div>

    <label for="f_desc">Description (full text on View Details / Mini App; Telegram card shows a preview)</label>
    <textarea id="f_desc" rows="5" maxlength="4000" style="min-height:118px;line-height:1.45" placeholder="Line 1: Account type (Own Account / Ready Account)&#10;Line 2: Validity &amp; device/quality limit&#10;Line 3: Delivery process (instant or manual chat)&#10;Line 4: What to expect after payment&#10;Line 5: Warranty or support note"></textarea>
    <div class="hint"><span id="descCount">0</span>/4000 chars · Each line becomes a neat bullet point.</div>

    <label for="f_deliv_instr">Delivery Instructions (optional — sent right under vault key)</label>
    <textarea id="f_deliv_instr" maxlength="600" style="min-height:58px" placeholder="e.g. Settings → System → Activation → Change product key"></textarea>

    <label for="f_prompt">After-Payment Prompt (optional, for Manual items)</label>
    <textarea id="f_prompt" maxlength="300" style="min-height:58px" placeholder="Leave blank for default email/phone prompt"></textarea>

    <div class="row2">
      <label class="tog"><input type="checkbox" id="f_stock" checked> In Stock (green)</label>
      <label class="tog"><input type="checkbox" id="f_enabled" checked> Visible in Shop</label>
    </div>
    <label class="tog"><input type="checkbox" id="f_announce"> Post to Channel on Save</label>

    <div id="itemErr" class="banner b-err hide" style="margin-top:10px"></div>
    <button class="btn-green" id="btnSaveItem" style="width:100%;margin-top:14px;padding:13px">Save Item Live</button>
  </div>
</div>

<!-- Import Qamify Modal -->
<div class="modal-bg" id="qModal">
  <div class="modal">
    <div class="m-hdr">
      <h3>Import from Qamify</h3>
      <button class="btn-soft btn-sm" data-close="qModal">Close</button>
    </div>
    <input id="qSearch" class="search" type="search" placeholder="Filter Qamify products...">
    <div id="qList"><p style="color:var(--muted)">Loading live Qamify catalog...</p></div>
  </div>
</div>

<!-- Stock Vault Modal -->
<div class="modal-bg" id="sModal">
  <div class="modal">
    <div class="m-hdr">
      <h3 id="sModalTitle">Key Stock Vault</h3>
      <button class="btn-soft btn-sm" data-close="sModal">Close</button>
    </div>
    <div class="stats" style="grid-template-columns:1fr 1fr;margin-bottom:10px">
      <div class="stat"><b id="svAvail" style="color:var(--green)">0</b><span>Available Keys</span></div>
      <div class="stat"><b id="svSold" style="color:var(--blue)">0</b><span>Sold Keys</span></div>
    </div>
    <label for="svInput">Bulk Paste Keys / Codes (1 line = 1 key)</label>
    <textarea id="svInput" style="min-height:90px;font-family:monospace;font-size:13px" placeholder="XXXXX-XXXXX-XXXXX-XXXXX-XXXXX&#10;YYYYY-YYYYY-YYYYY-YYYYY-YYYYY"></textarea>
    <button class="btn-green" id="btnSvAdd" style="width:100%;margin-top:8px">+ Add Keys to Vault</button>
    <div id="svMsg" class="hint" style="margin-top:6px"></div>
    <div class="chips" style="margin-top:12px">
      <button class="chip on" id="svTabAvail" type="button">Available</button>
      <button class="chip" id="svTabSold" type="button">Sold History</button>
    </div>
    <div id="svList"></div>
  </div>
</div>

<!-- Groups Modal -->
<div class="modal-bg" id="gModal">
  <div class="modal">
    <div class="m-hdr">
      <h3>Multi-Plan Groups (Blue Buttons)</h3>
      <button class="btn-soft btn-sm" data-close="gModal">Close</button>
    </div>
    <div id="gList"></div>
    <hr style="border:0;border-top:1px solid var(--line);margin:14px 0">
    <b style="font-size:14px">Add / Update Group</b>
    <div class="row2">
      <div><label>Key (slug)</label><input id="g_key" maxlength="15" placeholder="e.g. canva"></div>
      <div><label>Display Label</label><input id="g_label" maxlength="25" placeholder="e.g. Canva"></div>
    </div>
    <div class="row2">
      <div>
        <label>Category</label>
        <select id="g_cat">
          <option value="ott">OTT Subscription</option>
          <option value="ai">AI Tools</option>
          <option value="software">Software</option>
        </select>
      </div>
      <div><label>Sort Order</label><input id="g_sort" type="number" value="10"></div>
    </div>
    <label>Button Icon (Custom Emoji ID or Emoji, optional)</label>
    <input id="g_icon" maxlength="40" placeholder="e.g. 5368324170671202286 or 🎬 (easiest: /seticon)">
    <button class="btn-blue" id="btnSaveGroup" style="width:100%;margin-top:12px">Save Group</button>
  </div>
</div>

<!-- Recent Orders Modal -->
<div class="modal-bg" id="oModal">
  <div class="modal">
    <div class="m-hdr">
      <h3>Orders — Search &amp; View</h3>
      <div style="display:flex;gap:6px">
        <a href="/admin/api/orders.csv" style="text-decoration:none"><button class="btn-green btn-sm" type="button">Download CSV</button></a>
        <button class="btn-soft btn-sm" data-close="oModal">Close</button>
      </div>
    </div>
    <div style="display:grid;gap:8px;margin-bottom:10px">
      <input id="oSearch" placeholder="Search order no. (1001), buyer name / username / ID, plan...">
      <div style="display:flex;gap:6px;flex-wrap:wrap">
        <select id="oStatus" style="flex:1;min-width:130px">
          <option value="">All statuses</option>
          <option value="awaiting_payment">Awaiting payment</option>
          <option value="submitted">Submitted</option>
          <option value="approved">Approved / chat open</option>
          <option value="prebooked">Pre-booked</option>
          <option value="api_error">API error</option>
          <option value="delivered">Delivered</option>
          <option value="refunded">Cancelled &amp; wallet added</option>
          <option value="cancelled">Cancelled</option>
          <option value="rejected">Rejected</option>
        </select>
        <select id="oMethod" style="flex:1;min-width:110px">
          <option value="">All methods</option>
          <option value="UPI">UPI</option>
          <option value="USDT">USDT</option>
          <option value="CREDIT">Tirupati Wallet</option>
          <option value="UPI+CREDIT">UPI + credit</option>
        </select>
        <input id="oDate" type="date" style="flex:1;min-width:130px">
      </div>
      <label class="tog"><input type="checkbox" id="oShowOwner"> Show my own / test orders</label>
      <div class="hint" id="oCount"></div>
    </div>
    <div id="oList"></div>
  </div>
</div>

<!-- Campaigns Modal -->
<div class="modal-bg" id="cModal">
  <div class="modal">
    <div class="m-hdr">
      <h3>📣 Campaigns</h3>
      <button class="btn-soft btn-sm" data-close="cModal">Close</button>
    </div>
    <div class="hint" style="margin-bottom:10px">Cashback campaigns credit Tirupati Wallet on delivery for orders placed inside the dates (IST). Overlapping campaigns: highest % wins. Discount campaigns are not in this update.</div>
    <button class="btn-green" id="btnNewCampaign" style="width:100%;margin-bottom:12px">+ New Campaign</button>
    <div id="cList"></div>
    <div id="cFormBox" class="hide" style="border-top:1px solid var(--line);margin-top:14px;padding-top:6px">
      <b id="cFormTitle" style="font-size:15px">New Campaign</b>
      <input type="hidden" id="c_id">
      <label for="c_name">Campaign Name</label>
      <input id="c_name" maxlength="80" placeholder="e.g. New Year Cashback">
      <div class="row2">
        <div>
          <label for="c_type">Type</label>
          <select id="c_type"><option value="cashback">Cashback % to Tirupati Wallet</option></select>
        </div>
        <div>
          <label for="c_value">Cashback %</label>
          <input id="c_value" type="number" min="0" max="100" step="0.5" value="5">
        </div>
      </div>
      <div class="row2">
        <div><label for="c_start">Starts (IST)</label><input id="c_start" type="datetime-local"></div>
        <div><label for="c_end">Ends (IST)</label><input id="c_end" type="datetime-local"></div>
      </div>
      <div class="row2">
        <div>
          <label for="c_scope">Applies To</label>
          <select id="c_scope">
            <option value="all">All items</option>
            <option value="category">One category</option>
            <option value="items">Selected items</option>
          </select>
        </div>
        <div>
          <label for="c_scope_cat">Category</label>
          <select id="c_scope_cat">
            <option value="ott">OTT Subscription</option>
            <option value="ai">AI Tools</option>
            <option value="software">Software</option>
                </select>
        </div>
      </div>
      <label for="c_scope_items">Selected Items (only for Selected items)</label>
      <input id="c_scope_items" placeholder="e.g. m:hotstar_pm_1y, q:93">
      <div class="hint">Use source:item keys from the item list, separated by commas.</div>
      <label class="tog"><input type="checkbox" id="c_announce" checked> Announce on channel when it starts</label>
      <label for="c_announce_text">Announcement Text (optional — blank = auto text)</label>
      <textarea id="c_announce_text" maxlength="1000" style="min-height:58px" placeholder="Leave blank for automatic cashback announcement"></textarea>
      <label class="tog"><input type="checkbox" id="c_lastday"> Last-day reminder post on channel</label>
      <label class="tog"><input type="checkbox" id="c_paused"> Paused (do not run)</label>
      <div id="cErr" class="banner b-err hide" style="margin-top:10px"></div>
      <button class="btn-green" id="btnSaveCampaign" style="width:100%;margin-top:14px;padding:13px">Save Campaign</button>
    </div>
  </div>
</div>

<!-- Users / Wallet Modal -->
<div class="modal-bg" id="uModal">
  <div class="modal">
    <div class="m-hdr">
      <h3>👥 Users / Tirupati Wallet</h3>
      <button class="btn-soft btn-sm" data-close="uModal">Close</button>
    </div>
    <div id="uTotal" class="banner b-ok"></div>
    <input id="uSearch" class="search" type="search" placeholder="Search name, @username, or user ID...">
    <label class="tog" style="margin:0 0 10px"><input type="checkbox" id="uOnlyBal" checked> Only customers with wallet balance</label>
    <div id="uList"></div>
    <div id="uHistory"></div>
  </div>
</div>

<!-- Reviews & Expiries Modal (Update 3) -->
<div class="modal-bg" id="u3Modal">
  <div class="modal">
    <div class="m-hdr">
      <h3>⭐ Reviews, Expiries &amp; Reminders</h3>
      <button class="btn-soft btn-sm" data-close="u3Modal">Close</button>
    </div>
    <label class="tog"><input type="checkbox" id="u3PricePosts"> Price-change channel posts (manual panel price edits only, ₹50+ change, 1/item/day)</label>
    <label class="tog"><input type="checkbox" id="u3ReviewPosts"> Post 4–5 star reviews to channel (first name only)</label>
    <label class="tog"><input type="checkbox" id="u3ShowOwner"> Show my own / test orders in panel</label>
    <label for="u3AbandonedHours">Abandoned checkout reminder after (hours, once per order)</label>
    <input id="u3AbandonedHours" type="number" min="1" max="72" step="1">
    <button class="btn-green" id="btnSaveU3" style="width:100%;margin:10px 0">Save Settings</button>
    <h4 style="margin:14px 0 6px">⏰ Upcoming Expiries</h4>
    <div id="u3Expiries"></div>
    <h4 style="margin:14px 0 6px">⭐ Customer Reviews</h4>
    <div id="u3Reviews"></div>
  </div>
</div>

<div class="toast" id="toast"></div>

<script>
const STATE = { data: null, filter: "all", q: "", editing: false, iconId: "", qItems: [], stockItem: null, stockTab: "avail", stockData: null };
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function toast(msg, ms=2400){
  const t=$("toast"); t.textContent=msg; t.style.display="block";
  clearTimeout(toast._t); toast._t=setTimeout(()=>t.style.display="none", ms);
}

async function api(path, opts={}){
  const headers = Object.assign({"X-Requested-With":"SBAdmin"}, opts.headers||{});
  if(opts.body && typeof opts.body !== "string"){
    headers["Content-Type"]="application/json";
    opts.body=JSON.stringify(opts.body);
  }
  const res = await fetch(path, Object.assign({credentials:"same-origin"}, opts, {headers}));
  let data = {};
  try { data = await res.json(); } catch {}
  if(res.status === 401 && !path.endsWith("/login")) { showLogin(); throw new Error("Unauthorized"); }
  if(res.status === 503 && data.locked) { showLocked(); throw new Error("Locked"); }
  if(!res.ok) throw new Error(data.error || ("HTTP " + res.status));
  return data;
}

function showLocked(){
  $("lockedView").classList.remove("hide");
  $("loginView").classList.add("hide");
  $("appView").classList.add("hide");
  $("hdrBtns").classList.add("hide");
  $("hdrSub").textContent = "Setup needed";
}
function showLogin(){
  $("lockedView").classList.add("hide");
  $("loginView").classList.remove("hide");
  $("appView").classList.add("hide");
  $("hdrBtns").classList.add("hide");
  $("hdrSub").textContent = "Sign in";
}
function showApp(){
  $("lockedView").classList.add("hide");
  $("loginView").classList.add("hide");
  $("appView").classList.remove("hide");
  $("hdrBtns").classList.remove("hide");
}

async function loadState(){
  try {
    const data = await api("/admin/api/state");
    STATE.data = data;
    showApp();
    renderAll();
  } catch (e) {}
}

function renderAll(){
  const d = STATE.data; if(!d) return;
  const pg = d.storage_mode === "postgres";
  $("hdrSub").textContent = (pg ? "PostgreSQL" : "Local JSON") + (d.demo_mode ? " · DEMO" : " · LIVE");
  $("storageBanner").innerHTML = pg
    ? `<div class="banner b-ok"><b>Permanent PostgreSQL active.</b> Items, photos, and orders survive redeploys.</div>`
    : `<div class="banner b-warn"><b>Temporary storage active.</b> Add <b>DATABASE_URL</b> on Render for permanent storage.</div>`;

  const items = d.items;
  const vis = items.filter(x => x.enabled);
  const inCnt = vis.filter(x => x.q_available).length;
  const outCnt = vis.filter(x => !x.q_available).length;
  $("stTotal").textContent = items.length;
  $("stIn").textContent = inCnt;
  $("stOut").textContent = outCnt;
  $("stOrd").textContent = d.orders_count || 0;

  const filters = [
    ["all","All ("+items.length+")"],
    ["ott","OTT Subscription"],
    ["ai","AI Tools"],
    ["software","Software"],
    ["in","In Stock"],
    ["out","Out"],
    ["hidden","Hidden"],
  ];
  $("filterChips").innerHTML = filters.map(([k,l]) =>
    `<button class="chip ${STATE.filter===k?'on':''}" data-filter="${k}">${esc(l)}</button>`
  ).join("");

  const q = STATE.q.trim().toLowerCase();
  const groupMap = {};
  d.groups.forEach(g => groupMap[g.group_key] = g.label);

  const filtered = items.filter(it => {
    if(["ott","ai","software"].includes(STATE.filter) && it.cat!==STATE.filter) return false;
    if(STATE.filter==="in" && (!it.enabled || !it.q_available)) return false;
    if(STATE.filter==="out" && (!it.enabled || it.q_available)) return false;
    if(STATE.filter==="hidden" && it.enabled) return false;
    if(q){
      const hay = `${it.name} ${it.short_label} ${it.item_id} ${it.description} ${groupMap[it.group_key]||""}`.toLowerCase();
      if(!hay.includes(q)) return false;
    }
    return true;
  });

  if(!filtered.length){
    $("itemsList").innerHTML = `<div class="banner" style="background:#fff;border:1px solid var(--line);color:var(--muted);text-align:center">No items match this filter.</div>`;
    return;
  }

  $("itemsList").innerHTML = filtered.map(it => {
    const cls = !it.enabled ? "card hid" : (it.q_available ? "card" : "card out");
    const srcBadge = it.source==="q" ? `Qamify #${esc(it.item_id)}` : `Own: ${esc(it.item_id)}`;
    const stockBadge = !it.enabled
      ? `<span class="badge">Hidden</span>`
      : it.q_available
        ? `<span class="badge bg">${esc(it.q_stock_text)}</span>`
        : `<span class="badge br">${esc(it.q_stock_text || 'Out')}</span>`;
    const delivBadge = it.delivery==="auto"
      ? `<span class="badge bb">Auto</span>`
      : `<span class="badge ba">Manual</span>`;
    const gBadge = it.group_key && groupMap[it.group_key]
      ? `<span class="badge bb">${esc(groupMap[it.group_key])}</span>` : "";
    const picBadge = (it.image_url || it.q_image_url)
      ? `<span class="badge bb">Photo</span>` : "";
    const valBadge = it.validity ? `<span class="badge">${esc(it.validity)}</span>` : "";
    const accBadge = it.account_type ? `<span class="badge">${esc(it.account_type)}</span>` : "";
    const icBadge = it.icon_id ? `<span class="badge bb">Icon</span>` : "";
    const rateCard = Number(STATE.data?.usd_inr_rate || 103);
    const qUsdNum = Number(it.q_cost_usd || 0);
    const effCostInr = it.source==="q" && qUsdNum > 0
      ? Math.round(qUsdNum * rateCard)
      : Number(it.cost_inr || 0);
    const costLine = it.source==="q" && it.q_cost_usd && it.q_cost_usd!=="?"
      ? `<span class="badge">Cost $${esc(it.q_cost_usd)} (~₹${effCostInr})</span>`
      : (effCostInr > 0 ? `<span class="badge">Cost ₹${effCostInr}</span>` : "");
    const usdt = it.usdt_price ? `<small>${esc(it.usdt_price)} USDT</small>` : "";
    const descHtml = it.description
      ? `<div class="desc" style="white-space:pre-line;max-height:120px;overflow:hidden">${esc(it.description)}</div>`
      : `<div class="desc" style="color:var(--muted);font-style:italic">No brief description yet — tap Edit to add one.</div>`;
    const stockBtnLabel = it.in_stock ? "Mark Out" : "Mark In";
    const stockBtnCls = it.in_stock ? "btn-outline" : "btn-green";
    const vaultBtn = it.source === "m"
      ? `<button class="btn-green" data-act="vault" data-src="${esc(it.source)}" data-id="${esc(it.item_id)}" data-name="${esc(it.short_label||it.name)}">Stock (${it.vault_avail || 0})</button>`
      : '';
    return `<div class="${cls}">
      <div class="c-top">
        <div style="min-width:0">
          <div class="c-name">${esc(it.short_label || it.name)}</div>
          <div class="c-full">${esc(it.name)}</div>
        </div>
        <div class="price">₹${esc(it.price_inr)}${usdt}</div>
      </div>
      <div class="badges">${stockBadge}${delivBadge}<span class="badge">${srcBadge}</span>${gBadge}${valBadge}${accBadge}${picBadge}${icBadge}${costLine}</div>
      ${descHtml}
      <div class="c-btns">
        ${vaultBtn}
        <button class="${stockBtnCls}" data-act="stock" data-src="${esc(it.source)}" data-id="${esc(it.item_id)}" data-val="${it.in_stock?0:1}">${stockBtnLabel}</button>
        <button class="btn-outline" data-act="vis" data-src="${esc(it.source)}" data-id="${esc(it.item_id)}" data-val="${it.enabled?0:1}">${it.enabled?'Hide':'Show'}</button>
        <button class="btn-blue" data-act="edit" data-src="${esc(it.source)}" data-id="${esc(it.item_id)}">Edit</button>
        ${d.channel_connected ? `<button class="btn-outline" data-act="postch" data-src="${esc(it.source)}" data-id="${esc(it.item_id)}">Post</button>` : ''}
        <button class="btn-red" data-act="del" data-src="${esc(it.source)}" data-id="${esc(it.item_id)}" data-name="${esc(it.short_label||it.name)}">Del</button>
      </div>
    </div>`;
  }).join("");
}

function orderMatches(o){
  const q = ($("oSearch").value || "").trim().toLowerCase();
  const st = $("oStatus").value, meth = $("oMethod").value, dt = $("oDate").value;
  if(st && o.status !== st) return false;
  if(meth && String(o.method||"").toUpperCase() !== meth) return false;
  if(dt){
    const d = new Date((o.created_at||0)*1000);
    const ist = new Date(d.getTime() + (5.5*60 + d.getTimezoneOffset())*60000);
    if(ist.toISOString().slice(0,10) !== dt) return false;
  }
  if(!q) return true;
  const tail = String(o.ref||"").split("-").pop();
  const hay = [o.ref, o.buyer_name, o.buyer_username, o.buyer_id, o.item_name].join(" ").toLowerCase();
  return hay.includes(q) || q === tail || q.replace(/\s/g,"") === String(o.legacy_ref||"").toLowerCase();
}
function renderOrders(){
  const allRaw = STATE.data?.recent_orders || [];
  const showOwner = $("oShowOwner") ? $("oShowOwner").checked
    : !!(STATE.data?.update3_settings?.show_owner_orders);
  const all = showOwner ? allRaw : allRaw.filter(o => !o.is_owner);
  const orders = all.filter(orderMatches);
  $("oCount").textContent = orders.length + " of " + all.length + " orders";
  if(!orders.length){
    $("oList").innerHTML = `<p style="color:var(--muted)">No orders match.</p>`;
    return;
  }
  const cancellable = ["awaiting_payment","submitted","approved","prebooked","api_error"];
  $("oList").innerHTML = orders.map(o => {
    const dt = o.created_at ? new Date(o.created_at * 1000).toLocaleString() : "";
    const stCls = o.status==="delivered" ? "bg" : (["rejected","api_error","refunded","cancelled"].includes(o.status) ? "br" : "ba");
    const demo = o.demo_mode ? `<span class="badge">DEMO</span>` : "";
    const credit = Number(o.credit_reserved_inr||0)
      ? `<span class="badge">credit ₹${esc(o.credit_reserved_inr)} ${esc(o.credit_state||"")}</span>` : "";
    const issued = Number(o.credit_issued_inr||0)
      ? `<div class="hint">Tirupati Wallet issued on cancel: ₹${esc(o.credit_issued_inr)}${o.cancel_reason ? " · " + esc(o.cancel_reason) : ""}</div>` : "";
    const cancelBtn = cancellable.includes(o.status)
      ? `<button class="btn-red btn-sm" data-ocancel="${esc(o.ref)}" style="margin-top:8px">Cancel &amp; Wallet</button>` : "";
    return `<div class="q-item" style="display:block">
      <div class="c-top">
        <div><b>${esc(o.ref)}</b> · ${esc(o.item_name)}</div>
        <div class="price">₹${esc(o.amount_inr)}</div>
      </div>
      <div class="badges">
        <span class="badge ${stCls}">${esc(o.chat_active && o.status==="approved" ? "chat open" : o.status)}</span>
        <span class="badge">${esc(o.method)}</span>
        <span class="badge">${esc(o.delivery)}</span>
        ${credit}${demo}
      </div>
      <div class="hint">Buyer: ${esc(o.buyer_name)} (${esc(o.buyer_username || o.buyer_id)}) · ID ${esc(o.buyer_id)} · ${esc(dt)}</div>
      ${o.proof_note ? `<div class="hint">Proof: ${esc(o.proof_note)}</div>` : ""}
      ${o.buyer_details ? `<div class="hint">Details: ${esc(o.buyer_details)}</div>` : ""}
      ${(o.details_state && o.details_state !== "none") ? `<div class="hint">Buyer detail: ${esc(o.details_needed||"")} · ${esc(o.details_state)}${o.buyer_email ? " · " + esc(o.buyer_email) : ""}${o.buyer_mobile ? " · " + esc(o.buyer_mobile) : ""}</div>` : ""}
      ${o.expires_at ? `<div class="hint">Expires: ${esc(new Date(o.expires_at*1000).toLocaleDateString())}</div>` : ""}
      ${o.review_rating ? `<div class="hint">Review: ${"⭐".repeat(o.review_rating)} ${esc(o.review_text||"")}</div>` : ""}
      ${o.is_owner ? `<span class="badge">OWNER / TEST</span>` : ""}
      ${issued}
      ${cancelBtn}
    </div>`;
  }).join("");
  document.querySelectorAll("[data-ocancel]").forEach(btn => {
    btn.addEventListener("click", async () => {
      const ref = btn.getAttribute("data-ocancel");
      const reason = prompt(
        "Cancel " + ref + " and add to Tirupati Wallet?\nType a reason code:\n" +
        "changed_mind / out_of_stock / supplier_failed / duplicate_payment / wrong_item / other",
        "changed_mind"
      );
      if(reason === null) return;
      if(!confirm("Confirm cancel " + ref + "? Buyer gets the full amount in Tirupati Wallet. " +
        "If the supplier already charged your wallet, that cost may not come back.")) return;
      try{
        const data = await api("/admin/api/orders/cancel", {method:"POST", body:{ref:ref, reason:reason.trim()}});
        STATE.data = data.state;
        renderOrders();
        toast("Cancelled. Credit added ₹" + data.result.credit_issued_inr);
      }catch(e){ toast(e.message || "Cancel failed"); }
    });
  });
}
["oSearch","oStatus","oMethod","oDate","oShowOwner"].forEach(id => {
  document.addEventListener("input", e => { if(e.target && e.target.id === id) renderOrders(); });
  document.addEventListener("change", e => { if(e.target && e.target.id === id) renderOrders(); });
});

function populateGroupSelect(selectedKey=""){
  const cat = $("f_cat").value;
  const groups = (STATE.data?.groups || []).filter(g => g.cat === cat);
  let html = `<option value="">None (standalone button)</option>`;
  groups.forEach(g => {
    html += `<option value="${esc(g.group_key)}">${esc(g.label)} (${esc(g.group_key)})</option>`;
  });
  html += `<option value="__new__">+ Create new group...</option>`;
  $("f_group").innerHTML = html;
  $("f_group").value = groups.some(g => g.group_key===selectedKey) ? selectedKey : "";
  $("newGroupBox").classList.add("hide");
}

function updateSourceUi(){
  const isQ = $("f_source").value === "q";
  $("lbl_id").textContent = isQ ? "Qamify Product ID (number)" : "Item Key (short slug)";
  $("f_id").placeholder = isQ ? "e.g. 93" : "e.g. netflix_4k_1m";
  $("idHint").textContent = isQ ? "Exact numeric ID from Qamify." : "Lowercase a-z, 0-9, _ or - (max 20 chars). Blank = auto-generated.";
  if(!STATE.editing) $("f_delivery").value = isQ ? "auto" : "manual";
}

function openItemModal(item=null){
  STATE.editing = !!item;
  STATE.iconId = item ? (item.icon_id || "") : "";
  $("itemErr").classList.add("hide");
  $("itemModalTitle").textContent = item ? "Edit Item" : "Add Shop Item";
  $("f_source").value = item ? item.source : "m";
  $("f_source").disabled = !!item;
  $("f_id").value = item ? item.item_id : "";
  $("f_id").disabled = !!item;
  $("f_name").value = item ? item.name : "";
  $("f_short").value = item ? item.short_label : "";
  $("f_price").value = item ? item.price_inr : "";
  const rate = Number(STATE.data?.usd_inr_rate || 103);
  let autoCost = item ? Number(item.cost_inr || 0) : 0;
  if (item && item.source === "q" && (!autoCost || autoCost <= 0)) {
    const usd = Number(item.q_cost_usd || 0);
    if (usd > 0) autoCost = Math.round(usd * rate);
  }
  $("f_cost_inr").value = autoCost > 0 ? String(autoCost) : "";
  $("f_announce").checked = false;
  $("f_usdt").value = item ? (item.usdt_price || "") : "";
  $("f_cat").value = item ? item.cat : "ott";
  $("f_delivery").value = item ? item.delivery : "manual";
  $("f_sort").value = item ? item.sort_order : 50;
  $("f_image").value = item ? (item.image_url || "") : "";
  $("f_icon").value = item ? (item.icon_id || "") : "";
  $("f_validity").value = item ? (item.validity || "") : "";
  $("f_validity_days").value = item ? (item.validity_days || 0) : 0;
  $("f_needs_details").value = item ? (item.needs_details || "none") : "none";
  $("f_account_type").value = item ? (item.account_type || "") : "";
  $("f_devices").value = item ? (item.devices || "") : "";
  $("f_warranty").value = item ? (item.warranty || "") : "";
  $("f_desc").value = item ? (item.description || "") : "";
  $("f_deliv_instr").value = item ? (item.delivery_instructions || "") : "";
  $("f_prompt").value = item ? (item.details_prompt || "") : "";
  $("f_stock").checked = item ? !!item.in_stock : true;
  $("f_enabled").checked = item ? !!item.enabled : true;
  $("f_new_gkey").value = "";
  $("f_new_glabel").value = "";
  $("descCount").textContent = String($("f_desc").value.length);
  updateSourceUi();
  populateGroupSelect(item ? (item.group_key || "") : "");
  updateMarginPreview();
  $("itemModal").classList.add("open");
}

function updateMarginPreview(){
  const srcVal = $("f_source").value;
  const rate = Number(STATE.data?.usd_inr_rate || 103);
  const price = Number($("f_price").value || 0);
  let cost = Number($("f_cost_inr").value || 0);
  let qUsd = 0;
  if (srcVal === "q") {
    const qid = $("f_id").value.trim();
    const match = (STATE.data?.items || []).find(x => x.source === "q" && String(x.item_id) === qid);
    const qMatch = (STATE.qItems || []).find(x => String(x.id) === qid);
    qUsd = Number((match && match.q_cost_usd) || (qMatch && qMatch.unit_price) || 0);
    if ((!cost || cost <= 0) && qUsd > 0) {
      cost = Math.round(qUsd * rate);
      $("f_cost_inr").value = String(cost);
    }
  }
  if (price > 0 && cost > 0) {
    const profit = price - cost;
    const pct = Math.round((profit / price) * 100);
    const usdNote = qUsd > 0 ? ` ($${qUsd} × ₹${rate})` : "";
    $("marginPreview").textContent = `Landing: ₹${cost}${usdNote} · Profit: ${profit >= 0 ? "+" : ""}₹${profit} (${pct}%)`;
  } else if (srcVal === "q") {
    $("marginPreview").textContent = `Qamify landing rate: $1 = ₹${rate}`;
  } else {
    $("marginPreview").textContent = "Enter your landing cost to preview profit.";
  }
}

async function saveItem(){
  $("itemErr").classList.add("hide");
  let gkey = $("f_group").value;
  let glabel = "";
  if(gkey === "__new__"){
    gkey = $("f_new_gkey").value.trim().toLowerCase();
    glabel = $("f_new_glabel").value.trim();
    if(!gkey || !glabel){
      $("itemErr").textContent = "Enter both a new Group Key and Group Button Name.";
      $("itemErr").classList.remove("hide");
      return;
    }
  }
  const payload = {
    source: $("f_source").value,
    item_id: $("f_id").value.trim(),
    name: $("f_name").value.trim(),
    short_label: $("f_short").value.trim(),
    price_inr: Number($("f_price").value || 0),
    cost_inr: Number($("f_cost_inr").value || 0),
    announce_channel: $("f_announce").checked,
    usdt_price: $("f_usdt").value.trim(),
    cat: $("f_cat").value,
    delivery: $("f_delivery").value,
    group_key: gkey,
    new_group_label: glabel,
    sort_order: Number($("f_sort").value || 50),
    image_url: $("f_image").value.trim(),
    validity: $("f_validity").value.trim(),
    validity_days: Number($("f_validity_days").value || 0),
    needs_details: $("f_needs_details").value,
    account_type: $("f_account_type").value.trim(),
    devices: $("f_devices").value.trim(),
    warranty: $("f_warranty").value.trim(),
    description: $("f_desc").value.trim(),
    delivery_instructions: $("f_deliv_instr").value.trim(),
    details_prompt: $("f_prompt").value.trim(),
    icon_id: $("f_icon").value.trim(),
    in_stock: $("f_stock").checked,
    enabled: $("f_enabled").checked,
  };
  try {
    const res = await api("/admin/api/items", {method:"POST", body:payload});
    STATE.data = res.state;
    $("itemModal").classList.remove("open");
    renderAll();
    toast("Saved! Live in Telegram now.");
  } catch (e) {
    $("itemErr").textContent = e.message;
    $("itemErr").classList.remove("hide");
  }
}

async function loadQamify(){
  $("qList").innerHTML = `<p style="color:var(--muted)">Loading live Qamify catalog...</p>`;
  try {
    const res = await api("/admin/api/qamify");
    STATE.qItems = res.products || [];
    renderQamify();
  } catch (e) {
    $("qList").innerHTML = `<div class="banner b-err">${esc(e.message)}</div>`;
  }
}

function renderQamify(){
  const q = $("qSearch").value.trim().toLowerCase();
  const rate = Number(STATE.data?.usd_inr_rate || 100);
  const rows = STATE.qItems.filter(p => !q || `${p.name} ${p.id}`.toLowerCase().includes(q));
  if(!rows.length){
    $("qList").innerHTML = `<p style="color:var(--muted)">No matching Qamify products.</p>`;
    return;
  }
  $("qList").innerHTML = rows.slice(0, 80).map(p => {
    const estInr = p.unit_price ? Math.round(Number(p.unit_price) * rate) : "?";
    const status = p.already_added ? `<span class="badge bb">In Shop</span>` : `<span class="badge bg">${esc(p.stock_text)}</span>`;
    return `<div class="q-item">
      <div style="min-width:0">
        <div style="font-weight:700;font-size:14px">${esc(p.name)}</div>
        <div class="hint">ID ${esc(p.id)} · $${esc(p.unit_price)} (~₹${esc(estInr)}) · ${esc(p.delivery_type)} ${status}</div>
      </div>
      <button class="btn-green btn-sm" data-qadd="${esc(p.id)}">${p.already_added?'Edit':'+ Add'}</button>
    </div>`;
  }).join("");
}

function renderGroups(){
  const groups = STATE.data?.groups || [];
  $("gList").innerHTML = groups.map(g =>
    `<div class="q-item">
      <div><b>${esc(g.label)}</b> <span class="badge">${esc(g.group_key)}</span> <span class="badge bb">${esc(g.cat.toUpperCase())}</span></div>
      <div style="display:flex;gap:6px">
        <button class="btn-outline btn-sm" data-gedit="${esc(g.group_key)}">Edit</button>
        <button class="btn-red btn-sm" data-gdel="${esc(g.group_key)}">Del</button>
      </div>
    </div>`
  ).join("") || `<p style="color:var(--muted)">No groups yet.</p>`;
}

// Event listeners
$("btnLogin").addEventListener("click", async () => {
  $("loginErr").classList.add("hide");
  try {
    await api("/admin/api/login", {method:"POST", body:{password:$("pwInput").value}});
    $("pwInput").value = "";
    await loadState();
  } catch (e) {
    $("loginErr").textContent = e.message;
    $("loginErr").classList.remove("hide");
  }
});
$("pwInput").addEventListener("keydown", e => { if(e.key==="Enter") $("btnLogin").click(); });
$("btnLogout").addEventListener("click", async () => {
  try { await api("/admin/api/logout", {method:"POST"}); } catch {}
  showLogin();
});
$("btnRefresh").addEventListener("click", async () => {
  try {
    const res = await api("/admin/api/refresh", {method:"POST"});
    STATE.data = res.state;
    renderAll();
    toast("Qamify stock refreshed!");
  } catch (e) { toast(e.message); }
});
$("btnAdd").addEventListener("click", () => openItemModal(null));
$("btnSaveItem").addEventListener("click", saveItem);
$("btnQamify").addEventListener("click", () => { $("qModal").classList.add("open"); loadQamify(); });
$("btnGroups").addEventListener("click", () => { renderGroups(); $("gModal").classList.add("open"); });
$("btnOrders").addEventListener("click", () => { if($("oShowOwner")) $("oShowOwner").checked = !!(STATE.data?.update3_settings?.show_owner_orders); renderOrders(); $("oModal").classList.add("open"); });

function fmtIstInput(v){ return v ? String(v).slice(0,16) : ""; }
function renderCampaigns(){
  const rows = STATE.data?.campaigns || [];
  if(!rows.length){
    $("cList").innerHTML = `<p style="color:var(--muted)">No campaigns yet. Tap <b>+ New Campaign</b> to create your first cashback offer.</p>`;
    return;
  }
  const stCls = {live:"bg", scheduled:"bb", paused:"ba", ended:"br"};
  $("cList").innerHTML = rows.map(c => {
    const scope = c.scope_type==="all" ? "All items" : (c.scope_type==="category" ? "Category: "+esc(c.scope_value) : "Items: "+esc(c.scope_value));
    return `<div class="q-item" style="display:block">
      <div class="c-top"><div><b>${esc(c.name)}</b></div><div class="price">${esc(c.value)}%</div></div>
      <div class="badges"><span class="badge ${stCls[c.status]||""}">${esc(c.status.toUpperCase())}</span><span class="badge">Cashback</span><span class="badge">${scope}</span></div>
      <div class="hint">${esc(c.starts_ist.replace("T"," "))} → ${esc(c.ends_ist.replace("T"," "))} IST</div>
      <div class="hint">Orders: <b>${esc(c.orders)}</b> · Revenue: <b>₹${esc(c.revenue_inr)}</b> · Cashback issued: <b>₹${esc(c.cashback_issued_inr)}</b></div>
      <div class="c-btns" style="margin-top:8px">
        <button class="btn-blue" data-cact="edit" data-cid="${esc(c.id)}">Edit</button>
        ${c.paused ? `<button class="btn-green" data-cact="resume" data-cid="${esc(c.id)}">Resume</button>`
                   : (c.status!=="ended" ? `<button class="btn-soft" data-cact="pause" data-cid="${esc(c.id)}">Pause</button>` : "")}
        ${c.status==="live"||c.status==="scheduled" ? `<button class="btn-outline" data-cact="stop" data-cid="${esc(c.id)}">Stop</button>` : ""}
        <button class="btn-outline" data-cact="duplicate" data-cid="${esc(c.id)}">Duplicate</button>
        <button class="btn-red" data-cact="delete" data-cid="${esc(c.id)}">Del</button>
      </div>
    </div>`;
  }).join("");
}
function openCampaignForm(c){
  $("cFormBox").classList.remove("hide");
  $("cErr").classList.add("hide");
  $("cFormTitle").textContent = c ? "Edit Campaign" : "New Campaign";
  $("c_id").value = c ? c.id : "";
  $("c_name").value = c ? c.name : "";
  $("c_type").value = "cashback";
  $("c_value").value = c ? c.value : 5;
  $("c_start").value = c ? fmtIstInput(c.starts_ist) : "";
  $("c_end").value = c ? fmtIstInput(c.ends_ist) : "";
  $("c_scope").value = c ? c.scope_type : "all";
  $("c_scope_cat").value = (c && c.scope_type==="category") ? c.scope_value : "ott";
  $("c_scope_items").value = (c && c.scope_type==="items") ? c.scope_value : "";
  $("c_announce").checked = c ? !!c.announce : true;
  $("c_announce_text").value = c ? (c.announce_text||"") : "";
  $("c_lastday").checked = c ? !!c.last_day_reminder : false;
  $("c_paused").checked = c ? !!c.paused : false;
  $("cFormBox").scrollIntoView({behavior:"smooth"});
}
async function campaignAction(action, id, force){
  try{
    const res = await api("/admin/api/campaigns/action", {method:"POST", body:{action:action, id:id, force:!!force}});
    STATE.data = res.state;
    renderCampaigns(); renderAll();
    toast("Campaign updated.");
  }catch(e){
    if(action==="delete" && !force && confirm(e.message + "\nDelete anyway?")){
      return campaignAction(action, id, true);
    }
    toast(e.message || "Campaign action failed");
  }
}
function renderUsers(){
  const all = STATE.data?.wallet_users || [];
  const total = STATE.data?.wallet_total_liability || 0;
  const holders = all.filter(u => u.balance_inr > 0).length;
  $("uTotal").innerHTML = `<b>Total Tirupati Wallet outstanding: ₹${esc(total)}</b> across ${esc(holders)} customer(s). This is money you owe as future goods.`;
  const q = ($("uSearch").value||"").trim().toLowerCase().replace(/^@/,"");
  const onlyBal = $("uOnlyBal").checked;
  const rows = all.filter(u => {
    if(onlyBal && !(u.balance_inr > 0)) return false;
    if(!q) return true;
    return (`${u.name} ${u.username} ${u.user_id}`).toLowerCase().includes(q);
  });
  if(!rows.length){
    $("uList").innerHTML = `<p style="color:var(--muted)">No customers match.</p>`;
    return;
  }
  $("uList").innerHTML = rows.slice(0,200).map(u => `<div class="q-item" style="display:block">
    <div class="c-top"><div><b>${esc(u.name||"Customer")}</b> <span class="hint">${u.username ? "@"+esc(u.username) : ""} · ID ${esc(u.user_id)}</span></div>
    <div class="price">₹${esc(u.balance_inr)}</div></div>
    <div class="hint">Usable ₹${esc(u.usable_inr)}${u.reserved_inr ? " · Reserved ₹"+esc(u.reserved_inr) : ""}</div>
    <button class="btn-outline btn-sm" data-uhist="${esc(u.user_id)}" style="margin-top:6px">Wallet History</button>
  </div>`).join("");
}
async function showUserHistory(uid){
  $("uHistory").innerHTML = `<p style="color:var(--muted)">Loading history...</p>`;
  try{
    const res = await api("/admin/api/users/history?user_id=" + encodeURIComponent(uid));
    const rows = res.history || [];
    $("uHistory").innerHTML = `<hr style="border:0;border-top:1px solid var(--line);margin:14px 0">
      <b>Wallet history — ${esc(res.name||"Customer")} (ID ${esc(uid)}) · Balance ₹${esc(res.balance_inr)}</b>` +
      (rows.length ? rows.map(e => {
        const dt = e.created_at ? new Date(e.created_at*1000).toLocaleString() : "";
        const sign = e.amount_inr > 0 ? "+₹"+e.amount_inr : (e.amount_inr < 0 ? "-₹"+Math.abs(e.amount_inr) : "₹0");
        return `<div class="q-item" style="display:block"><b>${esc(e.label)}</b>: ${esc(sign)} · balance ₹${esc(e.balance_after)}
          <div class="hint">${esc(dt)}${e.order_ref ? " · "+esc(e.order_ref) : ""}${e.note ? " · "+esc(e.note) : ""}</div></div>`;
      }).join("") : `<p style="color:var(--muted)">No wallet activity yet.</p>`);
    $("uHistory").scrollIntoView({behavior:"smooth"});
  }catch(e){ $("uHistory").innerHTML = `<div class="banner b-err">${esc(e.message)}</div>`; }
}
function renderUpdate3(){
  const st = STATE.data?.update3_settings || {};
  $("u3PricePosts").checked = st.price_posts !== false;
  $("u3ReviewPosts").checked = st.review_posts !== false;
  $("u3ShowOwner").checked = !!st.show_owner_orders;
  if($("oShowOwner")) $("oShowOwner").checked = !!st.show_owner_orders;
  $("u3AbandonedHours").value = st.abandoned_hours || 3;
  const exps = STATE.data?.upcoming_expiries || [];
  $("u3Expiries").innerHTML = exps.length ? exps.map(o =>
    `<div class="q-item" style="display:block"><b>${esc(o.ref)}</b> · ${esc(o.item_name)}<div class="hint">${esc(o.buyer_name||"")} · expires ${esc(new Date(o.expires_at*1000).toLocaleDateString())} · ${esc(o.days_left)} day(s) left</div></div>`
  ).join("") : `<p style="color:var(--muted)">No upcoming expiries yet. Expiry is set on delivery from validity.</p>`;
  const revs = STATE.data?.reviews || [];
  $("u3Reviews").innerHTML = revs.length ? revs.map(o =>
    `<div class="q-item" style="display:block">${"⭐".repeat(o.review_rating||0)} <b>${esc(o.item_name)}</b><div class="hint">${esc(o.buyer_name||"")} · ${esc(o.ref)}${o.review_text ? " · " + esc(o.review_text) : ""}${o.review_posted_at ? " · posted to channel" : ""}</div></div>`
  ).join("") : `<p style="color:var(--muted)">No reviews yet. Buyers are asked after delivery.</p>`;
}
$("btnUpdate3").addEventListener("click", () => { renderUpdate3(); $("u3Modal").classList.add("open"); });
$("btnSaveU3").addEventListener("click", async () => {
  try{
    const data = await api("/admin/api/update3/settings", {method:"POST", body:{
      price_posts: $("u3PricePosts").checked,
      review_posts: $("u3ReviewPosts").checked,
      show_owner_orders: $("u3ShowOwner").checked,
      abandoned_hours: Number($("u3AbandonedHours").value || 3),
    }});
    STATE.data = data.state; renderUpdate3(); renderAll();
    toast("Saved!");
  }catch(e){ toast(e.message || "Save failed"); }
});
$("btnCampaigns").addEventListener("click", () => { renderCampaigns(); $("cModal").classList.add("open"); });
$("btnUsers").addEventListener("click", () => { renderUsers(); $("uHistory").innerHTML=""; $("uModal").classList.add("open"); });
$("btnNewCampaign").addEventListener("click", () => openCampaignForm(null));
$("btnSaveCampaign").addEventListener("click", async () => {
  const scope = $("c_scope").value;
  const body = {
    id: $("c_id").value, name: $("c_name").value.trim(), type: $("c_type").value,
    value: Number($("c_value").value), starts_ist: $("c_start").value, ends_ist: $("c_end").value,
    scope_type: scope,
    scope_value: scope==="category" ? $("c_scope_cat").value : (scope==="items" ? $("c_scope_items").value.trim() : ""),
    announce: $("c_announce").checked, announce_text: $("c_announce_text").value.trim(),
    last_day_reminder: $("c_lastday").checked, paused: $("c_paused").checked,
  };
  try{
    const res = await api("/admin/api/campaigns", {method:"POST", body});
    STATE.data = res.state;
    $("cFormBox").classList.add("hide");
    renderCampaigns(); renderAll();
    toast("Campaign saved!");
  }catch(e){
    $("cErr").textContent = e.message; $("cErr").classList.remove("hide");
  }
});
$("cList").addEventListener("click", e => {
  const b = e.target.closest("[data-cact]"); if(!b) return;
  const act = b.dataset.cact, id = b.dataset.cid;
  if(act==="edit"){
    const c = (STATE.data.campaigns||[]).find(x => x.id===id);
    if(c) openCampaignForm(c);
    return;
  }
  if(act==="delete" && !confirm("Delete this campaign? Cashback already given stays in wallets.")) return;
  if(act==="stop" && !confirm("Stop this campaign now? Orders already placed inside its dates still earn cashback on delivery.")) return;
  campaignAction(act, id, false);
});
$("uSearch").addEventListener("input", renderUsers);
$("uOnlyBal").addEventListener("change", renderUsers);
$("uList").addEventListener("click", e => {
  const b = e.target.closest("[data-uhist]"); if(!b) return;
  showUserHistory(b.dataset.uhist);
});


$("f_source").addEventListener("change", () => { updateSourceUi(); updateMarginPreview(); });
$("f_id").addEventListener("input", updateMarginPreview);
$("f_price").addEventListener("input", updateMarginPreview);
$("f_cost_inr").addEventListener("input", updateMarginPreview);
$("f_cat").addEventListener("change", () => populateGroupSelect(""));
$("f_group").addEventListener("change", () => {
  $("newGroupBox").classList.toggle("hide", $("f_group").value !== "__new__");
});
$("f_desc").addEventListener("input", () => $("descCount").textContent = String($("f_desc").value.length));
$("searchBox").addEventListener("input", e => { STATE.q = e.target.value; renderAll(); });
$("qSearch").addEventListener("input", renderQamify);

$("filterChips").addEventListener("click", e => {
  const b = e.target.closest("[data-filter]");
  if(!b) return;
  STATE.filter = b.dataset.filter;
  renderAll();
});

$("itemsList").addEventListener("click", async e => {
  const b = e.target.closest("[data-act]");
  if(!b) return;
  const act = b.dataset.act, src = b.dataset.src, id = b.dataset.id;
  if(act === "vault"){
    await openStockModal(src, id, b.dataset.name || id);
  } else if(act === "edit"){
    const item = STATE.data.items.find(x => x.source===src && String(x.item_id)===id);
    if(item) openItemModal(item);
  } else if(act === "stock" || act === "vis"){
    try {
      const body = {source:src, item_id:id};
      if(act==="stock") body.in_stock = b.dataset.val === "1";
      else body.enabled = b.dataset.val === "1";
      const res = await api("/admin/api/items/toggle", {method:"POST", body});
      STATE.data = res.state;
      renderAll();
      toast(act==="stock" ? (body.in_stock ? "Marked In Stock" : "Marked Out of Stock") : (body.enabled ? "Shown in shop" : "Hidden from shop"));
    } catch (err) { toast(err.message); }
  } else if(act === "postch"){
    try {
      await api("/admin/api/channel/post", {method:"POST", body:{source:src, item_id:id}});
      toast("Posted to channel!");
    } catch (err) { toast(err.message); }
  } else if(act === "del"){
    if(!confirm(`Delete "${b.dataset.name}" from your shop?`)) return;
    try {
      const res = await api("/admin/api/items/delete", {method:"POST", body:{source:src, item_id:id}});
      STATE.data = res.state;
      renderAll();
      toast("Item deleted.");
    } catch (err) { toast(err.message); }
  }
});

$("qList").addEventListener("click", e => {
  const b = e.target.closest("[data-qadd]");
  if(!b) return;
  const pid = b.dataset.qadd;
  const existing = STATE.data.items.find(x => x.source==="q" && String(x.item_id)===pid);
  $("qModal").classList.remove("open");
  if(existing){ openItemModal(existing); return; }
  const qp = STATE.qItems.find(x => String(x.id)===pid);
  openItemModal(null);
  $("f_source").value = "q";
  updateSourceUi();
  $("f_id").value = pid;
  $("f_name").value = qp ? qp.name : "";
  $("f_short").value = qp ? qp.name.slice(0, 20) : "";
  const rate = Number(STATE.data?.usd_inr_rate || 103);
  if(qp && qp.unit_price){
    const usd = Number(qp.unit_price);
    $("f_cost_inr").value = String(Math.round(usd * rate));
    $("f_price").value = Math.max(10, Math.ceil((usd*rate*1.5)/10)*10);
  }
  $("f_cat").value = "ai";
  populateGroupSelect("");
  $("f_delivery").value = (qp && qp.delivery_type==="auto") ? "auto" : "manual";
  $("f_image").value = (qp && qp.image_url) ? qp.image_url : "";
  $("f_desc").value = (qp && qp.description ? qp.description : (qp ? `${qp.name}. Delivered directly in this chat after payment verification.` : "")).slice(0,4000);
  $("descCount").textContent = String($("f_desc").value.length);
});

$("btnSaveGroup").addEventListener("click", async () => {
  try {
    const res = await api("/admin/api/groups", {
      method:"POST",
      body:{
        group_key:$("g_key").value.trim().toLowerCase(),
        label:$("g_label").value.trim(),
        cat:$("g_cat").value,
        icon_id:$("g_icon").value.trim(),
        sort_order:Number($("g_sort").value||10),
      }
    });
    STATE.data = res.state;
    $("g_key").value = ""; $("g_label").value = ""; $("g_icon").value = "";
    renderGroups(); renderAll();
    toast("Group saved!");
  } catch (err) { toast(err.message); }
});

$("gList").addEventListener("click", async e => {
  const ed = e.target.closest("[data-gedit]");
  if(ed){
    const g = STATE.data.groups.find(x => x.group_key===ed.dataset.gedit);
    if(g){ $("g_key").value=g.group_key; $("g_label").value=g.label; $("g_cat").value=g.cat; $("g_sort").value=g.sort_order; $("g_icon").value=g.icon_id||""; }
    return;
  }
  const del = e.target.closest("[data-gdel]");
  if(del){
    if(!confirm(`Delete group "${del.dataset.gdel}"? Items inside will stay live as standalone buttons.`)) return;
    try {
      const res = await api("/admin/api/groups/delete", {method:"POST", body:{group_key:del.dataset.gdel}});
      STATE.data = res.state;
      renderGroups(); renderAll();
      toast("Group deleted.");
    } catch (err) { toast(err.message); }
  }
});


async function openStockModal(src, id, name){
  STATE.stockItem = {source: src, item_id: id, name: name};
  STATE.stockTab = "avail";
  $("sModalTitle").textContent = "Stock Vault — " + name;
  $("svInput").value = "";
  $("svMsg").textContent = "";
  $("svTabAvail").classList.add("on");
  $("svTabSold").classList.remove("on");
  $("svList").innerHTML = `<p style="color:var(--muted)">Loading vault...</p>`;
  $("sModal").classList.add("open");
  await refreshStockModal();
}

async function refreshStockModal(){
  const it = STATE.stockItem; if(!it) return;
  try {
    const res = await api(`/admin/api/stock?source=${encodeURIComponent(it.source)}&item_id=${encodeURIComponent(it.item_id)}`);
    STATE.stockData = res;
    $("svAvail").textContent = res.avail_count;
    $("svSold").textContent = res.sold_count;
    renderStockList();
  } catch (err) {
    $("svList").innerHTML = `<div class="banner b-err">${esc(err.message)}</div>`;
  }
}

function renderStockList(){
  const sd = STATE.stockData; if(!sd) return;
  if(STATE.stockTab === "avail"){
    const rows = sd.available || [];
    $("svList").innerHTML = rows.length ? rows.map(r =>
      `<div class="q-item">
        <div style="font-family:monospace;font-size:13px;word-break:break-all;min-width:0">${esc(r.secret_value)}</div>
        <button class="btn-red btn-sm" data-svdel="${esc(r.id)}">Del</button>
      </div>`
    ).join("") : `<p style="color:var(--muted)">No unused keys left in vault.</p>`;
  } else {
    const rows = sd.sold || [];
    $("svList").innerHTML = rows.length ? rows.map(r => {
      const dt = r.sold_at ? new Date(r.sold_at * 1000).toLocaleString() : "";
      return `<div class="q-item" style="display:block">
        <div style="font-family:monospace;font-size:13px;word-break:break-all">${esc(r.secret_value)}</div>
        <div class="hint">Order: <b>${esc(r.order_ref || "-")}</b> · Buyer ID: ${esc(r.buyer_id || "-")} · ${esc(dt)}</div>
      </div>`;
    }).join("") : `<p style="color:var(--muted)">No keys sold from vault yet.</p>`;
  }
}

$("svTabAvail").addEventListener("click", () => {
  STATE.stockTab = "avail";
  $("svTabAvail").classList.add("on");
  $("svTabSold").classList.remove("on");
  renderStockList();
});
$("svTabSold").addEventListener("click", () => {
  STATE.stockTab = "sold";
  $("svTabSold").classList.add("on");
  $("svTabAvail").classList.remove("on");
  renderStockList();
});
$("btnSvAdd").addEventListener("click", async () => {
  const it = STATE.stockItem; if(!it) return;
  const txt = $("svInput").value.trim();
  if(!txt){ toast("Paste at least one key first."); return; }
  try {
    const res = await api("/admin/api/stock/add", {
      method:"POST",
      body:{source:it.source, item_id:it.item_id, keys_text:txt}
    });
    $("svInput").value = "";
    $("svMsg").textContent = `Added ${res.added} key(s), skipped ${res.skipped_dups} duplicate(s).`;
    STATE.data = res.state;
    renderAll();
    await refreshStockModal();
    toast(`Added ${res.added} key(s)!`);
  } catch (err) { toast(err.message); }
});
$("svList").addEventListener("click", async e => {
  const del = e.target.closest("[data-svdel]");
  if(!del || !STATE.stockItem) return;
  if(!confirm("Remove this unused key from vault?")) return;
  try {
    const res = await api("/admin/api/stock/delete", {
      method:"POST",
      body:{id:Number(del.dataset.svdel), source:STATE.stockItem.source, item_id:STATE.stockItem.item_id}
    });
    STATE.data = res.state;
    renderAll();
    await refreshStockModal();
    toast("Key removed.");
  } catch (err) { toast(err.message); }
});

document.addEventListener("click", e => {
  const cl = e.target.closest("[data-close]");
  if(cl) $(cl.dataset.close).classList.remove("open");
  if(e.target.classList.contains("modal-bg")) e.target.classList.remove("open");
});

loadState();
</script>
</body>
</html>
"""


class ManifestHandler(tornado.web.RequestHandler):
    def get(self) -> None:
        self.set_header("Content-Type", "application/manifest+json")
        self.write(ADMIN_MANIFEST)


class IconHandler(tornado.web.RequestHandler):
    def get(self) -> None:
        self.set_header("Content-Type", "image/svg+xml")
        self.write(ADMIN_ICON_SVG)


class AdminPageHandler(tornado.web.RequestHandler):
    def get(self) -> None:
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(ADMIN_HTML)


class AdminBaseApiHandler(tornado.web.RequestHandler):
    def require_auth(self) -> bool:
        if not ADMIN_PASS:
            _json_resp(self, 503, {"error": "ADMIN_PASS not configured on Render.", "locked": True})
            return False
        token = self.get_cookie(SESSION_COOKIE_NAME, "")
        if not _verify_session_token(token):
            _json_resp(self, 401, {"error": "Please sign in."})
            return False
        if self.request.method in ("POST", "PUT", "DELETE"):
            if self.request.headers.get("X-Requested-With") != "SBAdmin":
                _json_resp(self, 403, {"error": "Invalid request origin."})
                return False
        return True

    def json_body(self) -> dict | None:
        try:
            data = json.loads(self.request.body.decode("utf-8"))
            return data if isinstance(data, dict) else None
        except Exception:
            _json_resp(self, 400, {"error": "Invalid JSON body."})
            return None


class AdminLoginHandler(tornado.web.RequestHandler):
    def post(self) -> None:
        if not ADMIN_PASS:
            _json_resp(self, 503, {"error": "ADMIN_PASS not configured on Render.", "locked": True})
            return
        ip = _client_ip(self.request)
        if _rate_limited(ip):
            _json_resp(self, 429, {"error": "Too many attempts. Try again in 10 minutes."})
            return
        try:
            body = json.loads(self.request.body.decode("utf-8"))
        except Exception:
            _json_resp(self, 400, {"error": "Invalid JSON."})
            return
        pw = str(body.get("password") or "")
        if not hmac.compare_digest(pw, ADMIN_PASS):
            _record_failed_login(ip)
            _json_resp(self, 401, {"error": "Incorrect password."})
            return
        _login_attempts.pop(ip, None)
        is_https = (
            self.request.protocol == "https"
            or self.request.headers.get("X-Forwarded-Proto", "").lower() == "https"
        )
        self.set_cookie(
            SESSION_COOKIE_NAME,
            _make_session_token(),
            httponly=True,
            samesite="Strict",
            secure=is_https,
            expires_days=30,
            path="/",
        )
        _json_resp(self, 200, {"ok": True})


class AdminLogoutHandler(tornado.web.RequestHandler):
    def post(self) -> None:
        self.clear_cookie(SESSION_COOKIE_NAME, path="/")
        _json_resp(self, 200, {"ok": True})


class AdminStateHandler(AdminBaseApiHandler):
    def get(self) -> None:
        if not self.require_auth():
            return
        if _bot_app_ref is not None:
            fire_and_forget(check_campaign_announcements(_bot_app_ref.bot))
        _json_resp(self, 200, _serialize_admin_state())


class AdminRefreshHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        try:
            await fetch_catalog(force_refresh=True)
        except Exception as err:
            _json_resp(self, 502, {"error": f"Qamify refresh failed: {err}"})
            return
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminQamifyHandler(AdminBaseApiHandler):
    async def get(self) -> None:
        if not self.require_auth():
            return
        try:
            catalog = await fetch_catalog(force_refresh=not _catalog_cache)
        except Exception as err:
            _json_resp(self, 502, {"error": f"Could not load Qamify catalog: {err}"})
            return
        saved_q = {it["item_id"] for it in _items_store.values() if it["source"] == "q"}
        rows = []
        for p in catalog:
            pid = int(p.get("id") or 0)
            name = str(p.get("name") or "")
            if pid <= 0 or pid in TEST_PRODUCT_IDS or is_api_item(name):
                continue
            rows.append(
                {
                    "id": pid,
                    "name": name,
                    "unit_price": str(p.get("unit_price") or ""),
                    "stock_text": stock_count_text(p),
                    "delivery_type": str(p.get("delivery_type") or "auto"),
                    "description": clean_text(str(p.get("description") or "")),
                    "image_url": _extract_qamify_image_url(p),
                    "already_added": str(pid) in saved_q,
                }
            )
        rows.sort(key=lambda r: (r["already_added"], r["name"].lower()))
        _json_resp(self, 200, {"ok": True, "products": rows})


class AdminItemsHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return

        source = str(body.get("source") or "").strip().lower()
        if source not in ("m", "q"):
            _json_resp(self, 400, {"error": "Source must be Own Item or Qamify."})
            return

        name = str(body.get("name") or "").strip()
        if not name or len(name) > 120:
            _json_resp(self, 400, {"error": "Full name must be 1 to 120 characters."})
            return

        raw_id = str(body.get("item_id") or "").strip()
        if source == "q":
            if not raw_id.isdigit() or int(raw_id) <= 0:
                _json_resp(self, 400, {"error": "Qamify Product ID must be a positive number."})
                return
            item_id = str(int(raw_id))
        else:
            item_id = _slugify(raw_id or name, max_len=20, allow_dash=True)
            if not item_id or not re.fullmatch(r"[a-z0-9_-]{1,20}", item_id):
                _json_resp(self, 400, {"error": "Item key must use a-z, 0-9, _ or - (max 20 chars)."})
                return

        try:
            price_inr = int(body.get("price_inr"))
        except Exception:
            _json_resp(self, 400, {"error": "INR price must be a whole number."})
            return
        if price_inr < 1 or price_inr > 100000:
            _json_resp(self, 400, {"error": "INR price must be between 1 and 100000."})
            return

        usdt_price = str(body.get("usdt_price") or "").strip()
        if usdt_price:
            try:
                if Decimal(usdt_price) <= 0:
                    raise InvalidOperation
            except InvalidOperation:
                _json_resp(self, 400, {"error": "USDT price must be a valid positive number (e.g. 2.50)."})
                return

        image_url = str(body.get("image_url") or "").strip()
        if not _valid_image_ref(image_url):
            _json_resp(
                self,
                400,
                {"error": "Photo must be a valid https:// image link or Telegram file_id."},
            )
            return

        cat = str(body.get("cat") or "").strip().lower()
        if cat not in CATEGORIES:
            _json_resp(self, 400, {"error": "Choose OTT, AI Tools, or Others."})
            return

        delivery = str(body.get("delivery") or "").strip().lower()
        if delivery not in ("auto", "manual", "vault"):
            _json_resp(self, 400, {"error": "Delivery must be auto, manual or vault."})
            return
        # Vault keys are claimed automatically on approval for own items;
        # the stored mode stays "manual" so chat fallback still works if
        # the vault runs empty. For Qamify items vault means API auto.
        if delivery == "vault":
            delivery = "manual" if source == "m" else "auto"
        if source == "m" and delivery == "auto":
            delivery = "manual"

        group_key = _slugify(str(body.get("group_key") or ""), max_len=15, allow_dash=False)
        new_group_label = str(body.get("new_group_label") or "").strip()[:25]
        if group_key and group_key not in _groups_store:
            if new_group_label:
                await db_upsert_group(
                    {"group_key": group_key, "label": new_group_label, "cat": cat, "sort_order": 50}
                )
            else:
                group_key = ""
        elif group_key and _groups_store[group_key]["cat"] != cat:
            _json_resp(self, 400, {"error": "Selected group belongs to a different category."})
            return

        short_label = (str(body.get("short_label") or "").strip() or name)[:40]
        try:
            sort_order = int(body.get("sort_order") if body.get("sort_order") is not None else 50)
        except Exception:
            sort_order = 50

        record = {
            "source": source,
            "item_id": item_id,
            "name": name,
            "short_label": short_label,
            "price_inr": price_inr,
            "cost_inr": max(0, int(body.get("cost_inr") or 0)),
            "usdt_price": usdt_price,
            "cat": cat,
            "group_key": group_key,
            "delivery": delivery,
            "in_stock": bool(body.get("in_stock", True)),
            "enabled": bool(body.get("enabled", True)),
            "warranty": str(body.get("warranty") or "").strip()[:100],
            "validity": str(body.get("validity") or "").strip()[:60],
            "account_type": str(body.get("account_type") or "").strip()[:60],
            "devices": str(body.get("devices") or "").strip()[:80],
            "description": str(body.get("description") or "").strip()[:4000],
            "validity_days": _safe_validity_days(body.get("validity_days")),
            "needs_details": (str(body.get("needs_details") or "none").strip().lower()
                              if str(body.get("needs_details") or "none").strip().lower()
                              in NEEDS_DETAILS_VALUES else "none"),
            "price_posted_at": float((_items_store.get((source, item_id)) or {}).get("price_posted_at") or 0),
            "delivery_instructions": str(body.get("delivery_instructions") or "").strip()[:600],
            "details_prompt": str(body.get("details_prompt") or "").strip()[:300],
            "icon_id": str(body.get("icon_id") or "").strip()[:40],
            "image_url": image_url,
            "sort_order": sort_order,
            "updated_at": time.time(),
        }
        is_new_item = (source, item_id) not in _items_store
        _old_item = _items_store.get((source, item_id))
        _old_price = int(_old_item.get("price_inr") or 0) if _old_item else 0
        await db_upsert_item(record)
        # Price-change channel post: ONLY this manual panel edit path.
        # Qamify catalog refresh never calls this.
        if (_old_item and _old_price != price_inr
                and _bot_app_ref is not None):
            fire_and_forget(maybe_post_price_change(
                _bot_app_ref.bot, _old_price, dict(record), manual=True))
        should_post_new = is_new_item and record.get("enabled", True) and get_bool_setting("ch_auto_new_items", True)
        if (body.get("announce_channel") or should_post_new) and _bot_app_ref is not None and get_channel_target() is not None:
            info = resolve_item_from_cache(source, item_id)
            if info:
                fire_and_forget(
                    send_item_share_card(_bot_app_ref.bot, get_channel_target(), info, heading="🆕 New Plan Added!")
                )
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminToggleItemHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        source = str(body.get("source") or "")
        item_id = str(body.get("item_id") or "")
        cur = _items_store.get((source, item_id))
        if not cur:
            _json_resp(self, 404, {"error": "Item not found."})
            return
        was_in_stock = bool(cur.get("in_stock", True))
        updated = dict(cur)
        if "in_stock" in body:
            updated["in_stock"] = bool(body["in_stock"])
        if "enabled" in body:
            updated["enabled"] = bool(body["enabled"])
        updated["updated_at"] = time.time()
        await db_upsert_item(updated)
        if (
            not was_in_stock
            and updated.get("in_stock", False)
            and updated.get("enabled", True)
            and _bot_app_ref is not None
        ):
            fire_and_forget(post_restock_to_channel(_bot_app_ref.bot, [updated]))
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminDeleteItemHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        ok = await db_delete_item(str(body.get("source") or ""), str(body.get("item_id") or ""))
        if not ok:
            _json_resp(self, 404, {"error": "Item not found."})
            return
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminGroupsHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        gkey = _slugify(str(body.get("group_key") or ""), max_len=15, allow_dash=False)
        label = str(body.get("label") or "").strip()[:25]
        cat = str(body.get("cat") or "").strip().lower()
        if not gkey or not label or cat not in CATEGORIES:
            _json_resp(self, 400, {"error": "Provide a valid key, label, and category."})
            return
        try:
            sort_order = int(body.get("sort_order") or 10)
        except Exception:
            sort_order = 10
        icon_id = str(body.get("icon_id") or "").strip()[:40]
        await db_upsert_group(
            {"group_key": gkey, "label": label, "cat": cat, "icon_id": icon_id, "sort_order": sort_order}
        )
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminDeleteGroupHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        ok = await db_delete_group(str(body.get("group_key") or ""))
        if not ok:
            _json_resp(self, 404, {"error": "Group not found."})
            return
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})




class AdminOrdersCsvHandler(AdminBaseApiHandler):
    def get(self) -> None:
        if not self.require_auth():
            return
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow([
            "Ref", "Date_IST", "Status", "Item", "Source", "Delivery",
            "Method", "Quantity", "Unit_Price_INR", "Amount_INR", "Credit_Reserved_INR", "Credit_State",
            "Credit_Issued_INR", "Cancel_Reason", "Cost_USD", "Own_Cost_INR",
            "Buyer_Name", "Buyer_Username", "Buyer_ID", "Demo",
        ])
        _show_owner = get_bool_setting("panel_show_owner_orders", False)
        for o in sorted(_orders_store.values(), key=lambda x: float(x.get("created_at") or 0), reverse=True):
            if not _show_owner and is_owner_order(o):
                continue
            dt_s = ""
            if o.get("created_at"):
                dt_s = datetime.fromtimestamp(float(o["created_at"]), tz=IST).strftime("%Y-%m-%d %H:%M:%S")
            cfg = _items_store.get((str(o.get("source") or ""), str(o.get("item_id") or "")))
            own_cost = int((cfg or {}).get("cost_inr") or 0) if o.get("source") == "m" else 0
            writer.writerow([
                o.get("ref", ""), dt_s, o.get("status", ""), o.get("item_name", ""),
                o.get("source", ""), o.get("delivery", ""), o.get("method", ""),
                order_quantity(o), o.get("unit_price_inr", 0), o.get("amount_inr", 0), o.get("credit_reserved_inr", 0),
                o.get("credit_state", ""), o.get("credit_issued_inr", 0),
                o.get("cancel_reason", ""), o.get("cost_usd", ""), own_cost,
                o.get("buyer_name", ""), o.get("buyer_username", ""), o.get("buyer_id", ""),
                "YES" if o.get("demo_mode") else "NO",
            ])
        self.set_header("Content-Type", "text/csv; charset=utf-8")
        self.set_header("Content-Disposition", 'attachment; filename="tirupati_orders.csv"')
        self.write(buf.getvalue())


class AdminOrdersSearchHandler(AdminBaseApiHandler):
    def get(self) -> None:
        if not self.require_auth():
            return
        rows = search_orders(
            self.get_query_argument("q", ""),
            status=self.get_query_argument("status", ""),
            method=self.get_query_argument("method", ""),
            date_day=self.get_query_argument("date", ""),
            limit=200,
            include_owner=get_bool_setting("panel_show_owner_orders", False),
        )
        _json_resp(self, 200, {"ok": True, "orders": rows})


class AdminOrderCancelHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        ref = str(body.get("ref") or "").strip()
        reason = str(body.get("reason") or "other").strip()
        bot = _bot_app_ref.bot if _bot_app_ref is not None else None
        result = await cancel_order_with_credit(ref, reason, bot=bot)
        if not result.get("ok"):
            _json_resp(self, 400, {"error": result.get("error") or "Could not cancel order."})
            return
        _json_resp(self, 200, {"ok": True, "result": result, "state": _serialize_admin_state()})


class AdminUpdate3SettingsHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        if "price_posts" in body:
            await db_set_setting("ch_price_posts", "1" if body.get("price_posts") else "0")
        if "review_posts" in body:
            await db_set_setting("ch_review_posts", "1" if body.get("review_posts") else "0")
        if "show_owner_orders" in body:
            await db_set_setting("panel_show_owner_orders",
                                 "1" if body.get("show_owner_orders") else "0")
        if "abandoned_hours" in body:
            try:
                hours = max(1.0, min(72.0, float(body.get("abandoned_hours") or 3)))
            except (TypeError, ValueError):
                hours = 3.0
            await db_set_setting("abandoned_reminder_hours", str(hours))
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminChannelPostHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        target = get_channel_target()
        if target is None or _bot_app_ref is None:
            _json_resp(self, 400, {"error": "Set CHANNEL_ID on Render first."})
            return
        body = self.json_body()
        if body is None:
            return
        info = await resolve_item(str(body.get("source") or ""), str(body.get("item_id") or ""))
        if not info:
            _json_resp(self, 404, {"error": "Item not found or out of stock."})
            return
        ok = await send_item_share_card(_bot_app_ref.bot, target, info, heading="🔥 Featured Plan")
        if not ok:
            _json_resp(self, 502, {"error": "Could not post to channel. Check bot admin permissions."})
            return
        _json_resp(self, 200, {"ok": True})






def _parse_ist_datetime(raw: str) -> float:
    """Parse panel datetime-local value as Asia/Kolkata wall time."""
    txt = str(raw or "").strip()
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(txt, fmt).replace(tzinfo=IST).timestamp()
        except ValueError:
            continue
    raise ValueError("Dates must look like 2026-12-31T00:00 (IST).")


class AdminCampaignsHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        ctype = str(body.get("type") or body.get("campaign_type") or "cashback").strip().lower()
        if ctype != "cashback":
            _json_resp(self, 400, {"error": "Only cashback campaigns are available in this update. Discount campaigns were not built, to avoid breaking checkout pricing."})
            return
        name = str(body.get("name") or "").strip()
        if not name or len(name) > 80:
            _json_resp(self, 400, {"error": "Campaign name must be 1 to 80 characters."})
            return
        try:
            value = float(body.get("value"))
        except (TypeError, ValueError):
            _json_resp(self, 400, {"error": "Cashback % must be a number."})
            return
        if value <= 0 or value > 100:
            _json_resp(self, 400, {"error": "Cashback % must be between 0 and 100."})
            return
        try:
            starts_at = _parse_ist_datetime(str(body.get("starts_ist") or ""))
            ends_at = _parse_ist_datetime(str(body.get("ends_ist") or ""))
        except ValueError as err:
            _json_resp(self, 400, {"error": str(err)})
            return
        if ends_at <= starts_at:
            _json_resp(self, 400, {"error": "End date/time must be after the start."})
            return
        scope_type = str(body.get("scope_type") or "all").strip().lower()
        scope_value = str(body.get("scope_value") or "").strip()
        if scope_type not in ("all", "category", "items"):
            _json_resp(self, 400, {"error": "Scope must be all items, category, or selected items."})
            return
        if scope_type == "category" and scope_value.lower() not in CATEGORIES:
            _json_resp(self, 400, {"error": "Choose a valid category."})
            return
        if scope_type == "category":
            scope_value = scope_value.lower()
        if scope_type == "items":
            keys = [k.strip().lower() for k in scope_value.split(",") if k.strip()]
            if not keys:
                _json_resp(self, 400, {"error": "List at least one item like m:hotstar_pm_1y or q:93."})
                return
            for k in keys:
                src, _, iid = k.partition(":")
                if src not in ("m", "q") or (src, iid) not in _items_store:
                    _json_resp(self, 400, {"error": f"Unknown item key: {k}. Use source:item from the item list."})
                    return
            scope_value = ",".join(keys)
        if scope_type == "all":
            scope_value = ""
        cid = str(body.get("id") or "").strip()
        existing = _campaigns_store.get(cid) if cid else None
        if cid and not existing:
            _json_resp(self, 404, {"error": "Campaign not found."})
            return
        if not cid:
            cid = "cmp_" + secrets.token_hex(4)
        record = {
            "id": cid, "name": name, "campaign_type": "cashback", "value": value,
            "starts_at": starts_at, "ends_at": ends_at,
            "scope_type": scope_type, "scope_value": scope_value,
            "announce": bool(body.get("announce", True)),
            "announce_text": str(body.get("announce_text") or "").strip()[:1000],
            "last_day_reminder": bool(body.get("last_day_reminder", False)),
            "paused": bool(body.get("paused", False)),
            "announced_at": float((existing or {}).get("announced_at") or 0),
            "last_day_sent_at": float((existing or {}).get("last_day_sent_at") or 0),
            "created_at": float((existing or {}).get("created_at") or 0),
        }
        # If dates move into the future again, allow a fresh announcement.
        if existing and starts_at > time.time() and float(existing.get("starts_at") or 0) != starts_at:
            record["announced_at"] = 0
            record["last_day_sent_at"] = 0
        await db_upsert_campaign(record)
        if _bot_app_ref is not None:
            fire_and_forget(check_campaign_announcements(_bot_app_ref.bot))
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminCampaignActionHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        action = str(body.get("action") or "").strip().lower()
        cid = str(body.get("id") or "").strip()
        cur = _campaigns_store.get(cid)
        if not cur:
            _json_resp(self, 404, {"error": "Campaign not found."})
            return
        if action == "delete":
            if campaign_status(cur) == "live" and not body.get("force"):
                _json_resp(self, 400, {"error": "This campaign is LIVE right now."})
                return
            await db_delete_campaign(cid)
        elif action in ("pause", "resume", "stop", "duplicate"):
            if action == "duplicate":
                dup = dict(cur)
                dup["id"] = "cmp_" + secrets.token_hex(4)
                dup["name"] = (str(cur.get("name") or "Campaign") + " (copy)")[:80]
                dup["paused"] = True
                dup["announced_at"] = 0
                dup["last_day_sent_at"] = 0
                dup["created_at"] = 0
                await db_upsert_campaign(dup)
            else:
                upd = dict(cur)
                if action == "pause":
                    upd["paused"] = True
                elif action == "resume":
                    upd["paused"] = False
                elif action == "stop":
                    upd["ends_at"] = min(float(upd["ends_at"]), time.time())
                    upd["paused"] = False
                await db_upsert_campaign(upd)
        else:
            _json_resp(self, 400, {"error": "Unknown campaign action."})
            return
        if _bot_app_ref is not None:
            fire_and_forget(check_campaign_announcements(_bot_app_ref.bot))
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


class AdminUsersHandler(AdminBaseApiHandler):
    def get(self) -> None:
        if not self.require_auth():
            return
        rows = wallet_users_list(self.get_query_argument("q", ""))
        _json_resp(self, 200, {
            "ok": True, "users": rows,
            "total_liability_inr": wallet_liability(),
        })


class AdminUserHistoryHandler(AdminBaseApiHandler):
    def get(self) -> None:
        if not self.require_auth():
            return
        try:
            uid = int(self.get_query_argument("user_id", "0"))
        except ValueError:
            _json_resp(self, 400, {"error": "user_id must be a number."})
            return
        u = _users_store.get(uid) or {}
        hist = []
        for e in wallet_history(uid, limit=100):
            row = dict(e)
            row["label"] = LEDGER_LABELS.get(str(e["entry_type"]), str(e["entry_type"]))
            hist.append(row)
        _json_resp(self, 200, {
            "ok": True, "user_id": uid, "name": u.get("name", ""),
            "username": u.get("username", ""),
            "balance_inr": get_user_credit(uid),
            "reserved_inr": get_reserved_credit(uid),
            "usable_inr": get_available_credit(uid),
            "history": hist,
        })


class AdminStockHandler(AdminBaseApiHandler):
    def get(self) -> None:
        if not self.require_auth():
            return
        source = str(self.get_query_argument("source", "m")).strip().lower()
        item_id = str(self.get_query_argument("item_id", "")).strip()
        if source not in ("m", "q") or not item_id:
            _json_resp(self, 400, {"error": "Missing source or item_id."})
            return
        avail, sold = get_vault_rows(source, item_id)
        _json_resp(
            self,
            200,
            {
                "ok": True,
                "avail_count": len(avail),
                "sold_count": len(sold),
                "available": avail[:200],
                "sold": sold[:100],
            },
        )


class AdminStockAddHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        source = str(body.get("source") or "m").strip().lower()
        item_id = str(body.get("item_id") or "").strip()
        keys_text = str(body.get("keys_text") or "")
        if (source, item_id) not in _items_store:
            _json_resp(self, 404, {"error": "Item not found."})
            return
        res = await db_add_stock_keys(source, item_id, keys_text)
        if res.get("restocked_item") and _bot_app_ref is not None:
            fire_and_forget(post_restock_to_channel(_bot_app_ref.bot, [res["restocked_item"]]))
        _json_resp(
            self,
            200,
            {
                "ok": True,
                "added": res["added"],
                "skipped_dups": res["skipped_dups"],
                "avail": res["avail"],
                "sold": res["sold"],
                "state": _serialize_admin_state(),
            },
        )


class AdminStockDeleteHandler(AdminBaseApiHandler):
    async def post(self) -> None:
        if not self.require_auth():
            return
        body = self.json_body()
        if body is None:
            return
        try:
            stock_id = int(body.get("id"))
        except Exception:
            _json_resp(self, 400, {"error": "Invalid key ID."})
            return
        source = str(body.get("source") or "m").strip().lower()
        item_id = str(body.get("item_id") or "").strip()
        ok, msg = await db_delete_stock_key(stock_id, source, item_id)
        if not ok:
            _json_resp(self, 400, {"error": msg})
            return
        _json_resp(self, 200, {"ok": True, "state": _serialize_admin_state()})


# === TELEGRAM MINI APP: LIGHT-THEME PRODUCT POPUP SHEET ===
FALLBACK_LOGO_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 128 128">'
    '<circle cx="64" cy="64" r="62" fill="#FFF000" stroke="#EC008C" stroke-width="4"/>'
    '<circle cx="64" cy="64" r="53" fill="none" stroke="#EC008C" stroke-width="2.5"/>'
    '<text x="64" y="80" font-family="system-ui,-apple-system,sans-serif" '
    'font-size="48" font-weight="900" fill="#0B1528" text-anchor="middle">SB</text>'
    '</svg>'
)

ITEM_POPUP_HTML = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1,user-scalable=no,viewport-fit=cover">
<title>Tirupati Bulk Digital</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
  :root{
    --bg:#f4f6fa;
    --card:#ffffff;
    --ink:#0f172a;
    --muted:#64748b;
    --line:#e2e8f0;
    --green:#16a34a;
    --green-soft:#dcfce7;
    --green-ink:#166534;
    --blue:#2563eb;
    --blue-soft:#dbeafe;
    --blue-ink:#1d4ed8;
    --red:#dc2626;
    --red-soft:#fee2e2;
    --red-ink:#991b1b;
  }
  *{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
  html,body{margin:0;padding:0;background:var(--bg);color:var(--ink);font-family:system-ui,-apple-system,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;font-size:15px;line-height:1.45}
  body{padding-bottom:calc(88px + env(safe-area-inset-bottom))}
  .hero{position:relative;width:100%;aspect-ratio:16/9;background:#0b1528;overflow:hidden;border-bottom:1px solid var(--line)}
  .hero img.banner{width:100%;height:100%;object-fit:contain;display:block;background:#0b1528}
  .hero-fallback{width:100%;height:100%;background:linear-gradient(135deg,#fffef5 0%,#fef3c7 55%,#fde68a 100%);display:flex;flex-direction:column;align-items:center;justify-content:center;padding:16px;text-align:center;position:relative}
  .hero-fallback .f-brand{display:flex;align-items:center;gap:8px;margin-bottom:10px}
  .hero-fallback img.f-logo{width:34px;height:34px;border-radius:50%;object-fit:cover;box-shadow:0 2px 6px rgba(15,23,42,.12);background:#fff}
  .hero-fallback .f-shop{font-size:12px;font-weight:800;letter-spacing:.06em;color:#0f172a;text-transform:uppercase}
  .hero-fallback .f-title{font-size:22px;font-weight:800;line-height:1.2;color:#0f172a;max-width:92%;word-wrap:break-word}
  .hero-fallback .f-cat{margin-top:8px;font-size:11px;font-weight:700;padding:3px 10px;border-radius:999px;background:rgba(15,23,42,.08);color:#334155;text-transform:uppercase;letter-spacing:.04em}
  .stock-pill{position:absolute;top:12px;right:12px;font-size:12px;font-weight:700;padding:4px 10px;border-radius:999px;box-shadow:0 2px 8px rgba(0,0,0,.15)}
  .sp-in{background:var(--green-soft);color:var(--green-ink);border:1px solid #86efac}
  .sp-out{background:var(--red-soft);color:var(--red-ink);border:1px solid #fca5a5}
  .wrap{max-width:600px;margin:0 auto;padding:12px 12px 8px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 16px;margin-bottom:12px;box-shadow:0 1px 3px rgba(15,23,42,.04)}
  .cat-tag{display:inline-block;font-size:11px;font-weight:700;color:var(--blue-ink);background:var(--blue-soft);padding:3px 9px;border-radius:999px;text-transform:uppercase;letter-spacing:.04em;margin-bottom:8px}
  .title{margin:0;font-size:20px;font-weight:800;line-height:1.25;color:var(--ink)}
  .price-row{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap;margin-top:8px}
  .price-inr{font-size:26px;font-weight:900;color:var(--green-ink);letter-spacing:-.02em}
  .price-usdt{font-size:13px;font-weight:700;color:var(--muted);background:#f1f5f9;padding:3px 8px;border-radius:8px}
  .sec-title{margin:0 0 10px;font-size:12px;font-weight:800;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
  .spec-table{width:100%;border-collapse:collapse;font-size:14px}
  .spec-table tr{border-bottom:1px solid var(--line)}
  .spec-table tr:last-child{border-bottom:0}
  .spec-table td{padding:10px 4px;vertical-align:top}
  .spec-table td.k{width:40%;color:var(--muted);font-weight:600;padding-right:10px}
  .spec-table td.v{width:60%;color:var(--ink);font-weight:700;text-align:right;word-break:break-word}
  .val-in{color:var(--green-ink)}
  .val-out{color:var(--red-ink)}
  .val-auto{color:var(--blue-ink)}
  .desc-body{font-size:14.5px;color:#1e293b;white-space:pre-line;line-height:1.55;margin:0}
  .admin-card{border:1px dashed #94a3b8;background:#f8fafc}
  .admin-btns{display:flex;gap:8px}
  .admin-btns button{flex:1;padding:10px 12px;border-radius:11px;border:1px solid var(--line);background:#fff;color:var(--ink);font:inherit;font-size:13px;font-weight:700;cursor:pointer}
  .admin-btns button:active{opacity:.75}
  .err-box{background:var(--red-soft);color:var(--red-ink);border:1px solid #fca5a5;border-radius:12px;padding:10px 12px;font-size:13px;font-weight:600;margin-bottom:10px}
  .ok-box{background:var(--green-soft);color:var(--green-ink);border:1px solid #86efac;border-radius:12px;padding:10px 12px;font-size:13px;font-weight:600;margin-bottom:10px}
  .buy-bar{position:fixed;left:0;right:0;bottom:0;z-index:30;background:rgba(255,255,255,.97);backdrop-filter:blur(10px);border-top:1px solid var(--line);padding:10px 12px calc(12px + env(safe-area-inset-bottom));box-shadow:0 -4px 16px rgba(15,23,42,.07)}
  .buy-inner{max-width:600px;margin:0 auto;display:flex;gap:10px}
  .btn-pay{flex:1;border:0;border-radius:13px;padding:13px 10px;font:inherit;font-size:15px;font-weight:800;cursor:pointer;display:flex;align-items:center;justify-content:center;gap:6px;transition:transform .08s,opacity .12s;min-height:48px}
  .btn-pay:active{transform:scale(.98);opacity:.9}
  .btn-pay:disabled{opacity:.6;cursor:not-allowed}
  .btn-upi{flex:1.25;background:var(--green);color:#fff}
  .btn-usdt{flex:1;background:var(--blue);color:#fff}
  .btn-oos{flex:1;background:#cbd5e1;color:#334155}
  .hide{display:none!important}
  .empty{max-width:440px;margin:48px auto;padding:24px;text-align:center;background:#fff;border-radius:18px;border:1px solid var(--line)}
</style>
</head>
<body>
<div id="root"></div>

<script>
const ITEM = __ITEM_JSON__;
const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
if (tg) {
  try {
    tg.ready();
    tg.expand();
    if (tg.setHeaderColor) tg.setHeaderColor('#ffffff');
    if (tg.setBackgroundColor) tg.setBackgroundColor('#f4f6fa');
  } catch (e) {}
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

function showMsg(kind, txt) {
  const el = document.getElementById('alertBox');
  if (!el) return;
  el.className = kind === 'ok' ? 'ok-box' : 'err-box';
  el.textContent = txt;
}

function renderFallbackHero() {
  const hero = document.getElementById('heroBox');
  if (!hero) return;
  const pill = hero.querySelector('.stock-pill');
  hero.innerHTML =
    '<div class="hero-fallback">' +
      '<div class="f-brand">' +
        '<img class="f-logo" src="/webapp/logo" alt="SB">' +
        '<span class="f-shop">Tirupati Bulk Digital</span>' +
      '</div>' +
      '<div class="f-title">' + esc(ITEM.name) + '</div>' +
      '<div class="f-cat">' + esc(ITEM.cat_label) + '</div>' +
    '</div>';
  if (pill) hero.appendChild(pill);
}

function render() {
  const root = document.getElementById('root');
  if (!ITEM || !ITEM.exists) {
    root.innerHTML =
      '<div class="wrap"><div class="empty">' +
      '<h3>Plan Unavailable</h3>' +
      '<p style="color:#64748b">This product was removed or hidden. Close this window to browse live plans.</p>' +
      '</div></div>';
    return;
  }

  const stockCls = ITEM.in_stock ? 'sp-in' : 'sp-out';
  const stockTxt = ITEM.in_stock ? (ITEM.stock_text || 'In stock') : 'Sold out';

  const heroInner = ITEM.has_image
    ? '<img id="bannerImg" class="banner" src="' + esc(ITEM.image_endpoint) + '" alt="' + esc(ITEM.name) + '">'
    : '<div class="hero-fallback">' +
        '<div class="f-brand">' +
          '<img class="f-logo" src="/webapp/logo" alt="SB">' +
          '<span class="f-shop">Tirupati Bulk Digital</span>' +
        '</div>' +
        '<div class="f-title">' + esc(ITEM.name) + '</div>' +
        '<div class="f-cat">' + esc(ITEM.cat_label) + '</div>' +
      '</div>';

  const priceVal = '₹' + esc(ITEM.price_inr) + (ITEM.usdt ? ' · ' + esc(ITEM.usdt) + ' USDT' : '');
  const delivText = ITEM.delivery === 'auto' ? '⚡ Instant Auto' : 'Manual Delivery';
  const delivCls = ITEM.delivery === 'auto' ? 'v val-auto' : 'v';

  const rows = [];
  rows.push(['Price', priceVal, 'v']);
  if (ITEM.validity) rows.push(['Validity', ITEM.validity, 'v']);
  if (ITEM.account_type) rows.push(['Account Type', ITEM.account_type, 'v']);
  if (ITEM.devices) rows.push(['Devices / Quality', ITEM.devices, 'v']);
  rows.push(['Delivery', delivText, delivCls]);
  if (ITEM.warranty) rows.push(['Warranty', ITEM.warranty, 'v']);
  rows.push(['Status', stockTxt, ITEM.in_stock ? 'v val-in' : 'v val-out']);
  rows.push(['Sold', String(ITEM.sold_count || 0), 'v']);

  const tableHtml = rows.map(function(r) {
    return '<tr><td class="k">' + esc(r[0]) + '</td><td class="' + r[2] + '">' + esc(r[1]) + '</td></tr>';
  }).join('');

  const descText = (ITEM.desc || '').trim() || 'Delivered directly in this Telegram chat after payment verification.';
  const maxAttr = ITEM.stock_max ? ' max="' + esc(ITEM.stock_max) + '"' : '';
  const barHtml = ITEM.in_stock
    ? '<div class="buy-inner">' +
        '<label style="color:#fff;font-size:13px">Qty <input id="qtyInput" type="number" min="1" value="1"' + maxAttr + ' style="width:64px;padding:8px;border-radius:8px;border:0"></label>' +
        '<button id="btnUsdt" class="btn-pay btn-usdt" type="button">Binance Pay USDT</button>' +
        '<button id="btnBep20" class="btn-pay btn-usdt" type="button">USDT BEP20</button>' +
        '<button id="btnUpi" class="btn-pay btn-upi" type="button">Pay UPI</button>' +
        '<button id="btnWallet" class="btn-pay btn-upi" type="button">Pay Wallet</button>' +
      '</div>'
    : '<div class="buy-inner">' +
        '<button class="btn-pay btn-oos" type="button" disabled>Currently Sold Out</button>' +
      '</div>';

  root.innerHTML =
    '<div class="hero" id="heroBox">' + heroInner +
      '<div class="stock-pill ' + stockCls + '">' + esc(stockTxt) + '</div>' +
    '</div>' +
    '<div class="wrap">' +
      '<div id="alertBox" class="hide"></div>' +
      '<div class="card">' +
        '<div id="walletLine" class="hint">💳 Tirupati Wallet · ₹0</div>' +
        '<span class="cat-tag">' + esc(ITEM.cat_label) + '</span>' +
        '<h1 class="title">' + esc(ITEM.name) + '</h1>' +
        '<div class="price-row">' +
          '<span class="price-inr">₹' + esc(ITEM.price_inr) + '</span>' +
          (ITEM.usdt ? '<span class="price-usdt">' + esc(ITEM.usdt) + ' USDT</span>' : '') +
        '</div>' +
      '</div>' +
      '<div class="card">' +
        '<div class="sec-title">Plan Details</div>' +
        '<table class="spec-table">' + tableHtml + '</table>' +
      '</div>' +
      '<div class="card">' +
        '<div class="sec-title">What You Get &amp; Notes</div>' +
        '<p class="desc-body">' + esc(descText) + '</p>' +
      '</div>' +
      '<div id="adminBox" class="card admin-card hide">' +
        '<div class="sec-title">Admin Actions</div>' +
        '<div class="admin-btns">' +
          '<button id="btnShare" type="button">📤 Share Card</button>' +
          '<button id="btnPostCh" class="hide" type="button">📢 Post to Channel</button>' +
        '</div>' +
      '</div>' +
    '</div>' +
    '<div class="buy-bar">' + barHtml + '</div>';

  const imgEl = document.getElementById('bannerImg');
  if (imgEl) {
    imgEl.addEventListener('error', renderFallbackHero);
  }

  const upiBtn = document.getElementById('btnUpi');
  const usdtBtn = document.getElementById('btnUsdt');
  const bepBtn = document.getElementById('btnBep20');
  const walBtn = document.getElementById('btnWallet');
  if (upiBtn) upiBtn.addEventListener('click', function() { doAction('pay_upi', upiBtn); });
  if (usdtBtn) usdtBtn.addEventListener('click', function() { doAction('pay_binance', usdtBtn); });
  if (bepBtn) bepBtn.addEventListener('click', function() { doAction('pay_bep20', bepBtn); });
  if (walBtn) walBtn.addEventListener('click', function() { doAction('pay_wallet', walBtn); });

  const shBtn = document.getElementById('btnShare');
  const pchBtn = document.getElementById('btnPostCh');
  if (shBtn) shBtn.addEventListener('click', function() { doAction('share', shBtn); });
  if (pchBtn) pchBtn.addEventListener('click', function() { doAction('post_channel', pchBtn); });

  if (tg && tg.initData) {
    fetch('/webapp/api/check', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({initData: tg.initData}),
    }).then(function(r){ return r.json(); }).then(function(d){
      if (d && typeof d.wallet_balance_inr !== 'undefined') {
        var wl = document.getElementById('walletLine');
        if (wl) wl.textContent = '💳 Tirupati Wallet · ₹' + d.wallet_balance_inr;
      }
      if (d && d.is_admin) {
        document.getElementById('adminBox').classList.remove('hide');
        if (d.channel_connected) {
          document.getElementById('btnPostCh').classList.remove('hide');
        }
      }
    }).catch(function(){});
  }
}

async function doAction(action, btn) {
  if (!tg || !tg.initData) {
    showMsg('err', 'Please open this product from inside @TirupatiBulkBot in Telegram.');
    return;
  }
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Please wait...';
  try {
    if (tg.HapticFeedback && tg.HapticFeedback.impactOccurred) {
      tg.HapticFeedback.impactOccurred('medium');
    }
    const res = await fetch('/webapp/api/action', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        initData: tg.initData,
        action: action,
        source: ITEM.source,
        item_id: ITEM.id,
        quantity: Math.max(1, parseInt((document.getElementById('qtyInput') || {}).value || '1', 10) || 1),
      }),
    });
    let data = {};
    try { data = await res.json(); } catch (e) {}
    if (!res.ok || !data.ok) {
      showMsg('err', data.error || 'Something went wrong. Try again.');
      btn.disabled = false;
      btn.textContent = orig;
      return;
    }
    if (data.toast) showMsg('ok', data.toast);
    if (data.close && tg.close) {
      setTimeout(function() { tg.close(); }, 120);
      return;
    }
    btn.disabled = false;
    btn.textContent = orig;
  } catch (e) {
    showMsg('err', 'Network error. Please try again.');
    btn.disabled = false;
    btn.textContent = orig;
  }
}

render();
</script>
</body>
</html>
"""


def _build_webapp_item_payload(source: str, item_id: str) -> dict:
    it = _items_store.get((source, str(item_id)))
    if not it or not it.get("enabled", True):
        return {"exists": False}

    cat = it["cat"] if it["cat"] in CATEGORIES else "ott"
    cat_label = "Bulk · Wholesale"  # buyer UI: no categories
    custom_desc = str(it.get("description") or "").strip()
    custom_img = str(it.get("image_url") or "").strip()
    ver = int(it.get("updated_at") or 0)

    eff_delivery = str(it.get("delivery") or "manual")
    if source == "m":
        vst = get_vault_stats("m", item_id)
        if vst["total"] > 0:
            available = vst["avail"] > 0
            stock_txt = f"{vst['avail']} left" if available else "Out"
            eff_delivery = "auto" if available else eff_delivery
        else:
            available = bool(it.get("in_stock", True))
            stock_txt = "Available" if available else "Out"
        warranty = str(it.get("warranty") or "").strip()
        desc = clip(custom_desc, DESCRIPTION_LIMIT)
        has_img = bool(custom_img)
    else:
        pid = int(item_id)
        prod = find_product(_catalog_cache, pid)
        if not prod:
            available = False
            stock_txt = "Out"
            warranty = str(it.get("warranty") or "").strip()
            desc = clip(custom_desc, DESCRIPTION_LIMIT)
            has_img = bool(custom_img)
        else:
            available = is_qamify_available(prod, it)
            stock_txt = stock_count_text(prod) if available else "Out"
            warranty = str(it.get("warranty") or "").strip() or (
                str(prod.get("warranty_period") or "").strip()
                if prod.get("has_warranty")
                else ""
            )
            desc = clip(custom_desc or clean_text(str(prod.get("description") or "")), DESCRIPTION_LIMIT)
            has_img = bool(custom_img or _extract_qamify_image_url(prod))

    return {
        "exists": True,
        "source": source,
        "id": str(item_id),
        "name": str(it["name"]).strip(),
        "cat_label": cat_label,
        "price_inr": int(it["price_inr"]),
        "usdt": approx_usdt_text(int(it["price_inr"])),
        "usdt_rate": str(usdt_inr_rate()),
        "validity": str(it.get("validity") or "").strip(),
        "account_type": str(it.get("account_type") or "").strip(),
        "devices": str(it.get("devices") or "").strip(),
        "delivery": eff_delivery,
        "warranty": warranty,
        "in_stock": available,
        "stock_text": stock_txt,
        "sold_count": _item_sold_count(source, str(item_id)),
        "stock_max": (vst["avail"] if source == "m" and vst["total"] > 0
                      else (None if source == "m" or not prod or prod.get("stock_unlimited")
                            else int(prod.get("stock") or 0))),
        "desc": desc,
        "has_image": has_img,
        "image_endpoint": f"/webapp/img/{source}/{item_id}?v={ver}" if has_img else "",
    }


def _sniff_image_mime(raw: bytes) -> str:
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"RIFF") and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw.startswith(b"GIF8"):
        return "image/gif"
    return "image/jpeg"


class WebAppLogoHandler(tornado.web.RequestHandler):
    def get(self) -> None:
        logo_path = find_logo_path()
        if logo_path:
            try:
                with open(logo_path, "rb") as f:
                    raw = f.read()
                self.set_header("Content-Type", _sniff_image_mime(raw))
                self.set_header("Cache-Control", "public, max-age=86400")
                self.write(raw)
                return
            except OSError:
                pass
        if SHOP_LOGO_URL.startswith(("https://", "http://")):
            self.redirect(SHOP_LOGO_URL, permanent=False)
            return
        self.set_header("Content-Type", "image/svg+xml")
        self.set_header("Cache-Control", "public, max-age=86400")
        self.write(FALLBACK_LOGO_SVG)


class WebAppImageHandler(tornado.web.RequestHandler):
    async def get(self, source: str, item_id: str) -> None:
        it = _items_store.get((source, str(item_id)))
        if not it:
            self.set_status(404)
            return
        photo_src = str(it.get("image_url") or "").strip()
        if not photo_src and source == "q":
            prod = find_product(_catalog_cache, int(item_id))
            photo_src = _extract_qamify_image_url(prod)
        if not photo_src:
            self.set_status(404)
            return
        if photo_src.startswith(("https://", "http://")):
            self.redirect(photo_src, permanent=False)
            return
        if _bot_app_ref is None:
            self.set_status(503)
            return
        now = time.time()
        cached = _img_bytes_cache.get(photo_src)
        if cached and (now - cached[2]) < IMG_CACHE_TTL_SECONDS:
            raw, mime, _ = cached
            self.set_header("Content-Type", mime)
            self.set_header("Cache-Control", "public, max-age=3600")
            self.write(raw)
            return
        try:
            tg_file = await _bot_app_ref.bot.get_file(photo_src)
            raw = bytes(await tg_file.download_as_bytearray())
            if not raw:
                self.set_status(404)
                return
            mime = _sniff_image_mime(raw)
            if len(_img_bytes_cache) >= IMG_CACHE_MAX_ITEMS:
                oldest_key = min(_img_bytes_cache.items(), key=lambda kv: kv[1][2])[0]
                _img_bytes_cache.pop(oldest_key, None)
            _img_bytes_cache[photo_src] = (raw, mime, now)
            self.set_header("Content-Type", mime)
            self.set_header("Cache-Control", "public, max-age=3600")
            self.write(raw)
        except Exception as err:
            log.warning("WebApp image fetch failed for %s:%s: %s", source, item_id, err)
            self.set_status(404)


class WebAppItemHandler(tornado.web.RequestHandler):
    def get(self, source: str, item_id: str) -> None:
        if source == "q" and not _catalog_cache:
            fire_and_forget(_safe_bg_refresh(check_alerts=False))
        payload = _build_webapp_item_payload(source, item_id)
        safe_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")
        html = ITEM_POPUP_HTML.replace("__ITEM_JSON__", safe_json)
        self.set_header("Content-Type", "text/html; charset=utf-8")
        self.set_header("Cache-Control", "no-store")
        self.write(html)


class WebAppCheckHandler(tornado.web.RequestHandler):
    def post(self) -> None:
        try:
            body = json.loads(self.request.body.decode("utf-8"))
        except Exception:
            _json_resp(self, 400, {"ok": False})
            return
        user = verify_tg_init_data(str(body.get("initData") or ""))
        if not user:
            _json_resp(self, 401, {"ok": False})
            return
        is_adm = int(user["id"]) == ADMIN_ID
        _json_resp(
            self,
            200,
            {
                "ok": True,
                "is_admin": is_adm,
                "channel_connected": bool(is_adm and get_channel_target() is not None),
                "wallet_balance_inr": get_user_credit(int(user["id"])),
                "wallet_usable_inr": get_available_credit(int(user["id"])),
            },
        )


class WebAppActionHandler(tornado.web.RequestHandler):
    async def post(self) -> None:
        if _bot_app_ref is None:
            _json_resp(self, 503, {"ok": False, "error": "Bot is starting up."})
            return
        try:
            body = json.loads(self.request.body.decode("utf-8"))
        except Exception:
            _json_resp(self, 400, {"ok": False, "error": "Invalid request."})
            return
        user = verify_tg_init_data(str(body.get("initData") or ""))
        if not user:
            _json_resp(self, 401, {"ok": False, "error": "Session expired. Close and reopen this item."})
            return

        uid = int(user["id"])
        action = str(body.get("action") or "").strip().lower()
        source = str(body.get("source") or "").strip().lower()
        item_id = str(body.get("item_id") or "").strip()
        if source not in ("q", "m") or not re.fullmatch(r"[A-Za-z0-9_-]{1,20}", item_id):
            _json_resp(self, 400, {"ok": False, "error": "Invalid product."})
            return

        if action in ("pay_upi", "pay_usdt", "pay_binance", "pay_bep20", "pay_wallet"):
            method = {"pay_upi": "upi", "pay_usdt": "binance",
                      "pay_binance": "binance", "pay_bep20": "bep20",
                      "pay_wallet": "wallet"}[action]
            ud = _bot_app_ref.user_data[uid]
            ok, msg = await initiate_payment(
                _bot_app_ref.bot,
                _bot_app_ref.bot_data,
                ud,
                uid,
                uid,
                method,
                source,
                item_id,
                quantity=max(1, int(body.get("quantity") or 1)),
            )
            if not ok:
                _json_resp(self, 400, {"ok": False, "error": msg})
                return
            _json_resp(self, 200, {"ok": True, "close": True, "toast": "Payment screen sent to chat!"})
            return

        if action in ("share", "post_channel"):
            if uid != ADMIN_ID:
                _json_resp(self, 403, {"ok": False, "error": "Not authorized."})
                return
            info = await resolve_item(source, item_id)
            if not info:
                it = _items_store.get((source, item_id))
                if not it or action == "post_channel":
                    _json_resp(self, 404, {"ok": False, "error": "Item unavailable or out of stock."})
                    return
                info = {
                    "source": source,
                    "id": item_id,
                    "name": str(it["name"]),
                    "price_inr": int(it["price_inr"]),
                    "usdt": str(it.get("usdt_price") or ""),
                    "validity": str(it.get("validity") or ""),
                    "account_type": str(it.get("account_type") or ""),
                    "devices": str(it.get("devices") or ""),
                    "delivery": it.get("delivery", "manual"),
                    "warranty": str(it.get("warranty") or ""),
                    "desc": str(it.get("description") or ""),
                    "image_url": str(it.get("image_url") or ""),
                }
            if action == "share":
                ok = await send_item_share_card(_bot_app_ref.bot, ADMIN_ID, info)
                if not ok:
                    _json_resp(self, 502, {"ok": False, "error": "Could not send share card."})
                    return
                _json_resp(self, 200, {"ok": True, "close": True, "toast": "Share card sent!"})
                return
            target = get_channel_target()
            if target is None:
                _json_resp(self, 400, {"ok": False, "error": "Set CHANNEL_ID on Render first."})
                return
            ok = await send_item_share_card(_bot_app_ref.bot, target, info, heading="🔥 Featured Plan")
            if not ok:
                _json_resp(self, 502, {"ok": False, "error": "Failed — check bot admin rights in channel."})
                return
            _json_resp(self, 200, {"ok": True, "close": False, "toast": "Posted to channel!"})
            return

        _json_resp(self, 400, {"ok": False, "error": "Unknown action."})


# === TORNADO WEBHOOK SERVER ===
class HealthHandler(tornado.web.RequestHandler):
    def get(self) -> None:
        self.write("OK")

    def head(self) -> None:
        self.set_status(200)


class WebhookHandler(tornado.web.RequestHandler):
    def initialize(self, bot_app: Application, secret_token: str) -> None:
        self.bot_app = bot_app
        self.secret_token = secret_token

    async def post(self) -> None:
        incoming = self.request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not hmac.compare_digest(incoming, self.secret_token):
            self.set_status(403)
            self.write("Forbidden")
            return
        try:
            data = json.loads(self.request.body.decode("utf-8"))
        except Exception:
            self.set_status(400)
            self.write("Bad Request")
            return
        update = Update.de_json(data, self.bot_app.bot)
        if update is not None:
            await self.bot_app.update_queue.put(update)
        self.set_status(200)
        self.write("OK")


async def sync_commands(bot_app: Application) -> None:
    public_cmds = [
        BotCommand("start", "Open the home menu"),
        BotCommand("shop", "Browse all products"),
        BotCommand("search", "Search plans by keyword"),
        BotCommand("orders", "View your recent orders"),
        BotCommand("wallet", "Your Tirupati Wallet balance & history"),
        BotCommand("profile", "View your profile"),
        BotCommand("support", "Contact support"),
        BotCommand("help", "How to order & pay"),
    ]
    try:
        await bot_app.bot.set_my_commands(public_cmds)
        await bot_app.bot.set_my_commands(
            public_cmds
            + [
                BotCommand("panel", "Admin: open Shop Admin App"),
                BotCommand("setphoto", "Admin: set product preview photo"),
                BotCommand("seticon", "Admin: set button brand icon"),
                BotCommand("products", "Admin: list all products"),
                BotCommand("balance", "Admin: check Qamify wallet"),
                BotCommand("sales", "Admin: daily sales & profit report"),
                BotCommand("share", "Admin: forwardable share card for any plan"),
                BotCommand("sharecard", "Admin: forwardable Shop Details card"),
                BotCommand("channel", "Admin: channel auto-post settings"),
                BotCommand("postcatalog", "Admin: post live category price list"),
                BotCommand("setwelcomebanner", "Admin: set /start welcome banner"),
                BotCommand("setproductbanner", "Admin: set default product banner"),
                BotCommand("setshopbanner", "Admin: set shop banner"),
                BotCommand("chats", "Admin: open manual order chats"),
                BotCommand("addstock", "Admin: add keys to vault stock"),
                BotCommand("testrich", "Admin: test Qamify-style rich card"),
                BotCommand("addcredit", "Admin: add/deduct buyer Tirupati Wallet"),
                BotCommand("prebooks", "Admin: view paid pre-booking queue"),
                BotCommand("order", "Admin: search & view an order"),
                BotCommand("credits", "Admin: Tirupati Wallet balances & total liability"),
                BotCommand("user", "Admin: customer profile lookup"),
                BotCommand("costcheck", "Admin: compare USD cost vs INR price"),
            ],
            scope=BotCommandScopeChat(chat_id=ADMIN_ID),
        )
    except Exception as err:
        log.warning("Could not sync bot commands: %s", err)


async def run_server() -> None:
    global _external_url, _bot_app_ref
    port = int(os.environ.get("PORT", 10000))
    _external_url = os.environ["RENDER_EXTERNAL_URL"].rstrip("/")

    await init_storage()

    bot_app = (
        ApplicationBuilder()
        .token(BOT_TOKEN)
        .concurrent_updates(32)
        .connection_pool_size(64)
        .pool_timeout(5.0)
        .connect_timeout(5.0)
        .read_timeout(10.0)
        .write_timeout(10.0)
        .media_write_timeout(20.0)
        .build()
    )
    _bot_app_ref = bot_app

    bot_app.add_handler(CommandHandler("start", cmd_start))
    bot_app.add_handler(CommandHandler("shop", cmd_shop))
    bot_app.add_handler(CommandHandler("search", cmd_search))
    bot_app.add_handler(CommandHandler("orders", cmd_orders))
    bot_app.add_handler(CommandHandler("wallet", cmd_wallet))
    bot_app.add_handler(CommandHandler("profile", cmd_profile))
    bot_app.add_handler(CommandHandler("support", cmd_support))
    bot_app.add_handler(CommandHandler("help", cmd_help))
    bot_app.add_handler(CommandHandler("panel", cmd_panel))
    bot_app.add_handler(CommandHandler("setphoto", cmd_setphoto))
    bot_app.add_handler(CommandHandler("seticon", cmd_seticon))
    bot_app.add_handler(CommandHandler("products", cmd_products))
    bot_app.add_handler(CommandHandler("balance", cmd_balance))
    bot_app.add_handler(CommandHandler("sales", cmd_sales))
    bot_app.add_handler(CommandHandler("share", cmd_share))
    bot_app.add_handler(CommandHandler("sharecard", cmd_sharecard))
    bot_app.add_handler(CommandHandler("channel", cmd_channel))
    bot_app.add_handler(CommandHandler("postcatalog", cmd_postcatalog))
    bot_app.add_handler(CallbackQueryHandler(handle_postcatalog_cb, pattern=r"^pc_send$"))
    bot_app.add_handler(CommandHandler("setwelcomebanner", cmd_setwelcomebanner))
    bot_app.add_handler(CommandHandler("setproductbanner", cmd_setproductbanner))
    bot_app.add_handler(CommandHandler("setshopbanner", cmd_setshopbanner))
    bot_app.add_handler(CommandHandler("chats", cmd_chats))
    bot_app.add_handler(CommandHandler("addstock", cmd_addstock))
    bot_app.add_handler(CommandHandler("testrich", cmd_testrich))
    bot_app.add_handler(CommandHandler("addcredit", cmd_addcredit))
    bot_app.add_handler(CommandHandler("prebooks", cmd_prebooks))
    bot_app.add_handler(CommandHandler("order", cmd_order))
    bot_app.add_handler(CommandHandler("credits", cmd_credits))
    bot_app.add_handler(CommandHandler("user", cmd_user))
    bot_app.add_handler(CommandHandler("costcheck", cmd_costcheck))
    bot_app.add_handler(CommandHandler("setrate", cmd_setrate))
    bot_app.add_handler(CallbackQueryHandler(handle_topup, pattern=r"^topup:(\d+|(binance|bep20):\d+)$"))
    bot_app.add_handler(CallbackQueryHandler(handle_cryptock, pattern=r"^cryptock:(topup|TBD-\d{8}-\d+)$"))
    bot_app.add_handler(CallbackQueryHandler(handle_topup_submit_id, pattern=r"^topupid$"))

    bot_app.add_handler(
        CallbackQueryHandler(
            handle_setphoto_cb,
            pattern=r"^(sp_home|sp_cat:(ott|ai|software):\d+|sp_(pick|clear):(q:\d+|m:[A-Za-z0-9_-]{1,20}))$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_seticon_cb,
            pattern=r"^(si_home|si_grp|si_cat:(ott|ai|software):\d+|si_(pick|clear):(q:\d+|m:[A-Za-z0-9_-]{1,20})|si_(gpick|gclear):[a-z0-9_]{1,15})$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_addstock_cb,
            pattern=r"^(as_home|as_cat:(ott|ai|software):\d+|as_pick:m:[A-Za-z0-9_-]{1,20})$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_sales_cb,
            pattern=r"^sales:(today|yesterday|7d|month|all)$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_share_cb,
            pattern=r"^(sh_home|sh_main|sc_replace|sh_cat:(ott|ai|software):\d+|(sh_item|ch_post):(q:\d+|m:[A-Za-z0-9_-]{1,20}))$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_channel_tog_cb,
            pattern=r"^ch_tog:(ch_auto_btn|ch_auto_orders|ch_auto_restock|ch_auto_new_items|ch_review_posts|ch_price_posts|ch_daily_price_list)$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_menu_cb,
            pattern=r"^(home|shop|search_prompt|help|support|profile|orders|wallet)$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_flat_list,
            pattern=r"^(flat:\d+|cat:(ott|ai|software):\d+|refresh:(flat:\d+|ott|ai|software))$"
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_group, pattern=r"^grp:(ott|ai|software):[a-z0-9_]{1,15}$"
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_oos, pattern=r"^oos:(q:\d+|m:[A-Za-z0-9_-]{1,20})$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_prebook_pay, pattern=r"^prebook:(upi|usdt|credit):(q:\d+|m:[A-Za-z0-9_-]{1,20})$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_buy, pattern=r"^buy:(q:\d+|m:[A-Za-z0-9_-]{1,20})$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_quantity_cb,
            pattern=r"^(qty:(q:\d+|m:[A-Za-z0-9_-]{1,20}):(1|2|5|all)|qtycust:(q:\d+|m:[A-Za-z0-9_-]{1,20}))$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_pay,
            pattern=r"^pay:(upi|usdt|binance|bep20|wallet):(q:\d+|m:[A-Za-z0-9_-]{1,20})(:\d+)?$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_i_have_paid, pattern=r"^paid:(?:TBD|SB)-[A-Z0-9-]{4,20}$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_pay_credit_toggle,
            pattern=r"^paycredit:(on|off):(upi|usdt|binance|bep20|wallet):(q:\d+|m:[A-Za-z0-9_-]{1,20})(:\d+)?$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_credit_pay, pattern=r"^creditpay:(?:TBD|SB)-[A-Z0-9-]{4,20}$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_no_proof, pattern=r"^noproof:(?:TBD|SB)-[A-Z0-9-]{4,20}$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_skip_details, pattern=r"^skip_det:(?:TBD|SB)-[A-Z0-9-]{4,20}$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(handle_cancel_order, pattern=r"^cancel_order$")
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_update3_cb,
            pattern=r"^(remind_off|remind_on|resume_pay:(?:TBD|SB)-[A-Z0-9-]{4,20}|"
                    r"vdesc:(q:\d+|m:[A-Za-z0-9_-]{1,20})|"
                    r"(bdet_skip|bdet_fix|review_skip|review_text_skip):(?:TBD|SB)-[A-Z0-9-]{4,20}|"
                    r"review:(?:TBD|SB)-[A-Z0-9-]{4,20}:[1-5])$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_addcredit_cb, pattern=r"^addcr_(ok|no):[a-f0-9]{8}$"
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_order_admin_cb,
            pattern=r"^(ordv|ordcx):(?:TBD|SB)-[A-Z0-9-]{4,20}$|^(ordcr|ordok):(?:TBD|SB)-[A-Z0-9-]{4,20}:[a-z_]+$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_admin_action,
            pattern=r"^(ok|no|re|man_fb):(q|m):\d+:[A-Za-z0-9_-]{1,20}:(?:TBD|SB)-[A-Z0-9-]{4,20}$",
        )
    )
    bot_app.add_handler(
        CallbackQueryHandler(
            handle_chat_cb,
            pattern=r"^(chat_list|(chat_view|chat_send_login|chat_send_otp|chat_send_idpass|chat_custom_msg|chat_cancel_out|chat_ask_contact|chat_ask_email|chat_ask_phone|chat_ask_otp|chat_ask_pass|chat_cancel_ord_ask|chat_cancel_ord_ok|chat_complete|chat_cancel_complete|chat_done_now|chat_final|chat_cancel_final|chat_done_ask|chat_done_ok|chat_keep|bc_pick):(?:TBD|SB)-[A-Z0-9-]{4,20})$",
        )
    )
    bot_app.add_handler(
        MessageHandler(
            filters.UpdateType.CHANNEL_POST,
            handle_channel_post,
        )
    )
    bot_app.add_handler(
        MessageHandler(
            filters.UpdateType.EDITED_CHANNEL_POST,
            handle_edited_channel_post,
        )
    )
    bot_app.add_handler(
        MessageHandler(
            (filters.PHOTO | filters.Document.ALL | filters.VIDEO | filters.VOICE | filters.TEXT) & ~filters.COMMAND,
            handle_incoming_message,
        )
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    global _bot_username
    await bot_app.initialize()
    if bot_app.bot.username:
        _bot_username = bot_app.bot.username
    await bot_app.start()
    bg_task = asyncio.create_task(_catalog_bg_loop())
    sales_task = asyncio.create_task(_nightly_sales_loop())
    try:
        await bot_app.bot.set_webhook(
            url=f"{_external_url}/webhook",
            secret_token=WEBHOOK_SECRET,
            allowed_updates=Update.ALL_TYPES,
        )
        web_app = tornado.web.Application(
            [
                (r"/", HealthHandler),
                (r"/health", HealthHandler),
                (
                    r"/webhook",
                    WebhookHandler,
                    {"bot_app": bot_app, "secret_token": WEBHOOK_SECRET},
                ),
                (r"/manifest.webmanifest", ManifestHandler),
                (r"/admin/icon.svg", IconHandler),
                (r"/admin/?", AdminPageHandler),
                (r"/admin/api/login", AdminLoginHandler),
                (r"/admin/api/logout", AdminLogoutHandler),
                (r"/admin/api/state", AdminStateHandler),
                (r"/admin/api/refresh", AdminRefreshHandler),
                (r"/admin/api/qamify", AdminQamifyHandler),
                (r"/admin/api/items", AdminItemsHandler),
                (r"/admin/api/items/toggle", AdminToggleItemHandler),
                (r"/admin/api/items/delete", AdminDeleteItemHandler),
                (r"/admin/api/groups", AdminGroupsHandler),
                (r"/admin/api/groups/delete", AdminDeleteGroupHandler),
                (r"/admin/api/orders.csv", AdminOrdersCsvHandler),
                (r"/admin/api/orders/search", AdminOrdersSearchHandler),
                (r"/admin/api/orders/cancel", AdminOrderCancelHandler),
                (r"/admin/api/channel/post", AdminChannelPostHandler),
                (r"/admin/api/update3/settings", AdminUpdate3SettingsHandler),
                (r"/admin/api/campaigns", AdminCampaignsHandler),
                (r"/admin/api/campaigns/action", AdminCampaignActionHandler),
                (r"/admin/api/users", AdminUsersHandler),
                (r"/admin/api/users/history", AdminUserHistoryHandler),
                (r"/admin/api/stock", AdminStockHandler),
                (r"/admin/api/stock/add", AdminStockAddHandler),
                (r"/admin/api/stock/delete", AdminStockDeleteHandler),
                (r"/item/(q|m)/([A-Za-z0-9_-]{1,20})/?", WebAppItemHandler),
                (r"/webapp/img/(q|m)/([A-Za-z0-9_-]{1,20})", WebAppImageHandler),
                (r"/webapp/logo", WebAppLogoHandler),
                (r"/webapp/api/check", WebAppCheckHandler),
                (r"/webapp/api/action", WebAppActionHandler),
            ]
        )
        web_app.listen(port, address="0.0.0.0")
        fire_and_forget(sync_commands(bot_app))
        log.info(
            "Tirupati Bulk Digital running on port %s | storage=%s | admin=%s/admin",
            port,
            _storage_mode,
            _external_url,
        )
        await stop_event.wait()
    finally:
        bg_task.cancel()
        sales_task.cancel()
        if _bg_tasks:
            await asyncio.gather(*_bg_tasks, return_exceptions=True)
        if _http_client and not _http_client.is_closed:
            await _http_client.aclose()
        if _tg_http_client and not _tg_http_client.is_closed:
            await _tg_http_client.aclose()
        if _db_pool is not None:
            await _db_pool.close()
        await bot_app.stop()
        await bot_app.shutdown()


if __name__ == "__main__":
    asyncio.run(run_server())
