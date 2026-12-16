"""Umair's Discord auto bot: welcome + anti-spam + moderation + list counter.

Run:  DISCORD_TOKEN=... .venv/bin/python bot.py
Optional env: WELCOME_CHANNEL_ID, COMMAND_PREFIX (default !)
"""
import json
import os
import re
import time
import unicodedata
from datetime import timedelta
from collections import Counter, defaultdict, deque

import discord
from discord.ext import commands

TOKEN = os.environ.get("DISCORD_TOKEN", "")
WELCOME_CHANNEL_ID = int(os.environ.get("WELCOME_CHANNEL_ID", "0") or 0)
PREFIX = os.environ.get("COMMAND_PREFIX", "!")

intents = discord.Intents.default()
intents.members = True            # welcome messages (enable Server Members intent in portal)
intents.message_content = True    # prefix commands + anti-spam (enable Message Content intent)

bot = commands.Bot(command_prefix=commands.when_mentioned_or(PREFIX), intents=intents, help_command=None, proxy=os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY"))

# ---------------- anti-spam state ----------------
msg_times: dict[int, deque] = defaultdict(deque)   # user_id -> timestamps
last_text: dict[int, tuple[str, int]] = {}          # user_id -> (text, repeat count)
INVITE_RE = re.compile(r"(discord\.gg/|discord\.com/invite/)", re.I)
SPAM_LIMIT, SPAM_WINDOW = 5, 5        # 5 messages in 5 seconds = spam
REPEAT_LIMIT = 4                      # same message 4 times in a row = spam


def is_mod(member: discord.Member) -> bool:
    p = member.guild_permissions
    return p.administrator or p.kick_members or p.ban_members or p.moderate_members


STAFF_ROLE_WORDS = ("admin", "ceo", "owner", "mic", "host")


def _is_staff_role_name(name: str) -> bool:
    # NFKC so fancy-font role names (𝗔𝗱𝗺𝗶𝗻, 𝗠𝗶𝗰 𝗛𝗼𝘀𝘁) match too.
    normalized = unicodedata.normalize("NFKC", name).lower()
    return any(word in normalized for word in STAFF_ROLE_WORDS)


def is_staff(member) -> bool:
    """Staff = server owner, administrators, or Admin/CEO/Owner/Mic/Host roles
    (Umair, 2026-12-15)."""
    if not isinstance(member, discord.Member):
        return False
    if member.guild and member.id == member.guild.owner_id:
        return True
    if member.guild_permissions.administrator:
        return True
    return any(_is_staff_role_name(role.name) for role in member.roles)


# ---------------- saved spam words ----------------
SPAM_WORDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spam_words.json")


_SPAM_WORDS_CACHE = None


def _load_spam_words() -> dict:
    # Cached in memory: har message par disk nahi parhna (Umair).
    global _SPAM_WORDS_CACHE
    if _SPAM_WORDS_CACHE is None:
        try:
            with open(SPAM_WORDS_FILE, encoding="utf-8") as f:
                data = json.load(f)
            _SPAM_WORDS_CACHE = data if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            _SPAM_WORDS_CACHE = {}
    return _SPAM_WORDS_CACHE


def _save_spam_words(data: dict) -> None:
    # File sirf add/remove par likhi jati hai.
    global _SPAM_WORDS_CACHE
    _SPAM_WORDS_CACHE = data
    with open(SPAM_WORDS_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def guild_spam_words(guild_id: int) -> list:
    return list(_load_spam_words().get(str(guild_id), []))


def find_spam_word(guild_id: int, content: str):
    text = content.lower()
    for word in guild_spam_words(guild_id):
        if re.search(r"(?<!\w)" + re.escape(word.lower()) + r"(?!\w)", text):
            return word
    return None


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} | prefix commands only, no slash list")
    await bot.change_presence(activity=discord.Game(name=f"{PREFIX}help | moderation"))


# ---------------- welcome ----------------
def welcome_channel(guild: discord.Guild):
    def can_send(ch):
        return isinstance(ch, discord.TextChannel) and ch.permissions_for(guild.me).send_messages

    # Sirf welcome channel mein message (Umair): welcome channel na ho to
    # general/lobby ya kisi aur channel mein koi message nahi.
    if WELCOME_CHANNEL_ID:
        ch = guild.get_channel(WELCOME_CHANNEL_ID)
        if can_send(ch):
            return ch
    for ch in guild.text_channels:
        if "welcome" in ch.name.lower() and can_send(ch):
            return ch
    return None


@bot.event
async def on_member_join(member: discord.Member):
    ch = welcome_channel(member.guild)
    if not ch:
        return
    embed = discord.Embed(
        title="Welcome! 🎉",
        description=f"Hello {member.mention}, welcome to **{member.guild.name}**!\n"
                    f"You are member **#{member.guild.member_count}**. Enjoy your stay!",
        color=discord.Color.green(),
    )
    if member.avatar:
        embed.set_thumbnail(url=member.avatar.url)
    try:
        await ch.send(embed=embed)
    except discord.Forbidden:
        pass


@bot.event
async def on_member_remove(member: discord.Member):
    ch = welcome_channel(member.guild)
    if ch:
        try:
            await ch.send(f"👋 **{member}** left the server.")
        except discord.Forbidden:
            pass


# ---------------- anti-spam ----------------
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    member = message.author
    # Saved spam words apply to everyone, including mods and the owner.
    spam_word = find_spam_word(message.guild.id, message.content)
    if spam_word and not message.content.strip().lower().startswith(
            f"{PREFIX}spamword"):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        warn = await message.channel.send(
            f"⚠️ {member.mention}, no spamming.")
        await warn.delete(delay=2)
        return
    # Staff/hosts repeat call links and @everyone announcements on purpose:
    # anti-spam (fast/repeat/invite) never deletes staff messages.
    if isinstance(member, discord.Member) and not is_mod(member) and not is_staff(member):
        now = time.time()
        times = msg_times[member.id]
        times.append(now)
        while times and now - times[0] > SPAM_WINDOW:
            times.popleft()

        text = message.content.strip().lower()
        prev, count = last_text.get(member.id, ("", 0))
        count = count + 1 if text and text == prev else 1
        last_text[member.id] = (text, count)

        reason = None
        if INVITE_RE.search(message.content):
            reason = "invite links are not allowed"
        elif len(times) > SPAM_LIMIT:
            reason = "sending messages too fast"
        elif count >= REPEAT_LIMIT:
            reason = "repeating the same message"

        if reason:
            try:
                await message.delete()
            except discord.HTTPException:
                pass
            warn = await message.channel.send(
                f"⚠️ {member.mention}, stop spamming ({reason}).")
            await warn.delete(delay=2)
            if len(times) > SPAM_LIMIT + 3:  # heavy spam -> 1 minute timeout
                try:
                    await member.timeout(discord.utils.utcnow() + timedelta(minutes=1),
                                         reason="Auto anti-spam")
                except discord.HTTPException:
                    pass
            return
    # Mention forms: "@Bot count <list>", a plain list, or a reply-mention.
    mention = re.match(rf"^<@!?{bot.user.id}>\s*(.*)$", message.content.strip(), re.S) if bot.user else None
    if not mention:
        # Name form without @: "Enigma 40M list 41" / "Enigma Bot list 41".
        # Only when a command follows the name; just "Enigma" gets no reply,
        # and access stays staff-only below (Umair, 2026-12-16).
        # Bot pehchanta hai apna naam: server mein display name/nickname
        # change ho jaye to naya naam bhi chalega, purana Enigma bhi.
        names = {"enigma", "enigma bot"}
        if bot.user:
            names.add(bot.user.name.lower())
            names.add(bot.user.display_name.lower())
        if message.guild and bot.user:
            me = message.guild.get_member(bot.user.id)
            if me:
                names.add(me.display_name.lower())
                if me.nick:
                    names.add(me.nick.lower())
        alt = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True) if n)
        name_m = re.match(rf"^(?:{alt})[\s,:]+(.+)$",
                          message.content.strip(), re.I | re.S)
        if name_m and (message.reference or re.match(
                r"(?:\d+\s*M\b|list\b|count\b|status\b|gino\b|gin\b)",
                name_m.group(1).strip(), re.I)):
            mention = name_m
    if mention and not is_staff(member):
        return  # mention options are staff-only (Umair, 2026-12-15); no reply
    if mention:
        rest = mention.group(1).strip()
        first = rest.split(None, 1)[0].lower() if rest else ""
        if message.reference and rest and "\n" not in rest and first not in ("count", "gino", "gin") and (
                first in ("status", "player")
                or re.match(r"list\s*#?\s*(?:\d+\s*M\s+)?\d+\s+\S", rest, re.I)
                or (first != "list" and len(rest.split()) <= 3)):
            # Reply to an old list + player name: status straight from that
            # list, even if it was never counted/mentioned before.
            try:
                ref = message.reference.resolved
                if not isinstance(ref, discord.Message):
                    ref = await message.channel.fetch_message(message.reference.message_id)
                if ref and parse_slot_list(ref.content) is not None:
                    ctx = await bot.get_context(message)
                    query = rest.split(None, 1)[1] if first in ("status", "player") and len(rest.split(None, 1)) > 1 else rest
                    await ctx.send(status_from_list_text(ctx, ref.content, query))
                    return
            except Exception as e:  # noqa: BLE001
                print(f"Reply-mention status failed: {type(e).__name__}: {e}", flush=True)
        if (not rest or first in ("count", "list", "gino", "gin")) and message.reference:
            # List was sent first, then the bot was mentioned in a reply to it:
            # count the replied-to list message.
            try:
                ref = message.reference.resolved
                if not isinstance(ref, discord.Message):
                    ref = await message.channel.fetch_message(message.reference.message_id)
                if ref and ref.content.strip():
                    ctx = await bot.get_context(message)
                    await send_list_count(ctx, ref.content)
                    return
            except Exception as e:  # noqa: BLE001
                print(f"Reply-mention count failed: {type(e).__name__}: {e}", flush=True)
        if rest and (first not in bot.all_commands
                     or re.match(r"list\s*#?\s*\d", rest, re.I)):
            ctx = await bot.get_context(message)
            if first in ("status", "player"):
                await send_player_status(ctx, rest.split(None, 1)[1] if len(rest.split(None, 1)) > 1 else "")
                return
            if re.match(r"(?:\d+\s*M\s*)?(?:list\s*#?\s*)?(?:\d+\s*M\s*)?\d+\s+\S", rest, re.I) and "\n" not in rest \
                    and re.match(r"(?:list\b|\d+\s*M\b)", rest, re.I):
                # "@Bot 40M 41 Asif" / "@Bot list 41 Asif" -> player status
                await send_player_status(ctx, rest)
                return
            m_full = re.fullmatch(r"(?:(\d+)\s*M\s*)?(?:list\s*#?\s*)?(?:(\d+)\s*M\s*)?(\d+)", rest, re.I)
            if m_full:
                # "@Bot list 41" / "@Bot list 40M 41" -> whole list back
                await send_full_list(ctx, m_full.group(3),
                                     f"{m_full.group(1) or m_full.group(2)}M" if (m_full.group(1) or m_full.group(2)) else None)
                return
            items = parse_list(rest)
            if first in ("count", "list", "gino", "gin") or len(items) >= 2:
                await send_list_count(ctx, rest)
            elif rest:
                # "@Bot <player name>" -> that player's status in the last list
                await send_player_status(ctx, rest)
            return
    await bot.process_commands(message)


