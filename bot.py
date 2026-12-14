"""Umair's Discord auto bot: welcome + anti-spam + music + moderation.

Run:  DISCORD_TOKEN=... .venv/bin/python bot.py
Optional env: WELCOME_CHANNEL_ID, COMMAND_PREFIX (default !)
"""
import asyncio
import json
import os
import re
import time
import unicodedata
import urllib.parse
import urllib.request
from datetime import timedelta
from collections import Counter, defaultdict, deque

import discord
import yt_dlp
from discord.ext import commands

TOKEN = os.environ.get("DISCORD_TOKEN", "")
WELCOME_CHANNEL_ID = int(os.environ.get("WELCOME_CHANNEL_ID", "0") or 0)
PREFIX = os.environ.get("COMMAND_PREFIX", "!")

intents = discord.Intents.default()
intents.members = True            # welcome messages (enable Server Members intent in portal)
intents.message_content = True    # prefix commands + anti-spam (enable Message Content intent)
intents.voice_states = True       # music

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


# ---------------- saved spam words ----------------
SPAM_WORDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spam_words.json")


def _load_spam_words() -> dict:
    try:
        with open(SPAM_WORDS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save_spam_words(data: dict) -> None:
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
    await bot.change_presence(activity=discord.Game(name=f"{PREFIX}help | music + moderation"))


# ---------------- welcome ----------------
def welcome_channel(guild: discord.Guild):
    if WELCOME_CHANNEL_ID:
        ch = guild.get_channel(WELCOME_CHANNEL_ID)
        if isinstance(ch, discord.TextChannel):
            return ch
    for name in ("welcome", "general", "lobby"):
        ch = discord.utils.get(guild.text_channels, name=name)
        if ch:
            return ch
    return guild.system_channel or (guild.text_channels[0] if guild.text_channels else None)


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
    await ch.send(embed=embed)


@bot.event
async def on_member_remove(member: discord.Member):
    ch = welcome_channel(member.guild)
    if ch:
        await ch.send(f"👋 **{member}** left the server.")


# ---------------- anti-spam ----------------
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    member = message.author
    # Saved spam words apply to everyone, including mods and the owner.
    spam_word = find_spam_word(message.guild.id, message.content)
    if spam_word and not message.content.strip().lower().startswith(
            (f"{PREFIX}spamword", f"<@")):
        try:
            await message.delete()
        except discord.HTTPException:
            pass
        warn = await message.channel.send(
            f"⚠️ {member.mention}, no spamming. "
            f"The word '{spam_word}' is not allowed.")
        await warn.delete(delay=5)
        return
    if isinstance(member, discord.Member) and not is_mod(member):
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
            await warn.delete(delay=5)
            if len(times) > SPAM_LIMIT + 3:  # heavy spam -> 1 minute timeout
                try:
                    await member.timeout(discord.utils.utcnow() + timedelta(minutes=1),
                                         reason="Auto anti-spam")
                except discord.HTTPException:
                    pass
            return
    # "@Bot play <song>" works via mention prefix; "@Bot <song>" also plays it.
    mention = re.match(rf"^<@!?{bot.user.id}>\s*(.*)$", message.content.strip(), re.S) if bot.user else None
    if mention:
        rest = mention.group(1).strip()
        first = rest.split(None, 1)[0].lower() if rest else ""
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
        if rest and first not in bot.all_commands:
            ctx = await bot.get_context(message)
            items = parse_list(rest)
            if first in ("count", "list", "gino", "gin") or len(items) >= 2:
                await send_list_count(ctx, rest)
            else:
                await play.callback(ctx, query=rest)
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
    words = guild_spam_words(ctx.guild.id)
    if not words:
        await ctx.send("📋 No spam words saved yet.")
        return
    lines = ["📋 **Saved spam words:**"] + [f"{i}. {w}" for i, w in enumerate(words, 1)]
    await ctx.send("\n".join(lines[:60]))


# ---------------- music ----------------
queues: dict[int, deque] = defaultdict(deque)
now_playing: dict[int, dict] = {}
YTDL_OPTS = {"format": "bestaudio/best", "noplaylist": True, "quiet": True,
             "default_search": "ytsearch1", "source_address": "0.0.0.0",
             "retries": 3, "fragment_retries": 3, "socket_timeout": 20}
FFMPEG_OPTS = {"before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
               "options": "-vn"}


JIOSAAVN_API = "https://jiosaavn-api-privatecvc2.vercel.app/search/songs"


def _jiosaavn_search(query: str) -> list:
    url = JIOSAAVN_API + "?limit=30&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.load(resp)
    return (data.get("data") or {}).get("results") or []


def _fetch_jiosaavn(query: str) -> dict:
    clean = re.sub(r"\bby\b", " ", query, flags=re.I).strip()
    variant = (clean.lower().replace("sakoon", "sukoon")
               .replace("rajveer", "rajvir"))
    results, seen = [], set()
    for q in dict.fromkeys([clean, variant]):
        for r in _jiosaavn_search(q):
            if r.get("id") not in seen and r.get("downloadUrl"):
                seen.add(r.get("id"))
                results.append(r)
    if not results:
        raise RuntimeError("no JioSaavn results")
    toks = [t for t in re.findall(r"[a-z0-9]+", clean.lower()) if t != "by"]

    def norm(x: str) -> str:
        return x.lower().replace("sukoon", "sakoon").replace("rajvir", "rajveer")

    def score(r) -> float:
        title, artist = norm(r.get("name", "")), norm(r.get("primaryArtists", ""))
        sc = 0.0
        for t in toks:
            if re.search(r"\b" + re.escape(t) + r"\b", title):
                sc += 10
            if re.search(r"\b" + re.escape(t) + r"\b", artist):
                sc += 12
        if title.strip() in toks:
            sc += 25
        sc -= max(0, len(title.split()) - 2) * 3
        try:
            import math
            sc += min(math.log10(int(r.get("playCount") or 1)), 7)
        except Exception:  # noqa: BLE001
            pass
        return sc

    best = max(results, key=score)
    urls = [d for d in best["downloadUrl"] if d.get("link")]
    # 160kbps is plenty for Discord voice and starts faster than 320kbps.
    pick = next((d for d in urls if d.get("quality") == "160kbps"), urls[-1])
    title = best.get("name", query)
    artist = best.get("primaryArtists", "")
    return {"title": f"{title} - {artist}" if artist else title,
            "url": pick["link"], "webpage": best.get("url", ""),
            "duration": best.get("duration")}


async def fetch_track(query: str) -> dict:
    loop = asyncio.get_running_loop()
    if query.startswith(("http://", "https://")):
        with yt_dlp.YoutubeDL(YTDL_OPTS) as ydl:
            info = await loop.run_in_executor(None, lambda: ydl.extract_info(query, download=False))
    else:
        try:  # JioSaavn first: direct audio stream, no bot-block on hosting IPs
            return await loop.run_in_executor(None, lambda: _fetch_jiosaavn(query))
        except Exception as js_err:  # noqa: BLE001
            print(f"JioSaavn fetch failed ({js_err}); trying SoundCloud", flush=True)
        try:
            with yt_dlp.YoutubeDL(YTDL_OPTS) as ydl:
                info = await loop.run_in_executor(
                    None, lambda: ydl.extract_info(f"scsearch1:{query}", download=False))
        except Exception as sc_err:  # noqa: BLE001
            print(f"SoundCloud fetch failed ({sc_err}); trying YouTube", flush=True)
            with yt_dlp.YoutubeDL(YTDL_OPTS) as ydl:
                info = await loop.run_in_executor(None, lambda: ydl.extract_info(query, download=False))
    if "entries" in info:
        entries = [e for e in info["entries"] if e and e.get("url")]
        if not entries:
            raise RuntimeError("no playable entry in search results")
        info = entries[0]
    return {"title": info.get("title", query), "url": info["url"],
            "webpage": info.get("webpage_url", ""), "duration": info.get("duration")}


def play_next(guild: discord.Guild):
    vc = guild.voice_client
    if not vc or not queues[guild.id]:
        now_playing.pop(guild.id, None)
        return
    track = queues[guild.id].popleft()
    now_playing[guild.id] = track
    try:
        import imageio_ffmpeg
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        ffmpeg_exe = "ffmpeg"
    print(f"Playing {track['title']!r} with ffmpeg={ffmpeg_exe} "
          f"opus_loaded={discord.opus.is_loaded()}", flush=True)
    # Download the audio first, then play the local file. Streaming straight
    # from the CDN can stall silently on some hosting networks.
    local_path = track.get("local_path")
    if local_path and os.path.exists(local_path):
        source = discord.FFmpegOpusAudio(local_path, executable=ffmpeg_exe,
                                         options="-vn")
    else:
        source = discord.FFmpegOpusAudio(track["url"], executable=ffmpeg_exe,
                                         **FFMPEG_OPTS)

    def _after(err):
        if err:
            print(f"Voice playback error: {err!r}", flush=True)
        play_next(guild)

    vc.play(source, after=_after)


async def ensure_voice(ctx) -> bool:
    if not ctx.author.voice or not ctx.author.voice.channel:
        await ctx.send("🎧 Join a voice channel first, then play a song.")
        return False
    if ctx.voice_client is None:
        try:
            await ctx.author.voice.channel.connect(timeout=30, reconnect=True)
        except Exception as e:  # noqa: BLE001
            print(f"Voice connect failed: {type(e).__name__}: {e}", flush=True)
            await ctx.send("❌ Could not join the voice channel. Check the bot Connect/Speak permission.")
            return False
    elif ctx.voice_client.channel != ctx.author.voice.channel:
        await ctx.voice_client.move_to(ctx.author.voice.channel)
    return True


@bot.command(help="Play a song by name or YouTube link")
async def play(ctx, *, query: str):
    if not await ensure_voice(ctx):
        return
    try:
        track = await fetch_track(query)
    except Exception as e:  # noqa: BLE001
        print(f"fetch_track failed for {query!r}: {type(e).__name__}: {e}", flush=True)
        await ctx.send("❌ Song not found, try another name.")
        return
    try:  # pre-download so playback does not depend on CDN streaming
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".audio")
        os.close(fd)
        def _download():
            req = urllib.request.Request(track["url"],
                                         headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=30) as resp, open(path, "wb") as f:
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
            return os.path.getsize(path)
        size = await asyncio.get_running_loop().run_in_executor(None, _download)
        print(f"Downloaded {track['title']!r}: {size} bytes", flush=True)
        if size > 10000:
            track["local_path"] = path
    except Exception as dl_err:  # noqa: BLE001
        print(f"Pre-download failed ({dl_err}); streaming instead", flush=True)
    queues[ctx.guild.id].append(track)
    if ctx.voice_client.is_playing() or ctx.voice_client.is_paused():
        await ctx.send(f"➕ Added to queue: **{track['title']}** (position {len(queues[ctx.guild.id])})")
    else:
        play_next(ctx.guild)
        await ctx.send(f"🎵 Now playing: **{track['title']}**")


