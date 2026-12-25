"""Configuration loaded from environment variables."""
from pathlib import Path
import os
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")

DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
if not DISCORD_TOKEN:
    raise ValueError(
        "DISCORD_TOKEN is required. Copy env.example to .env and add your bot token."
    )

_db_path = os.getenv("DATABASE_PATH", "mod_bot.db").strip()
DATABASE_PATH = str((BASE_DIR / _db_path).resolve()) if not Path(_db_path).is_absolute() else _db_path

_uploads_dir = os.getenv("UPLOADS_DIR", "uploads").strip()
UPLOADS_DIR = (BASE_DIR / _uploads_dir).resolve() if not Path(_uploads_dir).is_absolute() else Path(_uploads_dir)
UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

_sync_guild_raw = os.getenv("SYNC_GUILD_ID", "").strip()
SYNC_GUILD_ID = int(_sync_guild_raw) if _sync_guild_raw.isdigit() else None