# ---------------- moderation ----------------
@bot.command(help="Kick a member")
@commands.has_permissions(kick_members=True)
async def kick(ctx, member: discord.Member, *, reason: str = "No reason given"):
    await member.kick(reason=reason)
    await ctx.send(f"👢 Kicked **{member}** — {reason}")


@bot.command(help="Ban a member")
@commands.has_permissions(ban_members=True)
async def ban(ctx, member: discord.Member, *, reason: str = "No reason given"):
    await member.ban(reason=reason)
    await ctx.send(f"🔨 Banned **{member}** — {reason}")


@bot.command(help="Unban by user ID")
@commands.has_permissions(ban_members=True)
async def unban(ctx, user_id: str):
    user = await bot.fetch_user(int(user_id))
    await ctx.guild.unban(user)
    await ctx.send(f"✅ Unbanned **{user}**")


@bot.command(help="Timeout (mute) a member for N minutes")
@commands.has_permissions(moderate_members=True)
async def mute(ctx, member: discord.Member, minutes: int = 10, *, reason: str = "No reason given"):
    await member.timeout(discord.utils.utcnow() + timedelta(minutes=minutes), reason=reason)
    await ctx.send(f"🔇 **{member}** muted for {minutes} minutes — {reason}")


@bot.command(help="Remove timeout from a member")
@commands.has_permissions(moderate_members=True)
async def unmute(ctx, member: discord.Member):
    await member.timeout(None)
    await ctx.send(f"🔊 **{member}** unmuted")


