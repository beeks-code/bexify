"""Discord Moderation Bot — configurable auto-replies (text + images/GIFs) and curse word counter."""
from pathlib import Path
from typing import List, Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands

from config import DISCORD_TOKEN, SYNC_GUILD_ID, UPLOADS_DIR
from database import Database
from matcher import (
    count_term_matches,
    find_matching_rule,
    is_direct_image_url,
    is_valid_url,
    parse_word_list,
    render_template,
    resolve_media_url,
    save_media_attachment,
)
from ui import (
    ConfigPanelView,
    CountsTableView,
    CurseWordsView,
    build_config_embed,
    build_counts_embed,
    build_curse_words_embed,
    build_rules_embed,
    format_user_breakdown_table,
    is_moderator,
)


async def send_configured_reply(
    message: discord.Message,
    text: str,
    media_url: str,
    media_path: str,
    as_embed: bool,
    mention_author: bool = False,
) -> None:
    """Send an auto-reply containing text, an image/GIF URL, and/or an uploaded file."""
    text = (text or "").strip()
    media_url = (media_url or "").strip()
    local_file: Optional[Path] = Path(media_path) if media_path else None
    has_local = local_file is not None and local_file.exists() and local_file.is_file()

    if not text and not media_url and not has_local:
        return

    file_obj: Optional[discord.File] = None
    attachment_name: Optional[str] = None
    if has_local and local_file is not None:
        attachment_name = f"reply{local_file.suffix.lower()}"
        file_obj = discord.File(local_file, filename=attachment_name)

    content: Optional[str] = None
    embed: Optional[discord.Embed] = None

    if media_url and not file_obj:
        media_url = await resolve_media_url(media_url)

    if as_embed and (file_obj or not media_url or is_direct_image_url(media_url)):
        embed = discord.Embed(description=text or None, color=discord.Color.red())
        if file_obj and attachment_name:
            embed.set_image(url=f"attachment://{attachment_name}")
        elif media_url:
            embed.set_image(url=media_url)
    else:
        # Plain message (or unresolved non-direct link) so Discord auto-unfurls the GIF/link.
        parts = [p for p in (text, media_url if not file_obj else "") if p]
        content = "\n".join(parts) if parts else None

    kwargs = {"mention_author": mention_author}
    if content:
        kwargs["content"] = content
    if embed:
        kwargs["embed"] = embed
    if file_obj:
        kwargs["file"] = file_obj

    try:
        await message.reply(**kwargs)
    except (discord.HTTPException, discord.NotFound):
        # Fallback to channel.send if original message was deleted
        kwargs.pop("mention_author", None)
        if has_local and local_file is not None:
            kwargs["file"] = discord.File(local_file, filename=attachment_name)
        await message.channel.send(**kwargs)


class ModBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(
            command_prefix="!",
            intents=intents,
            help_command=None,
        )
        self.db = Database()

    async def setup_hook(self) -> None:
        await self.db.initialize()
        if SYNC_GUILD_ID:
            guild = discord.Object(id=SYNC_GUILD_ID)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            print(f"Synced {len(synced)} command(s) to guild {SYNC_GUILD_ID}.")
        else:
            synced = await self.tree.sync()
            print(f"Synced {len(synced)} global slash command(s).")

    async def on_ready(self) -> None:
        print(f"Logged in as {self.user} (ID: {self.user.id})")
        print(f"Connected to {len(self.guilds)} server(s).")

    async def on_interaction(self, interaction: discord.Interaction) -> None:
        cmd_name = interaction.command.qualified_name if interaction.command else interaction.data
        print(
            f"[Interaction] type={interaction.type.name} user={interaction.user} "
            f"channel={interaction.channel} data={cmd_name}"
        )


bot = ModBot()


def _mod_only():
    async def predicate(interaction: discord.Interaction) -> bool:
        if is_moderator(interaction):
            return True
        raise app_commands.MissingPermissions(["manage_messages"])

    return app_commands.check(predicate)


