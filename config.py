"""config.py - every setting and default text of the platform lives here.

Secrets come from environment variables (.env). Texts are written in plain
English: service/ui.py turns them into tiny style when they are sent.
IMPORTANT: Telegram file_ids only work for the bot that received the file,
so every CLONE_*_IMAGE must be a public image URL (or empty for text only).
"""
import os

from dotenv import load_dotenv

load_dotenv()


def _need(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing environment variable: {name}")
    return value


# ───────────── secrets / ids ─────────────
BOT_TOKEN = _need("BOT_TOKEN")
DATABASE_URL = _need("DATABASE_URL")
ENCRYPTION_KEY = _need("ENCRYPTION_KEY")
OWNER_ID = int(_need("OWNER_ID"))
LOG_CHANNEL_ID = int(os.getenv("LOG_CHANNEL_ID", "0"))  # new-user logs of the main bot
UPDATE_CHANNEL_URL = os.getenv("UPDATE_CHANNEL_URL", "")

# ───────────── database page (collection) names ─────────────
MAIN_DB_NAME = "filestore_platform"
USER_INFO_COLLECTION = "user_info"        # main DB: users of the main bot
BOT_INFO_COLLECTION = "bot_info"          # main DB: clone registry (encrypted)
BAN_INFO_COLLECTION = "ban_info"          # main DB: users banned from the MAIN bot
PLATFORM_STATE_COLLECTION = "platform_state"  # main DB: small platform notes (heartbeat)
SETTING_INFO_COLLECTION = "setting_info"  # clone owner's DB: clone settings
CLONE_USERS_COLLECTION = "users"          # clone owner's DB: clone users
LINK_INFO_COLLECTION = "link_info"        # clone owner's DB: shareable links
DELETE_QUEUE_COLLECTION = "delete_queue"  # clone owner's DB: pending auto-deletes
BAN_USERS_COLLECTION = "ban_user"         # clone owner's DB: banned users
PREMIUM_USERS_COLLECTION = "premium_user"      # clone owner's DB: premium users (moved out of users)
MONETIZE_LINKS_COLLECTION = "monetize_links"   # clone owner's DB: shortener link + the real link it unlocks
POINTS_COLLECTION = "user_points"              # clone owner's DB: points each user spent today
SPECIAL_LINKS_COLLECTION = "special_link"      # clone owner's DB: customized links (custom name, limit, password, extra files)
LINK_STATS_COLLECTION = "link_stats"           # clone owner's DB: who used which link
CLONE_DEFAULT_DB_NAME = "filestore_clone"  # used when the URI has no db name

# ───────────── limits ─────────────
MAX_CLONES = 50          # clones the platform will host
MAX_CLONES_PER_USER = 3  # clones one user may create (the main owner has no limit)
IDLE_DAYS = 7            # a clone nobody used for this long is paused automatically
DEFAULT_BAN_REASON = "No reason provided"  # used when /ban has no reason
MAX_BATCH = 300        # messages in one /batch link
MAX_DB_CHANNELS = 5     # storage (db) channels per clone
MAX_ADMINS = 5          # bot admins per clone
CLONE_DB_QUOTA_MB = 512  # storage limit shown in db state (MongoDB Atlas free tier = 512)
TLINK_MIN = 60           # shortest /tlink duration (seconds)
TLINK_MAX = 12 * 3600    # longest /tlink duration
MAX_TLINKS = 5           # time links that may be active at the same time
BROADCAST_PER_SECOND = 25  # Telegram allows about 30 messages per second
BROADCAST_REFRESH = 3      # seconds between progress updates
MAX_FSUB = 5             # force-subscribe channels per clone
SESSION_TTL = 300        # seconds a secure session stays alive
AUTO_DEL_MIN = 5         # seconds
AUTO_DEL_MAX = 48 * 3600  # Telegram can delete bot messages for up to 48h
MAX_TEXT_LENGTH = 1000   # caption limit is 1024
MAX_POINTS = 100         # most points per day the owner can give (set point -> custom)
MAX_EXTRA_FILES = 200   # files one link can get with "add file"
MAX_LINK_LIMIT = 1000000  # biggest user limit for one link

# ───────────── runtime (filled by main.py) ─────────────
CLONE_PAYLOAD = "clone"  # t.me/<main_bot>?start=clone opens clone creation
MAIN_BOT_USERNAME = ""

# ───────────── main bot: texts + images ─────────────
START_IMAGE = ""   # image URL / file_id of the MAIN bot. empty = text only
START_CAPTION = (
    "👋 welcome to the file store platform!\n\n"
    "store files in telegram channels, share them with a link, "
    "and create your own file store bot in a minute."
)
ABOUT_IMAGE = ""
ABOUT_CAPTION = (
    "ℹ️ about\n\n"
    "a fast and lightweight file store bot platform. every clone has its own "
    "database, channels and settings."
)
HELP_IMAGE = ""
HELP_CAPTION = (
    "❓ help\n\n"
    "1. tap create my own clone\n"
    "2. send the bot token from @BotFather\n"
    "3. open your new bot and send /setting"
)

# ───────────── clone bots: default texts + images (URLs only!) ─────────────
CLONE_START_IMAGE = ""
CLONE_START_CAPTION = (
    "👋 hello! i am a file store bot.\n\n"
    "send me a file link and i will deliver your files."
)
CLONE_ABOUT_IMAGE = ""
CLONE_ABOUT_CAPTION = "ℹ️ about\n\nthis bot stores files in telegram channels and shares them with links."
CLONE_HELP_IMAGE = ""
CLONE_HELP_CAPTION = "❓ help\n\nopen a file link to get your files. join the required channels if asked."
CLONE_FSUB_IMAGE = ""
CLONE_FSUB_CAPTION = "📢 please join our channels first, then try again."
CLONE_AUTODEL_IMAGE = ""
CLONE_AUTODEL_CAPTION = "⏳ this file will be deleted in [time]. save it somewhere safe."
CLONE_SHORTENER_IMAGE = ""
CLONE_SHORTENER_CAPTION = (
    "🔒 your files are ready!\n\n"
    "tap open link, finish the steps on the website and you come back here automatically. "
    "premium users skip this step."
)
SETTING_IMAGE_URL = ""
PANEL_IMAGE = ""    # image of /panal (URL / file_id). empty = text only
STATUS_IMAGE = ""   # image of the bot status page of /panal. empty = text only