@bot.command(help="Delete last N messages in this channel")
@commands.has_permissions(manage_messages=True)
async def clear(ctx, amount: int = 10):
    deleted = await ctx.channel.purge(limit=min(amount, 100) + 1)
    msg = await ctx.send(f"🧹 Deleted {len(deleted) - 1} messages.")
    await msg.delete(delay=4)


@bot.command(help="Set slowmode seconds for this channel (0 = off)")
@commands.has_permissions(manage_channels=True)
async def slowmode(ctx, seconds: int = 0):
    await ctx.channel.edit(slowmode_delay=max(0, min(seconds, 21600)))
    await ctx.send(f"🐌 Slowmode set to {seconds}s")


@bot.command(help="Lock this channel for @everyone")
@commands.has_permissions(manage_channels=True)
async def lock(ctx):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=False)
    await ctx.send("🔒 Channel locked.")


@bot.command(help="Unlock this channel")
@commands.has_permissions(manage_channels=True)
async def unlock(ctx):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=None)
    await ctx.send("🔓 Channel unlocked.")


@bot.group(help="Manage saved spam words", invoke_without_command=True)
async def spamword(ctx):
    await spamword_list.callback(ctx)


@spamword.command(name="add", help="Save a spam word")
async def spamword_add(ctx, *, word: str):
    if not (isinstance(ctx.author, discord.Member) and is_mod(ctx.author)):
        await ctx.send("🚫 Only moderators can use this command.")
        return
    word = word.strip().lower()
    if not word:
        await ctx.send(f"⚠️ Usage: `{PREFIX}spamword add <word>`")
        return
    data = _load_spam_words()
    words = data.setdefault(str(ctx.guild.id), [])
    if word in words:
        await ctx.send(f"ℹ️ Spam word already saved: **{word}**")
        return
    words.append(word)
    _save_spam_words(data)
    await ctx.send(f"✅ Spam word saved: **{word}**")


@spamword.command(name="remove", help="Remove a saved spam word")
async def spamword_remove(ctx, *, word: str):
    if not (isinstance(ctx.author, discord.Member) and is_mod(ctx.author)):
        await ctx.send("🚫 Only moderators can use this command.")
        return
    word = word.strip().lower()
    data = _load_spam_words()
    words = data.get(str(ctx.guild.id), [])
    if word not in words:
        await ctx.send(f"ℹ️ Spam word not found: **{word}**")
        return
    words.remove(word)
    data[str(ctx.guild.id)] = words
    _save_spam_words(data)
    await ctx.send(f"🗑️ Spam word removed: **{word}**")


