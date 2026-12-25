"""Async SQLite database layer for the moderation & auto-reply bot."""
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import aiosqlite

from config import DATABASE_PATH
from matcher import normalize_word, parse_word_list

DEFAULT_REPLY_TEXT = "Hey {user}, watch your language! (Total flagged words: {count})"


def _utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_unlink(path_str: str) -> None:
    if not path_str:
        return
    try:
        p = Path(path_str)
        if p.exists() and p.is_file():
            p.unlink()
    except OSError:
        pass


class Database:
    """Manages guild settings, curse words, auto-reply rules, and word counters."""

    def __init__(self, db_path: str = DATABASE_PATH):
        self.db_path = db_path

    async def initialize(self) -> None:
        """Create all tables and indexes if they do not exist."""
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS guild_settings (
                    guild_id INTEGER PRIMARY KEY,
                    auto_reply_enabled INTEGER NOT NULL DEFAULT 1,
                    curse_counter_enabled INTEGER NOT NULL DEFAULT 1,
                    curse_match_mode TEXT NOT NULL DEFAULT 'word',
                    reply_as_embed INTEGER NOT NULL DEFAULT 1,
                    delete_trigger_message INTEGER NOT NULL DEFAULT 0,
                    default_reply_text TEXT NOT NULL DEFAULT '',
                    default_reply_media_url TEXT NOT NULL DEFAULT '',
                    default_reply_media_path TEXT NOT NULL DEFAULT ''
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS curse_words (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    word TEXT NOT NULL,
                    reply_text TEXT NOT NULL DEFAULT '',
                    reply_media_url TEXT NOT NULL DEFAULT '',
                    reply_media_path TEXT NOT NULL DEFAULT '',
                    added_by INTEGER NOT NULL,
                    added_at TEXT NOT NULL,
                    UNIQUE(guild_id, word)
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS auto_replies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    triggers TEXT NOT NULL,
                    match_mode TEXT NOT NULL DEFAULT 'word',
                    reply_text TEXT NOT NULL DEFAULT '',
                    reply_media_url TEXT NOT NULL DEFAULT '',
                    reply_media_path TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_by INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS word_counts (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    user_name TEXT NOT NULL,
                    word TEXT NOT NULL,
                    count INTEGER NOT NULL DEFAULT 0,
                    last_used TEXT NOT NULL,
                    PRIMARY KEY (guild_id, user_id, word)
                )
                """
            )
            await db.execute(
                """
                CREATE TABLE IF NOT EXISTS curse_word_groups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    guild_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    words TEXT NOT NULL,
                    reply_text TEXT NOT NULL DEFAULT '',
                    reply_media_url TEXT NOT NULL DEFAULT '',
                    reply_media_path TEXT NOT NULL DEFAULT '',
                    created_by INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_curse_words_guild ON curse_words(guild_id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_curse_groups_guild ON curse_word_groups(guild_id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_auto_replies_guild ON auto_replies(guild_id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_word_counts_guild ON word_counts(guild_id)"
            )
            await db.execute(
                "CREATE INDEX IF NOT EXISTS idx_word_counts_user ON word_counts(guild_id, user_id)"
            )
            await db.commit()

    # ── Guild Settings ──────────────────────────────────────────────────────

    async def get_settings(self, guild_id: int) -> Dict:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            await db.execute(
                "INSERT OR IGNORE INTO guild_settings (guild_id, default_reply_text) VALUES (?, ?)",
                (guild_id, DEFAULT_REPLY_TEXT),
            )
            await db.commit()
            async with db.execute(
                "SELECT * FROM guild_settings WHERE guild_id = ?", (guild_id,)
            ) as cursor:
                row = await cursor.fetchone()
                return dict(row)

    async def update_settings(self, guild_id: int, **kwargs) -> Dict:
        allowed = {
            "auto_reply_enabled",
            "curse_counter_enabled",
            "curse_match_mode",
            "reply_as_embed",
            "delete_trigger_message",
            "default_reply_text",
            "default_reply_media_url",
            "default_reply_media_path",
        }
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        current = await self.get_settings(guild_id)
        if not updates:
            return current

        # Clean up previous uploaded file if replacing/clearing it
        if "default_reply_media_path" in updates:
            old_path = current.get("default_reply_media_path", "")
            new_path = updates["default_reply_media_path"] or ""
            if old_path and old_path != new_path:
                _safe_unlink(old_path)

        cols = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [guild_id]
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                f"UPDATE guild_settings SET {cols} WHERE guild_id = ?", params
            )
            await db.commit()
        return await self.get_settings(guild_id)

    async def toggle_setting(self, guild_id: int, field: str) -> bool:
        settings = await self.get_settings(guild_id)
        if field == "curse_match_mode":
            new_val = "contains" if settings["curse_match_mode"] == "word" else "word"
            await self.update_settings(guild_id, curse_match_mode=new_val)
            return new_val == "word"
        new_val = 0 if settings.get(field) else 1
        await self.update_settings(guild_id, **{field: new_val})
        return bool(new_val)

    # ── Curse Words ─────────────────────────────────────────────────────────

    async def add_curse_words(
        self, guild_id: int, raw_words: str, added_by: int
    ) -> Tuple[List[str], List[str]]:
        """Add one or more curse words. Returns (added, already_existed)."""
        words = parse_word_list(raw_words)
        if not words:
            return [], []

        added: List[str] = []
        existing: List[str] = []
        now = _utcnow_iso()
        async with aiosqlite.connect(self.db_path) as db:
            for word in words:
                cursor = await db.execute(
                    """
                    INSERT OR IGNORE INTO curse_words (guild_id, word, added_by, added_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (guild_id, word, added_by, now),
                )
                if cursor.rowcount > 0:
                    added.append(word)
                else:
                    existing.append(word)
            await db.commit()
        return added, existing

    async def remove_curse_word(self, guild_id: int, word: str) -> bool:
        norm = normalize_word(word)
        if not norm:
            return False
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT reply_media_path FROM curse_words WHERE guild_id = ? AND word = ?",
                (guild_id, norm),
            ) as cursor:
                row = await cursor.fetchone()
            if not row:
                return False
            _safe_unlink(row["reply_media_path"])
            await db.execute(
                "DELETE FROM curse_words WHERE guild_id = ? AND word = ?",
                (guild_id, norm),
            )
            await db.commit()
        return True

    async def get_curse_words(self, guild_id: int) -> List[Dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM curse_words WHERE guild_id = ? ORDER BY word ASC",
                (guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def set_curse_word_reply(
        self,
        guild_id: int,
        word: str,
        reply_text: str,
        reply_media_url: str = "",
        reply_media_path: Optional[str] = None,
    ) -> bool:
        norm = normalize_word(word)
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, reply_media_path FROM curse_words WHERE guild_id = ? AND word = ?",
                (guild_id, norm),
            ) as cursor:
                row = await cursor.fetchone()
            if not row:
                return False

            if reply_media_path is not None:
                old_path = row["reply_media_path"] or ""
                if old_path and old_path != reply_media_path:
                    _safe_unlink(old_path)
                new_path = reply_media_path
            else:
                new_path = row["reply_media_path"] or ""

            await db.execute(
                """
                UPDATE curse_words
                SET reply_text = ?, reply_media_url = ?, reply_media_path = ?
                WHERE id = ?
                """,
                (reply_text.strip(), reply_media_url.strip(), new_path, row["id"]),
            )
            await db.commit()
        return True

    async def upsert_curse_word(
        self,
        guild_id: int,
        word: str,
        reply_text: str,
        added_by: int,
        reply_media_url: Optional[str] = None,
        reply_media_path: Optional[str] = None,
        old_word: Optional[str] = None,
    ) -> bool:
        """Create or update a single curse word with optional reply text and media.

        Returns True if created new, False if updated existing.
        If `old_word` is provided and differs from `word`, renames the existing entry.
        """
        norm = normalize_word(word)
        if not norm:
            raise ValueError("Word cannot be empty.")

        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            existing = None
            if old_word:
                old_norm = normalize_word(old_word)
                async with db.execute(
                    "SELECT * FROM curse_words WHERE guild_id = ? AND word = ?",
                    (guild_id, old_norm),
                ) as cursor:
                    existing = await cursor.fetchone()
            if existing is None:
                async with db.execute(
                    "SELECT * FROM curse_words WHERE guild_id = ? AND word = ?",
                    (guild_id, norm),
                ) as cursor:
                    existing = await cursor.fetchone()

            if existing is not None:
                new_url = (
                    reply_media_url.strip()
                    if reply_media_url is not None
                    else (existing["reply_media_url"] or "")
                )
                if reply_media_path is not None:
                    old_path = existing["reply_media_path"] or ""
                    if old_path and old_path != reply_media_path:
                        _safe_unlink(old_path)
                    new_path = reply_media_path
                else:
                    new_path = existing["reply_media_path"] or ""

                # Handle rename collision cleanly
                if existing["word"] != norm:
                    await db.execute(
                        "DELETE FROM curse_words WHERE guild_id = ? AND word = ? AND id != ?",
                        (guild_id, norm, existing["id"]),
                    )

                await db.execute(
                    """
                    UPDATE curse_words
                    SET word = ?, reply_text = ?, reply_media_url = ?, reply_media_path = ?
                    WHERE id = ?
                    """,
                    (norm, reply_text.strip(), new_url, new_path, existing["id"]),
                )
                await db.commit()
                return False

            await db.execute(
                """
                INSERT INTO curse_words
                (guild_id, word, reply_text, reply_media_url, reply_media_path, added_by, added_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    norm,
                    reply_text.strip(),
                    (reply_media_url or "").strip(),
                    reply_media_path or "",
                    added_by,
                    _utcnow_iso(),
                ),
            )
            await db.commit()
            return True

    async def clear_curse_words(self, guild_id: int) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT reply_media_path FROM curse_words WHERE guild_id = ?",
                (guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()
            for row in rows:
                _safe_unlink(row["reply_media_path"])
            cursor = await db.execute(
                "DELETE FROM curse_words WHERE guild_id = ?", (guild_id,)
            )
            await db.commit()
            return cursor.rowcount

    # ── Curse Word Groups (shared reply for a bunch of words) ───────────────

    async def create_curse_group(
        self,
        guild_id: int,
        name: str,
        words: str,
        reply_text: str,
        created_by: int,
        reply_media_url: str = "",
        reply_media_path: str = "",
    ) -> int:
        cleaned_words = ", ".join(parse_word_list(words))
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                INSERT INTO curse_word_groups
                (guild_id, name, words, reply_text, reply_media_url, reply_media_path, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    guild_id,
                    name.strip()[:80] or "Unnamed Group",
                    cleaned_words,
                    reply_text.strip(),
                    reply_media_url.strip(),
                    reply_media_path,
                    created_by,
                    _utcnow_iso(),
                ),
            )
            await db.commit()
            return cursor.lastrowid

    async def get_curse_groups(self, guild_id: int) -> List[Dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM curse_word_groups WHERE guild_id = ? ORDER BY id ASC",
                (guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def get_curse_group(self, guild_id: int, group_id: int) -> Optional[Dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM curse_word_groups WHERE guild_id = ? AND id = ?",
                (guild_id, group_id),
            ) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def update_curse_group(
        self, guild_id: int, group_id: int, **kwargs
    ) -> Optional[Dict]:
        group = await self.get_curse_group(guild_id, group_id)
        if not group:
            return None
        allowed = {
            "name",
            "words",
            "reply_text",
            "reply_media_url",
            "reply_media_path",
        }
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if "words" in updates:
            updates["words"] = ", ".join(parse_word_list(updates["words"]))
        if "reply_media_path" in updates:
            old_path = group.get("reply_media_path", "")
            new_path = updates["reply_media_path"] or ""
            if old_path and old_path != new_path:
                _safe_unlink(old_path)
        if not updates:
            return group

        cols = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [guild_id, group_id]
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                f"UPDATE curse_word_groups SET {cols} WHERE guild_id = ? AND id = ?",
                params,
            )
            await db.commit()
        return await self.get_curse_group(guild_id, group_id)

    async def delete_curse_group(self, guild_id: int, group_id: int) -> bool:
        group = await self.get_curse_group(guild_id, group_id)
        if not group:
            return False
        _safe_unlink(group.get("reply_media_path", ""))
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "DELETE FROM curse_word_groups WHERE guild_id = ? AND id = ?",
                (guild_id, group_id),
            )
            await db.commit()
        return True

    # ── Auto-Reply Rules ────────────────────────────────────────────────────

    async def create_rule(
        self,
        guild_id: int,
        name: str,
        triggers: str,
        reply_text: str,
        created_by: int,
        match_mode: str = "word",
        reply_media_url: str = "",
        reply_media_path: str = "",
    ) -> int:
        cleaned_triggers = ", ".join(parse_word_list(triggers))
        mode = "contains" if match_mode == "contains" else "word"
        async with aiosqlite.connect(self.db_path) as db:
            cursor = await db.execute(
                """
                INSERT INTO auto_replies
                (guild_id, name, triggers, match_mode, reply_text, reply_media_url, reply_media_path, enabled, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    guild_id,
                    name.strip()[:80] or "Unnamed Rule",
                    cleaned_triggers,
                    mode,
                    reply_text.strip(),
                    reply_media_url.strip(),
                    reply_media_path,
                    created_by,
                    _utcnow_iso(),
                ),
            )
            await db.commit()
            return cursor.lastrowid

    async def get_rules(self, guild_id: int) -> List[Dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM auto_replies WHERE guild_id = ? ORDER BY id ASC",
                (guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def get_rule(self, guild_id: int, rule_id: int) -> Optional[Dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT * FROM auto_replies WHERE guild_id = ? AND id = ?",
                (guild_id, rule_id),
            ) as cursor:
                row = await cursor.fetchone()
                return dict(row) if row else None

    async def update_rule(self, guild_id: int, rule_id: int, **kwargs) -> Optional[Dict]:
        rule = await self.get_rule(guild_id, rule_id)
        if not rule:
            return None
        allowed = {
            "name",
            "triggers",
            "match_mode",
            "reply_text",
            "reply_media_url",
            "reply_media_path",
            "enabled",
        }
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if "triggers" in updates:
            updates["triggers"] = ", ".join(parse_word_list(updates["triggers"]))
        if "reply_media_path" in updates:
            old_path = rule.get("reply_media_path", "")
            new_path = updates["reply_media_path"] or ""
            if old_path and old_path != new_path:
                _safe_unlink(old_path)
        if not updates:
            return rule

        cols = ", ".join(f"{k} = ?" for k in updates)
        params = list(updates.values()) + [guild_id, rule_id]
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                f"UPDATE auto_replies SET {cols} WHERE guild_id = ? AND id = ?", params
            )
            await db.commit()
        return await self.get_rule(guild_id, rule_id)

    async def delete_rule(self, guild_id: int, rule_id: int) -> bool:
        rule = await self.get_rule(guild_id, rule_id)
        if not rule:
            return False
        _safe_unlink(rule.get("reply_media_path", ""))
        async with aiosqlite.connect(self.db_path) as db:
            await db.execute(
                "DELETE FROM auto_replies WHERE guild_id = ? AND id = ?",
                (guild_id, rule_id),
            )
            await db.commit()
        return True

    async def toggle_rule(self, guild_id: int, rule_id: int) -> Optional[bool]:
        rule = await self.get_rule(guild_id, rule_id)
        if not rule:
            return None
        new_val = 0 if rule["enabled"] else 1
        await self.update_rule(guild_id, rule_id, enabled=new_val)
        return bool(new_val)

    # ── Word Counters ───────────────────────────────────────────────────────

    async def increment_word_counts(
        self,
        guild_id: int,
        user_id: int,
        user_name: str,
        hits: Dict[str, int],
    ) -> int:
        """Increment per-word counters for a member and return their new total count."""
        if not hits:
            return await self.get_user_total(guild_id, user_id)

        now = _utcnow_iso()
        async with aiosqlite.connect(self.db_path) as db:
            for word, delta in hits.items():
                await db.execute(
                    """
                    INSERT INTO word_counts (guild_id, user_id, user_name, word, count, last_used)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(guild_id, user_id, word) DO UPDATE SET
                        count = count + excluded.count,
                        user_name = excluded.user_name,
                        last_used = excluded.last_used
                    """,
                    (guild_id, user_id, user_name, normalize_word(word), int(delta), now),
                )
            await db.commit()
            async with db.execute(
                "SELECT COALESCE(SUM(count), 0) FROM word_counts WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ) as cursor:
                row = await cursor.fetchone()
                return int(row[0]) if row else 0

    async def get_user_total(self, guild_id: int, user_id: int) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            async with db.execute(
                "SELECT COALESCE(SUM(count), 0) FROM word_counts WHERE guild_id = ? AND user_id = ?",
                (guild_id, user_id),
            ) as cursor:
                row = await cursor.fetchone()
                return int(row[0]) if row else 0

    async def get_user_breakdown(self, guild_id: int, user_id: int) -> List[Dict]:
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT user_name, word, count, last_used
                FROM word_counts
                WHERE guild_id = ? AND user_id = ?
                ORDER BY count DESC, word ASC
                """,
                (guild_id, user_id),
            ) as cursor:
                rows = await cursor.fetchall()
                return [dict(row) for row in rows]

    async def get_counts_matrix(self, guild_id: int) -> Tuple[List[str], List[Dict]]:
        """Return (all_words_sorted_by_total_desc, member_rows_sorted_by_total_desc).

        Each member row is:
            {"user_id": int, "user_name": str, "total": int, "words": {word: count}}
        """
        async with aiosqlite.connect(self.db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                """
                SELECT user_id, user_name, word, count, last_used
                FROM word_counts
                WHERE guild_id = ? AND count > 0
                """,
                (guild_id,),
            ) as cursor:
                rows = await cursor.fetchall()

        word_totals: Dict[str, int] = {}
        members: Dict[int, Dict] = {}
        for row in rows:
            uid = row["user_id"]
            word = row["word"]
            cnt = int(row["count"])
            word_totals[word] = word_totals.get(word, 0) + cnt
            if uid not in members:
                members[uid] = {
                    "user_id": uid,
                    "user_name": row["user_name"],
                    "last_used": row["last_used"],
                    "total": 0,
                    "words": {},
                }
            elif row["last_used"] > members[uid]["last_used"]:
                members[uid]["user_name"] = row["user_name"]
                members[uid]["last_used"] = row["last_used"]
            members[uid]["words"][word] = cnt
            members[uid]["total"] += cnt

        sorted_words = [
            w for w, _ in sorted(word_totals.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        sorted_members = sorted(
            members.values(), key=lambda m: (-m["total"], m["user_name"].lower())
        )
        return sorted_words, sorted_members

    async def reset_counts(
        self, guild_id: int, user_id: Optional[int] = None
    ) -> int:
        async with aiosqlite.connect(self.db_path) as db:
            if user_id is not None:
                cursor = await db.execute(
                    "DELETE FROM word_counts WHERE guild_id = ? AND user_id = ?",
                    (guild_id, user_id),
                )
            else:
                cursor = await db.execute(
                    "DELETE FROM word_counts WHERE guild_id = ?", (guild_id,)
                )
            await db.commit()
            return cursor.rowcount