@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction, error: app_commands.AppCommandError
) -> None:
    print(f"[AppCommandError] user={interaction.user} error={error!r}")
    if isinstance(error, app_commands.MissingPermissions):
        msg = "❌ You need moderator permissions (`Manage Messages`, `Manage Server`, or `Administrator`) to use this command."
    else:
        msg = f"❌ Command error: {error}"

    if interaction.response.is_done():
        await interaction.followup.send(msg, ephemeral=True)
    else:
        await interaction.response.send_message(msg, ephemeral=True)


# ── Events ──────────────────────────────────────────────────────────────────


@bot.event
async def on_message(message: discord.Message) -> None:
    if message.author.bot or message.guild is None:
        return

    # Process prefix helper command (!sync) before moderation checks
    await bot.process_commands(message)

    content = message.content or ""
    if not content:
        return

    guild_id = message.guild.id
    settings = await bot.db.get_settings(guild_id)
    curse_rows = await bot.db.get_curse_words(guild_id)
    group_rows = await bot.db.get_curse_groups(guild_id)
    replied = False
    should_delete = False
    total_count: Optional[int] = None

    # 1. Check tracked curse words (single words + word groups)
    words_by_term = {r["word"]: r for r in curse_rows}
    word_to_group = {}
    for grp in group_rows:
        for term in parse_word_list(grp.get("words", "")):
            word_to_group.setdefault(term, grp)

    all_curse_terms = set(words_by_term.keys()) | set(word_to_group.keys())
    if all_curse_terms:
        hits = count_term_matches(
            content, all_curse_terms, match_mode=settings["curse_match_mode"]
        )
        if hits:
            should_delete = bool(settings["delete_trigger_message"])
            if settings["curse_counter_enabled"]:
                total_count = await bot.db.increment_word_counts(
                    guild_id=guild_id,
                    user_id=message.author.id,
                    user_name=message.author.display_name,
                    hits=hits,
                )
            else:
                total_count = await bot.db.get_user_total(guild_id, message.author.id)

            if settings["auto_reply_enabled"]:
                # Priority: single word (with custom reply/media first) -> word group
                matched_word = None
                entry_cfg = None

                single_hits = [w for w in hits if w in words_by_term]
                if single_hits:
                    matched_word = next(
                        (
                            w
                            for w in single_hits
                            if words_by_term[w]["reply_text"]
                            or words_by_term[w]["reply_media_url"]
                            or words_by_term[w]["reply_media_path"]
                        ),
                        single_hits[0],
                    )
                    entry_cfg = words_by_term[matched_word]
                else:
                    group_hits = [w for w in hits if w in word_to_group]
                    if group_hits:
                        matched_word = next(
                            (
                                w
                                for w in group_hits
                                if word_to_group[w]["reply_text"]
                                or word_to_group[w]["reply_media_url"]
                                or word_to_group[w]["reply_media_path"]
                            ),
                            group_hits[0],
                        )
                        entry_cfg = word_to_group[matched_word]

                if entry_cfg is not None and matched_word is not None:
                    has_custom = bool(
                        entry_cfg["reply_text"]
                        or entry_cfg["reply_media_url"]
                        or entry_cfg["reply_media_path"]
                    )
                    if has_custom:
                        # Respect exact optional fields configured on the word/group
                        raw_text = entry_cfg["reply_text"]
                        media_url = entry_cfg["reply_media_url"]
                        media_path = entry_cfg["reply_media_path"]
                    else:
                        # Both text & media blank -> use server default fallback
                        raw_text = settings["default_reply_text"]
                        media_url = settings["default_reply_media_url"]
                        media_path = settings["default_reply_media_path"]

                    rendered = render_template(
                        raw_text,
                        user_mention=message.author.mention,
                        user_name=message.author.display_name,
                        matched_word=matched_word,
                        count=total_count,
                    )
                    try:
                        await send_configured_reply(
                            message,
                            rendered,
                            media_url,
                            media_path,
                            as_embed=bool(settings["reply_as_embed"]),
                        )
                        replied = True
                    except discord.Forbidden:
                        pass

    # 2. Check custom auto-reply rules (only if curse word reply didn't already fire)
    if settings["auto_reply_enabled"] and not replied:
        rules = await bot.db.get_rules(guild_id)
        match = find_matching_rule(content, rules)
        if match:
            rule, matched_term = match
            if total_count is None:
                total_count = await bot.db.get_user_total(guild_id, message.author.id)
            rendered = render_template(
                rule["reply_text"],
                user_mention=message.author.mention,
                user_name=message.author.display_name,
                matched_word=matched_term,
                count=total_count,
            )
            try:
                await send_configured_reply(
                    message,
                    rendered,
                    rule["reply_media_url"],
                    rule["reply_media_path"],
                    as_embed=bool(settings["reply_as_embed"]),
                )
            except discord.Forbidden:
                pass

    # 3. Optionally delete the message containing a curse word
    if should_delete:
        try:
            await message.delete()
        except (discord.Forbidden, discord.NotFound):
            pass


