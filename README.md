# Discord Moderation & Auto-Reply Bot

A Discord bot that gives moderators an interactive control panel (`/config`) to:

- Configure **automatic replies** (text + images or GIFs via URL or direct file upload) when members use specific words or phrases
- Manage a server-specific **curse word list**
- Track a **curse word counter table** recording how many times each member has used each tracked word (with pagination and CSV export)

## Features

- **Interactive Mod Panel (`/config`)** — Ephemeral buttons, select menus, and modals directly in Discord
- **Curse Word List (`/cursewords`)** — Add/remove comma-separated words, set a default reply or per-word custom reply + image/GIF
- **Custom Auto-Reply Rules (`/rules`)** — Respond to any word/phrase with text, image/GIF URL (direct links or Tenor/Giphy), or uploaded image/GIF files (up to 8 MB)
- **Match Modes** — Whole-word (`word`) or substring (`contains`) matching
- **Curse Word Counter Table (`/counts`)** — Formatted table per member × word + grand totals, paginated, plus **Export CSV** for moderators
- **Member Breakdown (`/stats @user`)** — Full per-word count table for a single member
- **Placeholders** — `{user}`, `{username}`, `{word}`, `{count}`
- **Per-Server Isolation** — All settings, lists, rules, and counters are scoped by `guild_id` in SQLite

## Setup

### 1. Install Dependencies

```powershell
cd "d:\Discord bot"
uv venv --python 3.11
uv pip install discord.py python-dotenv aiosqlite
```

### 2. Discord Developer Portal Settings

1. Open [Discord Developer Portal](https://discord.com/developers/applications) → your application → **Bot**
2. Enable **Message Content Intent** under Privileged Gateway Intents
3. Under **OAuth2 → URL Generator**:
   - Scopes: `bot`, `applications.commands`
   - Permissions: `View Channels`, `Send Messages`, `Embed Links`, `Attach Files`, `Read Message History` (add `Manage Messages` if using auto-delete)

### 3. Configure `.env`

Copy `env.example` to `.env` and set your `DISCORD_TOKEN`.

### 4. Run

```powershell
.\start_bot.bat
```

Or run directly:

```powershell
.\.venv\Scripts\python.exe main.py
```

> Tip: Global slash commands can take ~1 minute to appear. Set `SYNC_GUILD_ID` in `.env` or run `!sync` as an admin in your server for instant sync.

## Commands

| Command | Access | Description |
|---|---|---|
| `/config` | Mod | Open the interactive Moderator Control Panel |
| `/cursewords add <words>` | Mod | Add one or more comma-separated curse words |
| `/cursewords remove <word>` | Mod | Remove a tracked curse word |
| `/cursewords list` | Mod | View tracked curse words |
| `/cursewords set-reply` | Mod | Set default or per-word reply text & image/GIF (URL or upload) |
| `/rules add` | Mod | Create a custom auto-reply rule (text + image/GIF URL or upload) |
| `/rules list` / `toggle` / `remove` | Mod | Manage custom auto-reply rules |
| `/counts` | Everyone | View the server-wide curse word counter table (Mod: CSV export) |
| `/stats [user]` | Everyone | View a member's full per-word breakdown table |
| `/counts-reset [user]` | Mod | Reset counts for one member or the whole server |
| `/help` | Everyone | Show command summary |
| `!sync` | Admin | Force instant slash-command sync in the current server |

And Deployed to a dc server via
https://fadehost.com/