@spamword.command(name="list", help="List saved spam words")
async def spamword_list(ctx):
    if not (isinstance(ctx.author, discord.Member) and is_mod(ctx.author)):
        await ctx.send("🚫 Only moderators can use this command.")
        return
    words = guild_spam_words(ctx.guild.id)
    if not words:
        await ctx.send("📋 No spam words saved yet.")
        return
    lines = ["📋 **Saved spam words:**"] + [f"{i}. {w}" for i, w in enumerate(words, 1)]
    await ctx.send("\n".join(lines[:60]))


# ---------------- list counter ----------------
# Umair's List Counting Rules:
# 1 line/bullet = 1 item; 2 commas in a line split items; 3 empty lines skipped;
# 4 heading/title not counted; 5 duplicates counted separately; 6 "Total = N" at end;
# 7 duplicate numbers reported; 8 duplicate names with counts;
# 9 numbering continues from the last list (per channel, saved to disk).
STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "list_state.json")
LIST_TYPES = ("40m", "mega", "100m", "gold rush", "500m")  # each type keeps its own numbering
LIST_RESET_SECONDS = 24 * 60 * 60  # after 24h with no list, numbering auto-resets


def _load_state() -> dict:
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state: dict):
    try:
        with open(STATE_FILE, "w") as f:
            json.dump(state, f)
    except OSError:
        pass


def _is_heading(line: str) -> bool:
    t = line.strip()
    if t.startswith("#"):
        return True
    if re.fullmatch(r"\*\*.+\*\*:?", t):        # **Title** or **Title**:
        return True
    if t.endswith(":") and not re.match(r"^\d", t):  # "Members:" style title
        return True
    return False


def _norm(text: str) -> str:
    return unicodedata.normalize("NFKC", text)


def detect_list_type(text: str) -> str:
    head = "\n".join(_norm(text).splitlines()[:5]).lower()
    for t in LIST_TYPES:
        if t in head:
            return t
    return "general"


def detect_format(text: str):
    """Table format from the list top, e.g. 20M/40M/50M/100M/200M/500M.
    Umair: har list ke top par format zaroor likha hota hai, sath M laga hota hai."""
    head = "\n".join(_norm(text).splitlines()[:5])
    m = re.search(r"\b(\d+)\s*M\b", head)
    return f"{m.group(1)}M" if m else None


def detect_start(text: str):
    m = re.search(r"\bstart(?:ing)?\s*(?:from|at|=|:)?\s*(\d+)", text, re.I)
    return int(m.group(1)) if m else None


def parse_list(text: str) -> list[str]:
    """Extract items: lines/bullets, comma-split, headings and empty lines skipped."""
    text = re.sub(r"^(count|list|gino|gin)\b[:\s-]*", "", text.strip(), flags=re.I)
    items = []
    for line in text.splitlines():
        if not line.strip() or _is_heading(line):
            continue
        low = _norm(line).strip().lower().strip("*_ :")
        if low in ("@everyone", "@here") or re.fullmatch(r"list\s*#\s*\d+", low) or \
                re.fullmatch(r"\d{1,2}[-/]\d{1,2}[-/]\d{2,4}", low):
            continue
        if low in LIST_TYPES or re.search(r"\bstart(?:ing)?\s*(?:from|at|=|:)?\s*\d+", low):
            continue
        for part in line.split(","):
            item = re.sub(r"^\s*(?:\d+\s*[.)\-:]\s*|\d+\s+(?=\D)|[-*•]\s*)", "", part).strip()
            item = item.strip("*_ ")
            if item and not _is_heading(item):
                items.append(item)
    return items



SLOT_RE = re.compile(r"^\s*(\d{1,3})\s*([✅❎✔✖])\s*(.*?)\s*$")


def parse_slot_list(text: str):
    """BLITZ-style format: WIN/LOSE sections, numbered slots with ✅/❎, empty slots.
    Returns {'win': [(slot, name)], 'lose': [...]} or None if not this format."""
    sections = {"win": [], "lose": [], "mistakes": []}
    current = None
    found = False
    for raw in text.splitlines():
        line = raw.strip()
        upper = _norm(line).upper()
        m = SLOT_RE.match(line)
        # Heading rule (Umair): NEXT WIN / NEXT LOSE counts whatever comes
        # after it (TABLES, DAYS, anything). Any non-slot WIN/LOSE heading
        # switches the section. Sign rule: ✅ = win, ❎ = lose, heading par
        # bhi aur slot par bhi, taake typing wala heading bhool jaye to bot
        # sign se pehchan le.
        if not m and (re.search(r"\bNEXT\s+LOSE\b|\bLOSE\s+TABLE", upper)
                      or line.startswith(("❎", "✖"))):
            current = "lose"; continue
        if not m and (re.search(r"\bNEXT\s+WIN\b|\bWIN\s+TABLE", upper)
                      or line.startswith(("✅", "✔"))):
            current = "win"; continue
        if m:
            found = True
            name = m.group(3).strip()
            if name:  # empty slot = not counted
                sign_side = "lose" if m.group(2) in "❎✖" else "win"
                # Heading hai to count heading se, sign galat ho to mistake
                # mark karo (Umair). Heading na ho to sign se pehchano.
                side = current or sign_side
                if current and sign_side != current:
                    sections["mistakes"].append(
                        (int(m.group(1)), name, current, m.group(2)))
                sections[side].append((int(m.group(1)), name))
    return sections if found else None