# ── Prefix Admin Helper ─────────────────────────────────────────────────────


@bot.command(name="sync")
@commands.has_permissions(administrator=True)
async def sync_prefix(ctx: commands.Context) -> None:
    """Force instant slash command sync to the current server."""
    if ctx.guild is None:
        return
    bot.tree.copy_global_to(guild=ctx.guild)
    synced = await bot.tree.sync(guild=ctx.guild)
    await ctx.send(f"✅ Synced **{len(synced)}** slash command(s) to **{ctx.guild.name}**.")


# ── Slash Commands: Control Panel & Help ────────────────────────────────────


@bot.tree.command(
    name="config", description="Open the interactive Moderator Control Panel."
)
@app_commands.guild_only()
@_mod_only()
async def config_cmd(interaction: discord.Interaction) -> None:
    embed = await build_config_embed(bot.db, interaction.guild)
    view = ConfigPanelView(bot.db, interaction.guild.id)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


@bot.tree.command(
    name="cuss-config",
    description="Add/edit a curse word (or comma-separated group) with reply, GIF link, or upload.",
)
@app_commands.guild_only()
@_mod_only()
@app_commands.describe(
    cuss="Word or words separated by comma (e.g. muji OR muji, gedey). Blank opens panel.",
    reply="What to reply (optional; placeholders: {user}, {username}, {word}, {count})",
    gif="GIF / image link (Tenor, Giphy, or direct URL) (optional)",
    media="Upload your own image/GIF if not using a GIF link (optional, max 8 MB)",
    group_name="Optional label when adding multiple comma-separated words",
)
async def cuss_config_cmd(
    interaction: discord.Interaction,
    cuss: Optional[str] = None,
    reply: Optional[str] = None,
    gif: Optional[str] = None,
    media: Optional[discord.Attachment] = None,
    group_name: Optional[str] = None,
) -> None:
    # No arguments -> open the connected Curse Words config panel directly
    if not cuss:
        embed = await build_curse_words_embed(bot.db, interaction.guild)
        view = await CurseWordsView.create(bot.db, interaction.guild.id)
        await interaction.response.send_message(embed=embed, view=view, ephemeral=True)
        return

    parsed_words = parse_word_list(cuss)
    if not parsed_words:
        await interaction.response.send_message(
            "❌ Please provide at least one valid word in `cuss`.", ephemeral=True
        )
        return

    gif_url = (gif or "").strip()
    if gif_url and not is_valid_url(gif_url):
        await interaction.response.send_message(
            "❌ Invalid `gif` URL. Provide a valid `http://` or `https://` link.",
            ephemeral=True,
        )
        return

    saved_path: Optional[str] = None
    note = ""
    if media is not None:
        try:
            saved_path = await save_media_attachment(
                interaction.guild.id, media, UPLOADS_DIR
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
        if gif_url:
            note = " *(uploaded `media` used instead of `gif` link)*"
            gif_url = ""

    reply_text = (reply or "").strip()

    if len(parsed_words) == 1:
        word = parsed_words[0]
        created = await bot.db.upsert_curse_word(
            guild_id=interaction.guild.id,
            word=word,
            reply_text=reply_text,
            added_by=interaction.user.id,
            reply_media_url=gif_url,
            reply_media_path=saved_path,
        )
        action = "Added" if created else "Updated"
        summary = f"✅ {action} curse word **`{word}`**.{note}"
    else:
        label = (group_name or "").strip()
        if not label:
            preview = ", ".join(parsed_words[:3])
            if len(parsed_words) > 3:
                preview += "…"
            label = f"Group ({preview})"
        gid = await bot.db.create_curse_group(
            guild_id=interaction.guild.id,
            name=label[:80],
            words=", ".join(parsed_words),
            reply_text=reply_text,
            created_by=interaction.user.id,
            reply_media_url=gif_url,
            reply_media_path=saved_path or "",
        )
        summary = (
            f"✅ Added curse group **#{gid} {label}** "
            f"({len(parsed_words)} words sharing this reply).{note}"
        )

    embed = await build_curse_words_embed(bot.db, interaction.guild)
    view = await CurseWordsView.create(bot.db, interaction.guild.id)
    await interaction.response.send_message(
        content=summary, embed=embed, view=view, ephemeral=True
    )


@bot.tree.command(name="help", description="Show available bot commands and usage.")
async def help_cmd(interaction: discord.Interaction) -> None:
    embed = discord.Embed(
        title="🛡️ Moderation & Auto-Reply Bot",
        description="Automatically replies to configured words (with text + images/GIFs) and tracks curse word usage per member.",
        color=discord.Color.blurple(),
    )
    embed.add_field(
        name="Moderator Commands",
        value=(
            "`/config` — Open the interactive control panel (toggles, lists, rules, replies)\n"
            "`/cuss-config` — Quick command: `cuss`, `reply`, `gif`, `media` upload (single word or comma-separated group)\n"
            "`/cursewords add <words>` — Add comma-separated curse words\n"
            "`/cursewords remove <word>` — Remove a tracked curse word\n"
            "`/cursewords list` — List all tracked curse words\n"
            "`/cursewords set-reply` — Set default or per-word reply text & image/GIF (URL or upload)\n"
            "`/rules add` — Add a custom auto-reply rule (text + image/GIF URL or upload)\n"
            "`/rules list` / `toggle` / `remove` — Manage custom auto-reply rules\n"
            "`/counts-reset [user]` — Reset counter data for a member or everyone"
        ),
        inline=False,
    )
    embed.add_field(
        name="Stats Commands",
        value=(
            "`/counts` — View the server-wide curse word counter table (with CSV export for mods)\n"
            "`/stats [user]` — View a detailed per-word breakdown table for a member"
        ),
        inline=False,
    )
    embed.add_field(
        name="Reply Placeholders",
        value="`{user}` mention • `{username}` name • `{word}` matched word • `{count}` user's total count",
        inline=False,
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


# ── Slash Commands: Curse Words Group ───────────────────────────────────────

curse_group = app_commands.Group(
    name="cursewords",
    description="Manage the tracked curse word list and auto-reply media.",
    guild_only=True,
)


@curse_group.command(
    name="add", description="Add one or more curse words (comma-separated)."
)
@_mod_only()
@app_commands.describe(words="Single word or comma-separated list, e.g. word1, word2")
async def curse_add(interaction: discord.Interaction, words: str) -> None:
    added, existing = await bot.db.add_curse_words(
        interaction.guild.id, words, interaction.user.id
    )
    parts = []
    if added:
        parts.append(f"✅ Added **{len(added)}**: " + ", ".join(f"`{w}`" for w in added[:20]))
    if existing:
        parts.append(
            f"ℹ️ Already tracked ({len(existing)}): "
            + ", ".join(f"`{w}`" for w in existing[:10])
        )
    if not parts:
        parts.append("❌ No valid words provided.")
    await interaction.response.send_message("\n".join(parts), ephemeral=True)


async def curse_word_autocomplete(
    interaction: discord.Interaction, current: str
) -> List[app_commands.Choice[str]]:
    if not interaction.guild:
        return []
    rows = await bot.db.get_curse_words(interaction.guild.id)
    needle = current.lower().strip()
    matches = [r["word"] for r in rows if needle in r["word"]][:25]
    return [app_commands.Choice(name=w, value=w) for w in matches]


@curse_group.command(name="remove", description="Remove a curse word from tracking.")
@_mod_only()
@app_commands.autocomplete(word=curse_word_autocomplete)
async def curse_remove(interaction: discord.Interaction, word: str) -> None:
    removed = await bot.db.remove_curse_word(interaction.guild.id, word)
    if removed:
        await interaction.response.send_message(
            f"🗑️ Removed `{word.lower().strip()}` from the curse word list.",
            ephemeral=True,
        )
    else:
        await interaction.response.send_message(
            f"❌ `{word}` is not in the curse word list.", ephemeral=True
        )


@curse_group.command(name="list", description="View all tracked curse words.")
@_mod_only()
async def curse_list(interaction: discord.Interaction) -> None:
    embed = await build_curse_words_embed(bot.db, interaction.guild)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@curse_group.command(
    name="set-reply",
    description="Set default or per-word auto-reply text and image/GIF (URL or file upload).",
)
@_mod_only()
@app_commands.autocomplete(word=curse_word_autocomplete)
@app_commands.describe(
    text="Reply text (placeholders: {user}, {username}, {word}, {count})",
    media_url="Direct image/GIF URL or Tenor/Giphy link",
    media_file="Upload an image or GIF file from your device (max 8 MB)",
    word="Leave blank to set the default reply for ALL curse words",
    clear_media="Set True to remove any saved image/GIF",
)
async def curse_set_reply(
    interaction: discord.Interaction,
    text: Optional[str] = None,
    media_url: Optional[str] = None,
    media_file: Optional[discord.Attachment] = None,
    word: Optional[str] = None,
    clear_media: bool = False,
) -> None:
    if media_url and not is_valid_url(media_url):
        await interaction.response.send_message(
            "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
            ephemeral=True,
        )
        return

    saved_path: Optional[str] = None
    if media_file is not None:
        try:
            saved_path = await save_media_attachment(
                interaction.guild.id, media_file, UPLOADS_DIR
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

    if word:
        rows = {r["word"]: r for r in await bot.db.get_curse_words(interaction.guild.id)}
        key = word.strip().lower()
        if key not in rows:
            await interaction.response.send_message(
                f"❌ `{key}` is not in your curse word list. Add it first with `/cursewords add`.",
                ephemeral=True,
            )
            return
        row = rows[key]
        new_text = text if text is not None else row["reply_text"]
        if clear_media:
            new_url, new_path = "", ""
        elif saved_path is not None:
            new_url, new_path = "", saved_path
        elif media_url is not None:
            new_url, new_path = media_url.strip(), ""
        else:
            new_url, new_path = row["reply_media_url"], None

        await bot.db.set_curse_word_reply(
            interaction.guild.id, key, new_text, new_url, reply_media_path=new_path
        )
        await interaction.response.send_message(
            f"✅ Updated custom auto-reply for `{key}`.", ephemeral=True
        )
    else:
        settings = await bot.db.get_settings(interaction.guild.id)
        updates = {}
        if text is not None:
            updates["default_reply_text"] = text.strip()
        if clear_media:
            updates["default_reply_media_url"] = ""
            updates["default_reply_media_path"] = ""
        elif saved_path is not None:
            updates["default_reply_media_url"] = ""
            updates["default_reply_media_path"] = saved_path
        elif media_url is not None:
            updates["default_reply_media_url"] = media_url.strip()
            updates["default_reply_media_path"] = ""

        if not updates:
            updates["default_reply_text"] = settings["default_reply_text"]
        await bot.db.update_settings(interaction.guild.id, **updates)
        await interaction.response.send_message(
            "✅ Updated default curse-word auto-reply.", ephemeral=True
        )


@curse_group.command(
    name="add-word",
    description="Add/update a single curse word with optional reply text and image/GIF.",
)
@_mod_only()
@app_commands.describe(
    word="Single curse word",
    reply_text="Optional reply text ({user}, {username}, {word}, {count})",
    media_url="Optional image/GIF URL (Tenor/Giphy or direct link)",
    media_file="Optional uploaded image/GIF file (max 8 MB)",
)
async def curse_add_word(
    interaction: discord.Interaction,
    word: str,
    reply_text: Optional[str] = None,
    media_url: Optional[str] = None,
    media_file: Optional[discord.Attachment] = None,
) -> None:
    if media_url and not is_valid_url(media_url):
        await interaction.response.send_message(
            "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
            ephemeral=True,
        )
        return
    saved_path: Optional[str] = None
    if media_file is not None:
        try:
            saved_path = await save_media_attachment(
                interaction.guild.id, media_file, UPLOADS_DIR
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
    created = await bot.db.upsert_curse_word(
        guild_id=interaction.guild.id,
        word=word,
        reply_text=reply_text or "",
        added_by=interaction.user.id,
        reply_media_url="" if saved_path else (media_url or ""),
        reply_media_path=saved_path,
    )
    action = "Added" if created else "Updated"
    await interaction.response.send_message(
        f"✅ {action} curse word **`{word.strip().lower()}`**.", ephemeral=True
    )


@curse_group.command(
    name="add-group",
    description="Create a group of curse words that share the same optional reply & image/GIF.",
)
@_mod_only()
@app_commands.describe(
    name="Group name (e.g. Heavy Curses)",
    words="Comma-separated list of curse words",
    reply_text="Optional shared reply text ({user}, {username}, {word}, {count})",
    media_url="Optional shared image/GIF URL (Tenor/Giphy or direct link)",
    media_file="Optional shared uploaded image/GIF file (max 8 MB)",
)
async def curse_add_group(
    interaction: discord.Interaction,
    name: str,
    words: str,
    reply_text: Optional[str] = None,
    media_url: Optional[str] = None,
    media_file: Optional[discord.Attachment] = None,
) -> None:
    parsed = parse_word_list(words)
    if not parsed:
        await interaction.response.send_message(
            "❌ Provide at least one curse word.", ephemeral=True
        )
        return
    if media_url and not is_valid_url(media_url):
        await interaction.response.send_message(
            "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
            ephemeral=True,
        )
        return
    saved_path = ""
    if media_file is not None:
        try:
            saved_path = await save_media_attachment(
                interaction.guild.id, media_file, UPLOADS_DIR
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return
    gid = await bot.db.create_curse_group(
        guild_id=interaction.guild.id,
        name=name,
        words=", ".join(parsed),
        reply_text=reply_text or "",
        created_by=interaction.user.id,
        reply_media_url="" if saved_path else (media_url or ""),
        reply_media_path=saved_path,
    )
    await interaction.response.send_message(
        f"✅ Created curse word group **#{gid} {name}** ({len(parsed)} words).",
        ephemeral=True,
    )


bot.tree.add_command(curse_group)


# ── Slash Commands: Custom Auto-Reply Rules Group ───────────────────────────

rules_group = app_commands.Group(
    name="rules",
    description="Manage custom word/phrase auto-reply rules (text + images/GIFs).",
    guild_only=True,
)


@rules_group.command(
    name="add",
    description="Create a custom auto-reply rule with text and/or image/GIF.",
)
@_mod_only()
@app_commands.describe(
    name="Short label for this rule",
    triggers="Trigger word(s) or phrase(s), comma-separated",
    reply_text="Reply message ({user}, {username}, {word}, {count})",
    media_url="Image/GIF URL (or Tenor/Giphy link)",
    media_file="Upload an image/GIF file from your device (max 8 MB)",
    match_mode="'word' matches whole words; 'contains' matches substrings",
)
async def rules_add(
    interaction: discord.Interaction,
    name: str,
    triggers: str,
    reply_text: Optional[str] = None,
    media_url: Optional[str] = None,
    media_file: Optional[discord.Attachment] = None,
    match_mode: Literal["word", "contains"] = "word",
) -> None:
    parsed = parse_word_list(triggers)
    if not parsed:
        await interaction.response.send_message(
            "❌ Provide at least one trigger word or phrase.", ephemeral=True
        )
        return
    if media_url and not is_valid_url(media_url):
        await interaction.response.send_message(
            "❌ Invalid URL. Provide a valid `http://` or `https://` link.",
            ephemeral=True,
        )
        return
    if not (reply_text and reply_text.strip()) and not media_url and not media_file:
        await interaction.response.send_message(
            "❌ Provide `reply_text`, `media_url`, or `media_file`.", ephemeral=True
        )
        return

    saved_path = ""
    if media_file is not None:
        try:
            saved_path = await save_media_attachment(
                interaction.guild.id, media_file, UPLOADS_DIR
            )
        except ValueError as exc:
            await interaction.response.send_message(f"❌ {exc}", ephemeral=True)
            return

    rule_id = await bot.db.create_rule(
        guild_id=interaction.guild.id,
        name=name,
        triggers=", ".join(parsed),
        reply_text=reply_text or "",
        created_by=interaction.user.id,
        match_mode=match_mode,
        reply_media_url="" if saved_path else (media_url or ""),
        reply_media_path=saved_path,
    )
    await interaction.response.send_message(
        f"✅ Created rule **#{rule_id} {name}** matching: "
        + ", ".join(f"`{t}`" for t in parsed[:10]),
        ephemeral=True,
    )


@rules_group.command(name="list", description="List all custom auto-reply rules.")
@_mod_only()
async def rules_list(interaction: discord.Interaction) -> None:
    embed = await build_rules_embed(bot.db, interaction.guild)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@rules_group.command(name="toggle", description="Enable or disable an auto-reply rule.")
@_mod_only()
async def rules_toggle(interaction: discord.Interaction, rule_id: int) -> None:
    state = await bot.db.toggle_rule(interaction.guild.id, rule_id)
    if state is None:
        await interaction.response.send_message(
            f"❌ Rule **#{rule_id}** not found.", ephemeral=True
        )
        return
    status = "enabled 🟢" if state else "disabled 🔴"
    await interaction.response.send_message(
        f"Rule **#{rule_id}** is now {status}.", ephemeral=True
    )


@rules_group.command(name="remove", description="Delete an auto-reply rule.")
@_mod_only()
async def rules_remove(interaction: discord.Interaction, rule_id: int) -> None:
    deleted = await bot.db.delete_rule(interaction.guild.id, rule_id)
    if deleted:
        await interaction.response.send_message(
            f"🗑️ Deleted rule **#{rule_id}**.", ephemeral=True
        )
    else:
        await interaction.response.send_message(
            f"❌ Rule **#{rule_id}** not found.", ephemeral=True
        )


bot.tree.add_command(rules_group)


# ── Slash Commands: Counter Table & Stats ───────────────────────────────────


@bot.tree.command(
    name="counts",
    description="Show the curse word counter table for all members in this server.",
)
@app_commands.guild_only()
async def counts_cmd(interaction: discord.Interaction) -> None:
    embed, page, total_pages = await build_counts_embed(
        bot.db, interaction.guild, page=0
    )
    view = CountsTableView(
        bot.db,
        interaction.guild.id,
        page=page,
        total_pages=total_pages,
        show_back=False,
    )
    await interaction.response.send_message(embed=embed, view=view)


@bot.tree.command(
    name="stats",
    description="Show a detailed curse word breakdown table for a specific member.",
)
@app_commands.guild_only()
@app_commands.describe(user="Member to inspect (defaults to yourself)")
async def stats_cmd(
    interaction: discord.Interaction, user: Optional[discord.Member] = None
) -> None:
    target = user or interaction.user
    rows = await bot.db.get_user_breakdown(interaction.guild.id, target.id)
    table = format_user_breakdown_table(target.display_name, rows)
    embed = discord.Embed(
        title=f"📋 Flagged Word Breakdown — {target.display_name}",
        description=table,
        color=discord.Color.orange(),
    )
    if target.display_avatar:
        embed.set_thumbnail(url=target.display_avatar.url)
    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="counts-reset",
    description="Reset curse word counts for one member or the whole server.",
)
@app_commands.guild_only()
@_mod_only()
@app_commands.describe(user="Leave blank to reset counts for ALL members")
async def counts_reset_cmd(
    interaction: discord.Interaction, user: Optional[discord.Member] = None
) -> None:
    if user:
        await bot.db.reset_counts(interaction.guild.id, user_id=user.id)
        await interaction.response.send_message(
            f"🗑️ Reset curse word counts for **{user.display_name}**.", ephemeral=True
        )
    else:
        await bot.db.reset_counts(interaction.guild.id)
        await interaction.response.send_message(
            "🗑️ Reset curse word counts for **all members** in this server.",
            ephemeral=True,
        )


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
