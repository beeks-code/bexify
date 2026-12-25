"""Discord UI components (Config Panel, Modals with FileUpload, Select Menus, Tables)."""
import csv
import io
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import discord

from config import UPLOADS_DIR
from database import Database
from matcher import is_valid_url, parse_word_list, save_media_attachment


def is_moderator(interaction: discord.Interaction) -> bool:
    """Return True if the user has moderation permissions in the guild."""
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        return False
    perms = interaction.user.guild_permissions
    return perms.administrator or perms.manage_guild or perms.manage_messages


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[: width - 1] + "…"


def _format_media_label(media_url: str, media_path: str) -> str:
    if media_path:
        return f"Uploaded file (`{Path(media_path).name}`)"
    if media_url:
        return f"[Media link]({media_url})"
    return "None"


def _media_badge(media_url: str, media_path: str) -> str:
    if media_path:
        return "File"
    if media_url:
        return "URL"
    return "-"


def _reply_badge(reply_text: str, media_url: str, media_path: str) -> str:
    text = " ".join((reply_text or "").split())
    if text:
        return text
    if media_url or media_path:
        return "(media only)"
    return "(default)"


def _modal_text_field(
    label: str,
    *,
    style: discord.TextStyle = discord.TextStyle.short,
    required: bool = True,
    max_length: int = 200,
    placeholder: Optional[str] = None,
    default: Optional[str] = None,
    description: Optional[str] = None,
) -> Tuple[discord.ui.Label, discord.ui.TextInput]:
    ti = discord.ui.TextInput(
        label=label,
        style=style,
        required=required,
        max_length=max_length,
        placeholder=placeholder,
        default=default or None,
    )
    lbl = discord.ui.Label(text=label, description=description, component=ti)
    return lbl, ti


def _modal_upload_field(
    label: str = "Upload Image / GIF (optional)",
    description: str = "Attach PNG/JPG/GIF/WEBP (max 8 MB). Overrides URL if attached.",
) -> Tuple[discord.ui.Label, discord.ui.FileUpload]:
    fu = discord.ui.FileUpload(required=False, max_values=1)
    lbl = discord.ui.Label(text=label, description=description, component=fu)
    return lbl, fu


async def _extract_uploaded_media(
    guild_id: int, upload: discord.ui.FileUpload
) -> Optional[str]:
    """Save the uploaded file from a modal FileUpload if one was attached."""
    files = list(upload.values or [])
    if not files:
        return None
    return await save_media_attachment(guild_id, files[0], UPLOADS_DIR)


# ── Table Formatters ────────────────────────────────────────────────────────