def _players_key(ctx) -> str:
    return f"players:{ctx.guild.id if ctx.guild else 0}:{ctx.channel.id}"


def _save_last_players(ctx, players: dict, list_no=None, text=None):
    """Remember counted lists for status lookups: last 100 lists per format,
    so staff can ask a player's status from an older list by its number.
    Full list text is saved too, so staff can get the whole list back."""
    state = _load_state()
    key = _players_key(ctx)
    entry = {"players": players, "list_no": list_no, "updated": time.time(),
             "text": text, "format": detect_format(text) if text else None}
    old = state.get(key)
    history = []
    if isinstance(old, dict):
        history = old.get("history") or (
            [{"players": old["players"], "list_no": old.get("list_no"),
              "updated": old.get("updated", 0)}] if old.get("players") else [])
    history = [h for h in history if not (
        str(h.get("list_no")) == str(list_no)
        and h.get("format") == entry["format"])]
    history.append({"players": players, "list_no": list_no,
                    "updated": entry["updated"], "text": text,
                    "format": entry["format"]})
    # Last 100 lists per format (Umair), each format saved separately.
    by_format: dict = {}
    for h in history:
        by_format.setdefault(h.get("format"), []).append(h)
    kept = []
    for items in by_format.values():
        kept += items[-100:]
    kept.sort(key=lambda h: h.get("updated", 0))
    entry["history"] = kept
    state[key] = entry
    _save_state(state)


def player_status_text(ctx, name: str) -> str:
    """English status reply for one player from the last counted list."""
    name = name.strip().strip("*_ ")
    if not name:
        return "📋 Mention me with a player name, e.g. `@Bot Nasir`."
    # Optional list number: "@Bot Asif 41" or "@Bot Asif list 41" searches
    # that older list; without a number the last counted list is used.
    want_list = None
    want_format = None
    # "@Bot 40M 41 Asif" / "@Bot list 40M 41 Asif" / "@Bot list 41 Asif"
    m = re.match(r"(?:(\d+)\s*M\s*)?(?:list\s*#?\s*)?(?:(\d+)\s*M\s*)?(\d+)\s+(.+)$", name, re.I) \
        if re.match(r"(?:list\b|\d+\s*M\b)", name, re.I) else None
    if m:
        want_format = f"{m.group(1) or m.group(2)}M" if (m.group(1) or m.group(2)) else None
        want_list, name = m.group(3), m.group(4).strip()
    else:
        m = re.search(r"\s+(?:list\s*#?\s*)?(\d+)\s*$", name, re.I)
        if m:
            want_list = m.group(1)
            name = name[:m.start()].strip()
    if want_list and not want_format:
        want_format = channel_format(ctx)
    state = _load_state()
    entry = state.get(_players_key(ctx))
    if not isinstance(entry, dict) or not entry.get("players"):
        # Fall back to the most recently counted list anywhere in this server,
        # so status also works when asked in a different channel.
        prefix = f"players:{ctx.guild.id if ctx.guild else 0}:"
        candidates = [v for k, v in state.items()
                      if k.startswith(prefix) and isinstance(v, dict) and v.get("players")]
        entry = max(candidates, key=lambda v: v.get("updated", 0), default=None)
    if not isinstance(entry, dict) or not entry.get("players"):
        return "📋 No list has been counted yet. Send a list first, then ask for a player."
    if want_list:
        found = next((h for h in reversed(_all_saved_entries(ctx))
                      if str(h.get("list_no")) == want_list
                      and (not want_format or not h.get("format")
                           or h["format"] == want_format)), None)
        if found is None:
            return (f"❌ List # {want_list} is not saved. "
                    f"I keep the last 100 counted lists per format.")
        entry = found
    players = entry["players"]
    key = _norm(re.sub(r"\s+\d+$", "", name)).lower()
    hit = players.get(key)
    if hit is None:  # unique partial match, e.g. first name only
        matches = [v for k, v in players.items() if key in k]
        hit = matches[0] if len(matches) == 1 else None
    if hit is None:
        where = f"List # {entry.get('list_no')}" if entry.get("list_no") else "the last list"
        return f"❌ **{name}** is not in {where}."
    list_no = entry.get("list_no")
    sides = []
    if hit.get("win"):
        sides.append("On Win")
    if hit.get("lose"):
        sides.append("On Lose")
    lines = [f"List # {list_no}" if list_no else "Last List"]
    lines += hit.get("entries") or [hit["display"]]
    if sides:
        lines.append(f"Status: {' & '.join(sides)}")
    lines.append(f"✅️Win: {hit.get('win', 0)}")
    lines.append(f"❎️Lose: {hit.get('lose', 0)}")
    return "\n".join(lines)