@bot.command(help="Skip current song")
async def skip(ctx):
    if ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.stop()
        await ctx.send("⏭️ Skipped.")
    else:
        await ctx.send("Nothing is playing.")


@bot.command(help="Pause music")
async def pause(ctx):
    if ctx.voice_client and ctx.voice_client.is_playing():
        ctx.voice_client.pause()
        await ctx.send("⏸️ Paused.")


@bot.command(help="Resume music")
async def resume(ctx):
    if ctx.voice_client and ctx.voice_client.is_paused():
        ctx.voice_client.resume()
        await ctx.send("▶️ Resumed.")


@bot.command(help="Stop music and clear queue")
async def stop(ctx):
    queues[ctx.guild.id].clear()
    if ctx.voice_client:
        ctx.voice_client.stop()
    await ctx.send("⏹️ Stopped, queue cleared.")


@bot.command(help="Show music queue")
async def queue(ctx):
    q = queues[ctx.guild.id]
    current = now_playing.get(ctx.guild.id)
    lines = [f"🎵 Now: **{current['title']}**"] if current else ["🎵 Nothing is playing right now."]
    lines += [f"{i}. {t['title']}" for i, t in enumerate(q, 1)]
    await ctx.send("\n".join(lines[:20]))


@bot.command(help="Bot leaves voice channel")
async def leave(ctx):
    if ctx.voice_client:
        queues[ctx.guild.id].clear()
        await ctx.voice_client.disconnect()
        await ctx.send("👋 Left the voice channel.")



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



