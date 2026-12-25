"""Word/phrase matching and input parsing utilities."""
import html as html_lib
from pathlib import Path
import re
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse
import uuid

MAX_UPLOAD_BYTES = 8 * 1024 * 1024  # 8 MB safe bot upload limit

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".gif", ".webp")
DIRECT_IMAGE_HOSTS = (
    "cdn.discordapp.com",
    "media.discordapp.net",
    "media.tenor.com",
    "media1.tenor.com",
    "c.tenor.com",
    "media.giphy.com",
    "i.giphy.com",
    "i.imgur.com",
)
RESOLVABLE_GIF_HOSTS = (
    "tenor.com",
    "www.tenor.com",
    "giphy.com",
    "www.giphy.com",
)
_MEDIA_CACHE: Dict[str, str] = {}
_OG_IMAGE_RE = re.compile(
    r'<meta[^>]+(?:property|name)=["\']og:image["\'][^>]+content=["\']([^"\']+)["\']',
    re.IGNORECASE,
)
_OG_IMAGE_REV_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+(?:property|name)=["\']og:image["\']',
    re.IGNORECASE,
)
_TENOR_GIF_RE = re.compile(
    r'https://media1?\.tenor\.com/[^\s"\'<>]+?\.gif', re.IGNORECASE
)


def normalize_word(word: str) -> str:
    """Normalize a tracked word/phrase for case-insensitive storage."""
    return " ".join(word.strip().lower().split())


def parse_word_list(raw: str) -> List[str]:
    """Parse comma- or newline-separated words into a deduplicated normalized list."""
    seen = set()
    result: List[str] = []
    for part in re.split(r"[,;\n\r]+", raw):
        cleaned = normalize_word(part)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)
    return result


def build_pattern(term: str, match_mode: str = "word") -> re.Pattern:
    """Compile a case-insensitive regex for a word or phrase."""
    escaped = re.escape(term)
    if match_mode == "contains":
        return re.compile(escaped, re.IGNORECASE)
    # Use Unicode word-character lookarounds so symbols/punctuation don't break matching.
    return re.compile(rf"(?<!\w){escaped}(?!\w)", re.IGNORECASE)


def count_term_matches(content: str, terms: Iterable[str], match_mode: str = "word") -> Dict[str, int]:
    """Count occurrences of each term in message content.

    Matches longer terms first so multi-word phrases don't double-count against substrings
    when both share the exact same span (contains/word boundaries respected).
    """
    if not content:
        return {}

    unique_terms = sorted(
        {normalize_word(t) for t in terms if normalize_word(t)},
        key=len,
        reverse=True,
    )
    if not unique_terms:
        return {}

    counts: Dict[str, int] = {}
    for term in unique_terms:
        pattern = build_pattern(term, match_mode)
        hits = len(pattern.findall(content))
        if hits > 0:
            counts[term] = hits
    return counts


def find_matching_rule(
    content: str, rules: List[Dict]
) -> Optional[Tuple[Dict, str]]:
    """Return the first enabled auto-reply rule matching content and the matched term."""
    if not content:
        return None
    for rule in rules:
        if not rule.get("enabled", 1):
            continue
        match_mode = rule.get("match_mode", "word")
        for term in parse_word_list(rule.get("triggers", "")):
            if build_pattern(term, match_mode).search(content):
                return rule, term
    return None


def is_valid_url(value: str) -> bool:
    """Check if a string is a valid http(s) URL."""
    if not value:
        return False
    parsed = urlparse(value.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def is_direct_image_url(value: str) -> bool:
    """Check whether a URL can be placed directly in Discord embed.set_image()."""
    if not is_valid_url(value):
        return False
    parsed = urlparse(value.strip())
    host = parsed.netloc.lower()
    path = parsed.path.lower()
    if path.endswith(IMAGE_EXTENSIONS):
        return True
    if host in DIRECT_IMAGE_HOSTS and not path.endswith((".html", ".htm")):
        return True
    return False


async def resolve_media_url(url: str) -> str:
    """Resolve Tenor/Giphy page URLs to a direct GIF URL for Discord embeds.

    Results are cached in memory so each page URL is fetched at most once.
    Falls back to the original URL if resolution fails.
    """
    cleaned = (url or "").strip()
    if not cleaned or is_direct_image_url(cleaned):
        return cleaned
    if cleaned in _MEDIA_CACHE:
        return _MEDIA_CACHE[cleaned]

    parsed = urlparse(cleaned)
    host = parsed.netloc.lower()
    if host not in RESOLVABLE_GIF_HOSTS:
        return cleaned

    try:
        import aiohttp

        timeout = aiohttp.ClientTimeout(total=6)
        headers = {"User-Agent": "Mozilla/5.0"}
        async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
            async with session.get(cleaned) as resp:
                if resp.status != 200:
                    return cleaned
                body = await resp.text(errors="ignore")

        resolved = ""
        for pat in (_OG_IMAGE_RE, _OG_IMAGE_REV_RE):
            m = pat.search(body)
            if m:
                candidate = html_lib.unescape(m.group(1).strip())
                if is_direct_image_url(candidate):
                    resolved = candidate
                    break
        if not resolved and "tenor.com" in host:
            m = _TENOR_GIF_RE.search(body)
            if m:
                resolved = m.group(0)

        if resolved:
            _MEDIA_CACHE[cleaned] = resolved
            return resolved
    except Exception:
        pass
    return cleaned


async def save_media_attachment(guild_id: int, attachment, uploads_dir: Path) -> str:
    """Validate and save an uploaded image/GIF Discord attachment locally."""
    suffix = Path(attachment.filename).suffix.lower()
    if suffix not in IMAGE_EXTENSIONS:
        raise ValueError(
            f"Unsupported file type `{suffix or 'unknown'}`. "
            f"Allowed: {', '.join(IMAGE_EXTENSIONS)}"
        )
    if attachment.size > MAX_UPLOAD_BYTES:
        raise ValueError("File is too large. Please upload an image/GIF under 8 MB.")

    guild_dir = uploads_dir / str(guild_id)
    guild_dir.mkdir(parents=True, exist_ok=True)
    dest = guild_dir / f"{uuid.uuid4().hex}{suffix}"
    await attachment.save(dest)
    return str(dest)


def render_template(
    template: str,
    user_mention: str,
    user_name: str,
    matched_word: str,
    count: Optional[int] = None,
) -> str:
    """Safely substitute supported placeholders in a reply template."""
    text = template or ""
    replacements = {
        "{user}": user_mention,
        "{username}": user_name,
        "{word}": matched_word,
        "{count}": str(count) if count is not None else "0",
    }
    for key, value in replacements.items():
        text = text.replace(key, value)
    return text