def channel_format(ctx):
    """Format running in this channel, from its last counted list.
    Umair: har format ka alag channel hai; us channel mein sirf wahi format."""
    state = _load_state()
    entry = state.get(_players_key(ctx))
    if isinstance(entry, dict):
        for h in reversed(entry.get("history") or [entry]):
            if h.get("format"):
                return h["format"]
    return None


def _all_saved_entries(ctx):
    state = _load_state()
    prefix = f"players:{ctx.guild.id if ctx.guild else 0}:"
    entries = []
    for k, v in state.items():
        if k.startswith(prefix) and isinstance(v, dict):
            entries += v.get("history") or [v]
    return entries


def saved_list_text(ctx, want: str, fmt=None):
    """Full text of a saved list by number (+format), or None."""
    fmt = fmt or channel_format(ctx)
    for h in reversed(_all_saved_entries(ctx)):
        if str(h.get("list_no")) != str(want) or not h.get("text"):
            continue
        if fmt and h.get("format") and h["format"] != fmt:
            continue
        return h["text"]
    return None


async def _search_channel(channel, want: str, fmt=None):
    async for msg in channel.history(limit=1000):
        if not msg.content or msg.author.bot:
            continue
        found = re.search(r"list\s*#\s*(\d+)", _norm(msg.content), re.I)
        if not found or found.group(1) != want or not parse_slot_list(msg.content):
            continue
        if fmt and detect_format(msg.content) not in (fmt, None):
            continue
        if fmt and detect_format(msg.content) is None:
            continue
        return msg.content
    return None


async def find_list_in_channel(ctx, want: str, fmt=None):
    """Search for an uncounted List #: this channel first (its own format),
    then, when a format is named, the other channels of the server."""
    fmt = fmt or channel_format(ctx)
    try:
        text = await _search_channel(ctx.channel, want, fmt)
        if text:
            return text
        if fmt and ctx.guild:
            for channel in ctx.guild.text_channels:
                if channel.id == ctx.channel.id:
                    continue
                try:
                    text = await _search_channel(channel, want, fmt)
                except Exception:  # noqa: BLE001 - no access to that channel
                    continue
                if text:
                    return text
    except Exception as e:  # noqa: BLE001
        print(f"List history search failed: {type(e).__name__}: {e}", flush=True)
    return None


async def send_full_list(ctx, want: str, fmt=None):
    """@Bot list 41 (no player name): send the whole List # 41 back.
    In a format channel only that format; elsewhere "@Bot list 40M 41"."""
    member = getattr(ctx, "author", None)
    if not is_staff(member):
        return
    text = saved_list_text(ctx, want, fmt)
    if not text:
        text = await find_list_in_channel(ctx, want, fmt)
        if text:
            sections = parse_slot_list(text)
            _save_last_players(ctx, build_players(sections), want, text)
    if not text:
        await ctx.send(f"❌ List # {want} was not found in this channel's "
                       f"recent messages.")
        return
    # Send in chunks under Discord's 2000-character limit, mentions off so
    # the copied @everyone/@here in the list does not ping everyone again.
    chunk = ""
    for line in text.splitlines():
        if len(chunk) + len(line) + 1 > 1900:
            await ctx.send(chunk, allowed_mentions=discord.AllowedMentions.none())
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        await ctx.send(chunk, allowed_mentions=discord.AllowedMentions.none())


async def send_player_status(ctx, name: str):
    # Player status is for server staff only (Umair, 2026-12-15).
    member = getattr(ctx, "author", None)
    if not is_staff(member):
        await ctx.send("🚫 Only server staff can check player status.")
        return
    result = player_status_text(ctx, name)
    m = re.match(r"(?:(\d+)\s*M\s*)?(?:list\s*#?\s*)?(?:(\d+)\s*M\s*)?(\d+)\s+(.+)$", name.strip(), re.I) \
        if re.match(r"(?:list\b|\d+\s*M\b)", name.strip(), re.I) else None
    if m and ("is not saved" in result or "No list has been counted" in result):
        # List was never counted: search channel messages for that List #
        # (this channel's format, or the named format in other channels).
        want = m.group(3)
        fmt = f"{m.group(1) or m.group(2)}M" if (m.group(1) or m.group(2)) else None
        found_text = await find_list_in_channel(ctx, want, fmt)
        if found_text:
            result = status_from_list_text(ctx, found_text, name)
        else:
            result = (f"❌ List # {want} was not found in this channel's "
                      f"recent messages.")
    await ctx.send(result)


def extract_list_heading(text: str) -> list[str]:
    """Copy the exact top heading lines of the given list (Umair: heading
    har list mein different ho sakti hai, bot wahi copy kare jo diya gaya).
    Lines before the first NEXT WIN/LOSE heading or first slot, excluding
    @everyone/@here and List # lines."""
    heading = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        upper = _norm(line).upper()
        if SLOT_RE.match(line) or "NEXT WIN" in upper or "NEXT LOSE" in upper:
            break
        if "@everyone" in line or "@here" in line:
            continue
        if re.search(r"list\s*#\s*\d+", _norm(line), re.I):
            continue
        heading.append(line)
        if len(heading) >= 3:
            break
    return heading