SLOT_RE = re.compile(r"^\s*(\d{1,3})\s*[✅❎✔✖]\s*(.*?)\s*$")


def parse_slot_list(text: str):
    """BLITZ-style format: WIN/LOSE sections, numbered slots with ✅/❎, empty slots.
    Returns {'win': [(slot, name)], 'lose': [...]} or None if not this format."""
    sections = {"win": [], "lose": []}
    current = None
    found = False
    for raw in text.splitlines():
        line = raw.strip()
        upper = _norm(line).upper()
        if "WIN" in upper and "TABLE" in upper:
            current = "win"; continue
        if "LOSE" in upper and "TABLE" in upper:
            current = "lose"; continue
        m = SLOT_RE.match(line)
        if m:
            found = True
            name = m.group(2).strip()
            if name:  # empty slot = not counted
                sections[current or "win"].append((int(m.group(1)), name))
    return sections if found else None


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
        result_line = f"Unequal List 🤩🥳🎉🎊\nWin is more by {win_total - lose_total}"
    else:
        result_line = f"Unequal List 🤩🥳🎉🎊\nLose is more by {lose_total - win_total}"

    lines = ["@everyone @here"]
    m = re.search(r"list\s*#\s*(\d+)", _norm(text), re.I)
    if m:
        lines.append(f"List # {m.group(1)}")
    lines.append(f"{win_total}W/{lose_total}L 🤩🥳🎉🎊")
    lines.append(result_line)
    if dup:
        lines.append("Duplicate(s) Found 😳😏🙄🤦‍♂️")
        for k, v in dup.items():
            lines.append(f"{display[k]} - On {join_positions(v)}")
    else:
        lines.append("No Duplicate Found 🤩🥳🎉🎊")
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
    low = text.strip().lower()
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
@bot.command(help="Check bot speed")
async def ping(ctx):
    await ctx.send(f"🏓 Pong! {round(bot.latency * 1000)}ms")