def format_counts_table(
    words: List[str],
    members: List[Dict],
    page: int = 0,
    page_size: int = 12,
) -> Tuple[str, int, int]:
    """Format the per-member curse word counter matrix as a monospace table."""
    if not members:
        return "No curse word usage has been recorded yet.", 0, 1

    total_pages = max(1, (len(members) + page_size - 1) // page_size)
    page = max(0, min(page, total_pages - 1))
    slice_members = members[page * page_size : (page + 1) * page_size]

    max_word_cols = 4
    shown_words = words[:max_word_cols]
    has_other = len(words) > max_word_cols
    other_words = set(words[max_word_cols:])

    name_w = 14
    col_w = 7
    total_w = 5

    headers = [_clip("Member", name_w).ljust(name_w)]
    for w in shown_words:
        headers.append(_clip(w, col_w).rjust(col_w))
    if has_other:
        headers.append("other".rjust(col_w))
    headers.append("Total".rjust(total_w))

    header_line = " | ".join(headers)
    sep_line = "-+-".join(
        [
            "-" * name_w,
            *["-" * col_w for _ in shown_words],
            *(["-" * col_w] if has_other else []),
            "-" * total_w,
        ]
    )

    lines = [header_line, sep_line]
    for m in slice_members:
        row = [_clip(m["user_name"], name_w).ljust(name_w)]
        for w in shown_words:
            row.append(str(m["words"].get(w, 0)).rjust(col_w))
        if has_other:
            other_sum = sum(
                cnt for w, cnt in m["words"].items() if w in other_words
            )
            row.append(str(other_sum).rjust(col_w))
        row.append(str(m["total"]).rjust(total_w))
        lines.append(" | ".join(row))

    grand_cols = ["TOTAL".ljust(name_w)]
    for w in shown_words:
        w_sum = sum(m["words"].get(w, 0) for m in members)
        grand_cols.append(str(w_sum).rjust(col_w))
    if has_other:
        o_sum = sum(
            cnt
            for m in members
            for w, cnt in m["words"].items()
            if w in other_words
        )
        grand_cols.append(str(o_sum).rjust(col_w))
    grand_cols.append(str(sum(m["total"] for m in members)).rjust(total_w))
    lines.append(sep_line)
    lines.append(" | ".join(grand_cols))

    return f"```\n{chr(10).join(lines)}\n```", page, total_pages


def format_user_breakdown_table(user_name: str, rows: List[Dict]) -> str:
    """Format a single member's per-word breakdown as a monospace table."""
    if not rows:
        return f"No flagged words recorded for **{user_name}**."

    word_w = 18
    cnt_w = 5
    date_w = 10

    lines = [
        f"{'Word'.ljust(word_w)} | {'Count'.rjust(cnt_w)} | {'Last Used'.ljust(date_w)}",
        f"{'-' * word_w}-+-{'-' * cnt_w}-+-{'-' * date_w}",
    ]
    total = 0
    for r in rows[:30]:
        total += int(r["count"])
        date_str = str(r.get("last_used", ""))[:10]
        lines.append(
            f"{_clip(r['word'], word_w).ljust(word_w)} | "
            f"{str(r['count']).rjust(cnt_w)} | "
            f"{date_str.ljust(date_w)}"
        )
    if len(rows) > 30:
        extra = sum(int(r["count"]) for r in rows[30:])
        total += extra
        lines.append(
            f"{f'+{len(rows) - 30} more'.ljust(word_w)} | {str(extra).rjust(cnt_w)} | {'—'.ljust(date_w)}"
        )
    lines.append(f"{'-' * word_w}-+-{'-' * cnt_w}-+-{'-' * date_w}")
    lines.append(f"{'TOTAL'.ljust(word_w)} | {str(total).rjust(cnt_w)} | ")
    return f"```\n{chr(10).join(lines)}\n```"


def format_single_words_config_table(words: List[Dict]) -> str:
    """Format single curse words and their replies/media as a monospace table."""
    if not words:
        return "_No single curse words yet. Click **+ Word** to add one._"

    word_w = 12
    reply_w = 24
    media_w = 5
    lines = [
        f"{'Word'.ljust(word_w)} | {'Reply Text'.ljust(reply_w)} | {'Media'.ljust(media_w)}",
        f"{'-' * word_w}-+-{'-' * reply_w}-+-{'-' * media_w}",
    ]
    for w in words[:15]:
        reply = _reply_badge(
            w.get("reply_text", ""),
            w.get("reply_media_url", ""),
            w.get("reply_media_path", ""),
        )
        media = _media_badge(
            w.get("reply_media_url", ""), w.get("reply_media_path", "")
        )
        if not w.get("reply_text") and not w.get("reply_media_url") and not w.get("reply_media_path"):
            media = "def."
        lines.append(
            f"{_clip(w['word'], word_w).ljust(word_w)} | "
            f"{_clip(reply, reply_w).ljust(reply_w)} | "
            f"{media.ljust(media_w)}"
        )
    suffix = f"\n_… +{len(words) - 15} more_" if len(words) > 15 else ""
    return f"```\n{chr(10).join(lines)}\n```{suffix}"


def format_groups_config_table(groups: List[Dict]) -> str:
    """Format curse word groups and their shared replies/media as a monospace table."""
    if not groups:
        return "_No word groups yet. Click **+ Group** to share one reply across multiple words._"

    grp_w = 11
    words_w = 16
    reply_w = 15
    media_w = 5
    lines = [
        f"{'Group'.ljust(grp_w)} | {'Words'.ljust(words_w)} | {'Reply'.ljust(reply_w)} | {'Media'.ljust(media_w)}",
        f"{'-' * grp_w}-+-{'-' * words_w}-+-{'-' * reply_w}-+-{'-' * media_w}",
    ]
    for g in groups[:10]:
        reply = _reply_badge(
            g.get("reply_text", ""),
            g.get("reply_media_url", ""),
            g.get("reply_media_path", ""),
        )
        media = _media_badge(
            g.get("reply_media_url", ""), g.get("reply_media_path", "")
        )
        if not g.get("reply_text") and not g.get("reply_media_url") and not g.get("reply_media_path"):
            media = "def."
        lines.append(
            f"{_clip(g['name'], grp_w).ljust(grp_w)} | "
            f"{_clip(g['words'], words_w).ljust(words_w)} | "
            f"{_clip(reply, reply_w).ljust(reply_w)} | "
            f"{media.ljust(media_w)}"
        )
    suffix = f"\n_… +{len(groups) - 10} more_" if len(groups) > 10 else ""
    return f"```\n{chr(10).join(lines)}\n```{suffix}"


def build_csv_bytes(words: List[str], members: List[Dict]) -> bytes:
    """Build a UTF-8 CSV export of the full server counter matrix."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["user_id", "member_name", *words, "total"])
    for m in members:
        writer.writerow(
            [
                m["user_id"],
                m["user_name"],
                *[m["words"].get(w, 0) for w in words],
                m["total"],
            ]
        )
    return buf.getvalue().encode("utf-8")


# ── Embed Builders ──────────────────────────────────────────────────────────


async def build_config_embed(db: Database, guild: discord.Guild) -> discord.Embed:
    """Build the main Moderator Config Panel embed."""
    settings = await db.get_settings(guild.id)
    curse_words = await db.get_curse_words(guild.id)
    curse_groups = await db.get_curse_groups(guild.id)
    rules = await db.get_rules(guild.id)
    enabled_rules = sum(1 for r in rules if r["enabled"])
    _, members = await db.get_counts_matrix(guild.id)
    total_hits = sum(m["total"] for m in members)

    on = lambda v: "🟢 ON" if v else "🔴 OFF"

    embed = discord.Embed(
        title=f"🛡️ Mod Control Panel — {guild.name}",
        description=(
            "Configure **single curse words** and **curse word groups** with optional "
            "reply text + image/GIF (URL or upload), plus view the member counter table.\n"
            "Placeholders: `{user}`, `{username}`, `{word}`, `{count}`"
        ),
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="System Toggles",
        value=(
            f"Auto-Replies: **{on(settings['auto_reply_enabled'])}**\n"
            f"Curse Counter: **{on(settings['curse_counter_enabled'])}**\n"
            f"Match Mode: **`{settings['curse_match_mode']}`**\n"
            f"Reply Style: **{'Embed' if settings['reply_as_embed'] else 'Plain Text'}**\n"
            f"Delete Trigger Msg: **{on(settings['delete_trigger_message'])}**"
        ),
        inline=True,
    )
    embed.add_field(
        name="Overview",
        value=(
            f"Single Curse Words: **{len(curse_words)}**\n"
            f"Curse Word Groups: **{len(curse_groups)}**\n"
            f"Custom Rules: **{enabled_rules}/{len(rules)} enabled**\n"
            f"Members Logged: **{len(members)}**\n"
            f"Total Flagged Hits: **{total_hits}**"
        ),
        inline=True,
    )

    reply_text = settings["default_reply_text"] or "_(no text — media only)_"
    media_desc = _format_media_label(
        settings["default_reply_media_url"], settings["default_reply_media_path"]
    )
    embed.add_field(
        name="Default Curse-Word Auto-Reply (fallback)",
        value=f"**Text:** {_clip(reply_text, 400)}\n**Image/GIF:** {media_desc}",
        inline=False,
    )
    return embed


async def build_counts_embed(
    db: Database,
    guild: discord.Guild,
    page: int = 0,
    page_size: int = 12,
) -> Tuple[discord.Embed, int, int]:
    """Build the paginated curse word counter table embed."""
    words, members = await db.get_counts_matrix(guild.id)
    table, safe_page, total_pages = format_counts_table(words, members, page, page_size)
    total_hits = sum(m["total"] for m in members)

    embed = discord.Embed(
        title=f"📊 Curse Word Counter — {guild.name}",
        description=table,
        color=discord.Color.orange(),
    )
    footer = f"Page {safe_page + 1}/{total_pages} • {len(members)} member(s) • {total_hits} total hit(s)"
    if len(words) > 4:
        footer += " • Use /stats @user or Export CSV for all columns"
    embed.set_footer(text=footer)
    return embed, safe_page, total_pages


async def build_curse_words_embed(
    db: Database, guild: discord.Guild
) -> discord.Embed:
    """Build the Curse Words config embed showing Single Words & Word Groups tables."""
    words = await db.get_curse_words(guild.id)
    groups = await db.get_curse_groups(guild.id)
    settings = await db.get_settings(guild.id)

    embed = discord.Embed(
        title=f"🤬 Curse Words Config ({len(words)} words, {len(groups)} groups)",
        description=(
            "Every word below (single or inside a group) is counted in the counter table. "
            "Single-word entries override groups if a word is in both.\n"
            "Both **Reply Text** and **Image/GIF** (URL or upload) are optional — "
            "leave both blank to use the default fallback reply."
        ),
        color=discord.Color.red(),
    )
    embed.add_field(
        name=f"Single Words ({len(words)})",
        value=format_single_words_config_table(words)[:1024],
        inline=False,
    )
    embed.add_field(
        name=f"Word Groups — Shared Reply ({len(groups)})",
        value=format_groups_config_table(groups)[:1024],
        inline=False,
    )
    embed.add_field(
        name=f"Default Fallback Reply  •  Match Mode: `{settings['curse_match_mode']}`",
        value=(
            f"**Text:** {_clip(settings['default_reply_text'] or '_(none)_', 250)}\n"
            f"**Image/GIF:** {_format_media_label(settings['default_reply_media_url'], settings['default_reply_media_path'])}"
        ),
        inline=False,
    )
    embed.set_footer(text="Placeholders: {user}, {username}, {word}, {count}")
    return embed


async def build_rules_embed(db: Database, guild: discord.Guild) -> discord.Embed:
    rules = await db.get_rules(guild.id)
    embed = discord.Embed(
        title=f"💬 Custom Auto-Reply Rules ({len(rules)})",
        color=discord.Color.teal(),
    )
    if not rules:
        embed.description = (
            "_No custom rules yet. Click **Add Rule** to respond to any word/phrase "
            "with custom text + image/GIF (not counted in curse counter)._"
        )
        return embed

    lines = []
    for r in rules[:20]:
        status = "🟢" if r["enabled"] else "🔴"
        media_tag = (
            " 🖼️"
            if (r["reply_media_url"] or r["reply_media_path"])
            else ""
        )
        triggers_preview = _clip(r["triggers"], 50)
        lines.append(
            f"{status} **#{r['id']} {r['name']}** (`{r['match_mode']}`){media_tag}\n"
            f"   Triggers: `{triggers_preview}`"
        )
    if len(rules) > 20:
        lines.append(f"… and **{len(rules) - 20}** more")
    embed.description = "\n".join(lines)
    return embed


# ── Modals (all using Label + native FileUpload for images/GIFs) ────────────


class DefaultReplyModal(discord.ui.Modal, title="Edit Default Curse-Word Reply"):
    def __init__(self, db: Database, settings: Dict):
        super().__init__()
        self.db = db
        lbl_t, self.reply_text = _modal_text_field(
            "Reply Text (optional)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
            placeholder="Hey {user}, watch your language! (Count: {count})",
            default=settings.get("default_reply_text", ""),
        )
        lbl_u, self.media_url = _modal_text_field(
            "Image / GIF URL (optional)",
            required=False,
            max_length=500,
            placeholder="https://tenor.com/view/... or direct .gif/.png URL",
            default=settings.get("default_reply_media_url", ""),
        )
        lbl_f, self.media_upload = _modal_upload_field()
        self.add_item(lbl_t)
        self.add_item(lbl_u)
        self.add_item(lbl_f)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Moderator permissions required.", ephemeral=True
            )
            return
        url = self.media_url.value.strip()
        if url and not is_valid_url(url):
            await interaction.response.send_message(
                "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
                ephemeral=True,
            )
            return
        try:
            uploaded_path = await _extract_uploaded_media(
                interaction.guild.id, self.media_upload
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        updates = {"default_reply_text": self.reply_text.value.strip()}
        if uploaded_path is not None:
            updates["default_reply_media_url"] = ""
            updates["default_reply_media_path"] = uploaded_path
        elif url:
            updates["default_reply_media_url"] = url
            updates["default_reply_media_path"] = ""
        else:
            updates["default_reply_media_url"] = ""

        await self.db.update_settings(interaction.guild.id, **updates)
        embed = await build_config_embed(self.db, interaction.guild)
        await interaction.response.edit_message(
            embed=embed, view=ConfigPanelView(self.db, interaction.guild.id)
        )


class SingleCurseWordModal(discord.ui.Modal):
    """Add or edit a single curse word with optional reply text and optional image/GIF."""

    def __init__(self, db: Database, existing_word: Optional[Dict] = None):
        title = "Edit Curse Word" if existing_word else "Add Single Curse Word"
        super().__init__(title=title)
        self.db = db
        self.existing_word = existing_word

        lbl_w, self.word_input = _modal_text_field(
            "Curse Word",
            required=True,
            max_length=80,
            placeholder="e.g. badword",
            default=existing_word["word"] if existing_word else "",
        )
        lbl_t, self.reply_text = _modal_text_field(
            "Reply Text (optional)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
            placeholder="Leave blank for media-only (or default if no media)",
            default=existing_word.get("reply_text", "") if existing_word else "",
        )
        lbl_u, self.media_url = _modal_text_field(
            "Image / GIF URL (optional)",
            required=False,
            max_length=500,
            placeholder="https://tenor.com/view/... or direct .gif/.png URL",
            default=existing_word.get("reply_media_url", "") if existing_word else "",
        )
        lbl_f, self.media_upload = _modal_upload_field()
        self.add_item(lbl_w)
        self.add_item(lbl_t)
        self.add_item(lbl_u)
        self.add_item(lbl_f)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Moderator permissions required.", ephemeral=True
            )
            return
        word = self.word_input.value.strip().lower()
        if not word:
            await interaction.response.send_message(
                "❌ Please enter a word.", ephemeral=True
            )
            return
        url = self.media_url.value.strip()
        if url and not is_valid_url(url):
            await interaction.response.send_message(
                "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
                ephemeral=True,
            )
            return
        try:
            uploaded_path = await _extract_uploaded_media(
                interaction.guild.id, self.media_upload
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        if uploaded_path is not None:
            new_url, new_path = "", uploaded_path
        elif url:
            new_url, new_path = url, ""
        else:
            new_url, new_path = "", None

        old_word = self.existing_word["word"] if self.existing_word else None
        created = await self.db.upsert_curse_word(
            guild_id=interaction.guild.id,
            word=word,
            reply_text=self.reply_text.value.strip(),
            added_by=interaction.user.id,
            reply_media_url=new_url,
            reply_media_path=new_path,
            old_word=old_word,
        )
        embed = await build_curse_words_embed(self.db, interaction.guild)
        view = await CurseWordsView.create(self.db, interaction.guild.id)
        action = "Added" if created else "Updated"
        await interaction.response.edit_message(
            content=f"✅ {action} curse word **`{word}`**.",
            embed=embed,
            view=view,
        )


class CurseGroupModal(discord.ui.Modal):
    """Add or edit a group of curse words sharing the same optional reply & media."""

    def __init__(self, db: Database, existing_group: Optional[Dict] = None):
        title = "Edit Curse Word Group" if existing_group else "Add Curse Word Group"
        super().__init__(title=title)
        self.db = db
        self.existing_group = existing_group

        lbl_n, self.name_input = _modal_text_field(
            "Group Name",
            required=True,
            max_length=80,
            placeholder="e.g. Heavy Curses",
            default=existing_group["name"] if existing_group else "",
        )
        lbl_w, self.words_input = _modal_text_field(
            "Curse Words (comma or newline list)",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=1000,
            placeholder="word1, word2, phrase three\nword4",
            default=existing_group["words"] if existing_group else "",
        )
        lbl_t, self.reply_text = _modal_text_field(
            "Shared Reply Text (optional)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
            placeholder="Same reply for every word in this group (optional)",
            default=existing_group.get("reply_text", "") if existing_group else "",
        )
        lbl_u, self.media_url = _modal_text_field(
            "Shared Image / GIF URL (optional)",
            required=False,
            max_length=500,
            placeholder="https://tenor.com/view/... or direct .gif/.png URL",
            default=existing_group.get("reply_media_url", "") if existing_group else "",
        )
        lbl_f, self.media_upload = _modal_upload_field()
        self.add_item(lbl_n)
        self.add_item(lbl_w)
        self.add_item(lbl_t)
        self.add_item(lbl_u)
        self.add_item(lbl_f)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Moderator permissions required.", ephemeral=True
            )
            return
        words = parse_word_list(self.words_input.value)
        if not words:
            await interaction.response.send_message(
                "❌ Please enter at least one curse word.", ephemeral=True
            )
            return
        url = self.media_url.value.strip()
        if url and not is_valid_url(url):
            await interaction.response.send_message(
                "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
                ephemeral=True,
            )
            return
        try:
            uploaded_path = await _extract_uploaded_media(
                interaction.guild.id, self.media_upload
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        if self.existing_group:
            updates = dict(
                name=self.name_input.value.strip(),
                words=", ".join(words),
                reply_text=self.reply_text.value.strip(),
            )
            if uploaded_path is not None:
                updates["reply_media_url"] = ""
                updates["reply_media_path"] = uploaded_path
            elif url:
                updates["reply_media_url"] = url
                updates["reply_media_path"] = ""
            else:
                updates["reply_media_url"] = ""
            await self.db.update_curse_group(
                interaction.guild.id, self.existing_group["id"], **updates
            )
            msg = f"✅ Updated group **`{self.name_input.value.strip()}`** ({len(words)} words)."
        else:
            await self.db.create_curse_group(
                guild_id=interaction.guild.id,
                name=self.name_input.value.strip(),
                words=", ".join(words),
                reply_text=self.reply_text.value.strip(),
                created_by=interaction.user.id,
                reply_media_url="" if uploaded_path else url,
                reply_media_path=uploaded_path or "",
            )
            msg = f"✅ Added group **`{self.name_input.value.strip()}`** ({len(words)} words)."

        embed = await build_curse_words_embed(self.db, interaction.guild)
        view = await CurseWordsView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=msg, embed=embed, view=view)


class RuleModal(discord.ui.Modal):
    """Add or edit a general custom auto-reply rule (not counted in curse counter)."""

    def __init__(self, db: Database, existing_rule: Optional[Dict] = None):
        title = "Edit Auto-Reply Rule" if existing_rule else "Add Auto-Reply Rule"
        super().__init__(title=title)
        self.db = db
        self.existing_rule = existing_rule

        lbl_n, self.name_input = _modal_text_field(
            "Rule Name",
            required=True,
            max_length=80,
            placeholder="e.g. Bonk GIF Reaction",
            default=existing_rule["name"] if existing_rule else "",
        )
        lbl_tr, self.triggers_input = _modal_text_field(
            "Trigger Words (comma/newline separated)",
            style=discord.TextStyle.paragraph,
            required=True,
            max_length=800,
            placeholder="word1, phrase two, word3",
            default=existing_rule["triggers"] if existing_rule else "",
        )
        lbl_r, self.reply_text_input = _modal_text_field(
            "Reply Text (optional)",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=1000,
            placeholder="Chill out {user}!",
            default=existing_rule.get("reply_text", "") if existing_rule else "",
        )
        lbl_u, self.media_url_input = _modal_text_field(
            "Image / GIF URL (optional)",
            required=False,
            max_length=500,
            placeholder="https://tenor.com/view/... or direct .gif/.png URL",
            default=existing_rule.get("reply_media_url", "") if existing_rule else "",
        )
        lbl_f, self.media_upload = _modal_upload_field()
        self.add_item(lbl_n)
        self.add_item(lbl_tr)
        self.add_item(lbl_r)
        self.add_item(lbl_u)
        self.add_item(lbl_f)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Moderator permissions required.", ephemeral=True
            )
            return
        triggers = parse_word_list(self.triggers_input.value)
        if not triggers:
            await interaction.response.send_message(
                "❌ Please enter at least one trigger word or phrase.",
                ephemeral=True,
            )
            return
        url = self.media_url_input.value.strip()
        if url and not is_valid_url(url):
            await interaction.response.send_message(
                "❌ Invalid image/GIF URL. Use a full `http://` or `https://` link.",
                ephemeral=True,
            )
            return
        try:
            uploaded_path = await _extract_uploaded_media(
                interaction.guild.id, self.media_upload
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

        reply_text = self.reply_text_input.value.strip()
        existing_local = (
            self.existing_rule.get("reply_media_path", "")
            if self.existing_rule
            else ""
        )
        if not reply_text and not url and not uploaded_path and not existing_local:
            await interaction.response.send_message(
                "❌ Provide reply text, an image/GIF URL, or upload a file.",
                ephemeral=True,
            )
            return

        if self.existing_rule:
            kwargs = dict(
                name=self.name_input.value.strip(),
                triggers=", ".join(triggers),
                reply_text=reply_text,
            )
            if uploaded_path is not None:
                kwargs["reply_media_url"] = ""
                kwargs["reply_media_path"] = uploaded_path
            elif url:
                kwargs["reply_media_url"] = url
                kwargs["reply_media_path"] = ""
            else:
                kwargs["reply_media_url"] = ""
            await self.db.update_rule(
                interaction.guild.id, self.existing_rule["id"], **kwargs
            )
            msg = f"✅ Updated rule **#{self.existing_rule['id']}**."
        else:
            rule_id = await self.db.create_rule(
                guild_id=interaction.guild.id,
                name=self.name_input.value.strip(),
                triggers=", ".join(triggers),
                reply_text=reply_text,
                created_by=interaction.user.id,
                match_mode="word",
                reply_media_url="" if uploaded_path else url,
                reply_media_path=uploaded_path or "",
            )
            msg = f"✅ Created rule **#{rule_id}**."

        embed = await build_rules_embed(self.db, interaction.guild)
        view = await RulesView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=msg, embed=embed, view=view)


# ── Views ───────────────────────────────────────────────────────────────────


class ConfigPanelView(discord.ui.View):
    """Main interactive Moderator Control Panel."""

    def __init__(self, db: Database, guild_id: int):
        super().__init__(timeout=300)
        self.db = db
        self.guild_id = guild_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Only moderators can use this control panel.", ephemeral=True
            )
            return False
        return True

    async def _refresh(self, interaction: discord.Interaction) -> None:
        embed = await build_config_embed(self.db, interaction.guild)
        await interaction.response.edit_message(content=None, embed=embed, view=self)

    @discord.ui.button(
        label="Curse Words", style=discord.ButtonStyle.danger, emoji="🤬", row=0
    )
    async def open_curse_words(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = await build_curse_words_embed(self.db, interaction.guild)
        view = await CurseWordsView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=None, embed=embed, view=view)

    @discord.ui.button(
        label="Auto-Reply Rules", style=discord.ButtonStyle.primary, emoji="💬", row=0
    )
    async def open_rules(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = await build_rules_embed(self.db, interaction.guild)
        view = await RulesView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=None, embed=embed, view=view)

    @discord.ui.button(
        label="Default Reply / GIF",
        style=discord.ButtonStyle.secondary,
        emoji="🖼️",
        row=0,
    )
    async def edit_default_reply(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        settings = await self.db.get_settings(interaction.guild.id)
        await interaction.response.send_modal(DefaultReplyModal(self.db, settings))

    @discord.ui.button(
        label="Counter Table", style=discord.ButtonStyle.success, emoji="📊", row=0
    )
    async def view_counts(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed, page, total_pages = await build_counts_embed(
            self.db, interaction.guild, page=0
        )
        view = CountsTableView(
            self.db,
            interaction.guild.id,
            page=page,
            total_pages=total_pages,
            show_back=True,
        )
        await interaction.response.edit_message(content=None, embed=embed, view=view)

    @discord.ui.button(
        label="Toggle Auto-Reply", style=discord.ButtonStyle.secondary, row=1
    )
    async def toggle_auto_reply(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.db.toggle_setting(interaction.guild.id, "auto_reply_enabled")
        await self._refresh(interaction)

    @discord.ui.button(
        label="Toggle Counter", style=discord.ButtonStyle.secondary, row=1
    )
    async def toggle_counter(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.db.toggle_setting(interaction.guild.id, "curse_counter_enabled")
        await self._refresh(interaction)

    @discord.ui.button(
        label="Match: Word/Contains", style=discord.ButtonStyle.secondary, row=1
    )
    async def toggle_match_mode(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.db.toggle_setting(interaction.guild.id, "curse_match_mode")
        await self._refresh(interaction)

    @discord.ui.button(
        label="Style: Embed/Plain", style=discord.ButtonStyle.secondary, row=1
    )
    async def toggle_embed_style(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.db.toggle_setting(interaction.guild.id, "reply_as_embed")
        await self._refresh(interaction)

    @discord.ui.button(
        label="Delete Trigger Msg", style=discord.ButtonStyle.secondary, row=1
    )
    async def toggle_delete_msg(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self.db.toggle_setting(interaction.guild.id, "delete_trigger_message")
        await self._refresh(interaction)


class CurseEntrySelect(discord.ui.Select):
    def __init__(self, words: List[Dict], groups: List[Dict]):
        options: List[discord.SelectOption] = []
        for w in words:
            if len(options) >= 25:
                break
            desc = _reply_badge(
                w.get("reply_text", ""),
                w.get("reply_media_url", ""),
                w.get("reply_media_path", ""),
            )
            media = _media_badge(
                w.get("reply_media_url", ""), w.get("reply_media_path", "")
            )
            options.append(
                discord.SelectOption(
                    label=_clip(f"[Word] {w['word']}", 100),
                    value=f"word:{w['word']}",
                    description=_clip(f"Reply: {desc} | Media: {media}", 100),
                )
            )
        for g in groups:
            if len(options) >= 25:
                break
            cnt = len(parse_word_list(g.get("words", "")))
            desc = _reply_badge(
                g.get("reply_text", ""),
                g.get("reply_media_url", ""),
                g.get("reply_media_path", ""),
            )
            options.append(
                discord.SelectOption(
                    label=_clip(f"[Group] {g['name']} ({cnt} words)", 100),
                    value=f"group:{g['id']}",
                    description=_clip(f"Reply: {desc}", 100),
                )
            )
        super().__init__(
            placeholder="Select a single word or group to edit / delete…",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: CurseWordsView = self.view
        view.selected_key = self.values[0]
        await interaction.response.defer()


class CurseWordsView(discord.ui.View):
    """Manage single curse words (1 word -> reply/GIF) and groups (many words -> 1 reply/GIF)."""

    def __init__(
        self,
        db: Database,
        guild_id: int,
        words: List[Dict],
        groups: List[Dict],
    ):
        super().__init__(timeout=300)
        self.db = db
        self.guild_id = guild_id
        self.words_map = {w["word"]: w for w in words}
        self.groups_map = {g["id"]: g for g in groups}

        if words:
            self.selected_key: Optional[str] = f"word:{words[0]['word']}"
        elif groups:
            self.selected_key = f"group:{groups[0]['id']}"
        else:
            self.selected_key = None

        if words or groups:
            self.add_item(CurseEntrySelect(words, groups))
        else:
            self.edit_entry.disabled = True
            self.clear_media.disabled = True
            self.delete_entry.disabled = True

    @classmethod
    async def create(cls, db: Database, guild_id: int) -> "CurseWordsView":
        words = await db.get_curse_words(guild_id)
        groups = await db.get_curse_groups(guild_id)
        return cls(db, guild_id, words, groups)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Only moderators can manage curse words.", ephemeral=True
            )
            return False
        return True

    def _parse_selected(self) -> Tuple[Optional[str], Optional[str]]:
        if not self.selected_key or ":" not in self.selected_key:
            return None, None
        return tuple(self.selected_key.split(":", 1))  # type: ignore[return-value]

    @discord.ui.button(
        label="+ Word", style=discord.ButtonStyle.success, emoji="➕", row=0
    )
    async def add_word(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(SingleCurseWordModal(self.db))

    @discord.ui.button(
        label="+ Group", style=discord.ButtonStyle.success, emoji="📦", row=0
    )
    async def add_group(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(CurseGroupModal(self.db))

    @discord.ui.button(
        label="Edit", style=discord.ButtonStyle.primary, emoji="✏️", row=0
    )
    async def edit_entry(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        kind, ident = self._parse_selected()
        if kind == "word" and ident in self.words_map:
            await interaction.response.send_modal(
                SingleCurseWordModal(self.db, existing_word=self.words_map[ident])
            )
        elif kind == "group" and ident is not None and int(ident) in self.groups_map:
            await interaction.response.send_modal(
                CurseGroupModal(self.db, existing_group=self.groups_map[int(ident)])
            )
        else:
            await interaction.response.send_message(
                "Select a word or group first.", ephemeral=True
            )

    @discord.ui.button(
        label="Clear Media", style=discord.ButtonStyle.secondary, emoji="🧹", row=0
    )
    async def clear_media(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        kind, ident = self._parse_selected()
        if kind == "word" and ident in self.words_map:
            row = self.words_map[ident]
            await self.db.set_curse_word_reply(
                interaction.guild.id, ident, row.get("reply_text", ""), "", reply_media_path=""
            )
            msg = f"🧹 Cleared media for word `{ident}`."
        elif kind == "group" and ident is not None and int(ident) in self.groups_map:
            gid = int(ident)
            await self.db.update_curse_group(
                interaction.guild.id, gid, reply_media_url="", reply_media_path=""
            )
            msg = f"🧹 Cleared media for group **{self.groups_map[gid]['name']}**."
        else:
            await interaction.response.send_message(
                "Select a word or group first.", ephemeral=True
            )
            return

        embed = await build_curse_words_embed(self.db, interaction.guild)
        new_view = await CurseWordsView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=msg, embed=embed, view=new_view)

    @discord.ui.button(
        label="Delete", style=discord.ButtonStyle.danger, emoji="🗑️", row=0
    )
    async def delete_entry(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        kind, ident = self._parse_selected()
        if kind == "word" and ident is not None:
            removed = await self.db.remove_curse_word(interaction.guild.id, ident)
            msg = f"🗑️ Deleted word `{ident}`." if removed else f"`{ident}` not found."
        elif kind == "group" and ident is not None:
            gid = int(ident)
            gname = self.groups_map.get(gid, {}).get("name", f"#{gid}")
            removed = await self.db.delete_curse_group(interaction.guild.id, gid)
            msg = f"🗑️ Deleted group **{gname}**." if removed else "Group not found."
        else:
            await interaction.response.send_message(
                "Select a word or group first.", ephemeral=True
            )
            return

        embed = await build_curse_words_embed(self.db, interaction.guild)
        new_view = await CurseWordsView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=msg, embed=embed, view=new_view)

    @discord.ui.button(
        label="Default Reply / GIF",
        style=discord.ButtonStyle.secondary,
        emoji="🖼️",
        row=2,
    )
    async def edit_default(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        settings = await self.db.get_settings(interaction.guild.id)
        await interaction.response.send_modal(DefaultReplyModal(self.db, settings))

    @discord.ui.button(
        label="Counter Table", style=discord.ButtonStyle.primary, emoji="📊", row=2
    )
    async def view_counter(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed, page, total_pages = await build_counts_embed(
            self.db, interaction.guild, page=0
        )
        view = CountsTableView(
            self.db,
            interaction.guild.id,
            page=page,
            total_pages=total_pages,
            show_back=True,
        )
        await interaction.response.edit_message(content=None, embed=embed, view=view)

    @discord.ui.button(
        label="Refresh", style=discord.ButtonStyle.secondary, emoji="🔄", row=2
    )
    async def refresh(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = await build_curse_words_embed(self.db, interaction.guild)
        new_view = await CurseWordsView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(content=None, embed=embed, view=new_view)

    @discord.ui.button(
        label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=2
    )
    async def go_back(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = await build_config_embed(self.db, interaction.guild)
        await interaction.response.edit_message(
            content=None,
            embed=embed,
            view=ConfigPanelView(self.db, interaction.guild.id),
        )


class RuleSelect(discord.ui.Select):
    def __init__(self, rules: List[Dict]):
        options = [
            discord.SelectOption(
                label=_clip(f"#{r['id']} {r['name']}", 100),
                value=str(r["id"]),
                description=_clip(
                    f"{'ON' if r['enabled'] else 'OFF'} • {r['match_mode']} • {r['triggers']}",
                    100,
                ),
            )
            for r in rules[:25]
        ]
        super().__init__(
            placeholder="Select an auto-reply rule…",
            min_values=1,
            max_values=1,
            options=options,
            row=1,
        )

    async def callback(self, interaction: discord.Interaction) -> None:
        view: RulesView = self.view
        view.selected_rule_id = int(self.values[0])
        await interaction.response.defer()


class RulesView(discord.ui.View):
    """Manage custom auto-reply rules."""

    def __init__(self, db: Database, guild_id: int, rules: List[Dict]):
        super().__init__(timeout=300)
        self.db = db
        self.guild_id = guild_id
        self.rules_map = {r["id"]: r for r in rules}
        self.selected_rule_id: Optional[int] = rules[0]["id"] if rules else None
        if rules:
            self.add_item(RuleSelect(rules))
        else:
            self.edit_rule.disabled = True
            self.toggle_rule.disabled = True
            self.toggle_mode.disabled = True
            self.delete_rule.disabled = True

    @classmethod
    async def create(cls, db: Database, guild_id: int) -> "RulesView":
        rules = await db.get_rules(guild_id)
        return cls(db, guild_id, rules)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Only moderators can manage auto-reply rules.", ephemeral=True
            )
            return False
        return True

    @discord.ui.button(
        label="Add Rule", style=discord.ButtonStyle.success, emoji="➕", row=0
    )
    async def add_rule(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await interaction.response.send_modal(RuleModal(self.db))

    @discord.ui.button(
        label="Edit Selected", style=discord.ButtonStyle.primary, emoji="✏️", row=0
    )
    async def edit_rule(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        rule = self.rules_map.get(self.selected_rule_id)
        if not rule:
            await interaction.response.send_message(
                "Select a rule first.", ephemeral=True
            )
            return
        await interaction.response.send_modal(RuleModal(self.db, existing_rule=rule))

    @discord.ui.button(
        label="Toggle ON/OFF", style=discord.ButtonStyle.secondary, emoji="🔄", row=0
    )
    async def toggle_rule(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.selected_rule_id is None:
            await interaction.response.send_message(
                "Select a rule first.", ephemeral=True
            )
            return
        state = await self.db.toggle_rule(interaction.guild.id, self.selected_rule_id)
        embed = await build_rules_embed(self.db, interaction.guild)
        new_view = await RulesView.create(self.db, interaction.guild.id)
        status = "enabled" if state else "disabled"
        await interaction.response.edit_message(
            content=f"Rule **#{self.selected_rule_id}** {status}.",
            embed=embed,
            view=new_view,
        )

    @discord.ui.button(
        label="Delete", style=discord.ButtonStyle.danger, emoji="🗑️", row=0
    )
    async def delete_rule(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if self.selected_rule_id is None:
            await interaction.response.send_message(
                "Select a rule first.", ephemeral=True
            )
            return
        deleted = await self.db.delete_rule(interaction.guild.id, self.selected_rule_id)
        embed = await build_rules_embed(self.db, interaction.guild)
        new_view = await RulesView.create(self.db, interaction.guild.id)
        msg = (
            f"Deleted rule **#{self.selected_rule_id}**."
            if deleted
            else "Rule not found."
        )
        await interaction.response.edit_message(content=msg, embed=embed, view=new_view)

    @discord.ui.button(
        label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️", row=0
    )
    async def go_back(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        embed = await build_config_embed(self.db, interaction.guild)
        await interaction.response.edit_message(
            content=None,
            embed=embed,
            view=ConfigPanelView(self.db, interaction.guild.id),
        )

    @discord.ui.button(
        label="Switch Mode: Word/Contains",
        style=discord.ButtonStyle.secondary,
        row=2,
    )
    async def toggle_mode(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        rule = self.rules_map.get(self.selected_rule_id)
        if not rule:
            await interaction.response.send_message(
                "Select a rule first.", ephemeral=True
            )
            return
        new_mode = "contains" if rule["match_mode"] == "word" else "word"
        await self.db.update_rule(interaction.guild.id, rule["id"], match_mode=new_mode)
        embed = await build_rules_embed(self.db, interaction.guild)
        new_view = await RulesView.create(self.db, interaction.guild.id)
        await interaction.response.edit_message(
            content=f"Rule **#{rule['id']}** match mode set to `{new_mode}`.",
            embed=embed,
            view=new_view,
        )


class CountsTableView(discord.ui.View):
    """Paginated counter table with CSV export."""

    def __init__(
        self,
        db: Database,
        guild_id: int,
        page: int = 0,
        total_pages: int = 1,
        show_back: bool = False,
    ):
        super().__init__(timeout=300)
        self.db = db
        self.guild_id = guild_id
        self.page = page
        self.total_pages = total_pages
        self.show_back = show_back
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.prev_page.disabled = self.page <= 0
        self.next_page.disabled = self.page >= self.total_pages - 1
        if not self.show_back and self.go_back in self.children:
            self.remove_item(self.go_back)

    async def _render(self, interaction: discord.Interaction, page: int) -> None:
        embed, safe_page, total_pages = await build_counts_embed(
            self.db, interaction.guild, page=page
        )
        self.page = safe_page
        self.total_pages = total_pages
        self._sync_buttons()
        await interaction.response.edit_message(content=None, embed=embed, view=self)

    @discord.ui.button(label="Prev", style=discord.ButtonStyle.secondary, emoji="◀️")
    async def prev_page(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._render(interaction, self.page - 1)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary, emoji="▶️")
    async def next_page(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._render(interaction, self.page + 1)

    @discord.ui.button(label="Refresh", style=discord.ButtonStyle.primary, emoji="🔄")
    async def refresh(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        await self._render(interaction, self.page)

    @discord.ui.button(
        label="Export CSV", style=discord.ButtonStyle.success, emoji="📥"
    )
    async def export_csv(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Only moderators can export the full CSV.", ephemeral=True
            )
            return
        words, members = await self.db.get_counts_matrix(interaction.guild.id)
        if not members:
            await interaction.response.send_message(
                "No data to export yet.", ephemeral=True
            )
            return
        data = build_csv_bytes(words, members)
        file = discord.File(
            io.BytesIO(data), filename=f"curse_counts_{interaction.guild.id}.csv"
        )
        await interaction.response.send_message(
            f"Exported **{len(members)}** member(s) × **{len(words)}** word(s).",
            file=file,
            ephemeral=True,
        )

    @discord.ui.button(
        label="Back", style=discord.ButtonStyle.secondary, emoji="⬅️"
    )
    async def go_back(
        self, interaction: discord.Interaction, button: discord.ui.Button
    ) -> None:
        if not is_moderator(interaction):
            await interaction.response.send_message(
                "❌ Only moderators can open the config panel.", ephemeral=True
            )
            return
        embed = await build_config_embed(self.db, interaction.guild)
        await interaction.response.edit_message(
            content=None,
            embed=embed,
            view=ConfigPanelView(self.db, interaction.guild.id),
        )