def _weight(name):
    m = re.search(r"\s(\d+)$", name)
    return int(m.group(1)) if m else 1


def build_players(sections) -> dict:
    players = {}
    for side, slots in (("win", sections["win"]), ("lose", sections["lose"])):
        for slot, n in slots:
            base = re.sub(r"\s+\d+$", "", n)
            k = _norm(base).lower()
            p = players.setdefault(k, {"display": base, "positions": [],
                                       "entries": [], "win": 0, "lose": 0})
            p["positions"].append(f"{side.capitalize()} {slot}")
            mark = "✅" if side == "win" else "❎"
            p["entries"].append(f"{slot:02d}{mark} {n}")
            p[side] += _weight(n)
    return players


def status_from_list_text(ctx, text: str, query: str) -> str:
    """Player status straight from a list message (old list reply-mention),
    even if that list was never counted before. Also saves it to history."""
    sections = parse_slot_list(text)
    if sections is None:
        return "❌ That message is not a win/lose list."
    m = re.search(r"list\s*#\s*(\d+)", _norm(text), re.I)
    _save_last_players(ctx, build_players(sections), m.group(1) if m else None, text)
    return player_status_text(ctx, query)


async def send_slot_count(ctx, text: str, sections):
    """Umair's output format (2026-12-14):
    @everyone @here
    List # 19
    75W/75L 🤩🥳🎉🎊
    Equal List 🤩🥳🎉🎊
    Duplicate(s) Found 😳😏🙄🤦‍♂️
    Nasir - On Win 79 & Lose 91
    No duplicate par "No Duplicate Found 🤩🥳🎉🎊" aata hai.
    Trailing number is a multiplier ("Alizy 2" = 2) in both win and lose."""
    win, lose = sections["win"], sections["lose"]

    def weight(name):
        m = re.search(r"\s(\d+)$", name)
        return int(m.group(1)) if m else 1

    win_total = sum(weight(n) for _, n in win)
    lose_total = sum(weight(n) for _, n in lose)

    # Duplicate = same name in 2 places (win+lose, or twice in one side).
    # The trailing number is only counting, never a duplicate by itself.
    positions: dict[str, list[str]] = defaultdict(list)
    display: dict[str, str] = {}
    for side, slots in (("Win", win), ("Lose", lose)):
        for slot, n in slots:
            base = re.sub(r"\s+\d+$", "", n)
            key = _norm(base).lower()
            display.setdefault(key, base)  # original font, as written in the list
            positions[key].append(f"{side} {slot}")
    dup = {k: v for k, v in positions.items() if len(v) > 1}

    def join_positions(v):
        if len(v) == 2:
            return f"{v[0]} & {v[1]}"
        return ", ".join(v[:-1]) + f" & {v[-1]}"

    if win_total == lose_total:
        result_line = "Equal List 🤩🥳🎉🎊"
    elif win_total > lose_total:
        result_line = f"Unequal List 😳😏🙄🤦‍♂️\nWin is more by {win_total - lose_total} 😳😏🙄🤦‍♂️"
    else:
        result_line = f"Unequal List 😳😏🙄🤦‍♂️\nLose is more by {lose_total - win_total} 😳😏🙄🤦‍♂️"

    _m = re.search(r"list\s*#\s*(\d+)", _norm(text), re.I)
    _save_last_players(ctx, build_players(sections), _m.group(1) if _m else None, text)

    lines = extract_list_heading(text) + ["@everyone @here"]
    m = re.search(r"list\s*#\s*(\d+)", _norm(text), re.I)
    if m:
        lines.append(f"List # {m.group(1)}")
    lines.append(f"{win_total}W/{lose_total}L "
                 f"{'🤩🥳🎉🎊' if win_total == lose_total else '😳😏🙄🤦‍♂️'}")
    lines.append(result_line)
    if dup:
        lines.append("Duplicate(s) Found 😳😏🙄🤦‍♂️")
        for k, v in dup.items():
            lines.append(f"{display[k]} - On {join_positions(v)}")
    else:
        lines.append("No Duplicate Found 🤩🥳🎉🎊")
    mistakes = sections.get("mistakes") or []
    if mistakes:
        lines.append(f"Sign Mistake(s) Found: {len(mistakes)} 😳😏🙄🤦‍♂️")
        for slot, name, side, sign in mistakes:
            lines.append(f"{slot:02d}{sign} {name} - On {side.title()}, wrong sign")
    await ctx.send("\n".join(lines))