@bot.command(help="Show all commands")
async def help(ctx):
    embed = discord.Embed(title="🤖 Bot Commands", color=discord.Color.blurple())
    embed.add_field(name="🎵 Music", inline=False, value=(
        f"`{PREFIX}play <song>` play/queue • `{PREFIX}skip` • `{PREFIX}pause` • `{PREFIX}resume` • `{PREFIX}stop` • `{PREFIX}queue` • `{PREFIX}leave`"))
    embed.add_field(name="🛡️ Moderation (mods only)", inline=False, value=(
        f"`{PREFIX}kick @user` • `{PREFIX}ban @user` • `{PREFIX}unban <id>` • `{PREFIX}mute @user <minutes>` • "
        f"`{PREFIX}unmute @user` • `{PREFIX}clear <n>` • `{PREFIX}slowmode <sec>` • `{PREFIX}lock` / `{PREFIX}unlock` • "
        f"`{PREFIX}spamword add/remove/list`"))
    embed.add_field(name="📋 List Counter", inline=False, value=(
        f"`{PREFIX}count` followed by a list, mention the bot with a list, or reply to a list and mention the bot — "
        "the bot will count it and send the result."))
    embed.add_field(name="👋 Auto", inline=False, value=(
        "New member welcome message • anti-spam (fast/repeat/invite-link messages auto-delete, "
        "heavy spam = 1 minute timeout)"))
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