async def send_list_count(ctx, text: str):
    sections = parse_slot_list(text)
    if sections is not None:
        await send_slot_count(ctx, text, sections)
        return
    items = parse_list(text)
    if not items:
        await ctx.send("📋 Send a list and I will count it. Example:\n`@Bot count` then each name on a new line.")
        return
    state = _load_state()
    list_type = detect_list_type(text)
    key = f"{ctx.guild.id if ctx.guild else 0}:{ctx.channel.id}:{list_type}"
    entry = state.get(key) if isinstance(state.get(key), dict) else {}
    explicit = detect_start(text)
    if explicit is not None:
        start = explicit
    elif entry and time.time() - float(entry.get("updated", 0)) <= LIST_RESET_SECONDS:
        start = int(entry.get("last", 0)) + 1   # Rule 9: continue from last number
    else:
        start = 1                                # 24h guzar gaye / pehli list: reset
    state[key] = {"last": start + len(items) - 1, "updated": time.time()}
    _save_state(state)

    players = {}
    for i, item in enumerate(items):
        base = re.sub(r"\s+\d+$", "", item)
        k = _norm(base).lower()
        p = players.setdefault(k, {"display": base, "positions": [], "entries": [],
                                   "win": 0, "lose": 0})
        p["positions"].append(f"Number {start + i}")
        p["entries"].append(f"{start + i}. {item}")
    _save_last_players(ctx, players, None)

    lines = [f"{start + i}. {item}" for i, item in enumerate(items)]
    lines.append(f"Total = {len(items)}")       # Rule 6
    if list_type != "general":
        lines.insert(0, f"List: {list_type.upper()}")

    counts = Counter(item.lower() for item in items)
    display = {}
    for item in items:
        display.setdefault(item.lower(), item)
    number_counts = Counter(n for item in items for n in re.findall(r"\d+", item))
    dup_numbers = {k: c for k, c in number_counts.items() if c > 1}  # Rule 7
    dup_names = {k: c for k, c in counts.items()
                 if c > 1 and not re.fullmatch(r"[\d+\-() ]+", k)}  # Rule 8
    lines.append(f"Duplicate Numbers = {len(dup_numbers)}")
    if dup_numbers:
        lines.append("Duplicate number details: " +
                     ", ".join(f"{k} x {c}" for k, c in dup_numbers.items()))
    if dup_names:
        lines.append("Duplicate Names: " +
                     ", ".join(f"{display[k]} x {c}" for k, c in dup_names.items()))
    else:
        lines.append("Duplicate Names: none")
    await ctx.send("\n".join(lines[:60]))


@bot.command(help="Count items in a list", aliases=["list", "gino"])
async def count(ctx, *, text: str = ""):
    if not is_staff(getattr(ctx, "author", None)):
        return  # list counting is staff-only; no reply to others
    low = text.strip().lower()
    m_full = re.fullmatch(r"(?:(\d+)\s*m\s+)?#?(\d+)", low)
    if m_full:
        # "!list 41" / "!list 40M 41" -> send the whole list back
        await send_full_list(ctx, m_full.group(2),
                             f"{m_full.group(1)}M" if m_full.group(1) else None)
        return
    if low in ("reset", "restart", "zero", "off", "list off", "band"):
        state = _load_state()
        prefix = f"{ctx.guild.id if ctx.guild else 0}:{ctx.channel.id}:"
        for k in [k for k in state if k.startswith(prefix)]:
            state.pop(k, None)
        _save_state(state)
        await ctx.send("🔄 List reset. The next list will start from its own starting number.")
        return
    body = text or ctx.message.content.split(None, 1)[-1]
    await send_list_count(ctx, body)


# ---------------- general ----------------
@bot.command(help="Show a player's status in the last list")
async def status(ctx, *, name: str = ""):
    await send_player_status(ctx, name)


@bot.command(help="Check bot speed")
async def ping(ctx):
    await ctx.send(f"🏓 Pong! {round(bot.latency * 1000)}ms")


@bot.command(help="Show all commands")
async def help(ctx):
    # Help shows the commands only, publicly (Umair, 2026-12-16).
    # The process behind them is never explained.
    embed = discord.Embed(title="🤖 Bot Commands", color=discord.Color.blurple())
    embed.add_field(name="📋 List (staff only)", inline=False, value=(
        "Reply to a list and mention the bot — count that list\n"
        "Mention the bot with a list — count it\n"
        "`@Bot list [number]` — get an old list in this channel\n"
        "`@Bot list [number] [player name]` — player status in this channel\n"
        "`@Bot [format] list [number]` — get that list from another channel\n"
        "`@Bot [format] list [number] [player name]` — player status\n"
        f"`{PREFIX}status <player name>` — player status"))
    embed.add_field(name="🛡️ Moderation (mods only)", inline=False, value=(
        f"`{PREFIX}kick @user` • `{PREFIX}ban @user` • `{PREFIX}unban <id>` • `{PREFIX}mute @user <minutes>` • "
        f"`{PREFIX}unmute @user` • `{PREFIX}clear <n>` • `{PREFIX}slowmode <sec>` • `{PREFIX}lock` / `{PREFIX}unlock` • "
        f"`{PREFIX}spamword add/remove/list`"))
    embed.add_field(name="⚙️ General", inline=False, value=(
        f"`{PREFIX}help` — all commands • `{PREFIX}ping` — bot speed"))
    embed.add_field(name="👋 Auto", inline=False, value=(
        "New member welcome message • anti-spam auto-delete"))
    await ctx.send(embed=embed)


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("🚫 Only moderators can use this command.")
    elif isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"⚠️ Something is missing. See `{PREFIX}help`.")
    elif isinstance(error, commands.CommandNotFound):
        pass
    else:
        print(f"Command error: {error!r}")


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit("Set the DISCORD_TOKEN environment variable first.")
    bot.run(TOKEN)
