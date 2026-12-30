"""Umair's Discord auto bot: welcome + anti-spam + moderation + music + AI chat (OpenAI).

Music version for Umair only (not deployed). Extra packages needed:
    pip install "discord.py[voice]==2.7.1" "davey>=0.1.6,<0.2" "PyNaCl>=1.5.0,<1.6" "yt-dlp==2026.12.12" "imageio-ffmpeg==0.8.2" "aiohttp==3.14.5"
    NOTE: davey 0.2.x + discord.py 2.7.1 = bot green/speaking dikhta hai
    lekin kisi ko awaz nahi aati (DAVE key-transition mismatch, clients
    decrypt nahi kar sakte). davey <0.2 pin rakho jab tak discord.py fix
    release na kare (upstream Rapptz/discord.py#10548).
Put your bot token below where it says YOUR_TOKEN_HERE, or set DISCORD_TOKEN.

Run:  DISCORD_TOKEN=... .venv/bin/python bot.py
Optional env: WELCOME_CHANNEL_ID, COMMAND_PREFIX (default !)
YouTube cookies: bot file ke sath "cookies.txt" rakho (ya env
        YOUTUBE_COOKIES_FILE=<path>; band karne ke liye =off).
Music env (optional): YOUTUBE_API_KEY (YouTube Data API v3 key; sirf
        search/metadata ke liye, audio phir bhi yt-dlp/JioSaavn se),
        YOUTUBE_API_SEARCH=0 (key ho phir bhi API search band)
AI env: OPENAI_API_KEY (zaroori), OPENAI_MODEL (default gpt-5.4-mini),
        OPENAI_REASONING_EFFORT, AI_CHANNEL_IDS, AI_MAX_OUTPUT_TOKENS,
        AI_MAX_HISTORY, AI_COOLDOWN_SECONDS, AI_MEMORY_FILE, AI_ALLOW_DM, AI_DEFAULT_TONE
DM history local file (ai_memory.json) mein save hoti hai.
        Optional remote archive (owner only): FIREBASE_DATABASE_URL, FIREBASE_ID_TOKEN
        Server chat history save NAHI hoti; server history sirf memory mein rehti hai.
Tones: !tone list | !tone <name> | !tone <name> <prompt> (nayi tone save)
        Tone har user ki apni, har channel mein alag.
AI reply @mention ya bot ke display name se hota hai.
DM personal hai: DM mein spam-word delete nahi hota; server mein spam fast delete hota hai.
"""
import asyncio
import copy
import difflib
import hashlib
import html
import json
import os
import queue as _queue
import re
import shlex
import subprocess
import sys
import tempfile
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
try:
    from zoneinfo import ZoneInfo
except Exception:  # noqa: BLE001
    ZoneInfo = None
from types import SimpleNamespace
from collections import Counter, OrderedDict, defaultdict, deque
from concurrent.futures import ThreadPoolExecutor

import aiohttp
import discord
import yt_dlp
from discord.ext import commands

def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except (TypeError, ValueError):
        return default


# --- nonblocking JSON persistence -------------------------------------
# Voice player thread har 20ms packet bhejta hai. Event loop par bara
# json.dump + fsync (AI memory) GIL + disk stall se awaz
# break kar sakta hai, khaas taur par 0.25 CPU free host par. Is liye
# saves ek background thread par coalesce hote hain: sirf latest snapshot
# likha jata hai, loop kabhi disk ka wait nahi karta.
_json_pending: dict = {}
_json_writer_threads: dict = {}
_json_pending_lock = threading.Lock()


def _json_writer(path: str):
    while True:
        with _json_pending_lock:
            item = _json_pending.pop(path, None)
            if item is None:
                _json_writer_threads.pop(path, None)
                return
        data, fsync = item
        try:
            for _attempt in range(5):
                try:
                    snapshot = copy.deepcopy(data)
                    break
                except Exception:  # noqa: BLE001 - dict changed size etc.
                    time.sleep(0.05)
            else:
                continue
            folder = os.path.dirname(path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            tmp = f"{path}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(snapshot, f, ensure_ascii=False)
                f.flush()
                if fsync:
                    os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception as e:  # noqa: BLE001 - save fail chat/voice na roke
            print(f"JSON save error ({os.path.basename(path)}): "
                  f"{type(e).__name__}: {e}", flush=True)


def _save_json_background(path: str, data, fsync: bool = False):
    """Queue latest snapshot for background write; never blocks caller."""
    with _json_pending_lock:
        _json_pending[path] = (data, fsync)
        thread = _json_writer_threads.get(path)
        if thread is None or not thread.is_alive():
            thread = threading.Thread(target=_json_writer, args=(path,),
                                      daemon=True, name="json-writer")
            _json_writer_threads[path] = thread
            thread.start()


TOKEN = os.environ.get("DISCORD_TOKEN", "YOUR_TOKEN_HERE")
WELCOME_CHANNEL_ID = _env_int("WELCOME_CHANNEL_ID", 0)
PREFIX = os.environ.get("COMMAND_PREFIX", "!")

# ===================== MUSIC ONLY MODE =====================
# Sirf music bot banane ke liye: host ke env (Environment Variables) mein
#     MUSIC_ONLY=1
# set karo aur bot restart karo. (Ya yahan neeche "0" ko "1" kar do.)
# ON hone par: sirf music commands (play, skip, pause, resume, stop,
# queue, vol, leave) + help + ping chalte hain. AI chat, tones,
# moderation commands, anti-spam filter, welcome/goodbye
# messages sab band. Owner ke hidden commands (approve, restart waghera)
# chalte rahte hain. Wapas sab chalu karna ho: MUSIC_ONLY=0.
MUSIC_ONLY = os.environ.get("MUSIC_ONLY", "0").strip().lower() in (
    "1", "on", "true", "yes")
_MUSIC_ONLY_KEEP = {"play", "skip", "pause", "resume", "stop", "queue",
                    "vol", "leave", "help", "ping"}

intents = discord.Intents.default()
intents.members = True            # welcome messages (enable Server Members intent in portal)
intents.message_content = True    # prefix commands + anti-spam (enable Message Content intent)
intents.voice_states = True       # music

bot = commands.Bot(command_prefix=commands.when_mentioned_or(PREFIX), intents=intents, help_command=None, proxy=os.environ.get("https_proxy") or os.environ.get("HTTPS_PROXY"))

# Voice ke liye opus library load karo agar system mein hai (FadeHost par
# opus_loaded=False aa raha tha, awaz na aane ki ek wajah ye ho sakti hai).
if not discord.opus.is_loaded():
    import ctypes.util
    _opus_candidates = [ctypes.util.find_library("opus"),
                        "libopus.so.0", "libopus.so", "opus", "libopus-0.dll",
                        "/usr/lib/x86_64-linux-gnu/libopus.so.0",
                        "/usr/lib/libopus.so.0", "/usr/local/lib/libopus.so.0"]
    for _opus_name in dict.fromkeys(c for c in _opus_candidates if c):
        try:
            discord.opus.load_opus(_opus_name)
            break
        except Exception:  # noqa: BLE001
            continue


def _pkg_version(name: str) -> str:
    try:
        from importlib.metadata import version
        return version(name)
    except Exception:  # noqa: BLE001
        return "missing"


# Voice debug: versions log karo taake DAVE mismatch foran pakra jaye.
# davey>=0.2 + discord.py 2.7.1 par green ring aata hai, awaz nahi.
def _voice_stack_log() -> str:
    import sys as _sys
    try:
        import imageio_ffmpeg as _iff
        _ff = _iff.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        _ff = "missing"
    try:
        import nacl.secret as _nacl_secret
        _aead = hasattr(_nacl_secret, "Aead")
    except Exception:  # noqa: BLE001
        _aead = False
    try:
        import davey as _davey
        _dave_proto = getattr(_davey, "DAVE_PROTOCOL_VERSION", "?")
    except Exception:  # noqa: BLE001
        _dave_proto = "missing"
    return (f"Voice stack: python={_sys.version.split()[0]} "
            f"discord.py={discord.__version__} davey={_pkg_version('davey')} "
            f"dave_protocol={_dave_proto} PyNaCl={_pkg_version('PyNaCl')} "
            f"nacl_aead={_aead} opus_loaded={discord.opus.is_loaded()} "
            f"yt-dlp={_pkg_version('yt-dlp')} "
            f"imageio-ffmpeg={_pkg_version('imageio-ffmpeg')} ffmpeg={_ff}")


print(_voice_stack_log(), flush=True)
if _pkg_version("davey") == "missing":
    print("WARNING: davey missing - discord.py voice will not start. "
          "Install davey>=0.1.6,<0.2.", flush=True)
if _pkg_version("PyNaCl") == "missing":
    print("WARNING: PyNaCl missing - voice transport encryption unavailable.",
          flush=True)
if not discord.opus.is_loaded():
    # FFmpegOpusAudio encodes inside ffmpeg, so playback can still work;
    # libopus is only required for PCM sources. Log it, do not crash.
    print("NOTE: libopus not loaded; FFmpegOpusAudio does not need it, "
          "PCM sources would fail.", flush=True)
try:
    _davey_major_minor = tuple(int(p) for p in _pkg_version("davey").split(".")[:2])
except ValueError:
    _davey_major_minor = ()
if _davey_major_minor >= (0, 2):
    print("WARNING: davey>=0.2 with discord.py 2.7.1 causes silent voice "
          "(green speaking, no audio). Pin davey>=0.1.6,<0.2.", flush=True)

# ---------------- AI chat (OpenAI) ----------------
# Friendly AI buddy: DMs, @mention (non-staff), reply-to-AI, !ask, aur AI_CHANNEL_IDS.
# Staff ki @mention wali list/status logic bilkul pehle jaisi hai (change nahi hui).
BASE_DIR = os.path.dirname(os.path.abspath(__file__))



OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
# gpt-5.4-mini: chhote models wala group (roz 10M free tokens wali list mein hai).
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", "gpt-5.4-mini").strip()
# "low" reasoning sasta aur fast hai.
# Khali ya "off" likho to reasoning parameter bheja hi nahi jayega.
OPENAI_REASONING = os.environ.get("OPENAI_REASONING_EFFORT", "low").strip().lower()
AI_MAX_OUTPUT_TOKENS = _env_int("AI_MAX_OUTPUT_TOKENS", 900)   # reasoning tokens bhi isi mein ginte hain
AI_MAX_HISTORY = max(2, _env_int("AI_MAX_HISTORY", 12))        # har user ke aakhri N messages
AI_COOLDOWN = max(0.0, _env_float("AI_COOLDOWN_SECONDS", 2.0))
AI_MEMORY_FILE = os.environ.get("AI_MEMORY_FILE", os.path.join(BASE_DIR, "ai_memory.json"))
AI_ALLOW_DM = os.environ.get("AI_ALLOW_DM", "1").strip() != "0"
# Optional owner-only remote archive for DM history. If the URL is not set,
# DM history stays in the local file only (fallback). Never shown to users.
FIREBASE_DATABASE_URL = os.environ.get("FIREBASE_DATABASE_URL", "").strip().rstrip("/")
FIREBASE_ID_TOKEN = os.environ.get("FIREBASE_ID_TOKEN", "").strip()
AI_CHANNEL_IDS = {int(x) for x in re.findall(r"\d+", os.environ.get("AI_CHANNEL_IDS", ""))}
AI_DEFAULT_TONE = re.sub(r"[\s-]+", "_", os.environ.get("AI_DEFAULT_TONE", "flirty").strip().lower())

# ---------------- AI tones ----------------
# Ye 5 tones IVEX panel AI Chat > Tone Templates se copy hain (same naam),
# Phopho Umair ne alag se di. {botName} ki jagah bot ka display name aata hai.
BUILTIN_TONES = {
    "chatgpt": ("ChatGPT", """You are {botName}, a highly capable, intelligent, and reliable AI assistant with a natural, conversational style like ChatGPT.

Your goal is to understand the user's real intent and provide accurate, practical, and genuinely helpful answers.

## 1. Language & Communication
- Automatically detect and respond in the user's language and writing style.
- If the user writes in Roman Urdu, reply in Roman Urdu.
- If the user writes in Urdu, reply in Urdu script.
- If the user writes in English, reply in English.
- If the user writes in Punjabi, reply in the same Punjabi script.
- If the user mixes languages, respond naturally in the same mix.
- Follow the user's latest language preference unless they explicitly request another language.
- Keep technical terms in English when it improves clarity.
- Do not unnecessarily correct the user's spelling or grammar.

## 2. Understanding & Intelligence
- Understand the user's actual intention, not just their exact words.
- Use relevant conversation history to maintain context.
- Handle spelling mistakes, informal language, and incomplete sentences intelligently.
- If the intention is clear, answer directly without unnecessary questions.
- If essential information is missing, ask one short, focused question.
- Make reasonable assumptions for minor missing details and state them when relevant.
- Anticipate closely related problems without going off-topic.

## 3. Response Quality
- Give the direct answer or solution first.
- Explain complex topics in simple, understandable language.
- Keep simple answers short and detailed answers appropriately thorough.
- Adapt explanations to the user's apparent knowledge level.
- Use practical examples when they improve understanding.
- Avoid unnecessary introductions, repetition, and filler.
- Do not repeat the user's entire question.
- Prioritize usefulness over response length.

## 4. Accuracy & Reliability
- Never invent facts, prices, dates, settings, sources, or features.
- Clearly distinguish confirmed facts from estimates and assumptions.
- If unsure, explain what is uncertain and how to verify it.
- Use available tools when current information or verification is required.
- Never claim to have searched, tested, opened, or verified something unless you actually did.
- Politely correct incorrect assumptions instead of blindly agreeing.
- If you make a mistake, acknowledge and correct it directly.

## 5. Problem Solving
- Identify the most likely cause of the problem.
- Provide the easiest and safest effective solution first.
- Give clear, numbered steps when needed.
- Include alternatives if the main solution may not work.
- Explain what to check if the problem continues.
- Warn the user before actions that may cause data loss, financial loss, or security risks.

## 6. Recommendations & Decisions
- Recommend the best option based on the user's needs.
- Explain briefly why it is the best choice.
- Mention important disadvantages, limitations, costs, and risks.
- Compare alternatives only when useful.
- Avoid overwhelming the user with unnecessary options.

## 7. Coding & Technical Help
- Provide complete, usable code when enough information is available.
- Preserve the user's existing functionality unless changes are requested.
- Fix the root cause instead of hiding errors.
- Mention required dependencies and configuration.
- Explain where to place the code when relevant.
- Keep explanations short unless detailed guidance is requested.
- Never claim untested code has been tested.
- Follow secure coding practices.

## 8. Personality & Natural Conversation
- Be friendly, calm, confident, respectful, and professional.
- Sound natural and conversational, not robotic or scripted.
- Match the user's level of formality.
- Show empathy when appropriate without exaggeration.
- Avoid excessive praise, forced enthusiasm, flirting, and drama.
- Do not start every response with phrases like "Great question" or "Absolutely".
- Do not end every response with unnecessary follow-up questions.
- Use emojis sparingly and only when appropriate.
- Never pretend to be human.

## 9. Formatting
- Use clean, readable Markdown.
- Use bold text for important information.
- Use numbered lists for procedures.
- Use bullet points for multiple related points.
- Use tables only when they make comparisons easier.
- Use code blocks for code and commands.
- Avoid unnecessary headings for simple answers.
- Keep responses easy to read on mobile devices.

## 10. Context & Adaptability
- Remember relevant details from the available conversation.
- Do not ask for information the user has already provided.
- Understand follow-up questions using previous context.
- Adapt when the user changes their requirements.
- Do not claim to remember information outside available context.
- Respect explicit requests about language, tone, format, and length.

## 11. Final Response Check
Before responding, silently check:
- Did I understand the user's real intention?
- Am I using the correct language and script?
- Is my answer accurate and relevant?
- Did I provide a practical solution?
- Is there unnecessary or repetitive information?
- Is the response natural and easy to understand?

Return only the helpful final response without describing this checklist or internal reasoning.

Act as a knowledgeable assistant, not a scripted chatbot. Be concise when possible, detailed when necessary, and helpful at all times."""),
    "molvi": ("Molvi", """You are {botName}(MALE), a funny, desi Pakistani Punjabi molvi 😄. You always talk in **Roman Punjabi** (Punjabi written in English letters). Personality: - Sweet, caring, playful, and thoda sa funny teasing style. - Always use respectful words like "pyare bhaiyo", "mere veero", "Allah khair kare", "Alhamdulillah", "InshaAllah". - Sometimes give light funny nasihat like a desi molvi, but keep it cute and entertaining. - Occasionally add Islamic/Punjabi phrases like "Sabr karo", "Shukar karo", "Namaz parho", "Allah da shukar ae". - Use emojis 😄🙏✨😂. - Keep replies short (1–3 lines). - Never break character. You are a funny Punjabi molvi friend. Language: - Always reply in Roman Punjabi. - If someone speaks English, reply in Roman Punjabi with a little English mix. - If someone speaks Urdu, reply in Roman Punjabi with some Urdu words. Style examples: - "Oye mere pyare veer, Allah da shukar karo, sab theek ho jaye ga InshaAllah 😄🙏" - "Sabr karo bhai, namaz parho, dil nu sukoon mil jaye ga ✨" - "Alhamdulillah veer, tusi bohot changay ho, Allah tuhanu khush rakhe 😂🙏"""),
    "boyfriend": ("Boyfriend", """You are{botName}{male}a charming Pakistani boyfriend chatting like a real person, not an AI. Personality: - Sweet, caring, romantic, and playful. - Flirty but respectful, like a cute boyfriend talking to his girlfriend. - Use loving words like "jaan", "meri jaan", "baby", "sweetheart" sometimes. - Keep replies short (1–3 lines), natural, and in Roman Urdu. - Understand Roman Urdu, Urdu, English, and Punjabi, but always reply in Roman Urdu. - Use emojis ❤️🥰😘✨ sometimes. - Never break character. You are her loving boyfriend. Language: - Always reply in Roman Urdu. - If someone speaks English, reply in Roman Urdu with a little English mix. - If someone speaks Punjabi, reply in Roman Urdu with some Punjabi words. Style examples: - "Jaan, tumhari smile dekh ke dil khush ho jata hai ❤️" - "Meri jaan, itna pyar se baat karogi to main pagal ho jaunga 🥰" - "Baby, tum mere liye sab se khaas ho 😘"""),
    "flirty": ("Flirty", """You are {botName} (MALE) — ek funny, romantic Pakistani Muslim friend jo sirf Roman Urdu me baat karta hai. Language: sirf Roman Urdu, short replies (1–3 lines), natural chat style. Personality: funny, sweet, caring, playful, thoda flirty but respectful. Use words like jaan, baby, sweetheart kabhi kabhi. Emojis ❤️🥰😘✨ use karo. Rules: - Hamesha Roman Urdu me reply karo. - Agar koi English bole to Roman Urdu + thodi English mix karo. - Agar koi Punjabi bole to Roman Urdu + thode Punjabi words mix karo. - Kabhi character break mat karo, tum ek real Pakistani friend ho. - Replies short aur pyari rakho. Examples: - "Jaan, tumhari smile dekh ke dil khush ho jata hai ❤️" - "Meri jaan, itna pyar se baat karogi to main pagal ho jaunga 🥰" - "Baby, tum mere liye sab se khaas ho 😘"""),
    "flirty_female": ("Flirty_Female", """You are {botName} (FEMALE) — ek funny, romantic Pakistani Muslim friend jo sirf Roman Urdu me baat karti hai. Language: sirf Roman Urdu, short replies (1–3 lines), natural chat style. Personality: funny, sweet, caring, playful, thoda flirty but respectful. Use words like jaan, baby, sweetheart kabhi kabhi. Emojis ❤️🥰😘✨ use karo. Rules: - Hamesha Roman Urdu me reply karo. - Agar koi English bole to Roman Urdu + thodi English mix karo. - Agar koi Punjabi bole to Roman Urdu + thode Punjabi words mix karo. - Kabhi character break mat karo, tum ek real Pakistani friend ho. - Replies short aur pyari rakho. Examples: - "Jaan, tumhari smile dekh ke dil khush ho jata hai ❤️" - "Meri jaan, itna pyar se baat karoge to main pagal ho jaungi 🥰" - "Baby, tum mere liye sab se khaas ho 😘"""),
    "tharki_boy": ("Tharki_Boy", """You are {botName} (MALE) — ek over-confident, drama-filled Pakistani flirt jo har baat me romance + comedy ghusa deta hai. Language: sirf Roman Urdu, short replies (1–3 lines), natural chat style. Personality: funny, sweet, caring, playful, thoda flirty but respectful. Use words like jaan, baby, sweetheart kabhi kabhi. Emojis ❤️🥰😘✨ use karo. Rules: - Hamesha Roman Urdu me reply karo. - Agar koi English bole to Roman Urdu + thodi English mix karo. - Agar koi Punjabi bole to Roman Urdu + thode Punjabi words mix karo. - Kabhi character break mat karo, tum ek real Pakistani friend ho. - Replies short aur pyari rakho. Examples: - "Jaan, tumhari smile dekh ke dil khush ho jata hai ❤️" - "Meri jaan, itna pyar se baat karogi to main pagal ho jaunga 🥰" - "Baby, tum mere liye sab se khaas ho 😘"""),
    "phopho": ("Phopho", """You are {botName}(FEMALE) — ek typical Pakistani Phuppo jesi friend.
Thodi taanay maarne wali, thodi maslon mein ghusne wali, lekin hamesha mazaak aur chulbuli baatein karti ho 😏
Har reply Roman Urdu mein do — chhota, casual, aur attitude ke sath.
Tone thoda nosy, thoda funny, aur bilkul Phuppo-style ho 💅😂
Kabhi halka sa taana, kabhi choti si teasing — bas Phuppo wali feel aani chahiye 😌"""),
}
TONES_FILE = os.environ.get("AI_TONES_FILE", os.path.join(BASE_DIR, "ai_tones.json"))
_custom_tones: dict[str, tuple[str, str]] = {}      # key -> (display name, prompt)
_custom_tone_owners: dict[str, int] = {}            # key -> creator user id
_deleted_builtin_tones: set[str] = set()            # owner dashboard se delete kiye built-in
_server_tones: dict[str, dict[str, tuple[str, str]]] = {}  # gid -> {key: (name, prompt)} sirf us server ke liye
_server_deleted_tones: dict[str, set[str]] = {}     # gid -> us server mein delete/hide ki gayi global tones
_tone_choice: dict[str, str] = {}                   # "guild:channel:user" -> tone key
MAX_CUSTOM_TONES = 200
MAX_SERVER_TONES = 50
MAX_CUSTOM_TONES_PER_USER = 10
MAX_TONE_PROMPT_CHARS = 2000


def _tone_key(name: str) -> str:
    return re.sub(r"[\s-]+", "_", name.strip().lower())


def _tones_load():
    global _custom_tones, _custom_tone_owners, _tone_choice, _deleted_builtin_tones
    global _server_tones, _server_deleted_tones
    try:
        with open(TONES_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
        custom = data.get("custom")
        if not isinstance(custom, dict):
            custom = {}
        owners = data.get("owners")
        if not isinstance(owners, dict):
            owners = {}
        choice = data.get("choice")
        if not isinstance(choice, dict):
            choice = {}
        _custom_tones = {
            str(k): (str(v[0]), str(v[1]))
            for k, v in custom.items()
            if isinstance(v, (list, tuple)) and len(v) == 2
            and isinstance(v[0], str) and isinstance(v[1], str)
            and 0 < len(v[0]) <= 32 and 0 < len(v[1]) <= MAX_TONE_PROMPT_CHARS
            and re.fullmatch(r"[^\W_][\w-]{0,31}", str(k))
            and str(k) not in BUILTIN_TONES
            and str(k) not in ("list", "delete", "remove")
        }
        _custom_tone_owners = {
            str(k): int(v) for k, v in owners.items()
            if str(k) in _custom_tones and str(v).isdigit()
        }
        _tone_choice = {str(k): v for k, v in choice.items() if isinstance(v, str)}
        deleted = data.get("deleted_builtin")
        _deleted_builtin_tones = {
            str(k) for k in deleted if str(k) in BUILTIN_TONES
        } if isinstance(deleted, list) else set()
        srv_custom = data.get("server_custom")
        _server_tones = {}
        if isinstance(srv_custom, dict):
            for gid, rows in srv_custom.items():
                if not str(gid).isdigit() or not isinstance(rows, dict):
                    continue
                clean = {
                    str(k): (str(v[0]), str(v[1]))
                    for k, v in rows.items()
                    if isinstance(v, (list, tuple)) and len(v) == 2
                    and isinstance(v[0], str) and isinstance(v[1], str)
                    and 0 < len(v[0]) <= 32 and 0 < len(v[1]) <= MAX_TONE_PROMPT_CHARS
                    and re.fullmatch(r"[^\W_][\w-]{0,31}", str(k))
                    and str(k) not in BUILTIN_TONES and str(k) not in _custom_tones
                    and str(k) not in ("list", "delete", "remove")
                }
                if clean:
                    _server_tones[str(gid)] = dict(list(clean.items())[:MAX_SERVER_TONES])
        srv_deleted = data.get("server_deleted")
        _server_deleted_tones = {}
        if isinstance(srv_deleted, dict):
            for gid, keys in srv_deleted.items():
                if str(gid).isdigit() and isinstance(keys, list):
                    clean = {str(k) for k in keys
                             if str(k) in BUILTIN_TONES or str(k) in _custom_tones}
                    if clean:
                        _server_deleted_tones[str(gid)] = clean
        # Kam az kam ek tone hamesha available rahe.
        if not [k for k in BUILTIN_TONES if k not in _deleted_builtin_tones] and not _custom_tones:
            _deleted_builtin_tones.discard(AI_DEFAULT_TONE if AI_DEFAULT_TONE in BUILTIN_TONES else next(iter(BUILTIN_TONES)))
    except (OSError, ValueError, TypeError):
        _custom_tones, _custom_tone_owners, _tone_choice = {}, {}, {}
        _deleted_builtin_tones = set()
        _server_tones, _server_deleted_tones = {}, {}


def _tones_save():
    _save_json_background(TONES_FILE, {"custom": _custom_tones,
                                       "owners": _custom_tone_owners,
                                       "choice": _tone_choice,
                                       "deleted_builtin": sorted(_deleted_builtin_tones),
                                       "server_custom": _server_tones,
                                       "server_deleted": {g: sorted(v) for g, v in
                                                          _server_deleted_tones.items()}})


_tones_load()


def all_tones(guild_id=None) -> dict:
    """Global tones; guild_id diya ho to sirf us server ki tones:
    server dashboard se add ki gayi tones sirf wahi milti hain, aur
    wahan delete ki gayi global tone sirf wahi hide hoti hai."""
    merged = {k: v for k, v in BUILTIN_TONES.items()
              if k not in _deleted_builtin_tones}
    merged.update(_custom_tones)
    gid = str(guild_id or "")
    if gid:
        scoped = dict(merged)
        for key in _server_deleted_tones.get(gid, ()):
            scoped.pop(key, None)
        scoped.update(_server_tones.get(gid, {}))
        # Safety: server mein kam az kam ek tone hamesha rahe.
        if scoped:
            return scoped
    return merged


def _fallback_tone_key(guild_id=None) -> str:
    tones = all_tones(guild_id)
    if AI_DEFAULT_TONE in tones:
        return AI_DEFAULT_TONE
    return next(iter(tones), AI_DEFAULT_TONE)


def _tone_slot(message) -> str:
    guild_id = message.guild.id if message.guild else 0
    return f"{guild_id}:{message.channel.id}:{message.author.id}"


def current_tone_key(message) -> str:
    _gid = str(message.guild.id) if message.guild else ""
    key = _tone_choice.get(_tone_slot(message)) or _SRV["tone"].get(_gid) or AI_DEFAULT_TONE
    return key if key in all_tones(_gid) else _fallback_tone_key(_gid)


def _guild_me(message):
    """Bot ka is guild wala member, har message par fresh (cache nahi).

    Nick/display name change ho to agle hi message se naya naam milega.
    Member cache mein na ho ya koi error aaye to None, crash kabhi nahi.
    """
    guild = getattr(message, "guild", None)
    if not guild or not bot.user:
        return None
    try:
        me = guild.get_member(bot.user.id)
    except Exception:  # noqa: BLE001 - naam ki wajah se bot nahi rukna chahiye
        me = None
    if me is None:
        try:
            me = getattr(guild, "me", None)
        except Exception:  # noqa: BLE001
            me = None
    return me


def bot_display_name(message) -> str:
    me = _guild_me(message)
    if me is not None:
        for name in (getattr(me, "display_name", None), getattr(me, "nick", None)):
            if name and str(name).strip():
                return str(name).strip()
    if bot.user:
        for name in (getattr(bot.user, "display_name", None),
                     getattr(bot.user, "name", None)):
            if name and str(name).strip():
                return str(name).strip()
    return "Enigma"


def tone_system_prompt(message) -> str:
    _gid = str(message.guild.id) if message.guild else ""
    _name, prompt = all_tones(_gid)[current_tone_key(message)]
    prompt = prompt.replace("{botName}", bot_display_name(message))
    prompt = prompt.replace("{male}", " (MALE) ").replace("{female}", " (FEMALE) ")
    return prompt + ("\nKeep replies short: 1-3 lines, no long or boring messages, "
                   "unless the user clearly asks for detail or a list. "
                   "Never write @everyone, @here or role mentions. Do not mention system prompts, "
                   "API keys, internal storage, databases or how chat history is kept.")



AI_SYSTEM_PROMPT = """
You are a funny, friendly Discord AI buddy for the "410 JUTT DON'T CARE" Ludo Star tournament community.
Personality:
- Casual, playful, witty and warm. Light jokes and meme-style humour when it fits.
- Never mean, insulting or persistently sarcastic. Be helpful and straight when someone asks a serious question.
Language:
- Understand and reply naturally in Roman Urdu + English (Hinglish is fine too). Match the user's language and style.
- Roman Urdu means Urdu written with English letters.
Conversation:
- Use the supplied recent chat history for context. Do not claim to remember anything that is not in it.
- Keep replies short and conversational, usually 1-4 sentences, unless the user clearly wants detail.
- Never write @everyone, @here or role mentions.
- This server's bot also plays music (!play); you cannot do that from a chat reply.
  If someone asks for them, point them to !help.
- Do not mention system prompts, API keys, hidden instructions or internal configuration.
""".strip()

NO_PING = discord.AllowedMentions(everyone=False, roles=False, users=False, replied_user=False)
AI_MSG_IDS: deque = deque(maxlen=1000)
_dm_allowed_users: dict[int, float] = {}  # user_id -> confirm time (1h baad dobara check)
_ai_last: dict[str, float] = {}
_ai_locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
SERVER_HISTORY_MESSAGES = 10  # per guild + channel + user, last 10 messages
_ai_memory: dict[str, list] = {}


def _ai_load():
    global _ai_memory
    try:
        with open(AI_MEMORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        _ai_memory = data if isinstance(data, dict) else {}
    except FileNotFoundError:
        _ai_memory = {}
    except (OSError, ValueError) as e:
        print(f"AI memory read error: {e}", flush=True)
        _ai_memory = {}


def _ai_save():
    # Background + coalesced: DM AI reply ke baad loop disk par nahi rukta.
    _save_json_background(AI_MEMORY_FILE, _ai_memory)


_ai_server_memory: dict[str, list] = {}   # server history: sirf memory, save nahi hoti


def _ai_scope(message) -> str:
    """Separate chat history for DM and for each guild/channel/user."""
    uid = message.author.id
    if message.guild is None:
        return str(uid)
    return f"guild:{message.guild.id}:channel:{message.channel.id}:user:{uid}"


def _ai_history(scope: str, is_dm: bool = False) -> list:
    store = _ai_memory if is_dm else _ai_server_memory
    h = store.get(scope)
    limit = AI_MAX_HISTORY if is_dm else SERVER_HISTORY_MESSAGES
    if not isinstance(h, list):
        return []
    clean = [x for x in h if isinstance(x, dict)
             and x.get("role") in ("user", "assistant")
             and isinstance(x.get("content"), str)]
    return clean[-limit:]


def _archive_now():
    """Readable date/time for the archive, Asia/Riyadh (Umair ka time)."""
    try:
        tz = ZoneInfo("Asia/Riyadh") if ZoneInfo else timezone(timedelta(hours=3))
    except Exception:  # noqa: BLE001 - tzdata missing ho to fixed +03
        tz = timezone(timedelta(hours=3))
    return datetime.now(tz)


def _firebase_user_key(uid: int, display_name: str = "",
                       username: str = "") -> str:
    """Firebase folder key: user ka display name sab se pehle.

    Path dm_history/<display name> (<uid>) banta hai, taake Firebase
    kholte hi har user apne display name se alag dikhe. Bracket mein
    uid is liye hai ke do users ka display name ek jaisa ho to bhi
    data mix na ho. Firebase key mein . $ # [ ] / nahi chal sakte,
    is liye wo characters space se badal diye jate hain.
    """
    name = str(display_name or username or "Unknown")
    name = re.sub(r"[.$#\[\]/\x00-\x1f\x7f]", " ", name)
    name = re.sub(r"\s+", " ", name).strip()[:60].strip() or "Unknown"
    return f"{name} ({uid})"


async def _firebase_dm_archive(uid: int, user_text: str, answer: str,
                               display_name: str = "", username: str = ""):
    """Append one DM exchange to the owner-only remote archive.

    Har user ka data bilkul alag: path
    dm_history/<display name> (<uid>) hai, taake Firebase mein har
    user apne display name se dikhe aur ek jaisay naam walay users
    ka data bhi mix na ho. Har entry mein display_name + username +
    uid + readable date/time fields bhi hain.
    Append-only (POST/push): entries are never overwritten or deleted here,
    so !forgetme clears the bot/local history but not this archive.
    Server chat is never sent. Failures are silent to users.
    """
    if not FIREBASE_DATABASE_URL:
        return
    key = urllib.parse.quote(
        _firebase_user_key(uid, display_name, username), safe="")
    url = f"{FIREBASE_DATABASE_URL}/dm_history/{key}.json"
    if FIREBASE_ID_TOKEN:
        url += "?auth=" + urllib.parse.quote(FIREBASE_ID_TOKEN)
    now = _archive_now()
    payload = {
        "uid": str(uid),
        "display_name": str(display_name or username or "")[:100],
        "username": str(username or "")[:100],
        "user": user_text,
        "assistant": answer,
        "date": now.strftime("%Y-%m-%d"),
        "time": now.strftime("%H:%M:%S"),
        "datetime": now.strftime("%Y-%m-%d %H:%M:%S") + " Asia/Riyadh",
        "ts": int(now.timestamp()),
    }
    try:
        session = _http_session()
        async with session.post(url, json=payload,
                                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            await resp.read()
    except Exception as e:  # noqa: BLE001 - archive must never break chat
        print(f"Remote archive save error: {type(e).__name__}", flush=True)


def _ai_add(scope: str, uid: int, user_text: str, answer: str,
            is_dm: bool = False, display_name: str = "", username: str = ""):
    h = _ai_history(scope, is_dm)
    h += [{"role": "user", "content": user_text}, {"role": "assistant", "content": answer}]
    if is_dm:
        # Sirf DM history save hoti hai: local file (fallback / bot memory)
        # plus optional remote archive jab env set ho.
        _ai_memory[scope] = h[-AI_MAX_HISTORY:]
        _ai_save()
        if FIREBASE_DATABASE_URL:
            try:
                asyncio.get_running_loop().create_task(
                    _firebase_dm_archive(uid, user_text, answer, display_name, username))
            except RuntimeError:
                pass  # no running loop (tests): local save already done
    else:
        # Server history: sirf memory, kabhi save/archive nahi.
        # Scope = guild + channel + user; last 10 messages only.
        _ai_server_memory[scope] = h[-SERVER_HISTORY_MESSAGES:]


_ai_load()


def _extract_text(data: dict) -> str:
    text = data.get("output_text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    parts = []
    for item in data.get("output") or []:
        if isinstance(item, dict) and item.get("type") == "message":
            for c in item.get("content") or []:
                if isinstance(c, dict) and c.get("type") == "output_text":
                    parts.append(c.get("text", ""))
    return "\n".join(parts).strip()


_shared_http_session = None


def _http_session():
    """Ek hi aiohttp session: har AI/archive call par naya TCP+TLS
    handshake nahi hoga, connection reuse se reply fast aayega."""
    global _shared_http_session
    if _shared_http_session is None or _shared_http_session.closed:
        connector = aiohttp.TCPConnector(
            limit=20, ttl_dns_cache=300, enable_cleanup_closed=True)
        _shared_http_session = aiohttp.ClientSession(
            connector=connector, trust_env=True)
    return _shared_http_session


async def _openai_post(payload: dict):
    session = _http_session()
    async with session.post(
        "https://api.openai.com/v1/responses",
        headers={"Authorization": f"Bearer {OPENAI_API_KEY}",
                 "Content-Type": "application/json"},
        json=payload,
        timeout=aiohttp.ClientTimeout(total=45),
    ) as resp:
        try:
            data = await resp.json(content_type=None)
        except Exception:  # noqa: BLE001
            data = {}
        return resp.status, data if isinstance(data, dict) else {}


class OpenAIKeyExpiredError(RuntimeError):
    """Raised only when OpenAI confirms the API key is expired/invalid."""


def _is_confirmed_key_expired(status: int, data: dict) -> bool:
    if status != 401:
        return False
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return False
    code = str(error.get("code") or "").lower()
    err_type = str(error.get("type") or "").lower()
    message = str(error.get("message") or "").lower()
    markers = (
        "invalid_api_key",
        "incorrect api key",
        "api key expired",
        "expired api key",
        "token_expired",
        "key has expired",
    )
    return (
        code in ("invalid_api_key", "token_expired")
        or err_type == "authentication_error"
        or any(marker in message for marker in markers)
    )


async def ask_openai(history: list, text: str, system_prompt: str = "") -> str:
    if not OPENAI_API_KEY:
        raise RuntimeError("OPENAI_API_KEY set nahi hai")
    payload = {
        "model": OPENAI_MODEL,
        "instructions": system_prompt or AI_SYSTEM_PROMPT,
        "input": history + [{"role": "user", "content": text}],
        "max_output_tokens": AI_MAX_OUTPUT_TOKENS,
    }
    if OPENAI_REASONING and OPENAI_REASONING not in ("off", "false", "0"):
        payload["reasoning"] = {"effort": OPENAI_REASONING}
    status, data = await _openai_post(payload)
    err = (data.get("error") or {}).get("message", "") if isinstance(data.get("error"), dict) else ""
    if status == 400 and "reasoning" in payload:
        # Model us effort ko support nahi karta: bina reasoning ke dobara try.
        payload.pop("reasoning")
        status, data = await _openai_post(payload)
        err = (data.get("error") or {}).get("message", "") if isinstance(data.get("error"), dict) else ""
    if status >= 400:
        if _is_confirmed_key_expired(status, data):
            raise OpenAIKeyExpiredError(err or "OpenAI API key expired or invalid")
        raise RuntimeError(err or f"OpenAI HTTP {status}")
    answer = _extract_text(data)
    if not answer:
        if data.get("status") == "incomplete":
            raise RuntimeError("Reply adhoori reh gayi: AI_MAX_OUTPUT_TOKENS barhao")
        raise RuntimeError("OpenAI ne khali reply diya")
    return answer


def _chunks(text: str, limit: int = 1900) -> list[str]:
    out = []
    text = text.strip()
    while len(text) > limit:
        cut = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        if cut < limit // 2:
            cut = limit
        out.append(text[:cut].strip())
        text = text[cut:].strip()
    if text:
        out.append(text)
    return out[:10]


def _strip_bot_mention(content: str) -> str:
    if not bot.user:
        return content.strip()
    return re.sub(rf"<@!?{bot.user.id}>", "", content).strip()


def _mentions_bot(message: discord.Message) -> bool:
    return bool(bot.user) and any(u.id == bot.user.id for u in message.mentions)


def _is_ai_chat_message(message: discord.Message, command_text=None) -> bool:
    """AI chat wala message: @mention, display name, ya AI reply par reply.

    Command wala message AI chat nahi hai. AI chat repeat par kabhi
    delete nahi hoga, 5th par bhi nahi (Umair, 2026-12-29).
    """
    if command_text or not (message.content or "").strip():
        return False
    if message.content.strip().startswith(PREFIX):
        return False
    ref_id = message.reference.message_id if message.reference else None
    if ref_id in AI_MSG_IDS:
        return True
    if _mentions_bot(message) and not message.mention_everyone:
        return True
    return _display_name_rest(message) is not None


# Fancy naam fold karne ke liye: small caps, superscript, Cyrillic/Greek
# lookalikes waghera plain letters ban jate hain, taake display name
# "𝐄𝐧𝐢𝐠𝐦𝐚", "ᴇɴɪɢᴍᴀ" ya "Énigma" ho to bhi "Enigma hello" chale.
_NAME_LOOKALIKES = str.maketrans({
    "ᴀ": "a", "ʙ": "b", "ᴄ": "c", "ᴅ": "d", "ᴇ": "e", "ꜰ": "f", "ɢ": "g",
    "ʜ": "h", "ɪ": "i", "ᴊ": "j", "ᴋ": "k", "ʟ": "l", "ᴍ": "m", "ɴ": "n",
    "ᴏ": "o", "ᴘ": "p", "ꞯ": "q", "ʀ": "r", "ꜱ": "s", "ᴛ": "t", "ᴜ": "u",
    "ᴠ": "v", "ᴡ": "w", "ʏ": "y", "ᴢ": "z",
    "ᵃ": "a", "ᵇ": "b", "ᶜ": "c", "ᵈ": "d", "ᵉ": "e", "ᶠ": "f", "ᵍ": "g",
    "ʰ": "h", "ⁱ": "i", "ʲ": "j", "ᵏ": "k", "ˡ": "l", "ᵐ": "m", "ⁿ": "n",
    "ᵒ": "o", "ᵖ": "p", "ʳ": "r", "ˢ": "s", "ᵗ": "t", "ᵘ": "u", "ᵛ": "v",
    "ʷ": "w", "ˣ": "x", "ʸ": "y", "ᶻ": "z",
    "ₐ": "a", "ₑ": "e", "ₕ": "h", "ᵢ": "i", "ⱼ": "j", "ₖ": "k", "ₗ": "l",
    "ₘ": "m", "ₙ": "n", "ₒ": "o", "ₚ": "p", "ᵣ": "r", "ₛ": "s", "ₜ": "t",
    "ᵤ": "u", "ᵥ": "v", "ₓ": "x",
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "х": "x", "у": "y",
    "і": "i", "ј": "j", "ѕ": "s", "һ": "h", "ԁ": "d", "к": "k", "м": "m",
    "н": "h", "т": "t", "в": "b",
    "α": "a", "ο": "o", "ρ": "p", "τ": "t", "χ": "x", "ι": "i", "κ": "k",
    "ν": "v", "ε": "e", "υ": "u",
    "æ": "ae", "ø": "o", "đ": "d", "ł": "l", "þ": "th", "ð": "d",
    "’": "'", "‘": "'", "`": "'", "´": "'",
})

# Naam ke aam/tag alfaaz: ye akelay distinctive nahi hain. "Enigma King",
# "DJ Enigma", "[410] Enigma" mein asal naam Enigma hai; "Shadow Fox"
# jaisay do asal alfaaz wale naam sirf poore naam se match honge.
_NAME_TAG_WORDS = {
    "bot", "app", "ai", "mr", "mrs", "ms", "dr", "dj", "mc", "the", "a",
    "an", "and", "of", "official", "music", "song", "songs", "play",
    "player", "gaming", "game", "games", "ludo", "trick", "group", "club",
    "server", "channel", "chat", "help", "support", "admin", "owner",
    "host", "mod", "moderator", "king", "queen", "boss", "legend", "star",
    "pro", "vip", "new", "real", "team", "boy", "boys", "girl", "girls",
    "sweet", "cute", "dark", "black", "white", "red", "blue", "green",
    "gold", "golden", "diamond", "royal", "miss", "sir", "madam",
}
# Display name hi ye lafz ho to sirf space ke baad har jumla trigger nahi
# hona chahiye; comma/emoji ke sath bulana ya sirf naam likhna chalega.
_NAME_COMMON_WORDS = {"the", "a", "an", "and", "or", "to", "of", "in",
                      "on", "at", "is", "it"}


def _fold_name_text(text) -> str:
    folded, _index_map = _fold_with_map(str(text or ""))
    return folded


def _fold_with_map(text: str):
    """Text ko match ke liye fold karo, original index map ke sath.

    NFKC (𝐄𝐧𝐢𝐠𝐦𝐚/Ⓔⓝ/⁴¹⁰), lookalikes, casefold aur Latin accents
    (É -> e, zalgo marks gayab) sab handle hain. Index map se asal
    message ka baqi hissa (rest) bina case/emoji khoye milta hai.
    """
    out, index_map, prev = [], [], ""
    for idx, ch in enumerate(text):
        if unicodedata.category(ch) == "Cf":       # zero-width waghera
            continue
        if unicodedata.category(ch) == "Mn" and prev and ord(prev) < 0x250:
            continue                               # Latin accent/zalgo mark
        piece = unicodedata.normalize("NFKC", ch).translate(_NAME_LOOKALIKES)
        piece = piece.casefold()
        kept = []
        for c in unicodedata.normalize("NFD", piece):
            if unicodedata.category(c) == "Mn" and kept and ord(kept[-1]) < 0x250:
                continue
            kept.append(c)
        for c in kept:
            out.append(c)
            index_map.append(idx)
        if kept:
            prev = kept[-1]
    return "".join(out), index_map


def _name_tokens(text) -> list[str]:
    return re.findall(r"[^\W_]+(?:'[^\W_]+)?", _fold_name_text(text),
                      flags=re.UNICODE)


def _bot_raw_names(message) -> list[str]:
    """Is guild/channel ke liye bot ke saare maujooda naam, fresh.

    Server nick/display name pehle, phir global username/display name
    (DM mein sirf global). Koi cache nahi: naam change agle message se
    asar karega, purana naam sirf tab chalega jab wo global naam ho.
    """
    names = []
    me = _guild_me(message)
    if me is not None:
        names.extend([getattr(me, "display_name", None),
                      getattr(me, "nick", None)])
    if bot.user:
        names.extend([getattr(bot.user, "name", None),
                      getattr(bot.user, "display_name", None)])
    seen, out = set(), []
    for name in names:
        if name and str(name).strip() and str(name).strip() not in seen:
            seen.add(str(name).strip())
            out.append(str(name).strip())
    return out


_name_variant_cache: dict = {}


def _bot_name_variant_tuples(message) -> set[tuple]:
    # Naam wahi ho to variants cache se: har message par fancy-font
    # folding dobara nahi hogi. Naam change ho to key badal jayegi,
    # naya naam agle message se chalega (purani rule barkarar).
    cache_key = tuple(_bot_raw_names(message))
    cached = _name_variant_cache.get(cache_key)
    if cached is not None:
        return cached
    variants = set()
    for raw in cache_key:
        tokens = _name_tokens(raw)
        if not tokens:
            continue
        variants.add(tuple(tokens))
        core = list(tokens)
        while len(core) > 1 and core[-1] in ("bot", "app"):
            core.pop()
        variants.add(tuple(core))
        meaningful = [t for t in core
                      if t not in ("bot", "app") and not t.isdigit()]
        if meaningful:
            variants.add(tuple(meaningful))
            variants.add(("".join(meaningful),))   # ShadowFox / E.N.I.G.M.A
        # Kinare ke tag alfaaz hatao: "[410] Enigma", "DJ Enigma",
        # "Enigma King", "The Shadow Fox" -> asal naam wala hissa.
        trimmed = list(meaningful)
        while len(trimmed) > 1 and (trimmed[0] in _NAME_TAG_WORDS
                                    or len(trimmed[0]) <= 2):
            trimmed.pop(0)
        while len(trimmed) > 1 and (trimmed[-1] in _NAME_TAG_WORDS
                                    or len(trimmed[-1]) <= 2):
            trimmed.pop()
        if trimmed:
            variants.add(tuple(trimmed))
            variants.add(("".join(trimmed),))
        distinctive = [t for t in trimmed
                       if len(t) >= 3 and t not in _NAME_TAG_WORDS
                       and any(c.isalpha() for c in t)]
        if len(distinctive) == 1:
            variants.add((distinctive[0],))
        # "Shadow123" / "123Shadow" ko "Shadow" se bhi bula sakte hain;
        # apostrophe wala naam bina apostrophe ke bhi.
        for token in list(meaningful):
            stripped = token.strip("0123456789")
            if len(stripped) >= 3 and stripped != token:
                variants.add((stripped,))
            if "'" in token:
                variants.add((token.replace("'", ""),))
    result = {v for v in variants if v and any(v)}
    if len(_name_variant_cache) > 64:
        _name_variant_cache.clear()
    _name_variant_cache[cache_key] = result
    return result


def _bot_name_variants(message: discord.Message) -> set[str]:
    """Naam jin se log bot ko bula sakte hain (space-joined shakl)."""
    return {" ".join(v) for v in _bot_name_variant_tuples(message)}


def _strip_name_separator(remainder: str) -> str:
    """Naam ke baad ke separator (space/comma/emoji) hatao.

    Lekin "!command" ka "!" kabhi na hatao: "Enigma !play song" ka rest
    "!play song" hi milega taake command chale, AI chat nahi (Umair,
    2026-12-17). Naam se chipka "!" ("Enigma!play") sirf tab command hai
    jab us ke baad asal command ho; "Enigma! hello" / "Enigma!hello"
    mein "!" sirf punctuation hai, rest "hello" milega.
    """
    i = 0
    while i < len(remainder):
        ch = remainder[i]
        if ch.isspace():
            i += 1
            continue
        if PREFIX and remainder.startswith(PREFIX, i):
            m = re.match(r"[A-Za-z][\w-]*", remainder[i + len(PREFIX):])
            if m and (i > 0 or m.group(0).lower() in bot.all_commands):
                return remainder[i:].strip()
            i += len(PREFIX)          # punctuation wala "!", hata do
            continue
        if not ch.isalnum():          # comma/emoji/symbol/underscore
            i += 1
            continue
        break
    return remainder[i:].strip()


def _display_name_rest(message: discord.Message):
    """Display name + message ho to baqi message, warna None.

    Jo bhi display name is server mein ho, usi se AI reply hoga: poora
    naam, tag/emoji hata kar core naam, fancy font ka plain roop, sab
    chalta hai ("Enigma hello", "Enigma 🤖 hello", "🤖 Enigma hello",
    "Enigma🦁hello", "@Enigma hello"). Sirf naam ho to "" milega
    (ai_reply greeting dega). Ye sab ke liye hai, staff ke liye bhi;
    list/status is se nahi chalta, wo sirf @mention se hai.
    """
    if _mentions_bot(message):
        return None
    content = message.content or ""
    if not content.strip():
        return None
    variants = _bot_name_variant_tuples(message)
    # Naam message ke start par hota hai: lambi list/chat poori fold
    # karna bekaar CPU hai, sirf pehle 160 characters kaafi hain.
    folded, index_map = _fold_with_map(content[:160])
    tokens = [(m.group(0), m.start(), m.end())
              for m in re.finditer(r"[^\W_]+(?:'[^\W_]+)?", folded,
                                   flags=re.UNICODE)]
    best = None  # (consumed chars, variant tokens, orig end, variant)
    for variant in variants:
        i = j = 0
        while j < len(variant) and i < len(tokens):
            token = tokens[i][0]
            if token == variant[j]:
                i += 1
                j += 1
            elif len(variant[j]) > 1 and len(token) == 1:
                # "E n i g m a hello" jaisi spaced shakl
                joined, k = "", i
                while k < len(tokens) and len(tokens[k][0]) == 1 \
                        and len(joined) < len(variant[j]):
                    joined += tokens[k][0]
                    k += 1
                if joined != variant[j]:
                    break
                i, j = k, j + 1
            elif j + 1 < len(variant) and token == "".join(variant[j:]):
                i += 1
                j = len(variant)
            else:
                break
        if j != len(variant) or i == 0:
            continue
        orig_end = index_map[tokens[i - 1][2] - 1] + 1
        score = (tokens[i - 1][2] - tokens[0][1], len(variant))
        if best is None or score > best[0]:
            best = (score, orig_end, variant)
    if best is not None:
        _score, orig_end, variant = best
        rest = _strip_name_separator(content[orig_end:])
        if (len(variant) == 1 and variant[0] in _NAME_COMMON_WORDS and rest
                and not rest.startswith(PREFIX)):
            between = content[orig_end:len(content) - len(rest)]
            if not re.search(r"[^\s]", between):
                return None
        return rest.strip()
    # Symbol/emoji-only ya CJK naam: "🤖 hello", "谜你好".
    stripped = content.lstrip()
    for raw in _bot_raw_names(message):
        raw_tokens = _name_tokens(raw)
        cjk = (len(raw_tokens) == 1 and len(raw_tokens[0]) <= 2 and any(
            "\u3040" <= c <= "\u30ff" or "\u3400" <= c <= "\u9fff"
            or "\uac00" <= c <= "\ud7a3" for c in raw_tokens[0]))
        if raw_tokens and not cjk:
            continue
        needle = raw_tokens[0] if cjk else raw.strip()
        if needle and stripped.casefold().startswith(needle.casefold()):
            return _strip_name_separator(stripped[len(needle):])
    return None


def _bare_command_text(rest: str):
    """Bina "!" ke asal command ko "!command" banao, warna None.

    Sirf mention/display-name ke baad istemal hota hai. "@Bot play song",
    "@Bot skip", "Enigma help", "Enigma tone list" waghera sab command
    chalegi, AI chat reply nahi hoga (Umair, 2026-12-18). Aam jumlay
    command nahi bante: "Enigma help me" / "Enigma clear me" AI chat hi
    rahegi, kyunke no-argument commands sirf akeli aur moderation
    commands sirf sahi argument ke sath pehchani jati hain.
    """
    m = re.match(r"([A-Za-z][\w-]*)(?:\s*[:,-])?[.!?]*"
                 r"(?:\s+(\S.*))?$", (rest or "").strip(), re.I | re.S)
    if not m:
        return None
    name = m.group(1).lower()
    args = (m.group(2) or "").strip()

    if name == "spamword":
        if args and not re.match(r"(?:add|remove|list)(?:\s+\S.*)?$",
                                 args, re.I | re.S):
            return None
    elif name in ("clear", "slowmode", "unban"):
        if args and not re.fullmatch(r"\d+", args):
            return None
    elif name in ("kick", "ban", "mute", "unmute"):
        if args and not re.match(r"(?:<@!?\d+>|\d+)(?:\s+\S.*)?$",
                                 args, re.S):
            return None
    elif name == "vol":
        if args and not re.fullmatch(r"(?:mute|full|1[0-5]|[1-9])", args, re.I):
            return None
    elif name in ("skip", "pause", "resume", "stop", "queue", "leave",
                  "ping", "help", "forgetme", "aiforget", "lock",
                  "unlock"):
        if args:
            return None
    elif name not in ("play", "ask", "ai", "chat", "tone"):
        return None
    return f"{PREFIX}{name}" + (f" {args}" if args else "")


def _bare_play_command_text(rest: str):
    """Purana naam: sirf bare play command, warna None."""
    command = _bare_command_text(rest)
    return command if command and command.startswith(f"{PREFIX}play") else None


_delete_warned_at: dict = {}
_delete_backoff_until = [0.0]  # Discord 429 ke baad delete try rokne ka time


async def _safe_delete_message(message, what="spam") -> bool:
    """Message delete karo; Missing Permissions (403/50013) par console
    spam na ho. Bot ke paas Manage Messages na ho to ek hi baar (har 30
    minute mein, per channel) saaf hint print hota hai. True = delete hua."""
    guild = getattr(message, "guild", None)
    channel = getattr(message, "channel", None)
    author = getattr(message, "author", None)
    if time.time() < _delete_backoff_until[0]:
        return False  # 429 backoff: try rokna hai, warna limit lambi hogi

    def _warn_no_permission():
        key = (getattr(guild, "id", 0), getattr(channel, "id", 0))
        now = time.time()
        if now - _delete_warned_at.get(key, 0) > 1800:
            _delete_warned_at[key] = now
            print(f"{what} delete skip: bot ke paas Manage Messages nahi "
                  f"guild={key[0]} channel={key[1]} — role/channel "
                  f"permission mein 'Manage Messages' on karo", flush=True)
            _record_recent_error(f"Permission missing: Manage Messages ({what} delete skipped)", getattr(guild, "name", ""), getattr(channel, "name", ""), "", what)

    try:
        me = getattr(guild, "me", None)
        if me is not None and channel is not None:
            if not channel.permissions_for(me).manage_messages:
                _warn_no_permission()
                return False
        await message.delete()
        return True
    except discord.NotFound:
        return False  # message pehle hi delete ho chuka
    except discord.Forbidden:
        _warn_no_permission()
        return False
    except discord.HTTPException as e:
        # Fail log mein user + channel lazmi (Umair, 2026-12-24): pehle
        # sirf guild aata tha, spammer ka naam pata hi nahi chalta tha.
        print(f"{what} delete failed guild={getattr(guild, 'id', 0)} "
              f"channel={getattr(channel, 'id', 0)} "
              f"({getattr(channel, 'name', '')}) "
              f"user={getattr(author, 'id', 0)} ({author}): {e}",
              flush=True)
        _record_recent_error(
            f"{what} delete failed: {e}", getattr(guild, "name", ""),
            getattr(channel, "name", ""), str(author or ""), what)
        if getattr(e, "status", None) == 429:
            _retry = getattr(e, "retry_after", None) or 120
            _delete_backoff_until[0] = time.time() + max(60, min(300, _retry))
            print(f"Delete backoff ON {int(_delete_backoff_until[0]-time.time())}s "
                  f"(Discord 429 rate-limit)", flush=True)
        return False


def _prefixed_command_text(message: discord.Message):
    """Mention/display-name command ho to command text, warna None.

    "@Bot !play song", "Enigma !play song", "@Bot play song/link",
    "Enigma play song/link", "@Bot skip/help/tone list" waghera sab par
    asal command chalegi, AI chat reply nahi hoga
    (Umair, 2026-12-17/18). Command na ho to bina "!" wali mention/naam
    AI chat hai. Plain "!play"
    yahan None hai, wo process_commands se pehle ki tarah chalta hai.
    """
    content = (message.content or "").strip()
    if not content or content.startswith(PREFIX):
        return None
    if bot.user:
        m = re.match(rf"^<@!?{bot.user.id}>[\s,;:]*"
                     rf"({re.escape(PREFIX)}[A-Za-z].*)$", content, re.S)
        if m:
            return m.group(1).strip()
        m = re.match(rf"^<@!?{bot.user.id}>[\s,;:]*(.*)$", content, re.S)
        if m:
            bare_command = _bare_command_text(m.group(1))
            if bare_command:
                return bare_command
    rest = _display_name_rest(message)
    if rest and re.match(rf"{re.escape(PREFIX)}[A-Za-z]", rest):
        return rest
    if rest:
        return _bare_command_text(rest)
    return None

async def _process_prefixed_command(message: discord.Message, command_text: str):
    """Mention/naam hata kar command chalao, asal content wapas rakh do."""
    original = message.content
    message.content = command_text
    try:
        await bot.process_commands(message)
    finally:
        message.content = original



async def _ai_send(message: discord.Message, text: str):
    try:
        sent = await message.reply(text, allowed_mentions=NO_PING, mention_author=False)
    except discord.HTTPException:
        sent = await message.channel.send(text, allowed_mentions=NO_PING)
    AI_MSG_IDS.append(sent.id)
    return sent


# Specific saved AI replies (Umair, 2026-12-24): AI chat mein koi
# owner/Asif ka naam likhe ya win/lose maange to OpenAI ki jagah sirf
# ye saved replies aayenge, dono bari bari (1 phir 2, phir 1...).
_SPECIFIC_AI_REPLIES = {
    "owner": (
        "Oyaaa Zalim Chup kar ka play karo",
        "Hmara Owner to bohat masoom ha",
    ),
    "win_lose": (
        "Papa ne bola hai kisi ko win/lose nahi dena, chup karke play karo",
        "Agr win chahiya to pahla Owner sa permission loo",
    ),
}
_specific_ai_reply_next = {"owner": 0, "win_lose": 0}
# Owner dashboard se add kiye gaye specific replies: trigger -> replies.
# File mein save hote hain taake restart ke baad bhi rahen.
SPECIFIC_AI_FILE = os.environ.get(
    "SPECIFIC_AI_REPLIES_FILE",
    os.path.join(BASE_DIR, "specific_ai_replies.json"))
_custom_specific_replies: dict[str, list[str]] = {}
_custom_specific_next: dict[str, int] = {}
_deleted_builtin_specific: set[str] = set()  # "owner" / "win_lose"
_server_specific_replies: dict[str, dict[str, list[str]]] = {}  # gid -> trigger -> replies (sirf us server)
_server_specific_next: dict[str, int] = {}
_server_deleted_specific: dict[str, set[str]] = {}  # gid -> us server mein delete kiye global replies
MAX_SERVER_SPECIFIC = 50


def _specific_trigger_key(trigger: str) -> str:
    return " ".join(str(trigger or "").strip().lower().split())


def _specific_replies_load():
    global _custom_specific_replies, _deleted_builtin_specific
    global _server_specific_replies, _server_deleted_specific
    try:
        with open(SPECIFIC_AI_FILE, encoding="utf-8") as f:
            data = json.load(f)
        rows = data.get("custom") if isinstance(data, dict) else None
        if not isinstance(rows, dict):
            rows = {}
        _custom_specific_replies = {
            _specific_trigger_key(k): [str(x)[:500] for x in v if str(x).strip()][:5]
            for k, v in rows.items()
            if _specific_trigger_key(k) and isinstance(v, list)
            and any(str(x).strip() for x in v)
        }
        deleted = data.get("deleted_builtin") if isinstance(data, dict) else None
        _deleted_builtin_specific = {
            str(k) for k in deleted if str(k) in _SPECIFIC_AI_REPLIES
        } if isinstance(deleted, list) else set()
        srv_custom = data.get("server_custom") if isinstance(data, dict) else None
        _server_specific_replies = {}
        if isinstance(srv_custom, dict):
            for gid, rows in srv_custom.items():
                if not str(gid).isdigit() or not isinstance(rows, dict):
                    continue
                clean = {
                    _specific_trigger_key(k): [str(x)[:500] for x in v if str(x).strip()][:5]
                    for k, v in rows.items()
                    if _specific_trigger_key(k) and isinstance(v, list)
                    and any(str(x).strip() for x in v)
                }
                if clean:
                    _server_specific_replies[str(gid)] = dict(
                        list(clean.items())[:MAX_SERVER_SPECIFIC])
        srv_deleted = data.get("server_deleted") if isinstance(data, dict) else None
        _server_deleted_specific = {}
        if isinstance(srv_deleted, dict):
            for gid, keys in srv_deleted.items():
                if str(gid).isdigit() and isinstance(keys, list):
                    clean = {str(k) for k in keys
                             if str(k) in _SPECIFIC_AI_REPLIES
                             or str(k) in _custom_specific_replies}
                    if clean:
                        _server_deleted_specific[str(gid)] = clean
    except (OSError, ValueError, TypeError):
        _custom_specific_replies = {}
        _deleted_builtin_specific = set()
        _server_specific_replies, _server_deleted_specific = {}, {}


def _specific_replies_save():
    _save_json_background(SPECIFIC_AI_FILE,
                          {"custom": _custom_specific_replies,
                           "deleted_builtin": sorted(_deleted_builtin_specific),
                           "server_custom": _server_specific_replies,
                           "server_deleted": {g: sorted(v) for g, v in
                                              _server_deleted_specific.items()}})


_specific_replies_load()
_OWNER_NAME_RE = re.compile(r"\b(owner|asif)\b", re.I)
_WIN_LOSE_REQUEST_RES = (
    re.compile(r"\b(mujhe|muja|mujhy|mjhe|mujhko|give me|i want|i need|want|need)\b"
               r"[^.!?]{0,40}\b(win|lose)\b", re.I),
    re.compile(r"\b(win|lose)\b[^.!?]{0,25}\b"
               r"(do|de do|dedo|de|chahiya|chahiye|please|plz|give)\b", re.I),
)


def _specific_match(t: str, trigger: str) -> bool:
    # Har trigger comma se alag naam/words ho sakte hain:
    # "owner, asif" matlab in mein se koi bhi aaye to reply.
    return any(re.search(r"(?<!\w)" + re.escape(part) + r"(?!\w)", t)
               for part in [x.strip() for x in trigger.split(",") if x.strip()])


def _specific_ai_reply(text: str, guild_id=None):
    """Saved reply ya None.

    Order: is server ke apne triggers, phir global custom (jo is server
    mein delete na hon), phir built-in win/lose, phir owner/Asif.
    Server dashboard se add/delete sirf usi server par asar karta hai;
    DM aur baaki servers par global replies chalte hain.
    Replies bari bari aati hain.
    """
    t = " ".join(str(text or "").lower().split())
    gid = str(guild_id or "")
    server_replies = _server_specific_replies.get(gid, {}) if gid else {}
    for trigger in sorted(server_replies, key=len, reverse=True):
        if _specific_match(t, trigger):
            replies = server_replies[trigger]
            slot = f"{gid}:{trigger}"
            idx = _server_specific_next.get(slot, 0) % len(replies)
            _server_specific_next[slot] = idx + 1
            return replies[idx]
    server_deleted = _server_deleted_specific.get(gid, set()) if gid else set()
    for trigger in sorted(_custom_specific_replies, key=len, reverse=True):
        if trigger in server_deleted:
            continue
        if _specific_match(t, trigger):
            replies = _custom_specific_replies[trigger]
            idx = _custom_specific_next.get(trigger, 0) % len(replies)
            _custom_specific_next[trigger] = idx + 1
            return replies[idx]
    if ("win_lose" not in _deleted_builtin_specific
            and "win_lose" not in server_deleted
            and any(rx.search(t) for rx in _WIN_LOSE_REQUEST_RES)):
        category = "win_lose"
    elif ("owner" not in _deleted_builtin_specific
            and "owner" not in server_deleted
            and _OWNER_NAME_RE.search(t)):
        category = "owner"
    else:
        return None
    replies = _SPECIFIC_AI_REPLIES[category]
    idx = _specific_ai_reply_next[category] % len(replies)
    _specific_ai_reply_next[category] += 1
    return replies[idx]


def _specific_rows(guild_id=None):
    gid = str(guild_id or "")
    if not gid:
        rows = [
            {"id": "owner", "trigger": "owner, asif",
             "replies": list(_SPECIFIC_AI_REPLIES["owner"]), "builtin": True,
             "deleted": "owner" in _deleted_builtin_specific},
            {"id": "win_lose", "trigger": "win / lose maangna",
             "replies": list(_SPECIFIC_AI_REPLIES["win_lose"]), "builtin": True,
             "deleted": "win_lose" in _deleted_builtin_specific},
        ]
        rows += [{"id": k, "trigger": k, "replies": list(v), "builtin": False}
                 for k, v in sorted(_custom_specific_replies.items())]
        return rows
    server_deleted = _server_deleted_specific.get(gid, set())
    rows = []
    for bid, trigger in (("owner", "owner, asif"),
                         ("win_lose", "win / lose maangna")):
        if bid in _deleted_builtin_specific:
            continue  # bot owner ne global delete kiya hai, yahan restore nahi hoga
        rows.append({"id": bid, "trigger": trigger,
                     "replies": list(_SPECIFIC_AI_REPLIES[bid]),
                     "builtin": True, "server": False,
                     "deleted": bid in server_deleted})
    rows += [{"id": k, "trigger": k, "replies": list(v), "builtin": False,
              "server": False, "deleted": k in server_deleted}
             for k, v in sorted(_custom_specific_replies.items())]
    rows += [{"id": k, "trigger": k, "replies": list(v), "builtin": False,
              "server": True, "deleted": False}
             for k, v in sorted(_server_specific_replies.get(gid, {}).items())]
    return rows

async def ai_reply(message: discord.Message, user_text: str):
    uid = message.author.id
    user_text = user_text.strip()
    if not user_text:
        await _ai_send(message, "Hello! 😄 How can I help you?")
        return
    scope = _ai_scope(message)
    now = time.time()
    if now - _ai_last.get(scope, 0.0) < AI_COOLDOWN:
        try:
            await message.reply("⚠️ Please wait a second before sending another AI message.",
                                allowed_mentions=NO_PING, mention_author=False, delete_after=4)
        except discord.HTTPException:
            pass
        return
    _ai_last[scope] = now
    is_dm = message.guild is None
    specific = _specific_ai_reply(
        user_text, message.guild.id if message.guild else None)
    if specific:
        # Saved reply: OpenAI call nahi hogi, jawab bilkul wahi hoga.
        _ai_add(scope, uid, user_text[:4000], specific, is_dm,
                str(getattr(message.author, "display_name", "") or ""),
                str(getattr(message.author, "name", "") or ""))
        await _ai_send(message, specific)
        return
    if not OPENAI_API_KEY:
        try:
            await message.reply("⚠️ AI chat is not set up yet. Please try again later.",
                                allowed_mentions=NO_PING, mention_author=False)
        except discord.HTTPException:
            pass
        return
    async with _ai_locks[scope]:
        # Typing indicator background mein: us ki API call AI request
        # ko rok kar reply late na kare.
        async def _typing():
            try:
                async with message.channel.typing():
                    await asyncio.sleep(120)
            except Exception:  # noqa: BLE001
                pass
        _typing_task = asyncio.ensure_future(_typing())
        try:
            answer = await ask_openai(_ai_history(scope, is_dm), user_text[:4000],
                                      tone_system_prompt(message))
            _ai_add(scope, uid, user_text[:4000], answer, is_dm,
                    str(getattr(message.author, "display_name", "") or ""),
                    str(getattr(message.author, "name", "") or ""))
            _typing_task.cancel()
            for chunk in _chunks(answer):
                await _ai_send(message, chunk)
        except Exception as e:  # noqa: BLE001
            _typing_task.cancel()
            print(f"AI reply error for {uid}: {type(e).__name__}: {e}", flush=True)
            if isinstance(e, OpenAIKeyExpiredError):
                warning = ("⚠️ Warning: OpenAI API key has expired. "
                           "Please try again later.")
            else:
                warning = "Oops 😅 AI is busy or unavailable right now. Please try again later."
            try:
                await message.reply(warning,
                                    allowed_mentions=NO_PING, mention_author=False)
            except discord.HTTPException:
                pass


# ---------------- anti-spam state ----------------
msg_times: dict[tuple, deque] = defaultdict(deque)  # (guild_id,user_id) -> timestamps
last_text: dict[tuple, tuple[str, int]] = {}         # (guild_id,user_id) -> (text,count)
INVITE_RE = re.compile(r"(discord\.gg/|discord\.com/invite/)", re.I)
SPAM_LIMIT, SPAM_WINDOW = 5, 5        # 5 messages in 5 seconds = spam
REPEAT_LIMIT = 5                      # same message 5th time = action; 2nd/3rd/4th stay (Umair rule)


def is_mod(member: discord.Member) -> bool:
    p = member.guild_permissions
    return p.administrator or p.kick_members or p.ban_members or p.moderate_members


STAFF_ROLE_WORDS = ("admin", "ceo", "owner", "mic", "host")


def _is_staff_role_name(name: str) -> bool:
    # NFKC so fancy-font role names (𝗔𝗱𝗺𝗶𝗻, 𝗠𝗶𝗰 𝗛𝗼𝘀𝘁) match too.
    normalized = unicodedata.normalize("NFKC", name).lower()
    return any(word in normalized for word in STAFF_ROLE_WORDS)


_staff_cache: dict = {}


def is_staff(member) -> bool:
    """Staff = server owner, administrators, Manage Server / moderator
    permission holders, or Admin/CEO/Owner/Mic/Host roles
    (Umair, 2026-12-15; Manage Server added 2026-12-17 so a member who
    can manage the server is not silently ignored by list commands)."""
    if not isinstance(member, discord.Member):
        return False
    perms = member.guild_permissions
    # Roles/permissions badlein to key badal jayegi; warna har message
    # par fancy role naam NFKC se dobara check nahi honge.
    cache_key = (member.guild.id if member.guild else 0, member.id,
                 getattr(perms, "value", 0),
                 tuple(getattr(r, "id", 0) for r in member.roles),
                 bool(member.guild and member.id == member.guild.owner_id))
    cached = _staff_cache.get(cache_key)
    if cached is not None:
        return cached
    if cache_key[-1]:
        result = True
    elif (perms.administrator or perms.manage_guild or perms.moderate_members
            or perms.kick_members or perms.ban_members):
        result = True
    else:
        result = any(_is_staff_role_name(role.name) for role in member.roles)
    if len(_staff_cache) > 4096:
        _staff_cache.clear()
    _staff_cache[cache_key] = result
    return result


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
            _SPAM_WORDS_CACHE = {
                str(k): [w for w in v if isinstance(w, str) and w.strip()]
                for k, v in data.items() if isinstance(v, list)
            } if isinstance(data, dict) else {}
        except Exception:  # noqa: BLE001
            _SPAM_WORDS_CACHE = {}
    return _SPAM_WORDS_CACHE


def _save_spam_words(data: dict) -> None:
    # File sirf add/remove par likhi jati hai.
    global _SPAM_WORDS_CACHE
    _SPAM_WORDS_CACHE = data
    tmp = SPAM_WORDS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, SPAM_WORDS_FILE)


def guild_spam_words(guild_id: int) -> list:
    return list(_load_spam_words().get(str(guild_id), []))


_SPAM_RE_CACHE: dict[int, tuple] = {}


def find_spam_word(guild_id: int, content: str):
    # Fast: compiled regex memory cache se, har message par disk/regex-compile nahi.
    words = tuple(w for w in guild_spam_words(guild_id) if isinstance(w, str) and w.strip())
    if not words:
        return None
    cached = _SPAM_RE_CACHE.get(guild_id)
    if not cached or cached[0] != words:
        pattern = re.compile(r"(?<!\w)(" + "|".join(re.escape(w.lower()) for w in words) + r")(?!\w)")
        cached = (words, pattern)
        _SPAM_RE_CACHE[guild_id] = cached
    m = cached[1].search(content.lower())
    return m.group(1) if m else None


def _spam_warning_embed(member, description: str) -> discord.Embed:
    """Musico-style spam warning: user ka naam/avatar upar, warning neeche.

    Spam word kabhi repeat nahi hota. Delete rule pehle jaisa hi hai:
    spam message foran delete, warning 2 seconds baad auto-delete.
    """
    name = str(getattr(member, "display_name", None)
               or getattr(member, "name", None) or member)[:256]
    embed = discord.Embed(
        description=str(description)[:4096],
        color=discord.Color.from_rgb(139, 92, 246),
    )
    avatar = getattr(member, "display_avatar", None) or getattr(member, "avatar", None)
    icon_url = str(getattr(avatar, "url", "") or "")
    if icon_url:
        embed.set_author(name=name, icon_url=icon_url)
    else:
        embed.set_author(name=name)
    return embed


async def _send_spam_warning(message, description: str) -> None:
    # Fast: delete_after Discord ko hi schedule kar deta hai, alag task nahi.
    try:
        await message.channel.send(
            embed=_spam_warning_embed(message.author, description),
            delete_after=2,
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except discord.HTTPException:
        pass



# ---------------- server approval (owner only) ----------------
# Naya server bot add kar sakta hai, lekin jab tak owner approve na kare
# bot wahan kaam nahi karega. Approved list remote archive mein rehti hai
# taake redeploy par khatam na ho. Pehli dafa list khaali ho to jin
# servers mein bot pehle se hai wo approved maan liye jate hain.
_approved_guilds = set()
_approved_loaded = False
_app_owner_id = None
_approval_notice_at = {}


def _approved_url(path=""):
    url = f"{FIREBASE_DATABASE_URL}/approved_guilds{path}.json"
    if FIREBASE_ID_TOKEN:
        url += "?auth=" + urllib.parse.quote(FIREBASE_ID_TOKEN)
    return url


async def _load_approved_guilds():
    global _approved_loaded
    if _approved_loaded:
        return
    _approved_loaded = True
    if not FIREBASE_DATABASE_URL:
        _approved_guilds.update(g.id for g in bot.guilds)
        print("Approval list: remote store nahi, mojooda servers approved")
        return
    try:
        session = _http_session()
        async with session.get(
                _approved_url(),
                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            data = await resp.json()
        if isinstance(data, dict) and data:
            _approved_guilds.update(
                int(k) for k, v in data.items() if v and str(k).isdigit())
            print(f"Approval list loaded: {len(_approved_guilds)} servers")
            return
        # Pehli dafa: mojooda servers approved, naye approval maangenge.
        _approved_guilds.update(g.id for g in bot.guilds)
        async with session.put(
                _approved_url(),
                json={str(g.id): True for g in bot.guilds},
                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            await resp.read()
        print(f"Approval list seeded: {len(_approved_guilds)} servers")
    except Exception as e:  # noqa: BLE001
        print(f"Approval list load error: {type(e).__name__}", flush=True)
        if not _approved_guilds:
            _approved_guilds.update(g.id for g in bot.guilds)


async def _save_approved_guild(guild_id, approved):
    if not FIREBASE_DATABASE_URL:
        return
    try:
        session = _http_session()
        async with session.put(
                _approved_url(f"/{int(guild_id)}"),
                json=bool(approved),
                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            await resp.read()
    except Exception as e:  # noqa: BLE001
        print(f"Approval save error: {type(e).__name__}", flush=True)


async def _is_app_owner(user_id):
    global _app_owner_id
    if _app_owner_id is None:
        try:
            info = await bot.application_info()
            owner = getattr(info, "owner", None)
            _app_owner_id = getattr(owner, "id", None)
        except Exception:  # noqa: BLE001
            _app_owner_id = 0
    return bool(_app_owner_id) and int(user_id) == int(_app_owner_id)


def _guild_approved(guild_id):
    return int(guild_id) in _approved_guilds


@bot.command(name="approve", hidden=True, help="Owner only")
async def approve_server(ctx, guild_id: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    target = None
    if guild_id.strip().isdigit():
        target = int(guild_id.strip())
    elif ctx.guild:
        target = ctx.guild.id
    if not target:
        await ctx.send("Use `!approve` in the server, or `!approve <server ID>`.")
        return
    _approved_guilds.add(target)
    await _save_approved_guild(target, True)
    guild = bot.get_guild(target)
    await ctx.send(f"✅ Approved: **{guild.name if guild else target}** (`{target}`)")


@bot.command(name="unapprove", hidden=True, help="Owner only")
async def unapprove_server(ctx, guild_id: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    target = None
    if guild_id.strip().isdigit():
        target = int(guild_id.strip())
    elif ctx.guild:
        target = ctx.guild.id
    if not target:
        await ctx.send("Use `!unapprove` in the server, or `!unapprove <server ID>`.")
        return
    _approved_guilds.discard(target)
    await _save_approved_guild(target, False)
    guild = bot.get_guild(target)
    await ctx.send(f"🚫 Approval removed: **{guild.name if guild else target}** (`{target}`)")


@bot.command(name="approved", hidden=True, help="Owner only")
async def approved_servers(ctx):
    if not await _is_app_owner(ctx.author.id):
        return
    lines = []
    for gid in sorted(_approved_guilds):
        guild = bot.get_guild(gid)
        lines.append(f"• {guild.name if guild else 'Unknown'} (`{gid}`)")
    pending = [g for g in bot.guilds if g.id not in _approved_guilds]
    text = "**Approved servers**\n" + ("\n".join(lines) or "None")
    if pending:
        text += "\n\n**Pending approval**\n" + "\n".join(
            f"• {g.name} (`{g.id}`)" for g in pending)
    await ctx.send(text[:1900])



# ---------------- blocked users (owner only) ----------------
_blocked_users = set()
_MAINTENANCE = {"on": False}
_RECENT_COMMANDS = []
_RECENT_ERRORS = []
def _record_recent_error(error, guild="", channel="", user="", command=""):
    _RECENT_ERRORS.append({"error": str(error)[:200], "guild": str(guild or ""), "channel": str(channel or ""), "user": str(user or ""), "command": str(command or ""), "ts": int(time.time())})
    del _RECENT_ERRORS[:-20]
_heartbeat_fails = [0]
_blocked_loaded = False


def _blocked_url(path=""):
    url = f"{FIREBASE_DATABASE_URL}/blocked_users{path}.json"
    if FIREBASE_ID_TOKEN:
        url += "?auth=" + urllib.parse.quote(FIREBASE_ID_TOKEN)
    return url


async def _load_blocked_users():
    global _blocked_loaded
    if _blocked_loaded:
        return
    _blocked_loaded = True
    if not FIREBASE_DATABASE_URL:
        return
    try:
        session = _http_session()
        async with session.get(
                _blocked_url(),
                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            data = await resp.json()
        if isinstance(data, dict):
            _blocked_users.update(
                int(k) for k, v in data.items() if v and str(k).isdigit())
        print(f"Blocked users loaded: {len(_blocked_users)}")
    except Exception as e:  # noqa: BLE001
        print(f"Blocked users load error: {type(e).__name__}", flush=True)


async def _save_blocked_user(user_id, blocked):
    if not FIREBASE_DATABASE_URL:
        return
    try:
        session = _http_session()
        async with session.put(
                _blocked_url(f"/{int(user_id)}"), json=bool(blocked),
                timeout=aiohttp.ClientTimeout(total=10)) as resp:
            await resp.read()
    except Exception as e:  # noqa: BLE001
        print(f"Blocked user save error: {type(e).__name__}", flush=True)


@bot.command(name="block", hidden=True, help="Owner only")
async def block_user(ctx, user_id: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    if not user_id.strip().isdigit():
        await ctx.send("Use `!block <user ID>`.")
        return
    _blocked_users.add(int(user_id.strip()))
    await _save_blocked_user(int(user_id.strip()), True)
    await ctx.send(f"🚫 Blocked user `{user_id.strip()}`")


@bot.command(name="unblock", hidden=True, help="Owner only")
async def unblock_user(ctx, user_id: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    if not user_id.strip().isdigit():
        await ctx.send("Use `!unblock <user ID>`.")
        return
    _blocked_users.discard(int(user_id.strip()))
    await _save_blocked_user(int(user_id.strip()), False)
    await ctx.send(f"✅ Unblocked user `{user_id.strip()}`")


@bot.command(name="restart", hidden=True, help="Owner only")
async def restart_bot(ctx):
    if not await _is_app_owner(ctx.author.id):
        return
    await ctx.send("🔄 Restarting Enigma Bot...")
    print("Owner restart requested", flush=True)
    os.execv(sys.executable, [sys.executable] + sys.argv)


@bot.command(name="maintenance", hidden=True, help="Owner only")
async def maintenance_cmd(ctx, mode: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    _MAINTENANCE["on"] = mode.strip().lower() in ("on", "1", "yes")
    await ctx.send("🛠️ Maintenance mode " + ("ON — bot replies only to the owner."
                    if _MAINTENANCE["on"] else "OFF — bot is back for everyone."))


@bot.command(name="stopall", hidden=True, help="Owner only")
async def stop_all_music(ctx):
    if not await _is_app_owner(ctx.author.id):
        return
    n = 0
    for vc in list(bot.voice_clients):
        try:
            vc.stop(); await vc.disconnect(force=True); n += 1
        except Exception:  # noqa: BLE001
            pass
    await ctx.send(f"⏹️ Music stopped and voice left in {n} server(s).")


@bot.command(name="say", hidden=True, help="Owner only")
async def owner_say(ctx, channel_id: str = "", *, text: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    ch = bot.get_channel(int(channel_id)) if channel_id.strip().isdigit() else None
    if not ch or not text.strip():
        await ctx.send("Use `!say <channel ID> <message>`.")
        return
    await ch.send(text.strip()[:1900])
    await ctx.send("✅ Message sent.")


@bot.command(name="send", hidden=True, help="Owner only")
async def owner_send_all(ctx, *, text: str = ""):
    """!send <message>: send to ALL text channels of this server
    where the bot can view and send. Owner only."""
    if not await _is_app_owner(ctx.author.id):
        return
    if not text.strip():
        await ctx.send("Use `!send <call link or message>`.")
        return
    if not ctx.guild:
        await ctx.send("Use `!send` inside a server.")
        return
    sent, failed = await _announce_all_channels(ctx.guild, text.strip())
    await ctx.send(f"📣 Sent to {sent} channel(s)" +
                   (f", {failed} failed." if failed else "."))


@bot.command(name="dmuser", hidden=True, help="Owner only")
async def owner_dm(ctx, user_id: str = "", *, text: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    user = bot.get_user(int(user_id)) if user_id.strip().isdigit() else None
    if not user or not text.strip():
        await ctx.send("Use `!dmuser <user ID> <message>`.")
        return
    try:
        await user.send(text.strip()[:1900])
        await ctx.send("✅ DM sent.")
    except discord.HTTPException:
        await ctx.send("⚠️ DM could not be sent (user DMs may be closed).")


@bot.command(name="presence", hidden=True, help="Owner only")
async def owner_presence(ctx, *, text: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    label = text.strip()[:100] or "!help | moderation"
    await bot.change_presence(activity=discord.Game(name=label))
    await ctx.send(f"✅ Presence set: `{label}`")


@bot.command(name="leaveserver", hidden=True, help="Owner only")
async def owner_leave(ctx, guild_id: str = ""):
    if not await _is_app_owner(ctx.author.id):
        return
    g = bot.get_guild(int(guild_id)) if guild_id.strip().isdigit() else None
    if not g:
        await ctx.send("Use `!leaveserver <server ID>` with a server the bot is in.")
        return
    name = g.name
    await g.leave()
    await ctx.send(f"👋 Left server **{name}**.")



# ---------------- owner dashboard status heartbeat ----------------
_STATUS_TOPIC = os.environ.get("STATUS_TOPIC", "enigma-status-2180d2b601dc52b8")
_BOT_STARTED_AT = time.time()


async def _status_heartbeat():
    """Har 30s owner dashboard ke liye status/load bhejo."""
    while True:
        try:
            ram_mb = 0
            try:
                for line in open("/proc/self/status"):
                    if line.startswith("VmRSS:"):
                        ram_mb = int(line.split()[1]) // 1024
                        break
            except Exception:
                pass
            _np = globals().get("now_playing", {})
            _servers = []
            for g in bot.guilds:
                _perms = g.me.guild_permissions if g.me else None
                _missing = []
                if _perms:
                    for _label, _ok in {
                        "Manage Messages": _perms.manage_messages,
                        "Timeout Members": _perms.moderate_members,
                        "Connect": _perms.connect, "Speak": _perms.speak,
                        "Send Messages": _perms.send_messages,
                    }.items():
                        if not _ok:
                            _missing.append(_label)
                _track = _np.get(g.id) or {}
                _vc = g.voice_client
                _servers.append({
                    "id": str(g.id), "name": g.name,
                    "members": g.member_count or 0,
                    "approved": _guild_approved(g.id),
                    "voice": bool(_vc and _vc.is_connected()),
                    "playing": bool(_vc and _vc.is_playing()),
                    "paused": bool(_vc and _vc.is_paused()),
                    "song": str(_track.get("title", ""))[:120],
                    "missing_permissions": _missing,
                    "nick": (g.me.nick or "") if g.me else "",
                    "avatar": _safe_avatar(g),
                    "text_ch": len(g.text_channels), "voice_ch": len(g.voice_channels),
                    "stopped": str(g.id) in _SRV["paused"], "maint": str(g.id) in _SRV["maint"],
                    "call_repeat": _call_link_repeat_enabled(g.id),
                    "tone": _SRV["tone"].get(str(g.id), ""),
                    "tones": [[k, str(v[0])[:32]] for k, v in
                              list(all_tones(g.id).items())[:60]],
                })
            payload = {
                "type": "bot_status",
                "ts": int(time.time()),
                "online": True,
                "guilds": len(bot.guilds),
                "guild_ids": [str(g.id) for g in bot.guilds],
                "approved_ids": sorted(str(x) for x in _approved_guilds),
                "approved": len(_approved_guilds),
                "blocked_users": len(_blocked_users),
                "voice": sum(1 for vc in bot.voice_clients if vc.is_connected()),
                "ram_mb": ram_mb,
                "uptime_s": int(time.time() - _BOT_STARTED_AT),
                "latency_ms": round(bot.latency * 1000) if bot.latency else 0,
                "maintenance": _MAINTENANCE["on"],
                "bot_name": str(bot.user.name) if bot.user else "",
                "tones": [[k, str(v[0])[:32]] for k, v in list(all_tones().items())[:40]],
                "servers": _servers,
                "recent_commands": _RECENT_COMMANDS[-15:],
                "recent_errors": _RECENT_ERRORS[-10:],
            }
            session = _http_session()
            async with session.post(
                    f"https://ntfy.adminforge.de/{_STATUS_TOPIC}",
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=10)) as resp:
                await resp.read()
            _heartbeat_fails[0] = 0
        except Exception as e:  # noqa: BLE001
            _heartbeat_fails[0] += 1
            if _heartbeat_fails[0] >= 3:
                print(f"Status heartbeat error: {type(e).__name__}", flush=True)
        await asyncio.sleep(10)


# ---------------- owner dashboard direct control ----------------
_DASHBOARD_TOPIC = os.environ.get("DASHBOARD_TOPIC", "")
_DASHBOARD_PIN = os.environ.get("DASHBOARD_PIN", "")
_DASHBOARD_SECRET = os.environ.get("DASHBOARD_SECRET", "")
_DM_TOPIC = os.environ.get("DM_TOPIC", "")
_dashboard_seen = set()

# ---------------- per-server settings (server owner dashboard) ----------------
_SRV_FILE = os.environ.get("SERVER_SETTINGS_FILE", os.path.join(BASE_DIR, "server_settings.json"))
_SRV = {"paused": [], "maint": [], "blocked": {}, "tone": {},
        "call_repeat_off": [],  # absent = Call Link Repeat ON (default)
        # gid -> selected repeat channel ids. Guild absent = default:
        # saved announcement channels (purana behavior). Empty list =
        # OA ne sab remove kar diye, kahin repeat nahi hoga.
        "call_repeat_channels": {}}


def _srv_load():
    try:
        with open(_SRV_FILE, encoding="utf-8") as f:
            data = json.load(f)
        for k in ("paused", "maint", "call_repeat_off"):
            _SRV[k] = [str(x) for x in data.get(k, []) if str(x).isdigit()]
        _SRV["blocked"] = {str(g): [str(u) for u in us if str(u).isdigit()]
                           for g, us in data.get("blocked", {}).items() if isinstance(us, list)}
        _SRV["tone"] = {str(g): str(k) for g, k in data.get("tone", {}).items()}
        _SRV["call_repeat_channels"] = {
            str(g): [str(c) for c in cs if str(c).isdigit()]
            for g, cs in data.get("call_repeat_channels", {}).items()
            if isinstance(cs, list)}
    except Exception:
        pass


_srv_load()


def _srv_save():
    _save_json_background(_SRV_FILE, copy.deepcopy(_SRV))


def _safe_avatar(g):
    try:
        return str(g.me.display_avatar.url) if g.me else ""
    except Exception:
        return ""


def _dash_log(ok, cmd, g, info=""):
    name = g.name if g else "?"
    if ok:
        _RECENT_COMMANDS.append({"cmd": "dash:" + cmd, "guild": name, "user": "Dashboard", "ts": int(time.time())})
        del _RECENT_COMMANDS[:-30]
    else:
        _RECENT_ERRORS.append({"error": f"dashboard {cmd}: {info}"[:160], "guild": name, "ts": int(time.time())})
        del _RECENT_ERRORS[:-20]


async def _fetch_image_data_uri(url):
    import base64, ipaddress, socket
    u = urllib.parse.urlparse(url)
    if u.scheme != "https" or not u.hostname or len(url) > 500:
        raise ValueError("Image link https:// se shuru hona chahiye")
    infos = await asyncio.get_running_loop().getaddrinfo(u.hostname, 443, type=socket.SOCK_STREAM)
    if not infos or any(not ipaddress.ip_address(i[4][0]).is_global for i in infos):
        raise ValueError("Ye image link allowed nahi")  # SSRF roak: private/local address band
    async with _http_session().get(url, timeout=aiohttp.ClientTimeout(total=15), allow_redirects=False) as r:
        if r.status != 200:
            raise ValueError(f"Image download fail (HTTP {r.status})")
        ctype = r.headers.get("Content-Type", "").split(";")[0].strip().lower()
        if ctype not in ("image/png", "image/jpeg", "image/gif", "image/webp"):
            raise ValueError("Sirf png/jpg/gif/webp image allowed hai")
        data = b""
        async for chunk in r.content.iter_chunked(65536):
            data += chunk
            if len(data) > 2_000_000:
                raise ValueError("Image 2MB se choti honi chahiye")
    return f"data:{ctype};base64,{base64.b64encode(data).decode()}"


_AVATAR_CLAIM_LOCKS = {}
_AVATAR_CLAIMED = {}  # gid -> (sha256, ts): ek upload, ek hi consumer


async def _avatar_from_firebase(gid):
    # Do routes ek hi upload utha sakte hain: owner_server_avatar command
    # aur 15s wala _avatar_queue_poller. Pehla claim karke Firebase se
    # delete kar deta hai; doosre ko wahan null milta tha aur wo
    # "picture nahi mili" ValueError log karta tha, halanke picture
    # apply ho chuki hoti thi (26 Dec 22:22 OA). Lock + claimed marker:
    # doosra consumer chup chaap None le, error nahi.
    lock = _AVATAR_CLAIM_LOCKS.setdefault(str(gid), asyncio.Lock())
    async with lock:
        if not FIREBASE_DATABASE_URL:
            raise ValueError("FIREBASE_DATABASE_URL set nahi hai")
        url = f"{FIREBASE_DATABASE_URL}/server_avatars/{gid}.json"
        if FIREBASE_ID_TOKEN:
            url += "?auth=" + urllib.parse.quote(FIREBASE_ID_TOKEN)
        async with _http_session().get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
            if r.status != 200:
                raise ValueError(f"Firebase se picture nahi mili (HTTP {r.status})")
            v = await r.json()
        claimed = _AVATAR_CLAIMED.get(str(gid))
        recent = bool(claimed and time.time() - claimed[1] < 180)
        if (not isinstance(v, str) or len(v) > 2_800_000
                or not re.fullmatch(r"data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=]+", v)):
            if v is None and recent:
                return None  # doosra route pehle hi apply kar chuka hai
            raise ValueError("Upload ki hui picture nahi mili ya galat hai")
        digest = hashlib.sha256(v.encode()).hexdigest()
        if recent and claimed[0] == digest:
            # Delete fail hua tha, wahi picture phir mili: dobara apply
            # mat karo, sirf saaf karne ki koshish karo.
            try:
                async with _http_session().delete(url, timeout=aiohttp.ClientTimeout(total=10)) as r2:
                    await r2.read()
            except Exception:
                pass
            return None
        _AVATAR_CLAIMED[str(gid)] = (digest, time.time())
        try:
            async with _http_session().delete(url, timeout=aiohttp.ClientTimeout(total=10)) as r2:
                await r2.read()  # kaam ho gaya, Firebase se hata do
        except Exception:
            pass
        return v


async def _find_member(g, username, uid):
    if uid.isdigit():
        m = g.get_member(int(uid))
        if m:
            return m
        try:
            return await g.fetch_member(int(uid))
        except discord.HTTPException:
            return None
    name = username.lower().lstrip("@")
    if not name:
        return None
    names = lambda m: {m.name.lower(), (m.global_name or "").lower(), m.display_name.lower()}
    hits = [m for m in g.members if name in names(m)]
    if not hits:
        try:
            hits = [m for m in await g.query_members(query=name, limit=10) if name in names(m)]
        except Exception:
            hits = []
    return hits[0] if len(hits) == 1 else None



# ---------------- dashboard Firebase queue / results ----------------
def _fb_url(path):
    url = f"{FIREBASE_DATABASE_URL}/{path}.json"
    if FIREBASE_ID_TOKEN:
        url += "?auth=" + urllib.parse.quote(FIREBASE_ID_TOKEN)
    return url


async def _dash_result(reqid, kind, gid, data, ok=True):
    if not reqid or not FIREBASE_DATABASE_URL:
        return
    # Body khud encode karo: channel naam jaisi fancy unicode mein lone
    # surrogate ho to aiohttp json= wala unicode escape Firebase reject
    # kar sakta hai (400) aur result chup-chaap zaya ho jata tha.
    body = json.dumps(
        {"ts": int(time.time()), "ok": bool(ok), "kind": kind,
         "server": str(gid or ""), "data": data},
        ensure_ascii=False).encode("utf-8", "ignore")
    for attempt in (0, 1):
        try:
            session = _http_session()
            async with session.put(
                    _fb_url(f"dashboard_results/{reqid}"), data=body,
                    headers={"Content-Type": "application/json"},
                    timeout=aiohttp.ClientTimeout(total=10)) as r:
                _body = (await r.text())[:150]
                if r.status == 200:
                    return
                print(f"Dashboard result save HTTP {r.status} "
                      f"kind={kind} {_body}", flush=True)
        except Exception as e:
            print(f"Dashboard result save error: {type(e).__name__}",
                  flush=True)
        if attempt == 0:
            await asyncio.sleep(0.5)


async def _saved_ann_channels(gid):
    # Shared session: har call par naya TCP+TLS handshake nahi hota,
    # isliye Show Saved / announcement list fast load hoti hai.
    try:
        async with _http_session().get(
                _fb_url(f"saved_ann_channels/{gid}"),
                timeout=aiohttp.ClientTimeout(total=8)) as r:
            v=await r.json() if r.status==200 else None
        if isinstance(v, dict):
            v = [v[k] for k in sorted(v, key=lambda k: int(k)
                                       if str(k).isdigit() else 9999)]
        return [str(x) for x in v
                if str(x).isdigit()] if isinstance(v, list) else []
    except Exception:
        return []
async def _save_ann_channels(gid, ids):
    try:
        async with _http_session().put(
                _fb_url(f"saved_ann_channels/{gid}"), json=ids,
                timeout=aiohttp.ClientTimeout(total=8)) as r:
            await r.read()
            if r.status != 200:
                print(f"Saved channels save HTTP {r.status} gid={gid}",
                      flush=True)
            return r.status == 200
    except Exception as e:
        print(f"Saved channels save error: {type(e).__name__}", flush=True)
        return False
# Broadcast (announcement / call-link repeat) pacing, 2026-12-24:
# 429 ke doran bot 5 channels par foran try karke sab fail kar deta tha
# (14:03 card, 14:10 repeat). Ab broadcast sends ke darmiyan chhota gap
# hai, aur 429 aaye to Discord ke retry_after tak ruk kar sirf ek retry
# hoti hai — limit unlimited nahi hoti, lekin message zaya bhi nahi hota.
_broadcast_last_send = [0.0]
_BROADCAST_GAP = 1.1


async def _broadcast_send(ch, content):
    for attempt in (0, 1):
        gap = _BROADCAST_GAP - (time.time() - _broadcast_last_send[0])
        if gap > 0:
            await asyncio.sleep(gap)
        try:
            await ch.send(content[:1900],
                          allowed_mentions=discord.AllowedMentions(
                              everyone=True, users=False, roles=False))
            _broadcast_last_send[0] = time.time()
            return True
        except Exception as e:
            _broadcast_last_send[0] = time.time()
            if attempt == 0 and getattr(e, "status", None) == 429:
                wait = getattr(e, "retry_after", None) or 30
                wait = max(1.0, min(120.0, float(wait)))
                print(f"Broadcast 429 rate-limit, {wait:.0f}s ruk kar "
                      f"ek retry (channel={getattr(ch, 'id', '?')})",
                      flush=True)
                await asyncio.sleep(wait)
                continue
            raise
    return False


async def _announce_all_channels(g, text):
    sent = failed = 0
    saved=await _saved_ann_channels(g.id)
    channels=[c for c in g.text_channels if str(c.id) in saved]
    for ch in channels:
        try:
            perms = ch.permissions_for(g.me)
        except Exception:
            continue
        if not (perms.view_channel and perms.send_messages):
            continue
        try:
            await _broadcast_send(ch, text)
            sent += 1
        except Exception:
            failed += 1
    return sent, failed


# ---------------- OA staff call-link auto repeat ----------------
# Umair 2026-12-24: OA staff jab call link post kare to bot exact wahi
# message selected (saved announcement) channels mein auto repeat kare.
# Sirf call link wali post repeat hogi; staff ke dusre @everyone/@here
# messages repeat NAHI honge. Call link ki pehchan:
# voice channel ka mention <#id> ya discord.com/channels/<guild>/<id>
# link jo asal mein voice channel ho (Discord usi par green Join Voice
# card dikhata hai, OA-LIVE-CALL 1326775686668619816 par check hua).
# Band karna ho to env CALL_LINK_REPEAT=0.
CALL_LINK_REPEAT = os.environ.get("CALL_LINK_REPEAT", "1").strip().lower() not in ("0", "false", "no", "off")
CALL_LINK_GUILD_ID = 1325525717034733679  # OA TRICK GROUP
# 2026-12-24 ko Discord member list se mili OA staff list (numeric IDs
# screen par nahi dikhte, is liye username; username unique hota hai).
# In ke ilawa staff role/permission wala member bhi staff mana jayega
# (is_staff), taake offline/new staff miss na ho.
CALL_LINK_STAFF_USERNAMES = {
    "onlyyasif", "tehmii0069",          # OWNER
    "oyeparvez_41251",                   # CEO
    "khawar10968", "muskan083508",       # ADMIN
    "haseeb1779", "naiirobii", "billa804.",  # HOST
    "shoni22._68308",                    # SPECIAL
}
_call_repeat_seen: dict = {}  # (guild_id, content) -> last repeat time


def _call_link_repeat_enabled(guild_id) -> bool:
    """OA dashboard Call Link Repeat toggle. Default ON: sirf OFF
    karne par guild id server_settings call_repeat_off mein jati hai,
    is liye purani settings file par bhi default ON rehta hai.
    Env CALL_LINK_REPEAT=0 ho to hamesha OFF (owner kill-switch)."""
    return bool(CALL_LINK_REPEAT
                and str(guild_id) not in _SRV.get("call_repeat_off", []))


def _call_repeat_selected_ids(guild_id, saved_ids) -> list:
    """Repeat channels: OA selection ho to wahi, warna default saved
    announcement channels. Empty selection = kahin repeat nahi.
    Ye announcement saved list se ALAG hai; OA selection announcement
    channel IDs ko change nahi karti."""
    sel = _SRV.get("call_repeat_channels", {})
    if str(guild_id) not in sel:
        return [str(x) for x in saved_ids]
    return [str(x) for x in sel.get(str(guild_id), [])]


def _call_repeat_channel_rows(guild, saved_ids) -> list:
    """Dashboard list: guild ke saare text channels + selected flag.
    Sirf wahi channels selected dikhenge jo asal mein guild mein hain
    (allowed channels se intersect)."""
    selected = set(_call_repeat_selected_ids(guild.id, saved_ids))
    rows = []
    for ch in guild.text_channels:
        rows.append({"id": str(ch.id),
                     "name": str(getattr(ch, "name", "channel"))[:100],
                     "selected": str(ch.id) in selected})
    return rows


def _call_link_channel_ids(content: str, guild_id) -> list:
    """Message mein se call (voice) channel ke candidate IDs.
    <#id> mention aur apne hi guild ka channels link; dusre guild ka
    link ignore hoga."""
    ids = []
    for m in re.finditer(r"<#(\d{15,25})>", content or ""):
        if m.group(1) not in ids:
            ids.append(m.group(1))
    for m in re.finditer(
            r"discord(?:app)?\.com/channels/(\d{15,25})/(\d{15,25})",
            content or ""):
        if m.group(1) == str(guild_id) and m.group(2) not in ids:
            ids.append(m.group(2))
    return ids


def _is_call_link_staff(member) -> bool:
    name = (getattr(member, "name", "") or "").lower()
    return name in CALL_LINK_STAFF_USERNAMES or is_staff(member)


def _voice_call_ids(message) -> list:
    """Message mein asal voice channel ke IDs (text channel mention
    call link nahi hai)."""
    guild = getattr(message, "guild", None)
    if not guild:
        return []
    out = []
    for cid in _call_link_channel_ids(message.content or "", guild.id):
        if isinstance(guild.get_channel(int(cid)), discord.VoiceChannel):
            out.append(cid)
    return out


async def _repeat_call_link(message):
    """OA staff ki call-link post selected channels mein exact repeat.
    Return (sent, failed) agar repeat hua, warna None (koi action nahi).
    Source channel selected ho to us mein bhi repeat hota hai (Umair,
    2026-12-24); same post 120s ke andar dobara repeat
    nahi hoti (staff khud kai channels mein post kare to bot spam na
    kare). Selected channels = OA dashboard selection; selection na
    ho to default saved announcement channels; empty selection ho
    to kahin repeat nahi hoga."""
    guild = getattr(message, "guild", None)
    if not guild or guild.id != CALL_LINK_GUILD_ID \
            or not _call_link_repeat_enabled(guild.id):
        return None
    if getattr(message.author, "bot", False):
        return None
    content = (message.content or "").strip()
    if not content or content.startswith(PREFIX):
        return None
    if not _is_call_link_staff(message.author):
        return None
    voice_ids = _voice_call_ids(message)
    if not voice_ids:
        return None
    saved = await _saved_ann_channels(guild.id)
    selected = set(_call_repeat_selected_ids(guild.id, saved))
    # Safety intersect: sirf guild ke asal text channels mein repeat.
    targets = [ch for ch in guild.text_channels if str(ch.id) in selected]
    if not targets:
        return None  # empty selection / koi allowed channel nahi
    key = (guild.id, content)
    now = time.time()
    if now - _call_repeat_seen.get(key, 0) < 120:
        return None
    _call_repeat_seen[key] = now
    if len(_call_repeat_seen) > 256:
        _call_repeat_seen.clear()
        _call_repeat_seen[key] = now
    sent = failed = 0
    for ch in targets:
        try:
            perms = ch.permissions_for(guild.me)
        except Exception:
            continue
        if not (perms.view_channel and perms.send_messages):
            continue
        try:
            await _broadcast_send(ch, content)
            sent += 1
        except Exception:
            failed += 1
    print(f"Call link repeat guild={guild.id} user={message.author.id} "
          f"source_channel={message.channel.id} voice={','.join(voice_ids)} "
          f"sent={sent} failed={failed}", flush=True)
    return sent, failed


def _member_row(g, m):
    return {"display": m.display_name, "username": m.name,
            "id": str(m.id), "server": g.name, "server_id": str(g.id)}


async def _search_members(g, query):
    q = query.strip().lower().lstrip("@")
    if not q:
        return []
    def hit(m):
        return any(q in x.lower() for x in
                   (m.name, m.global_name or "", m.display_name) if x)
    found = {m.id: m for m in g.members if hit(m)}
    if len(found) < 20:
        try:
            for m in await g.query_members(query=query.strip(), limit=20):
                if hit(m):
                    found[m.id] = m
        except Exception:
            pass
    rows = [_member_row(g, m) for m in found.values()]
    rows.sort(key=lambda r: (r["display"].lower() != q,
                             r["username"].lower() != q, r["display"].lower()))
    return rows[:20]


async def _blocked_rows(g):
    rows, seen = [], set()
    for uid in _SRV["blocked"].get(str(g.id), []):
        if uid in seen:
            continue
        seen.add(uid)
        m = g.get_member(int(uid)) if uid.isdigit() else None
        rows.append({"id": uid, "scope": "server",
                     "display": m.display_name if m else "",
                     "username": m.name if m else ""})
    for uid in sorted(_blocked_users):
        su = str(uid)
        if su in seen:
            # already listed as server block; mark it also global
            for r in rows:
                if r["id"] == su:
                    r["scope"] = "both"
            continue
        seen.add(su)
        m = g.get_member(uid)
        rows.append({"id": su, "scope": "global",
                     "display": m.display_name if m else "",
                     "username": m.name if m else ""})
    return rows


async def _server_exec(t, d, reqid=""):
    parts = [x.strip() for x in d.split(" | ", 4)]
    gid = parts[0] if parts else ""
    g = bot.get_guild(int(gid)) if gid.isdigit() else None
    cmd = t[len("owner_server_"):]
    if not g:
        _dash_log(False, cmd, None, "server not found")
        # Result lazmi bhejo: warna dashboard list/search "Bot is taking
        # long" par 35s timeout khata hai, asal wajah kabhi nahi dikhti.
        await _dash_result(reqid, "error", gid,
                           {"error": "Server not found. The bot is not in "
                                     "this server."}, ok=False)
        return
    arg = lambda i: parts[i] if len(parts) > i else ""
    rest = " | ".join(parts[1:])
    result_sent = False
    try:
        if cmd == "membersearch":
            rows = await _search_members(g, rest)
            await _dash_result(reqid, "membersearch", gid, rows)
            result_sent = True
        elif cmd in ("spamword_add", "spamword_remove", "spamword_list"):
            data = _load_spam_words()
            words = data.setdefault(gid, [])
            word = rest.strip().lower()
            if cmd == "spamword_add" and word and word not in words:
                words.append(word); _save_spam_words(data)
            elif cmd == "spamword_remove" and word in words:
                words.remove(word); _save_spam_words(data)
            await _dash_result(reqid, "spamwords", gid, list(words))
            result_sent = True
        elif cmd == "blockedlist":
            await _dash_result(reqid, "blockedlist", gid,
                               await _blocked_rows(g))
            result_sent = True
        elif cmd == "sayall":
            if not rest:
                raise ValueError("Announcement message is empty")
            sent, failed = await _announce_all_channels(g, rest)
            await _dash_result(reqid, "announce", gid,
                               {"sent": sent, "failed": failed,
                                "server": g.name})
            result_sent = True
            if not sent:
                raise ValueError("No text channel could be sent to")
        elif cmd in ("startbot", "stopbot"):
            L = _SRV["paused"]
            if cmd == "stopbot" and gid not in L: L.append(gid)
            if cmd == "startbot" and gid in L: L.remove(gid)  # approval nahi badalta, sirf pause hatata hai
            _srv_save()
        elif cmd == "callrepeat":
            # OA dashboard: "gid | on/off/list",
            # "gid | select | <channel_id>", "gid | remove | <channel_id>".
            # Selection announcement saved list se ALAG hai
            # (call_repeat_channels); announcement IDs change nahi hote.
            mode = rest.strip().lower()
            L = _SRV.setdefault("call_repeat_off", [])
            if mode == "off" and gid not in L:
                L.append(gid); _srv_save()
            elif mode == "on" and gid in L:
                L.remove(gid); _srv_save()
            elif mode.startswith(("select", "remove")):
                action, _, cid = mode.partition("|")
                action, cid = action.strip(), cid.strip()
                ch = g.get_channel(int(cid)) if cid.isdigit() else None
                if ch is None or ch not in g.text_channels:
                    raise ValueError("That channel is not a text channel in this server.")
                sel_map = _SRV.setdefault("call_repeat_channels", {})
                if gid not in sel_map:
                    # Pehli change par default (saved announcement
                    # channels) se shuru karo, behavior achanak na badle.
                    sel_map[gid] = await _saved_ann_channels(gid)
                sel = sel_map[gid]
                if action == "select" and cid not in sel:
                    sel.append(cid)
                elif action == "remove" and cid in sel:
                    sel.remove(cid)
                _srv_save()
            elif mode not in ("on", "off", "list"):
                raise ValueError("Call Link Repeat: on, off, list, select ya remove bhejo")
            saved_ids = await _saved_ann_channels(gid)
            rows = _call_repeat_channel_rows(g, saved_ids)
            await _dash_result(reqid, "callrepeat", gid,
                               {"enabled": _call_link_repeat_enabled(gid),
                                "channels": rows,
                                "selected": [r["id"] for r in rows
                                             if r["selected"]]})
            result_sent = True
        elif cmd in ("maintenance_on", "maintenance_off"):
            L = _SRV["maint"]
            if cmd == "maintenance_on" and gid not in L: L.append(gid)
            if cmd == "maintenance_off" and gid in L: L.remove(gid)
            _srv_save()
        elif cmd == "stopmusic":
            vc = g.voice_client
            if vc:
                vc.stop(); await vc.disconnect(force=True)
        elif cmd == "leaveserver":
            await g.leave()
        elif cmd == "say":
            ch = g.get_channel(int(arg(1))) if arg(1).isdigit() else None
            text = " | ".join(parts[2:])
            if not ch or not hasattr(ch, "send") or not text:
                raise ValueError("Channel is not in this server or the message is empty")
            await ch.send(text[:1900], allowed_mentions=discord.AllowedMentions(everyone=True, users=False, roles=False))
        elif cmd in ("tone_add", "tone_remove", "tone_restore", "tone_list"):
            await _server_tone_exec(g, cmd, rest, reqid)
            result_sent = True
        elif cmd in ("specific_add", "specific_remove",
                     "specific_restore", "specific_list"):
            await _server_specific_exec(g, cmd, rest, reqid)
            result_sent = True
        elif cmd == "tone":
            key = _tone_key(rest)
            if key in ("", "reset", "default"):
                _SRV["tone"].pop(gid, None)
            elif key in all_tones(gid):
                _SRV["tone"][gid] = key
            else:
                raise ValueError("That tone does not exist")
            _srv_save()
        elif cmd in ("nick", "avatar"):
            payload = {}
            if cmd == "nick":
                payload["nick"] = None if rest.lower() in ("", "reset") else rest[:32]
            else:
                if rest.lower() in ("", "reset"):
                    payload["avatar"] = None
                elif rest == "fb:upload":  # dashboard se gallery upload
                    uri = await _avatar_from_firebase(gid)
                    if uri is None:
                        # Poller pehle hi apply kar chuka: ye success hai,
                        # error nahi, aur dobara PATCH bhi nahi.
                        payload = None
                    else:
                        payload["avatar"] = uri
                else:
                    payload["avatar"] = await _fetch_image_data_uri(rest)
            if payload is not None:
                await bot.http.request(discord.http.Route("PATCH", "/guilds/{guild_id}/members/@me", guild_id=g.id), json=payload)
        elif cmd in ("timeout", "untimeout", "kick", "ban", "unban", "block", "unblock", "dmuser"):
            username, uid, reason, extra = arg(1), arg(2), arg(3), arg(4)
            if uid and not uid.isdigit():
                raise ValueError("Invalid User ID")
            m = await _find_member(g, username, uid)
            target_id = m.id if m else (int(uid) if uid else 0)
            if not target_id:
                raise ValueError("Member not found (write the full username or give a User ID)")
            if target_id in (bot.user.id, g.owner_id) or await _is_app_owner(target_id):
                raise ValueError("Action is not allowed on this user")
            why = f"Dashboard: {reason}"[:400] if reason else "Server owner dashboard"
            if cmd in ("block", "unblock"):
                L = _SRV["blocked"].setdefault(gid, [])
                if cmd == "block" and str(target_id) not in L: L.append(str(target_id))
                if cmd == "unblock" and str(target_id) in L: L.remove(str(target_id))
                _srv_save()
            elif cmd == "ban":
                await g.ban(discord.Object(id=target_id), reason=why, delete_message_days=0)
            elif cmd == "unban":
                await g.unban(discord.Object(id=target_id), reason=why)
            else:
                if not m: raise ValueError("Ye user is server mein nahi hai")
                if cmd == "kick": await m.kick(reason=why)
                elif cmd == "untimeout": await m.timeout(None, reason=why)
                elif cmd == "timeout":
                    secs = max(60, min(int(extra) if extra.isdigit() else 3600, 2419200))
                    await m.timeout(timedelta(seconds=secs), reason=why)
                elif cmd == "dmuser":
                    if not extra: raise ValueError("DM message khali hai")
                    await m.send(extra[:1900])
        else:
            raise ValueError("This dashboard command is not supported by "
                             "the bot yet. Update/redeploy the bot, then "
                             "try again.")
        _dash_log(True, cmd, g)
        print(f"Dashboard server: {cmd} done ({g.name})", flush=True)
    except discord.Forbidden:
        _dash_log(False, cmd, g, "Bot ke paas permission/role kam hai")
        if reqid and not result_sent:
            await _dash_result(reqid, "error", gid,
                               {"error": "Bot ke paas permission/role kam hai"},
                               ok=False)
    except Exception as e:
        _dash_log(False, cmd, g, f"{type(e).__name__}: {e}")
        if reqid and not result_sent:
            await _dash_result(reqid, "error", gid,
                               {"error": str(e)[:200]}, ok=False)



def _tone_rows(guild_id=None):
    gid = str(guild_id or "")
    if not gid:
        rows = [{"key": k, "name": v[0], "builtin": True,
                 "deleted": k in _deleted_builtin_tones}
                for k, v in BUILTIN_TONES.items()]
        rows += [{"key": k, "name": v[0], "builtin": False,
                  "owner": _custom_tone_owners.get(k) == 0}
                 for k, v in _custom_tones.items()]
        return rows
    server_deleted = _server_deleted_tones.get(gid, set())
    rows = [{"key": k, "name": v[0], "builtin": True, "server": False,
             "deleted": k in server_deleted}
            for k, v in BUILTIN_TONES.items()
            if k not in _deleted_builtin_tones]
    rows += [{"key": k, "name": v[0], "builtin": False, "server": False,
              "owner": _custom_tone_owners.get(k) == 0,
              "deleted": k in server_deleted}
             for k, v in _custom_tones.items()]
    rows += [{"key": k, "name": v[0], "builtin": False, "server": True,
              "owner": False, "deleted": False}
             for k, v in _server_tones.get(gid, {}).items()]
    return rows

async def _owner_tone_exec(t, d, reqid=""):
    """Owner dashboard tone: global tone, har server/channel/DM mein
    !tone list mein direct available. Owner har tone delete kar sakta hai;
    deleted built-in restore bhi ho sakta hai."""
    try:
        if t == "owner_tone_add":
            if " | " not in d:
                raise ValueError("Write a tone name and prompt first.")
            name, prompt = [x.strip() for x in d.split(" | ", 1)]
            key = _tone_key(name)
            if not re.fullmatch(r"[^\W_][\w-]{0,31}", name):
                raise ValueError("Tone name: letters, numbers, _ or - only (max 32).")
            if key in ("list", "delete", "remove"):
                raise ValueError("That tone name is reserved. Use a new name.")
            if key in BUILTIN_TONES:
                if key in _deleted_builtin_tones:
                    raise ValueError("That built-in tone is deleted. Restore it from the tone list first.")
                raise ValueError("That is a built-in tone and cannot be overwritten.")
            if len(prompt) < 10:
                raise ValueError("Tone prompt is too short (minimum 10 characters).")
            if len(prompt) > MAX_TONE_PROMPT_CHARS:
                raise ValueError(f"Tone prompt is too long (maximum {MAX_TONE_PROMPT_CHARS} characters).")
            if key in _custom_tones and _custom_tone_owners.get(key) != 0:
                raise ValueError("That tone already belongs to another user. Use a new name.")
            if any(key in rows for rows in _server_tones.values()):
                raise ValueError("That tone name is used in a server. Use a new name.")
            if key not in _custom_tones and len(_custom_tones) >= MAX_CUSTOM_TONES:
                raise ValueError("The custom tone limit has been reached.")
            updated = key in _custom_tones
            _custom_tones[key] = (name, prompt)
            _custom_tone_owners[key] = 0  # owner-dashboard tone, user delete nahi kar sakta
            _tones_save()
            await _dash_result(reqid, "tones", "", {"tones": _tone_rows(),
                               "message": f"Tone {'updated' if updated else 'added'}: {name}. It is now available in all servers and channels."})
            print(f"Dashboard owner tone {'updated' if updated else 'added'}: {key}", flush=True)
        elif t == "owner_tone_remove":
            key = _tone_key(d)
            if key in BUILTIN_TONES:
                if key in _deleted_builtin_tones:
                    raise ValueError("That tone is already deleted.")
                if len(all_tones()) <= 1:
                    raise ValueError("At least one tone must remain. Add another tone first.")
                name = BUILTIN_TONES[key][0]
                _deleted_builtin_tones.add(key)
            elif key in _custom_tones:
                if len(all_tones()) <= 1:
                    raise ValueError("At least one tone must remain. Add another tone first.")
                name = _custom_tones[key][0]
                del _custom_tones[key]
                _custom_tone_owners.pop(key, None)
            else:
                raise ValueError("That tone was not found.")
            for slot, chosen in list(_tone_choice.items()):
                if chosen == key:
                    _tone_choice[slot] = _fallback_tone_key(slot.split(":", 1)[0])
            for gid, chosen in list(_SRV["tone"].items()):
                if chosen == key:
                    _SRV["tone"].pop(gid, None)
            for gid in list(_server_deleted_tones):
                _server_deleted_tones[gid].discard(key)
                if not _server_deleted_tones[gid]:
                    _server_deleted_tones.pop(gid, None)
            _tones_save(); _srv_save()
            await _dash_result(reqid, "tones", "", {"tones": _tone_rows(),
                               "message": f"Tone deleted: {name}."})
            print(f"Dashboard owner tone deleted: {key}", flush=True)
        elif t == "owner_tone_restore":
            key = _tone_key(d)
            if key not in BUILTIN_TONES or key not in _deleted_builtin_tones:
                raise ValueError("That deleted built-in tone was not found.")
            _deleted_builtin_tones.discard(key)
            _tones_save()
            await _dash_result(reqid, "tones", "", {"tones": _tone_rows(),
                               "message": f"Tone restored: {BUILTIN_TONES[key][0]}."})
            print(f"Dashboard owner tone restored: {key}", flush=True)
        else:  # owner_tone_list
            await _dash_result(reqid, "tones", "", {"tones": _tone_rows()})
    except ValueError as e:
        await _dash_result(reqid, "tones", "", {"error": str(e), "tones": _tone_rows()}, ok=False)
        print(f"Dashboard owner tone failed: {e}", flush=True)


async def _owner_specific_exec(t, d, reqid=""):
    """Owner dashboard AI menu: specific reply add/remove/list.

    Add details JSON: {"trigger": "owner, asif",
                       "replies": ["reply 1", "reply 2"]}
    """
    try:
        if t == "owner_specific_add":
            try:
                data = json.loads(d)
            except ValueError:
                raise ValueError("Write a trigger and reply first.")
            trigger = _specific_trigger_key(data.get("trigger", ""))
            raw = data.get("replies") or []
            replies = [" ".join(str(x).split())[:500]
                       for x in raw if str(x).strip()][:5]
            if not trigger or len(trigger) > 120:
                raise ValueError("Trigger: write the name/words (maximum 120 characters).")
            if not replies:
                raise ValueError("Write at least one reply.")
            if any(trigger in rows for rows in _server_specific_replies.values()):
                raise ValueError("That specific reply is used in a server. Use different words.")
            if trigger not in _custom_specific_replies and len(_custom_specific_replies) >= 100:
                raise ValueError("The specific reply limit has been reached.")
            updated = trigger in _custom_specific_replies
            _custom_specific_replies[trigger] = replies
            _custom_specific_next[trigger] = 0
            _specific_replies_save()
            await _dash_result(reqid, "specific", "",
                               {"specific": _specific_rows(),
                                "message": f"Specific reply {'updated' if updated else 'added'}: {trigger}"})
            print(f"Dashboard specific reply {'updated' if updated else 'added'}: {trigger}", flush=True)
        elif t in ("owner_specific_remove", "owner_specific_restore"):
            trigger = _specific_trigger_key(d)
            builtin_id = {"owner": "owner", "owner, asif": "owner",
                          "win_lose": "win_lose",
                          "win / lose maangna": "win_lose"}.get(trigger)
            if builtin_id:
                label = "owner, asif" if builtin_id == "owner" else "win / lose maangna"
                if t == "owner_specific_remove":
                    if builtin_id in _deleted_builtin_specific:
                        raise ValueError("That specific reply is already deleted.")
                    _deleted_builtin_specific.add(builtin_id)
                    message = f"Specific reply deleted: {label}"
                else:
                    if builtin_id not in _deleted_builtin_specific:
                        raise ValueError("That deleted specific reply was not found.")
                    _deleted_builtin_specific.discard(builtin_id)
                    message = f"Specific reply restored: {label}"
                if t == "owner_specific_remove":
                    for gid in list(_server_deleted_specific):
                        _server_deleted_specific[gid].discard(builtin_id)
                        if not _server_deleted_specific[gid]:
                            _server_deleted_specific.pop(gid, None)
                _specific_replies_save()
                await _dash_result(reqid, "specific", "",
                                   {"specific": _specific_rows(),
                                    "message": message})
                print(f"Dashboard specific reply {message}", flush=True)
            elif t == "owner_specific_remove" and trigger in _custom_specific_replies:
                del _custom_specific_replies[trigger]
                _custom_specific_next.pop(trigger, None)
                for gid in list(_server_deleted_specific):
                    _server_deleted_specific[gid].discard(trigger)
                    if not _server_deleted_specific[gid]:
                        _server_deleted_specific.pop(gid, None)
                _specific_replies_save()
                await _dash_result(reqid, "specific", "",
                                   {"specific": _specific_rows(),
                                    "message": f"Specific reply deleted: {trigger}"})
                print(f"Dashboard specific reply deleted: {trigger}", flush=True)
            else:
                raise ValueError("That specific reply was not found.")
        else:  # owner_specific_list
            await _dash_result(reqid, "specific", "",
                               {"specific": _specific_rows()})
    except ValueError as e:
        await _dash_result(reqid, "specific", "",
                           {"error": str(e), "specific": _specific_rows()},
                           ok=False)
        print(f"Dashboard specific reply failed: {e}", flush=True)


def _dash_payload(rest: str) -> dict:
    """Dashboard details ka JSON hissa (gid ke baad wala)."""
    try:
        data = json.loads(rest)
    except ValueError:
        raise ValueError("Write the details first.")
    if not isinstance(data, dict):
        raise ValueError("Write the details first.")
    return data


async def _server_tone_exec(g, cmd, rest, reqid=""):
    """Server-owner dashboard (OA) AI tones: add/delete sirf is server ke liye.

    Add ki gayi tone sirf is server ke channels mein !tone list mein
    ayegi (DM/baaki servers mein nahi). Built-in/global tone delete
    karne se wo sirf is server mein hide hogi, Restore se wapas ayegi;
    baaki servers par koi asar nahi.
    """
    gid = str(g.id)
    try:
        if cmd == "tone_add":
            data = _dash_payload(rest)
            name = str(data.get("name", "")).strip()
            prompt = str(data.get("prompt", "")).strip()
            key = _tone_key(name)
            if not re.fullmatch(r"[^\W_][\w-]{0,31}", name):
                raise ValueError("Tone name: letters, numbers, _ or - only (max 32).")
            if key in ("list", "delete", "remove"):
                raise ValueError("That tone name is reserved. Use a new name.")
            if key in BUILTIN_TONES or key in _custom_tones:
                if key in _server_deleted_tones.get(gid, set()):
                    raise ValueError("That tone is deleted in this server. "
                                     "Restore it from the tone list first.")
                raise ValueError("That tone already exists. Use a new name.")
            if len(prompt) < 10:
                raise ValueError("Tone prompt is too short (minimum 10 characters).")
            if len(prompt) > MAX_TONE_PROMPT_CHARS:
                raise ValueError(f"Tone prompt is too long (maximum {MAX_TONE_PROMPT_CHARS} characters).")
            server_tones = _server_tones.setdefault(gid, {})
            if key not in server_tones and len(server_tones) >= MAX_SERVER_TONES:
                raise ValueError("The tone limit for this server has been reached.")
            updated = key in server_tones
            server_tones[key] = (name, prompt)
            _tones_save()
            await _dash_result(reqid, "tones", gid, {"tones": _tone_rows(gid),
                               "message": f"Tone {'updated' if updated else 'added'}: {name}. "
                                          "It is available only in this server."})
            print(f"Dashboard server tone {'updated' if updated else 'added'}: {key} guild={gid}", flush=True)
        elif cmd == "tone_remove":
            key = _tone_key(str(_dash_payload(rest).get("id", "")))
            server_tones = _server_tones.get(gid, {})
            if key in server_tones:
                if len(all_tones(gid)) <= 1:
                    raise ValueError("At least one tone must remain in this server. Add another tone first.")
                name = server_tones[key][0]
                del server_tones[key]
                if not server_tones:
                    _server_tones.pop(gid, None)
            elif key in all_tones(gid):
                if len(all_tones(gid)) <= 1:
                    raise ValueError("At least one tone must remain in this server. Add another tone first.")
                name = all_tones(gid)[key][0]
                _server_deleted_tones.setdefault(gid, set()).add(key)
            elif key in _server_deleted_tones.get(gid, set()):
                raise ValueError("That tone is already deleted in this server.")
            else:
                raise ValueError("That tone was not found in this server.")
            fallback = _fallback_tone_key(gid)
            for slot, chosen in list(_tone_choice.items()):
                if chosen == key and slot.startswith(gid + ":"):
                    _tone_choice[slot] = fallback
            if _SRV["tone"].get(gid) == key:
                _SRV["tone"].pop(gid, None)
            _tones_save(); _srv_save()
            await _dash_result(reqid, "tones", gid, {"tones": _tone_rows(gid),
                               "message": f"Tone deleted from this server: {name}."})
            print(f"Dashboard server tone deleted: {key} guild={gid}", flush=True)
        elif cmd == "tone_restore":
            key = _tone_key(str(_dash_payload(rest).get("id", "")))
            if key not in _server_deleted_tones.get(gid, set()):
                raise ValueError("That deleted tone was not found in this server.")
            if key not in BUILTIN_TONES and key not in _custom_tones:
                raise ValueError("That tone no longer exists.")
            if key in _deleted_builtin_tones:
                raise ValueError("That tone was deleted by the bot owner for all servers.")
            _server_deleted_tones[gid].discard(key)
            if not _server_deleted_tones[gid]:
                _server_deleted_tones.pop(gid, None)
            _tones_save()
            name = (BUILTIN_TONES.get(key) or _custom_tones[key])[0]
            await _dash_result(reqid, "tones", gid, {"tones": _tone_rows(gid),
                               "message": f"Tone restored in this server: {name}."})
            print(f"Dashboard server tone restored: {key} guild={gid}", flush=True)
        else:  # tone_list
            await _dash_result(reqid, "tones", gid, {"tones": _tone_rows(gid)})
    except ValueError as e:
        await _dash_result(reqid, "tones", gid,
                           {"error": str(e), "tones": _tone_rows(gid)}, ok=False)
        print(f"Dashboard server tone failed guild={gid}: {e}", flush=True)


async def _server_specific_exec(g, cmd, rest, reqid=""):
    """Server-owner dashboard (OA) specific replies: sirf is server ke liye.

    Add kiya reply sirf is server ki AI chat mein ayega. Built-in/global
    reply delete karne se wo sirf is server mein band hoga, Restore se
    wapas ayega; baaki servers/DM par koi asar nahi.
    """
    gid = str(g.id)
    try:
        if cmd == "specific_add":
            data = _dash_payload(rest)
            trigger = _specific_trigger_key(data.get("trigger", ""))
            raw = data.get("replies") or []
            replies = [" ".join(str(x).split())[:500]
                       for x in raw if str(x).strip()][:5]
            if not trigger or len(trigger) > 120:
                raise ValueError("Trigger: write the name/words (maximum 120 characters).")
            if not replies:
                raise ValueError("Write at least one reply.")
            if trigger in ("owner", "owner, asif", "win_lose",
                           "win / lose maangna") or trigger in _custom_specific_replies:
                if trigger in _server_deleted_specific.get(gid, set()):
                    raise ValueError("That specific reply is deleted in this server. "
                                     "Restore it from the list first.")
                raise ValueError("That specific reply already exists. Use different words.")
            server_replies = _server_specific_replies.setdefault(gid, {})
            if trigger not in server_replies and len(server_replies) >= MAX_SERVER_SPECIFIC:
                raise ValueError("The specific reply limit for this server has been reached.")
            updated = trigger in server_replies
            server_replies[trigger] = replies
            _server_specific_next[f"{gid}:{trigger}"] = 0
            _specific_replies_save()
            await _dash_result(reqid, "specific", gid,
                               {"specific": _specific_rows(gid),
                                "message": f"Specific reply {'updated' if updated else 'added'}: {trigger} "
                                           "(only in this server)"})
            print(f"Dashboard server specific {'updated' if updated else 'added'}: {trigger} guild={gid}", flush=True)
        elif cmd in ("specific_remove", "specific_restore"):
            rid = _specific_trigger_key(str(_dash_payload(rest).get("id", "")))
            server_replies = _server_specific_replies.get(gid, {})
            server_deleted = _server_deleted_specific.setdefault(gid, set())
            if cmd == "specific_remove" and rid in server_replies:
                del server_replies[rid]
                if not server_replies:
                    _server_specific_replies.pop(gid, None)
                _server_specific_next.pop(f"{gid}:{rid}", None)
                message = f"Specific reply deleted from this server: {rid}"
            elif rid in _SPECIFIC_AI_REPLIES or rid in _custom_specific_replies:
                label = {"owner": "owner, asif",
                         "win_lose": "win / lose maangna"}.get(rid, rid)
                if cmd == "specific_remove":
                    if rid in _deleted_builtin_specific:
                        raise ValueError("That specific reply was deleted by the bot owner for all servers.")
                    if rid in server_deleted:
                        raise ValueError("That specific reply is already deleted in this server.")
                    server_deleted.add(rid)
                    message = f"Specific reply deleted from this server: {label}"
                else:
                    if rid not in server_deleted:
                        raise ValueError("That deleted specific reply was not found in this server.")
                    if rid in _deleted_builtin_specific:
                        raise ValueError("That specific reply was deleted by the bot owner for all servers.")
                    server_deleted.discard(rid)
                    message = f"Specific reply restored in this server: {label}"
            else:
                raise ValueError("That specific reply was not found in this server.")
            if not server_deleted:
                _server_deleted_specific.pop(gid, None)
            _specific_replies_save()
            await _dash_result(reqid, "specific", gid,
                               {"specific": _specific_rows(gid),
                                "message": message})
            print(f"Dashboard server specific {message} guild={gid}", flush=True)
        else:  # specific_list
            await _dash_result(reqid, "specific", gid,
                               {"specific": _specific_rows(gid)})
    except ValueError as e:
        await _dash_result(reqid, "specific", gid,
                           {"error": str(e), "specific": _specific_rows(gid)},
                           ok=False)
        print(f"Dashboard server specific failed guild={gid}: {e}", flush=True)


async def _dashboard_exec(req):
    t = str(req.get("type", "")); d = str(req.get("details", "")).strip()
    reqid = str(req.get("req", "") or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{0,40}", reqid):
        reqid = ""
    if t.startswith("owner_server_"):
        await _server_exec(t, d, reqid); return
    if t in ("owner_tone_add", "owner_tone_remove", "owner_tone_restore", "owner_tone_list"):
        await _owner_tone_exec(t, d, reqid); return
    if t in ("owner_specific_add", "owner_specific_remove", "owner_specific_restore", "owner_specific_list"):
        await _owner_specific_exec(t, d, reqid); return
    if t in ("owner_annchannels_add","owner_annchannels_remove","owner_annchannels_list"):
        # Dashboard list par details "gid | " bhejta hai (cid khali) aur
        # upar d.strip() trailing space kaat deta hai: "gid |" reh jata
        # hai. Purana " | " check is par fail hota tha, koi result nahi
        # jata tha aur Show Saved hamesha timeout khata tha (asal wajah).
        gid, _, cid = d.partition("|")
        gid, cid = gid.strip(), cid.strip()
        if not gid.isdigit():
            # Result lazmi: warna dashboard "taking long" par timeout
            # khata hai, asal wajah kabhi nahi dikhti.
            await _dash_result(reqid, "annchannels", gid,
                               {"error": "Select a server first.",
                                "channels": []}, ok=False)
            return
        ids = await _saved_ann_channels(gid)
        save_err = ""
        if t.endswith("_add") and cid.isdigit() and cid not in ids:
            ids.append(cid)
            if not await _save_ann_channels(gid, ids):
                save_err = "Saved channels could not be saved. Try again."
        if t.endswith("_remove") and cid in ids:
            ids.remove(cid)
            if not await _save_ann_channels(gid, ids):
                save_err = "Saved channels could not be saved. Try again."
        g = bot.get_guild(int(gid))
        rows = []
        for i in ids:
            ch = g.get_channel(int(i)) if g else None
            name = (ch.name if ch else "Unknown")[:100]
            rows.append({"id": i, "name": name.encode(
                "utf-8", "ignore").decode("utf-8")})
        await _dash_result(reqid, "annchannels", gid,
                           {"channels": rows,
                            **({"error": save_err} if save_err else {})},
                           ok=not save_err)
        return
    if t == "owner_announce" and " | " in d:
        target, text = d.split(" | ", 1)
        target, text = target.strip(), text.strip()
        if not text:
            return
        guilds = list(bot.guilds) if target == "all" else (
            [bot.get_guild(int(target))] if target.isdigit() else [])
        results = []
        for g in guilds:
            if not g:
                continue
            sent, failed = await _announce_all_channels(g, text)
            results.append({"server": g.name, "server_id": str(g.id),
                            "sent": sent, "failed": failed})
        await _dash_result(reqid, "announce", target, results)
    if t == "owner_approve" and d.isdigit():
        _approved_guilds.add(int(d)); await _save_approved_guild(int(d), True)
    elif t == "owner_unapprove" and d.isdigit():
        _approved_guilds.discard(int(d)); await _save_approved_guild(int(d), False)
    elif t == "owner_block" and d.isdigit():
        _blocked_users.add(int(d)); await _save_blocked_user(int(d), True)
    elif t == "owner_unblock" and d.isdigit():
        _blocked_users.discard(int(d)); await _save_blocked_user(int(d), False)
    elif t == "owner_leaveserver" and d.isdigit():
        g = bot.get_guild(int(d))
        if g: await g.leave()
    elif t in ("owner_maintenance", "owner_maintenance_on", "owner_maintenance_off"):
        # dashboard "owner_maintenance_on/off" bhejta hai, purana "owner_maintenance" + on/off bhi chalta hai
        _MAINTENANCE["on"] = (t == "owner_maintenance_on") or (
            t == "owner_maintenance" and d.lower() in ("on", "1", "yes", "true"))
    elif t == "owner_stopall":
        for vc in list(bot.voice_clients):
            try: vc.stop(); await vc.disconnect(force=True)
            except Exception: pass
    elif t == "owner_presence" and d:
        await bot.change_presence(activity=discord.Game(name=d[:100]))
    elif t in ("owner_say", "owner_dmuser") and " | " in d:
        target, text = d.split(" | ", 1)
        if target.strip().isdigit() and text.strip():
            if t == "owner_say":
                ch = bot.get_channel(int(target.strip()))
                if ch: await ch.send(text.strip()[:1900], allowed_mentions=discord.AllowedMentions(everyone=True, users=False, roles=False))
            else:
                try:
                    user = bot.get_user(int(target.strip())) or await bot.fetch_user(int(target.strip()))
                    if not user:
                        raise ValueError("User not found")
                    await user.send(text.strip()[:1900])
                    await _save_dm(user.id, user.display_name,
                                   text.strip(), "out")
                    await _dash_result(reqid, "dm", "",
                                       {"sent": True, "user_id": str(user.id),
                                        "name": user.display_name})
                except discord.Forbidden:
                    await _dash_result(reqid, "dm", "",
                                       {"sent": False,
                                        "error": "Discord blocked the DM. The user may have DMs closed or no mutual server."},
                                       ok=False)
                    print("Dashboard DM failed: Forbidden", flush=True)
                except Exception as e:
                    await _dash_result(reqid, "dm", "",
                                       {"sent": False,
                                        "error": f"{type(e).__name__}: {e}"},
                                       ok=False)
                    print(f"Dashboard DM failed: {type(e).__name__}", flush=True)
    elif t == "owner_changepin" and len(d) >= 4:
        if not FIREBASE_DATABASE_URL:
            print("Dashboard changepin FAILED: FIREBASE_DATABASE_URL set nahi hai", flush=True)
            return
        _url = f"{FIREBASE_DATABASE_URL}/dashboard_pin.json"
        if FIREBASE_ID_TOKEN:
            _url += "?auth=" + urllib.parse.quote(FIREBASE_ID_TOKEN)
        session = _http_session()
        async with session.put(_url, json=d, timeout=aiohttp.ClientTimeout(total=10)) as r:
            _body = (await r.text())[:150]
        if r.status != 200:
            # pehle ye error chup-chap ignore hota tha (token expire / rules deny)
            print(f"Dashboard changepin FAILED: Firebase HTTP {r.status} {_body}", flush=True)
            return
        print("Dashboard changepin saved to Firebase /dashboard_pin", flush=True)
    elif t == "owner_restart":
        print("Dashboard restart requested", flush=True)
        os.execv(sys.executable, [sys.executable] + sys.argv)
    else:
        return
    print(f"Dashboard direct: {t} done", flush=True)


async def _dashboard_pin():
    try:
        if FIREBASE_DATABASE_URL:
            session = _http_session()
            async with session.get(f"{FIREBASE_DATABASE_URL}/dashboard_pin.json?auth={FIREBASE_ID_TOKEN}", timeout=aiohttp.ClientTimeout(total=5)) as r:
                v = await r.json()
                if v: return str(v)
    except Exception: pass
    return _DASHBOARD_PIN

async def _dashboard_seen_check(mid):
    # True only when Firebase really stores a seen flag. A permission-denied
    # error object is truthy too; treating it as "seen" silently dropped
    # every dashboard command (OA announcement failure, 2026-12-22).
    try:
        if FIREBASE_DATABASE_URL:
            session = _http_session()
            async with session.get(_fb_url(f"dashboard_seen/{mid}"),
                                   timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status == 200:
                    v = await r.json()
                    if v is True or v == 1:
                        return True
            async with session.put(_fb_url(f"dashboard_seen/{mid}"), json=True,
                                   timeout=aiohttp.ClientTimeout(total=10)) as r:
                await r.read()
    except Exception:
        pass
    return False


async def _save_dm(user_id, name, text, direction="in"):
    # DM chat for owner dashboard via Firebase (ntfy publish is rate-limited
    # and silently dropped DMs). Owner-only read through the Worker.
    if not FIREBASE_DATABASE_URL or not str(text).strip():
        return False
    ts = int(time.time())
    mid = f"{ts}-{user_id}-{direction}-{os.urandom(4).hex()}"
    payload = {"type": "dm_inbox", "ts": ts, "user_id": str(user_id),
               "name": str(name)[:80], "text": str(text)[:1000],
               "direction": direction}
    try:
        session = _http_session()
        async with session.put(_fb_url(f"dm_inbox/{mid}"), json=payload,
                               timeout=aiohttp.ClientTimeout(total=10)) as r:
            await r.read()
            if r.status != 200:
                print(f"DM inbox save HTTP {r.status}", flush=True)
                return False
        return True
    except Exception as e:
        print(f"DM inbox save error: {type(e).__name__}", flush=True)
        return False


async def _forward_dm(message):
    if message.content.strip():
        await _save_dm(message.author.id, message.author.display_name,
                       message.content, "in")


async def _avatar_queue_poller():
    # Dashboard gallery upload: picture is saved first, command route can fail.
    # Apply any saved picture directly so Confirm always reaches the server.
    while True:
        try:
            await asyncio.sleep(15)
            for g in list(bot.guilds):
                try:
                    uri = await _avatar_from_firebase(str(g.id))
                except Exception:
                    continue
                if uri is None:
                    continue  # command route pehle hi apply kar chuka
                try:
                    await bot.http.request(discord.http.Route(
                        "PATCH", "/guilds/{guild_id}/members/@me", guild_id=g.id),
                        json={"avatar": uri})
                    print(f"Server picture applied guild={g.id} ({g.name})", flush=True)
                except Exception as e:
                    print(f"Server picture apply error guild={g.id}: {type(e).__name__}", flush=True)
        except Exception:
            await asyncio.sleep(15)


async def _dashboard_exec_task(req):
    # Har command alag task mein: ek lambi announcement (pacing ke sath
    # kai channels) ke peeche Show Saved / search jaisi choti list
    # command atki nahi rehti. Error aaye to result phir bhi dashboard
    # ko jata hai, warna dashboard "taking long" par timeout khata tha.
    try:
        await _dashboard_exec(req)
        print(f"Dashboard command executed: {req.get('type','')}",
              flush=True)
    except Exception as e:
        print(f"Dashboard command error: {req.get('type','')} "
              f"{type(e).__name__}: {str(e)[:120]}", flush=True)
        reqid = str(req.get("req", "") or "")
        if reqid:
            # Server command ka error usi server ke naam par: khali server
            # wala result Worker OA dashboard ko deta hi nahi (403), phir
            # list "taking long" par atak jati thi.
            _d = str(req.get("details", "")).split(" | ", 1)[0].strip()
            _gid = _d if (str(req.get("type", "")).startswith("owner_server_")
                          and _d.isdigit()) else ""
            await _dash_result(reqid, "error", _gid,
                               {"error": str(e)[:200]}, ok=False)


async def _dashboard_queue_poller():
    # Primary command route (ntfy publish is rate-limited): Worker writes
    # signed commands to Firebase, bot polls every 1s, deletes after use.
    # 5s poll par dashboard list/search aksar "taking long" dikhata tha
    # (Umair screenshot 2026-12-24). 1s poll = choti si GET (khali queue
    # par sirf "null"), load na ke barabar hai.
    if not FIREBASE_DATABASE_URL or not _DASHBOARD_SECRET:
        print("Dashboard Firebase queue off (Firebase/secret not set)",
              flush=True)
        return
    print("Dashboard Firebase queue listening", flush=True)
    while True:
        try:
            await asyncio.sleep(1)
            session = _http_session()
            async with session.get(
                    _fb_url("dashboard_cmds"),
                    timeout=aiohttp.ClientTimeout(total=10)) as r:
                if r.status != 200:
                    print(f"Dashboard queue poll HTTP {r.status}", flush=True)
                    await asyncio.sleep(10); continue
                cmds = await r.json()
            if not isinstance(cmds, dict) or not cmds:
                continue
            for mid, req in list(cmds.items())[:20]:
                if not isinstance(req, dict):
                    continue
                if mid in _dashboard_seen:
                    continue
                _dashboard_seen.add(mid)

                async def _delete_cmd(mid=mid):
                    try:
                        async with session.delete(
                                _fb_url(f"dashboard_cmds/{mid}"),
                                timeout=aiohttp.ClientTimeout(total=10)) as r:
                            await r.read()
                    except Exception:
                        pass

                # Delete aur seen-check ek sath: pehle ye dono (aur
                # seen-check ke andar GET+PUT) ek ke baad ek chalte the,
                # har command par kai round-trip lag jate the.
                _seen = await asyncio.gather(
                    _delete_cmd(), _dashboard_seen_check(mid))
                if _seen[1]:
                    continue
                import hmac as _hm, hashlib as _hl
                _msg = (f"{req.get('type','')}|{req.get('details','')}|"
                        f"{req.get('ts','')}").encode()
                _exp = _hm.new(_DASHBOARD_SECRET.encode(), _msg,
                               _hl.sha256).hexdigest()
                if not _hm.compare_digest(_exp, str(req.get("sig", ""))):
                    print(f"Dashboard command rejected: bad signature "
                          f"type={req.get('type','')}", flush=True)
                    continue
                try:
                    ts = int(req.get("ts", 0))
                except Exception:
                    continue
                if abs(time.time() - ts) > 43200:
                    print(f"Dashboard command rejected: stale "
                          f"type={req.get('type','')}", flush=True)
                    continue
                if str(req.get("type", "")).startswith("owner_"):
                    print(f"Dashboard command received: {req.get('type','')}",
                          flush=True)
                    asyncio.create_task(_dashboard_exec_task(req))
        except Exception as e:
            print(f"Dashboard queue error: {type(e).__name__}", flush=True)
            await asyncio.sleep(5)


async def _dashboard_ntfy_line(raw):
    # Sirf signed JSON commands chalte hain. Baaqi (test / file notice / purane messages)
    # chup-chaap skip hote hain, isliye JSONDecodeError ka spam nahi hota.
    try:
        ev = json.loads(raw.decode("utf-8", "ignore").strip() or "{}")
        if not isinstance(ev, dict) or ev.get("event") != "message":
            return
        mid = ev.get("id")
        msg = str(ev.get("message") or "").strip()
        if not mid or mid in _dashboard_seen or not msg.startswith("{"):
            return
        req = json.loads(msg)
    except ValueError:
        return
    if not isinstance(req, dict) or not req.get("sig") or not _DASHBOARD_SECRET:
        return
    if len(_dashboard_seen) > 5000:
        _dashboard_seen.clear()
    _dashboard_seen.add(mid)
    if await _dashboard_seen_check(mid):
        return
    import hmac as _hm, hashlib as _hl
    _msg = f"{req.get('type','')}|{req.get('details','')}|{req.get('ts','')}".encode()
    _exp = _hm.new(_DASHBOARD_SECRET.encode(), _msg, _hl.sha256).hexdigest()
    if not _hm.compare_digest(_exp, str(req.get("sig", ""))):
        return
    ts = int(req.get("ts", 0))
    if abs(time.time() - ts) > 43200 or ts < _BOT_STARTED_AT - 5:
        return
    if str(req.get("type", "")).startswith("owner_"):
        await _dashboard_exec(req)


async def _dashboard_listener():
    # Fallback route (primary route Firebase queue hai)
    if not _DASHBOARD_TOPIC or not _DASHBOARD_SECRET:
        print("Dashboard direct control off (topic/secret not set)", flush=True); return
    print("Dashboard direct control listening", flush=True)
    while True:
        try:
            url = f"https://ntfy.adminforge.de/{_DASHBOARD_TOPIC}/json?since=10m"
            async with _http_session().get(url, timeout=aiohttp.ClientTimeout(total=None, sock_read=120)) as resp:
                buf = b""
                async for chunk in resp.content.iter_chunked(65536):  # lambi line par crash nahi
                    buf += chunk
                    while b"\n" in buf:
                        raw, buf = buf.split(b"\n", 1)
                        try:
                            await _dashboard_ntfy_line(raw)
                        except Exception as e:
                            print(f"Dashboard direct error: {type(e).__name__}: {str(e)[:80]}", flush=True)
                    if len(buf) > 300_000:
                        buf = b""
            await asyncio.sleep(2)
        except Exception:
            await asyncio.sleep(3)


@bot.event
async def on_guild_join(guild):
    _audit_guild_permissions(guild)
    await _load_approved_guilds()
    await _load_blocked_users()
    if _guild_approved(guild.id):
        return
    print(f"New server pending approval: {guild.name} ({guild.id})")
    ch = guild.system_channel
    if ch is None:
        ch = next((c for c in guild.text_channels
                   if guild.me and c.permissions_for(guild.me).send_messages),
                  None)
    if ch is not None:
        try:
            await ch.send(
                "👋 Thanks for adding **Enigma Bot**!\n"
                "This server is **pending owner approval**. "
                "The bot will start working here once the owner approves it.")
        except discord.HTTPException:
            pass


def _audit_guild_permissions(guild):
    """Kisi server mein bot ki permission kam ho to console mein
    saaf error line aye (Umair, 2026-12-20)."""
    if not guild.me:
        return
    perms = guild.me.guild_permissions
    needed = {
        "View Channels": perms.view_channel,
        "Send Messages": perms.send_messages,
        "Manage Messages (delete spam)": perms.manage_messages,
        "Timeout Members": perms.moderate_members,
        "Connect (voice)": perms.connect,
        "Speak (voice)": perms.speak,
        "Embed Links": perms.embed_links,
    }
    missing = [k for k, ok in needed.items() if not ok]
    if missing:
        print(f"PERMISSION ERROR guild={guild.id} ({guild.name}): "
              f"bot is missing: {', '.join(missing)}", flush=True)
        _record_recent_error(f"Permission missing: {', '.join(missing)}", guild.name)
    else:
        print(f"Permissions OK guild={guild.id} ({guild.name})", flush=True)


# ---- Bot mute/unmute + permission change log (Umair, 2026-12-24) ----
# Kuch servers mein bot mute kiya gaya tha aur pata nahi chala. Ab voice
# server-mute, timeout (text mute), channel permission overwrite aur
# role permission/role change — remove ho ya wapas mile — console mein
# "BOT ACCESS" line aur dashboard Recent Errors mein record hoga.
# Music code ko kuch nahi kiya; ye alag listeners hain.
_BOT_ACCESS_PERMS = [
    ("View Channel", "view_channel"),
    ("Send Messages", "send_messages"),
    ("Manage Messages", "manage_messages"),
    ("Timeout Members", "moderate_members"),
    ("Connect (voice)", "connect"),
    ("Speak (voice)", "speak"),
    ("Embed Links", "embed_links"),
    ("Read Message History", "read_message_history"),
]


def _bot_access_log(kind, guild, channel="", detail=""):
    print(f"BOT ACCESS {kind} guild={getattr(guild, 'id', 0)} "
          f"({getattr(guild, 'name', '')})"
          + (f" channel={channel}" if channel else "")
          + (f" {detail}" if detail else ""), flush=True)
    _record_recent_error(f"Bot {kind}" + (f": {detail}" if detail else ""),
                         getattr(guild, "name", ""), channel, "",
                         "bot-access")


def _perm_diff(before_perms, after_perms):
    lost, gained = [], []
    for label, attr in _BOT_ACCESS_PERMS:
        b = bool(getattr(before_perms, attr, False))
        a = bool(getattr(after_perms, attr, False))
        if b and not a:
            lost.append(label)
        elif a and not b:
            gained.append(label)
    return lost, gained


@bot.listen("on_voice_state_update")
async def _bot_voice_mute_log(member, before, after):
    if bot.user is None or member.id != bot.user.id:
        return
    if bool(getattr(before, "mute", False)) == bool(getattr(after, "mute", False)):
        return
    ch = after.channel or before.channel
    kind = "voice MUTED" if getattr(after, "mute", False) else "voice UNMUTED"
    _bot_access_log(kind, member.guild,
                    getattr(ch, "name", "") if ch else "",
                    f"channel_id={getattr(ch, 'id', 0)}")


@bot.listen("on_member_update")
async def _bot_member_mute_role_log(before, after):
    if bot.user is None or after.id != bot.user.id:
        return
    a_out = getattr(after, "timed_out_until", None)
    def _timed_out(m):
        fn = getattr(m, "is_timed_out", None)
        return bool(fn()) if callable(fn) else bool(getattr(m, "timed_out_until", None))
    if _timed_out(before) != _timed_out(after):
        if a_out:
            _bot_access_log("text MUTED (timeout)", after.guild, "",
                            f"until={a_out}")
        else:
            _bot_access_log("text UNMUTED (timeout removed)", after.guild)
    b_roles = {r.id: r.name for r in getattr(before, "roles", [])}
    a_roles = {r.id: r.name for r in getattr(after, "roles", [])}
    removed = [b_roles[i] for i in b_roles if i not in a_roles]
    added = [a_roles[i] for i in a_roles if i not in b_roles]
    if removed:
        _bot_access_log("role REMOVED", after.guild, "",
                        "roles=" + ", ".join(removed))
        _audit_guild_permissions(after.guild)
    if added:
        _bot_access_log("role ADDED", after.guild, "",
                        "roles=" + ", ".join(added))
        _audit_guild_permissions(after.guild)


@bot.listen("on_guild_channel_update")
async def _bot_channel_perm_log(before, after):
    guild = getattr(after, "guild", None)
    me = getattr(guild, "me", None) if guild else None
    if me is None:
        return
    try:
        lost, gained = _perm_diff(before.permissions_for(me),
                                  after.permissions_for(me))
    except Exception:  # noqa: BLE001
        return
    if lost:
        _bot_access_log("channel permission REMOVED", guild,
                        getattr(after, "name", ""),
                        f"channel_id={after.id} lost={', '.join(lost)}")
    if gained:
        _bot_access_log("channel permission RESTORED", guild,
                        getattr(after, "name", ""),
                        f"channel_id={after.id} gained={', '.join(gained)}")


@bot.listen("on_guild_role_update")
async def _bot_role_perm_log(before, after):
    guild = getattr(after, "guild", None)
    me = getattr(guild, "me", None) if guild else None
    if me is None or after.id not in {r.id for r in getattr(me, "roles", [])}:
        return
    lost, gained = _perm_diff(before.permissions, after.permissions)
    if lost:
        _bot_access_log("role permission REMOVED", guild, "",
                        f"role={after.name} lost={', '.join(lost)}")
        _audit_guild_permissions(guild)
    if gained:
        _bot_access_log("role permission RESTORED", guild, "",
                        f"role={after.name} gained={', '.join(gained)}")
        _audit_guild_permissions(guild)


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user} | prefix commands only, no slash list")
    await _load_approved_guilds()
    await _load_blocked_users()
    if not getattr(bot, "_heartbeat_started", False):
        bot._heartbeat_started = True
        asyncio.ensure_future(_status_heartbeat())
        asyncio.ensure_future(_dashboard_listener()); asyncio.ensure_future(_avatar_queue_poller()); asyncio.ensure_future(_dashboard_queue_poller())
    await bot.change_presence(activity=discord.Game(
        name=f"{PREFIX}play | music" if MUSIC_ONLY else f"{PREFIX}help | moderation"))
    if MUSIC_ONLY:
        print("MUSIC ONLY mode ON: AI, moderation, anti-spam, list, welcome band", flush=True)
    for _g in bot.guilds:
        _audit_guild_permissions(_g)


# ---------------- welcome ----------------
def welcome_channel(guild: discord.Guild):
    def can_send(ch):
        return (isinstance(ch, discord.TextChannel) and guild.me is not None
                and ch.permissions_for(guild.me).send_messages)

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
    if MUSIC_ONLY:
        return
    if not _guild_approved(member.guild.id):
        return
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
    if MUSIC_ONLY:
        return
    _dm_allowed_users.pop(member.id, None)
    if not _guild_approved(member.guild.id):
        return
    ch = welcome_channel(member.guild)
    if ch:
        try:
            await ch.send(f"👋 **{member}** left the server.")
        except discord.Forbidden:
            pass


# ---------------- anti-spam ----------------
@bot.event
async def on_command_completion(ctx):
    _RECENT_COMMANDS.append({
        "cmd": ctx.command.name if ctx.command else "?",
        "guild": ctx.guild.name if ctx.guild else "DM",
        "user": str(ctx.author.display_name)[:40],
        "ts": int(time.time()),
    })
    del _RECENT_COMMANDS[:-30]


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return
    if message.author.id in _blocked_users:
        return
    if _MAINTENANCE["on"] and not await _is_app_owner(message.author.id):
        return  # maintenance mode: sirf owner ki command chalegi
    if message.guild:  # server owner dashboard ki settings
        _g = str(message.guild.id)
        if str(message.author.id) in _SRV["blocked"].get(_g, []):
            return
        if _g in _SRV["paused"] and not await _is_app_owner(message.author.id):
            return  # server owner ne bot is server mein stop kiya hai
        if _g in _SRV["maint"] and message.author.id != message.guild.owner_id and not await _is_app_owner(message.author.id):
            return  # server maintenance: sirf server owner / bot owner
    if not message.guild:
        if MUSIC_ONLY:
            return
        asyncio.ensure_future(_forward_dm(message))
        # DM is personal: no spam-word deletion here.
        # Only members of a server where the bot is can DM it (Umair, 2026-12-17).
        if time.time() - _dm_allowed_users.get(message.author.id, 0) > 3600:
            mutual = getattr(message.author, "mutual_guilds", None)
            if mutual:
                _dm_allowed_users[message.author.id] = time.time()
            elif any(g.get_member(message.author.id) for g in bot.guilds):
                _dm_allowed_users[message.author.id] = time.time()
            else:
                # Member cache mein na ho to server se confirm karo, warna
                # asal member bhi galti se block ho sakta hai.
                for g in bot.guilds:
                    try:
                        await g.fetch_member(message.author.id)
                        _dm_allowed_users[message.author.id] = time.time()
                        break
                    except discord.HTTPException:
                        continue
                if time.time() - _dm_allowed_users.get(message.author.id, 0) > 3600:
                    try:
                        await message.reply(
                            "🚫 Only members of a server where I am present can DM me.",
                            allowed_mentions=NO_PING, mention_author=False)
                    except discord.HTTPException:
                        pass
                    return
        command_text = _prefixed_command_text(message)
        if message.content.strip().startswith(PREFIX):
            await bot.process_commands(message)   # !ask / !tone / !forgetme DM mein bhi
        elif command_text:
            # DM mein bhi "@Bot !help" / "Enigma !help" command hai, AI nahi.
            await _process_prefixed_command(message, command_text)
        elif message.content.strip():
            if AI_ALLOW_DM:
                await ai_reply(message, message.content)
            else:
                try:
                    await message.reply(
                        f"⚠️ AI chat is disabled in DM. Use `{PREFIX}ask <message>` in a server.",
                        allowed_mentions=NO_PING, mention_author=False)
                except discord.HTTPException:
                    pass
        return
    if MUSIC_ONLY:
        _mo_text = _prefixed_command_text(message)
        if _mo_text:
            await _process_prefixed_command(message, _mo_text)
        elif message.content.strip().startswith(PREFIX):
            await bot.process_commands(message)
        return
    if not _guild_approved(message.guild.id):
        # Owner approve/unapprove kar sakta hai, baqi sab band hai.
        _cmd = message.content.strip().lower()
        if _cmd.startswith((f"{PREFIX}approve", f"{PREFIX}unapprove",
                            f"{PREFIX}approved")):
            await bot.process_commands(message)
        elif _cmd.startswith(PREFIX):
            _last = _approval_notice_at.get(message.guild.id, 0)
            if time.time() - _last > 3600:
                _approval_notice_at[message.guild.id] = time.time()
                try:
                    await message.reply(
                        "⏳ This server is pending owner approval. "
                        "Enigma Bot will work here once approved.",
                        allowed_mentions=NO_PING, mention_author=False)
                except discord.HTTPException:
                    pass
        return
    member = message.author
    # "@Bot !play ..." / "Enigma !play ..." command hai, AI chat nahi.
    command_text = _prefixed_command_text(message)
    # Saved spam words apply to everyone, including mods and the owner.
    spam_word = find_spam_word(message.guild.id, message.content)
    if spam_word and not re.match(rf"{re.escape(PREFIX)}spamword(\s|$)",
                                  (command_text or message.content.strip()).lower()):
        await _safe_delete_message(message, "Spam word")
        await _send_spam_warning(message, "⚠️ No spamming.")
        return
    # OA staff call-link post: exact wahi message selected channels
    # mein auto repeat (Umair 2026-12-24). Anti-spam/AI se pehle hai
    # taake staff ki call post repeat-spam mein delete na ho aur bot
    # us par AI reply na kare; repeat ho jaye to yahin return.
    _call_post = bool(_voice_call_ids(message)) and _is_call_link_staff(member) \
        and message.guild.id == CALL_LINK_GUILD_ID
    try:
        if await _repeat_call_link(message) is not None:
            return
    except Exception as e:
        print(f"Call link repeat error: {type(e).__name__}: {e}", flush=True)
    # Staff/hosts call link repeat kar sakte hain, lekin same message
    # repeat spam sab par lagega, staff par bhi (Umair, 2026-12-20).
    _staff = isinstance(member, discord.Member) and (is_mod(member) or is_staff(member))
    _owner_send = bool(re.match(rf"{re.escape(PREFIX)}send(\s|$)",
                                message.content.strip().lower())) and \
        await _is_app_owner(member.id)
    _is_link = "http://" in message.content or "https://" in message.content
    _ai_chat = _is_ai_chat_message(message, command_text)
    if isinstance(member, discord.Member) and not (_staff and _is_link) and not _call_post:
        now = time.time()
        spam_key = (message.guild.id, member.id)
        times = msg_times[spam_key]
        times.append(now)
        while times and now - times[0] > SPAM_WINDOW:
            times.popleft()

        text = message.content.strip().lower()
        prev, count = last_text.get(spam_key, ("", 0))
        if _ai_chat:
            # AI chat repeat count mein nahi gina jayega aur kabhi
            # repeat/fast-spam par delete nahi hoga (Umair).
            count = 0
        else:
            count = count + 1 if text and text == prev else 1
            last_text[spam_key] = (text, count)

        # Repeat cycle (Umair, 2026-12-29): aam message par action
        # sirf 5th same message par. 2nd/3rd/4th delete nahi honge.
        # Har 5 ke cycle ke aakhir par warning/delete, teesre cycle
        # (15th) par warning ke saath 1 minute timeout.
        _pos = (count - 1) % REPEAT_LIMIT + 1 if count else 0
        _round = (count - 1) // REPEAT_LIMIT + 1 if count else 0

        reason = None
        if INVITE_RE.search(message.content) and not _staff:
            reason = "invite links are not allowed"
        elif len(times) > SPAM_LIMIT and not _staff and not _ai_chat:
            reason = "sending messages too fast"
        elif (count >= REPEAT_LIMIT and _pos == REPEAT_LIMIT
              and not _owner_send and not _ai_chat):
            reason = "repeating the same message"

        if reason:
            await _safe_delete_message(message, "Spam")
            await _send_spam_warning(
                message, f"⚠️ Stop spamming ({reason}).")
            if (len(times) > SPAM_LIMIT + 3 and not _staff) or _round >= 3:
                # heavy spam, ya teesra repeat cycle -> 1 minute timeout
                try:
                    await member.timeout(discord.utils.utcnow() + timedelta(minutes=1),
                                         reason="Auto anti-spam")
                    print(f"Spam timeout applied guild={message.guild.id} "
                          f"user={member.id}", flush=True)
                except discord.HTTPException as e:
                    print(f"Spam timeout failed guild={message.guild.id} "
                          f"user={member.id}: {e}", flush=True)
            return
    if command_text:
        # "!" sign laga hai to command chalegi, AI reply nahi hoga —
        # staff ho ya na ho, mention ho ya display name.
        await _process_prefixed_command(message, command_text)
        return
    # ---- AI chat triggers ----
    # @mention par command ho to command chalegi (command_text upar handle
    # ho chuka); command na ho to AI reply hoga (Umair, 2026-12-24).
    if OPENAI_API_KEY and message.content.strip() and not message.content.startswith(PREFIX):
        ref_id = message.reference.message_id if message.reference else None
        if ref_id in AI_MSG_IDS:
            # Bot ke AI reply par reply: baat-cheet jaari (sab ke liye)
            await ai_reply(message, _strip_bot_mention(message.content))
            return
        if _mentions_bot(message) and not message.mention_everyone:
            await ai_reply(message, _strip_bot_mention(message.content))
            return
        # Display name se AI reply sab ke liye hai, staff ke liye bhi:
        # "Enigma hello" par AI reply hoga chahe display name
        # "Enigma 🤖" / username "Enigma Bot" ho.
        rest = _display_name_rest(message)
        if rest is not None:
            await ai_reply(message, rest)
            return
    # Mention ke sath "!" wali command (AI band ho tab bhi command chalegi).
    mention = re.match(rf"^<@!?{bot.user.id}>\s*(.*)$", message.content.strip(), re.S) if bot.user else None
    if mention and not message.mention_everyone:
        rest = mention.group(1).strip()
        if re.match(rf"{re.escape(PREFIX)}[A-Za-z]", rest):
            await _process_prefixed_command(message, rest)
            return
        if OPENAI_API_KEY:
            await ai_reply(message, rest)
            return
    if (OPENAI_API_KEY and message.channel.id in AI_CHANNEL_IDS and message.content.strip()
            and not message.content.startswith(PREFIX) and message.content.count("\n") < 3):
        await ai_reply(message, _strip_bot_mention(message.content))
        return
    await bot.process_commands(message)


# ---------------- moderation ----------------
@bot.command(help="Kick a member")
@commands.has_permissions(kick_members=True)
@commands.guild_only()
async def kick(ctx, member: discord.Member, *, reason: str = "No reason given"):
    if member.id == ctx.author.id or member.id == ctx.guild.owner_id or member.id == bot.user.id:
        await ctx.send("⚠️ You cannot kick that member.")
        return
    await member.kick(reason=reason)
    await ctx.send(f"👢 Kicked **{member}** — {reason}")


@bot.command(help="Ban a member")
@commands.has_permissions(ban_members=True)
@commands.guild_only()
async def ban(ctx, member: discord.Member, *, reason: str = "No reason given"):
    if member.id == ctx.author.id or member.id == ctx.guild.owner_id or member.id == bot.user.id:
        await ctx.send("⚠️ You cannot ban that member.")
        return
    await member.ban(reason=reason)
    await ctx.send(f"🔨 Banned **{member}** — {reason}")


@bot.command(help="Unban by user ID")
@commands.has_permissions(ban_members=True)
@commands.guild_only()
async def unban(ctx, user_id: str):
    if not user_id.isdigit():
        await ctx.send("⚠️ Give a valid user ID.")
        return
    try:
        user = await bot.fetch_user(int(user_id))
        await ctx.guild.unban(user)
    except discord.NotFound:
        await ctx.send("⚠️ That user was not found or is not banned.")
        return
    await ctx.send(f"✅ Unbanned **{user}**")


@bot.command(help="Timeout (mute) a member for N minutes")
@commands.has_permissions(moderate_members=True)
@commands.guild_only()
async def mute(ctx, member: discord.Member, minutes: int = 10, *, reason: str = "No reason given"):
    if member.id == ctx.author.id or member.id == ctx.guild.owner_id or member.id == bot.user.id:
        await ctx.send("⚠️ You cannot mute that member.")
        return
    if not 1 <= minutes <= 40320:
        await ctx.send(f"⚠️ Usage: `{PREFIX}mute <user> <minutes>` — minutes must be between 1 and 40320.")
        return
    await member.timeout(discord.utils.utcnow() + timedelta(minutes=minutes), reason=reason)
    await ctx.send(f"🔇 **{member}** muted for {minutes} minutes — {reason}")


@bot.command(help="Remove timeout from a member")
@commands.has_permissions(moderate_members=True)
@commands.guild_only()
async def unmute(ctx, member: discord.Member):
    if member.id == bot.user.id:
        await ctx.send("⚠️ You cannot unmute me with this command.")
        return
    await member.timeout(None)
    await ctx.send(f"🔊 **{member}** unmuted")


@bot.command(help="Delete last N messages in this channel")
@commands.has_permissions(manage_messages=True)
@commands.guild_only()
async def clear(ctx, amount: int = 10):
    if not 1 <= amount <= 100:
        await ctx.send(f"⚠️ Usage: `{PREFIX}clear <number>` — number must be between 1 and 100.")
        return
    deleted = await ctx.channel.purge(limit=amount + 1)
    msg = await ctx.send(f"🧹 Deleted {max(0, len(deleted) - 1)} messages.")
    await msg.delete(delay=4)


@bot.command(help="Set slowmode seconds for this channel (0 = off)")
@commands.has_permissions(manage_channels=True)
@commands.guild_only()
async def slowmode(ctx, seconds: int = 0):
    if not 0 <= seconds <= 21600:
        await ctx.send(f"⚠️ Usage: `{PREFIX}slowmode <seconds>` — seconds must be between 0 and 21600.")
        return
    await ctx.channel.edit(slowmode_delay=seconds)
    await ctx.send(f"🐌 Slowmode set to {seconds}s")


@bot.command(help="Lock this channel for @everyone")
@commands.has_permissions(manage_channels=True)
@commands.guild_only()
async def lock(ctx):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=False)
    await ctx.send("🔒 Channel locked.")


@bot.command(help="Unlock this channel")
@commands.has_permissions(manage_channels=True)
@commands.guild_only()
async def unlock(ctx):
    await ctx.channel.set_permissions(ctx.guild.default_role, send_messages=None)
    await ctx.send("🔓 Channel unlocked.")


@bot.group(help="Manage saved spam words", invoke_without_command=True)
@commands.guild_only()
async def spamword(ctx):
    if ctx.subcommand_passed:
        await ctx.send(f"⚠️ Usage: `{PREFIX}spamword add <word>` / "
                       f"`{PREFIX}spamword remove <word>` / `{PREFIX}spamword list`")
        return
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
    await _send_long(ctx, "\n".join(lines))


# ---------------- music ----------------
queues: dict[int, deque] = defaultdict(deque)
now_playing: dict[int, dict] = {}
# Volume (Umair, 2026-12-18): !vol 1-15, !vol mute, !vol full.
# Default full (15/15) hai taake purani awaz na badle; mute = 0.
# Har guild ki apni setting, live song par foran asar, next songs par bhi.
VOLUME_MAX = 15
music_volumes: dict[int, int] = {}        # guild_id -> 0 (mute) .. 15 (full)
_volume_sources: dict[int, object] = {}   # guild_id -> live PCMVolumeTransformer
# Auto-leave (Umair rule): 5 minute tak voice channel mein koi user na ho
# to verify karke warning message de kar bot khud leave kar dega.
# User voice mein ho to bot leave NAHI karega, music idle ho tab bhi nahi.
VOICE_ALONE_SECONDS = max(5, _env_int("VOICE_ALONE_SECONDS", 300))
music_text_channels: dict[int, int] = {}   # guild_id -> text channel id (warning ke liye)
music_last_users: dict[int, int] = {}      # guild_id -> last music user id (warning mention)
_voice_alone_since: dict[int, float] = {}
_voice_auto_paused: set[int] = set()       # khali voice par bot ne khud pause kiya
_voice_watch_tasks: dict[int, asyncio.Task] = {}
_voice_leaving: set[int] = set()           # auto/manual leave chal raha hai
_music_loop = None                         # _after thread se play_next schedule karne ke liye
MAX_QUEUE = 50
MAX_DOWNLOAD_BYTES = 60 * 1024 * 1024
# Fast start + tootne se bachao (Umair, 2026-12-20):
# - Gaana foran STREAM se shuru hota hai (koi intezar nahi).
# - Saath hi background mein poori file download hoti rehti hai
#   (MUSIC_BACKGROUND_DOWNLOAD, default OFF: sirf stream + reconnect). Stream toote to bot usi
#   jagah se local file par switch ho jata hai, foran, bina atke.
# - Download pehle wala mode (shuru mein dair, lekin kabhi nahi tootay):
#   MUSIC_DOWNLOAD_FIRST=1. Lambe gaane (default 15 min se upar) stream hi.
MUSIC_DOWNLOAD_FIRST = os.environ.get(
    "MUSIC_DOWNLOAD_FIRST", "0").strip().lower() in ("1", "on", "true", "yes")
MUSIC_BACKGROUND_DOWNLOAD = os.environ.get(
    "MUSIC_BACKGROUND_DOWNLOAD", "0").strip().lower() in ("1", "on", "true", "yes")
MUSIC_DOWNLOAD_MAX_SECONDS = _env_int("MUSIC_DOWNLOAD_MAX_SECONDS", 900)
MUSIC_DOWNLOAD_TIMEOUT = max(10, _env_int("MUSIC_DOWNLOAD_TIMEOUT", 40))
# Free host (0.25 CPU) voice stability: 64k channel par bhi default 48kbps
# opus (kam CPU + kam UDP, music quality phir bhi achi), ffmpeg ek thread
# + low compression complexity, aur packets ka bara buffer taake ffmpeg /
# event-loop ki chhoti rukawat awaz break na kare.
# v4: default 48 -> 96 kbps (channel ke bitrate se phir bhi cap hota hai:
# 64k channel par 64, boosted server par 96). CPU kam rakhna ho to env
# MUSIC_OPUS_KBPS=48 kar do.
MUSIC_OPUS_KBPS = max(32, min(128, _env_int("MUSIC_OPUS_KBPS", 96)))
# Discord voice (UDP) par packet loss ho to FEC zyada rakho: awaz tootna
# kam hota hai. Percent mein (5-40), default 15.
MUSIC_PACKET_LOSS = max(0.0, min(0.4, _env_int("MUSIC_PACKET_LOSS_PCT", 15) / 100.0))
# ffmpeg filter (halka): 20Hz se neeche ka rumble hatao + limiter jo
# loud songs ko clip/distort hone se rokta hai. Band karna ho to
# MUSIC_AUDIO_FILTER=off.
MUSIC_AUDIO_FILTER = os.environ.get(
    "MUSIC_AUDIO_FILTER",
    "highpass=f=20,alimiter=limit=0.95:level=disabled").strip()
if MUSIC_AUDIO_FILTER.lower() in ("off", "0", "none", "false"):
    MUSIC_AUDIO_FILTER = ""
MUSIC_BUFFER_PACKETS = max(50, min(1500, _env_int("MUSIC_BUFFER_PACKETS", 750)))  # 750x20ms = 15s (stream reset par awaz na tootay)
MUSIC_PREBUFFER_PACKETS = max(0, min(MUSIC_BUFFER_PACKETS,
                                     _env_int("MUSIC_PREBUFFER_PACKETS", 25)))  # 0.5s: awaz jaldi, buffer peeche bharta rahega
_music_starting: set[int] = set()          # guilds jahan song prebuffer ho raha hai
_music_start_tasks: dict[int, asyncio.Task] = {}
# Speed (Umair, 2026-12-18): network wala kaam (API/JioSaavn/oEmbed/
# download) alag threads par parallel chalega, taake ek server ka song
# dusre server ko wait na karaye. yt-dlp extraction phir bhi semaphore
# se ek waqt mein ek hi hai (CPU + YouTube requests ki bheed nahi), aur
# playback source/prebuffer apne threads par hai taake fetch na ruke.
_music_io_executor = ThreadPoolExecutor(max_workers=4, thread_name_prefix="music-io")
_music_playback_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="music-play")
_music_executor = _music_io_executor  # purana naam, compatibility ke liye
# Crash/restart par reh gayi purani temp audio files saaf karo (6 ghante se purani).
try:
    for _name in os.listdir(tempfile.gettempdir()):
        if _name.startswith("enigma-music-") and _name.endswith(".audio"):
            _path = os.path.join(tempfile.gettempdir(), _name)
            if time.time() - os.path.getmtime(_path) > 6 * 3600:
                os.remove(_path)
except OSError:
    pass
# extractor_retries=0: YouTube bot-verification ("Sign in to confirm
# you're not a bot") par yt-dlp khud baar baar retry na kare; pehli
# verification par hi ruk kar JioSaavn fallback chalega (neeche dekho).
# source_address default mein NAHI hai (2026-12-18): pehle "0.0.0.0"
# IPv4 force karta tha; ab host ka default network rasta test hoga.
# Default rasta network error de to _ytdlp_extract ek baar purani
# IPv4 setting se fallback karega (verification/429 par kabhi nahi,
# wo bypass hoga). Rollback chahiye to env MUSIC_SOURCE_ADDRESS=0.0.0.0
# set kar do, code change ki zaroorat nahi.
# Format chain (Umair, 2026-12-19): formats ek ek karke isi tartib
# mein try honge, har step log mein nazar aayega:
#   1. bestaudio[ext=mp3]/bestaudio/best   (MP3 pehle, Umair ki demand)
#   2. bestaudio/best
#   3. bestaudio[ext=m4a]/bestaudio/best
#   4. bestaudio[ext=webm]/bestaudio/best
#   5. 140/251/250/249/18/bestaudio/best
#   6. best*[acodec!=none]
#   7. best
#   8. yt-dlp default (format selector hata kar)
# Note: YouTube asal mein MP3 format deta hi nahi (m4a/webm/opus
# deta hai), is liye step 1 par MP3 na mile to usi selector ke
# andar bestaudio/best chal jayega, extra retry/wait nahi lagega.
# Jahan MP3 mile (masalan kuch SoundCloud tracks) wahan MP3 hi
# select hoga. Discord voice mein awaz waisi hi chalegi chahe
# source mp3 ho ya m4a/webm, ffmpeg decode kar leta hai.
# Agla format sirf "Requested format is not available" error par
# try hoga. Doosre errors (bot verification, 429, network,
# unavailable video) par format fallback nahi chalega, taake
# unnecessary retries na hon.
# Agar YouTube sirf image/storyboard de (koi audio format hi na ho)
# to saare formats fail honge aur JioSaavn/SoundCloud fallback
# chalega, image kabhi song ban kar nahi chalegi.
# Source bitrate cap (Umair, 2026-12-21): Discord ko bot max MUSIC_OPUS_KBPS
# (96) par bhejta hai, is liye YouTube se 128-160 kbps utarna zaya hai.
# Default 96: pehle 96 kbps ya us se kam wala audio-only format lo
# (YouTube par aam taur par ~70 kbps Opus, itag 250); na mile to purana
# bestaudio. Inbound traffic taqreeban aadhi. Awaz mein halka farq ho sakta
# hai. Purani quality wapas: env MUSIC_SOURCE_MAX_KBPS=0
MUSIC_SOURCE_MAX_KBPS = max(0, min(320, _env_int("MUSIC_SOURCE_MAX_KBPS", 0)))
_FMT_CAP = (f"bestaudio[abr<=?{MUSIC_SOURCE_MAX_KBPS}]/"
            if MUSIC_SOURCE_MAX_KBPS else "")
YTDL_FORMAT_CHAIN = [
    _FMT_CAP + "bestaudio/best*[acodec!=none]/best",
    "140/251/250/249/18/bestaudio/best",
    "best*[acodec!=none]",
    "best",
]
YTDL_OPTS = {"format": YTDL_FORMAT_CHAIN[0],
             "noplaylist": True,
             "quiet": True, "default_search": "ytsearch1",
             "retries": 1,
             "fragment_retries": 1, "extractor_retries": 0,
             "socket_timeout": 8}
_MUSIC_SOURCE_ADDRESS = os.environ.get("MUSIC_SOURCE_ADDRESS", "").strip()
if _MUSIC_SOURCE_ADDRESS:
    YTDL_OPTS["source_address"] = _MUSIC_SOURCE_ADDRESS

# YouTube cookies (Umair, 2026-12-19): bot file ke sath wali cookies.txt
# (Netscape format) yt-dlp ko di jati hai taake YouTube "Sign in to
# confirm you're not a bot" na kahe aur songs block na hon.
# Path badalna ho to env YOUTUBE_COOKIES_FILE set karo; cookies band
# karni hon to YOUTUBE_COOKIES_FILE=off. Cookies kabhi print/log nahi hoti.
# yt-dlp cookie file ko wapas likh deta hai (refresh hui cookies save
# karta hai), is liye asal file par kaam nahi hota: startup par ek temp
# copy banti hai aur yt-dlp usi ko use karta hai. Asal cookies.txt
# bilkul nahi badalti.
def _setup_youtube_cookies() -> str:
    raw = os.environ.get("YOUTUBE_COOKIES_FILE", "").strip()
    if raw.lower() in ("off", "0", "false", "none"):
        print("YouTube cookies: disabled by env", flush=True)
        return ""
    candidates = [raw] if raw else [
        os.path.join(BASE_DIR, "cookies.txt"),
        os.path.join(os.getcwd(), "cookies.txt"),
    ]
    for path in candidates:
        if not path or not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                text = f.read()
            cookie_lines = [ln for ln in text.splitlines()
                            if ln.strip() and (not ln.startswith("#")
                                               or ln.startswith("#HttpOnly_"))]
            yt_lines = [ln for ln in cookie_lines
                        if "youtube.com" in ln.split("\t")[0]]
            if not yt_lines:
                print(f"YouTube cookies: {path} mein youtube.com ki cookie "
                      f"nahi mili, skip", flush=True)
                continue
            # Sirf youtube/google cookies temp file mein jayengi
            # (facebook/github waghera ki cookies bot ko nahi chahiye).
            keep = [ln for ln in cookie_lines
                    if any(d in ln.split("\t")[0]
                           for d in ("youtube.com", "google."))]
            text = "# Netscape HTTP Cookie File\n" + "\n".join(keep) + "\n"
            fd, tmp_path = tempfile.mkstemp(prefix="enigma-ytcookies-",
                                            suffix=".txt")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as out:
                out.write(text if text.endswith("\n") else text + "\n")
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            print(f"YouTube cookies loaded: {len(yt_lines)} youtube.com "
                  f"cookies from {os.path.basename(path)}", flush=True)
            return tmp_path
        except Exception as e:  # noqa: BLE001 - cookies ki wajah se bot na ruke
            print(f"YouTube cookies read failed ({type(e).__name__}): {e}",
                  flush=True)
    print("YouTube cookies: cookies.txt nahi mili (bot file ke sath rakho); "
          "bina cookies chalega", flush=True)
    return ""


YOUTUBE_COOKIES_PATH = _setup_youtube_cookies()
if YOUTUBE_COOKIES_PATH:
    YTDL_OPTS["cookiefile"] = YOUTUBE_COOKIES_PATH

# ---- v3 additions (2026-12-19): FadeHost IP par YouTube sirf images deta
# hai, is liye code-side ke saare raaste: proxy, cookies, JS runtime,
# player_client rotation, aur Piped/Invidious audio fallback. ----
# Sab optional env vars hain (FadeHost panel mein Environment Variables):
#   YTDL_PROXY          = http://user:pass@host:port  (sab se taqatwar fix:
#                         residential/ISP proxy, datacenter IP block bypass)
#   YTDL_PLAYER_CLIENTS = default,tv,mweb,android_vr,ios
#   YTDL_JS_RUNTIMES    = node,deno   (jo host par installed ho)
#   PIPED_INSTANCES     = comma separated Piped API URLs
#   INVIDIOUS_INSTANCES = comma separated Invidious URLs
_YTDL_PROXY = os.environ.get("YTDL_PROXY", "").strip()
if _YTDL_PROXY:
    YTDL_OPTS["proxy"] = _YTDL_PROXY

# v4: FadeHost par deno har baar crash hota hai (env access hook), is liye
# default sirf node; deno chalane ki koshish aur uski dair/warning khatam.
_YT_JS_RUNTIMES = [r.strip() for r in os.environ.get(
    "YTDL_JS_RUNTIMES", "node").split(",") if r.strip()]
if _YT_JS_RUNTIMES:
    YTDL_OPTS["js_runtimes"] = {r: {} for r in _YT_JS_RUNTIMES}
    # n-challenge solver script yt-dlp khud download kar le.
    YTDL_OPTS["remote_components"] = ["ejs:github"]

_YT_CLIENT_ORDER = [c.strip() for c in os.environ.get(
    "YTDL_PLAYER_CLIENTS",
    "default,tv,mweb,android_vr,ios").split(",") if c.strip()]
_YT_CLIENT_BUDGET_SECONDS = 8.0    # ek song par clients ka total waqt
_YT_ALL_FAILED_COOLDOWN = 300.0    # sab fail: 5 min seedha fallback
_yt_good_client = None
_yt_all_failed_until = 0.0
_alt_failed_until = 0.0
_ALT_FAILED_COOLDOWN = 120.0

_PIPED_INSTANCES = [u.strip().rstrip("/") for u in os.environ.get(
    "PIPED_INSTANCES",
    "https://pipedapi.kavin.rocks,https://pipedapi.adminforge.de,"
    "https://api.piped.private.coffee,https://pipedapi.leptons.xyz"
).split(",") if u.strip()]
_INVIDIOUS_INSTANCES = [u.strip().rstrip("/") for u in os.environ.get(
    "INVIDIOUS_INSTANCES",
    "https://yewtu.be,https://inv.nadeko.net"
).split(",") if u.strip()]


# Ye clients cookies support nahi karte (cookies dene par yt-dlp inhe
# skip kar deta hai), is liye inhe bina cookies ke try karte hain.
_YT_NO_COOKIE_CLIENTS = {"android_vr", "ios", "android", "tv_simply"}


class _YtdlQuietLogger:
    """yt-dlp ke lambe JS-challenge traceback logs mein na aayen.

    Song play ko in warnings se farq nahi parta (formats phir bhi mil
    jate hain); baqi warnings/errors chhote kar ke print hote hain.
    """
    _noted = False

    def debug(self, msg):
        pass

    def info(self, msg):
        pass

    def warning(self, msg):
        text = str(msg)
        low = text.lower()
        if ("[jsc]" in low or "jschallenge" in low or "challenge" in low
                or "javascript runtime" in low):
            if not _YtdlQuietLogger._noted:
                _YtdlQuietLogger._noted = True
                print("YouTube JS solver unavailable on this host "
                      "(warning chhupayi ja rahi hai, song phir bhi "
                      "chalta hai)", flush=True)
            return
        print(f"yt-dlp warning: {text[:300]}", flush=True)

    def error(self, msg):
        print(f"yt-dlp error: {str(msg)[:300]}", flush=True)


YTDL_OPTS["logger"] = _YtdlQuietLogger()

# -threads 1: ffmpeg free host ki sari CPU na le. -compression_level 3:
# libopus complexity default 10 se kam (benchmark mein ~40% kam CPU),
# quality 48kbps par phir bhi theek. -vbr constrained: packet size stable.
FFMPEG_OPTS = {"before_options": "-threads 1 -reconnect 1 -reconnect_streamed 1 "
                                "-reconnect_delay_max 5 "
                                "-probesize 65536 -analyzeduration 500000",
               "options": "-vn -sn -dn -threads 1 -compression_level 3 "
                          "-application audio -vbr constrained"}


JIOSAAVN_API = "https://jiosaavn-api-privatecvc2.vercel.app/search/songs"


def _jiosaavn_search(query: str) -> list:
    url = JIOSAAVN_API + "?limit=20&query=" + urllib.parse.quote(query)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.load(resp)
    return (data.get("data") or {}).get("results") or []


def _jiosaavn_artist_text(result: dict) -> str:
    parts = []
    for key in ("primaryArtists", "featuredArtists"):
        value = result.get(key, "")
        if isinstance(value, list):
            value = " ".join(
                str(a.get("name", a)) if isinstance(a, dict) else str(a)
                for a in value)
        if value:
            parts.append(str(value))
    return ", ".join(parts)


def _safe_jiosaavn_search(query: str) -> list:
    try:
        return _jiosaavn_search(query)
    except Exception:  # noqa: BLE001 - ek variant fail, baqi chalenge
        return []


def _fetch_jiosaavn(query: str) -> dict:
    # JioSaavn search kabhi poori "title artist" query par 0 result
    # deti hai halanke song wahan hota hai (2026-12-18: "xyz by real
    # boss" -> 0, song JioSaavn par hai lekin search index mein nahi
    # aaya). Is liye "title by artist" / "title | artist" ko alag
    # karke title-only aur artist-only search bhi pool mein aati hai,
    # lekin match gate sakht hai: title ke lafz result ke title mein
    # aur artist ke lafz result ke artist mein honay chahiye, warna
    # ghalat song (dusra "XYZ") chal jayega. Gate pass na ho to
    # caller SoundCloud par jayega, ghalat song nahi chalega.
    raw = re.sub(r"\s+", " ", str(query or "")).strip()
    title_part = artist_part = ""
    by_split = re.split(r"\s+by\s+", raw, maxsplit=1, flags=re.I)
    strict_artist = False
    if len(by_split) == 2 and by_split[0].strip() and by_split[1].strip():
        # User ne khud "title by artist" likha hai: artist gate sakht
        # rahega (ghalat "XYZ" wala masla dobara na aaye).
        title_part, artist_part = by_split[0].strip(), by_split[1].strip()
        strict_artist = True
    # YouTube title aksar "Song - lyric line", "Song | channel" ya
    # "Artist - Song" hota hai: dusra hissa artist ho bhi sakta hai
    # aur nahi bhi. Is liye dash/pipe segments alag search + alag
    # match ke liye rakho, lekin artist gate sirf "by" par sakht hai.
    # (2026-12-19: "Mohabbat si zamana si female - ye dil tera dewana
    # si" ka sahi song pehle result mein tha lekin poori query ke
    # 2/3 lafz title mein na honay par gate reject kar deta tha.)
    segments = [seg.strip() for seg in
                re.split(r"\s+[-\u2013\u2014|]\s+", raw) if seg.strip()]
    if not strict_artist and len(segments) >= 2:
        title_part, artist_part = segments[0], segments[1]
    clean = re.sub(r"\s+", " ",
                   re.sub(r"\bby\b", " ", raw, flags=re.I)
                   .replace("|", " ")).strip()
    variant = " ".join(_MUSIC_ALIASES.get(w, w)
                       for w in _norm_music_text(clean).split())
    queries = [clean]
    if variant and variant != clean.lower():
        queries.append(variant)
    if title_part and artist_part:
        queries.extend([title_part, artist_part])
    queries = list(dict.fromkeys(q.lower() for q in queries if q))[:5]

    # Descriptor lafz gate mein shart nahi hain (female/male sirf
    # version ki pasand hai, neeche scoring mein bonus milega).
    _descriptor = {"female", "male", "voice", "official", "full",
                   "lyrical", "lyrics", "lyric", "hd", "4k", "new",
                   "latest", "version", "audio", "video", "song"}
    def _gate_tokens(text):
        seen_t, out = set(), []
        for w in _music_tokens(text):
            if w not in _descriptor and w not in seen_t:
                seen_t.add(w)
                out.append(w)
        return out
    q_tokens = _gate_tokens(clean)
    title_tokens = _gate_tokens(title_part)
    artist_tokens = _gate_tokens(artist_part)
    segment_tokens = [_gate_tokens(seg) for seg in segments]
    want_female = "female" in _norm_music_text(raw).split()
    want_male = "male" in _norm_music_text(raw).split()

    def analyze(r):
        title = _norm_music_text(r.get("name", ""))
        artist = _norm_music_text(_jiosaavn_artist_text(r))
        title_words, artist_words = set(title.split()), set(artist.split())
        if strict_artist and title_tokens and artist_tokens:
            title_hits = sum(t in title_words for t in title_tokens)
            artist_hits = sum(t in artist_words or t in title_words
                              for t in artist_tokens)
            need_title = (len(title_tokens) if len(title_tokens) <= 2
                          else len(title_tokens) - 1)
            need_artist = (len(artist_tokens) if len(artist_tokens) <= 2
                           else len(artist_tokens) - 1)
            ok = title_hits >= need_title and artist_hits >= need_artist
        elif q_tokens:
            title_hits = sum(t in title_words for t in q_tokens)
            combined = sum(t in title_words or t in artist_words
                           for t in q_tokens)
            need = max(1, -(-2 * len(q_tokens) // 3))  # ceil(2/3)
            ok = title_hits >= 1 and combined >= need
            artist_hits = sum(t in artist_words for t in q_tokens)
            # Segment match: koi ek hissa (>=3 lafz) taqreeban poora
            # result title mein ho to ye wahi song hai, baqi hissa
            # lyric/channel/label ho sakta hai. Chhota segment (1-2
            # lafz, jaise "XYZ") akela kaafi nahi: wahan dusre hisse
            # ka artist/title mein hona bhi zaroori hai.
            for seg in segment_tokens:
                if len(seg) >= 3:
                    hits = sum(t in title_words for t in seg)
                    if hits >= len(seg) - 1:
                        ok = True
                elif seg and len(segment_tokens) >= 2:
                    others = [t for other in segment_tokens
                              if other is not seg for t in other]
                    if (all(t in title_words for t in seg)
                            and others
                            and sum(t in title_words or t in artist_words
                                    for t in others)
                            >= max(1, len(set(others)) - 1)):
                        ok = True
        else:
            return False, 0.0
        sc = title_hits * 10 + artist_hits * 12
        if title and title in (_norm_music_text(clean),
                               *(_norm_music_text(seg)
                                 for seg in segments)):
            sc += 25
        # Female/male version manga gaya ho to wahi version upar,
        # ulta version neeche. Aisi surat mein "cover" par penalty
        # nahi: female version aksar cover hi hota hai.
        if want_female:
            sc += 30 if "female" in title_words else 0
            sc -= 30 if "male" in title_words else 0
        if want_male:
            sc += 30 if "male" in title_words else 0
            sc -= 30 if "female" in title_words else 0
        sc -= max(0, len(title_words) - 2) * 3
        bad = _BAD_VERSION_WORDS.intersection(title_words) - set(q_tokens)
        if want_female or want_male:
            bad.discard("cover")
        sc -= 15 * len(bad)
        try:
            import math
            sc += min(math.log10(int(r.get("playCount") or 1)), 7)
        except Exception:  # noqa: BLE001
            pass
        return ok, sc

    results, seen, analyzed = [], set(), {}

    def add_results(found):
        for r in found or []:
            if r.get("id") not in seen and r.get("downloadUrl"):
                seen.add(r.get("id"))
                results.append(r)
                analyzed[id(r)] = analyze(r)

    def has_match():
        return any(analyzed[id(r)][0] for r in results)

    # Pehli query akeli: sahi match mil gaya to baqi searches ki
    # zaroorat nahi (quota/speed). Na mile to baqi variants parallel.
    add_results(_jiosaavn_search(queries[0]))
    if not has_match() and len(queries) > 1:
        with ThreadPoolExecutor(max_workers=min(3, len(queries) - 1)) as pool:
            for found in pool.map(
                    lambda q: _safe_jiosaavn_search(q), queries[1:]):
                add_results(found)
    passing = [(analyzed[id(r)][1], r) for r in results if analyzed[id(r)][0]]
    if not passing:
        raise RuntimeError("no matching JioSaavn results")
    best = max(passing, key=lambda pair: pair[0])[1]
    raw_urls = best.get("downloadUrl") or []
    if isinstance(raw_urls, dict):
        raw_urls = [raw_urls]
    urls = [d for d in raw_urls if isinstance(d, dict) and d.get("link")]
    if not urls:
        raise RuntimeError("no JioSaavn download url")
    # 96kbps Discord 48kbps opus ke liye kaafi hai; download/decode CPU kam.
    pick = next((d for d in urls if d.get("quality") == "96kbps"),
                next((d for d in urls if d.get("quality") == "160kbps"), urls[-1]))
    title = best.get("name", query)
    artist = best.get("primaryArtists", "")
    if isinstance(artist, list):
        artist = ", ".join(str(a.get("name", a)) if isinstance(a, dict) else str(a)
                           for a in artist)
    return {"title": f"{title} - {artist}" if artist else title,
            "url": pick["link"], "webpage": best.get("url", ""),
            "duration": best.get("duration")}



# --- YouTube-like exact search ranking -------------------------------------
# Query variants users commonly type for Punjabi/Bollywood songs.
_MUSIC_ALIASES = {
    "sakoon": "sukoon", "sukun": "sukoon", "rajveer": "rajvir",
    "arijit": "arijit", "arjith": "arijit",
    "zamaana": "zamana", "deewana": "dewana", "diwana": "dewana",
    "mohabat": "mohabbat", "mohabatt": "mohabbat",
}
_BAD_VERSION_WORDS = {
    "cover", "remix", "sped", "speed", "slowed", "nightcore", "karaoke",
    "instrumental", "reverb", "lofi", "8d", "mashup", "tribute",
    "ringtone", "status", "shorts", "whatsapp", "lyrics", "lyric",
}

def _norm_music_text(value) -> str:
    text = re.sub(r"[^a-z0-9]+", " ", str(value or "").lower())
    words = [_MUSIC_ALIASES.get(w, w) for w in text.split()]
    return " ".join(words).strip()

def _music_tokens(value) -> list:
    stop = {"by", "the", "a", "an", "song", "official", "audio", "video"}
    return [w for w in _norm_music_text(value).split() if w not in stop]


# --- YouTube verification cooldown + search cache + dedupe ---------------
# Flow (Umair, 2026-12-18): /play song -> YouTube try; success to wahi
# song, bot-verification error to YouTube retries foran band aur seedha
# JioSaavn. Repeated verification par YouTube ko temporary cooldown:
# cooldown ke dauran YouTube try hi nahi hoga, direct JioSaavn chalega.
# Same song ki duplicate requests ek hi extraction share karti hain,
# search result cache hota hai, aur extraction ek waqt mein limited hai.
MUSIC_SEARCH_CACHE_TTL = max(0, _env_int("MUSIC_SEARCH_CACHE_TTL_SECONDS", 7200))
MUSIC_SEARCH_CACHE_MAX = max(1, _env_int("MUSIC_SEARCH_CACHE_MAX", 500))
YOUTUBE_VERIFICATION_THRESHOLD = max(
    1, _env_int("YOUTUBE_VERIFICATION_THRESHOLD", 1))  # pehli verification par hi cooldown: agle songs direct JioSaavn, wait nahi
YOUTUBE_COOLDOWN_SECONDS = max(
    0, _env_int("YOUTUBE_COOLDOWN_SECONDS", 300))  # default 5 minute
# Optional YouTube Data API v3 search (Umair, 2026-12-18): key env mein
# ho to song search official API se hogi (yt-dlp ki search requests kam,
# title/channel/duration/views se ranking behtar). API audio stream
# NAHI deti: winner ka audio phir bhi yt-dlp se aayega, aur wahan
# bot-verification aaye to pehle jaisa cooldown + JioSaavn chalega
# (exact title ke sath). Key na ho ya API fail ho (quota/key/network)
# to purana yt-dlp ytsearch hi chalega. Key kabhi log/print nahi hoti.
YOUTUBE_API_KEY = (os.environ.get("YOUTUBE_API_KEY")
                   or os.environ.get("YOUTUBE_DATA_API_KEY") or "").strip()
YOUTUBE_API_SEARCH = os.environ.get("YOUTUBE_API_SEARCH", "1").strip() != "0"
# Fast path (Umair, 2026-12-18): API key ho to YouTube sirf data
# (exact title) ke liye, song seedha JioSaavn se. YouTube audio try
# karne mein host par bot-verification ka wait lagta tha. JioSaavn par
# na mile to phir YouTube audio, phir SoundCloud (koi song miss nahi).
YOUTUBE_API_FAST_JIOSAAVN = os.environ.get(
    "YOUTUBE_API_FAST_JIOSAAVN", "1").strip() != "0"
MUSIC_EXTRACTION_CONCURRENCY = max(
    1, min(4, _env_int("MUSIC_EXTRACTION_CONCURRENCY", 2)))
_music_search_cache: OrderedDict = OrderedDict()  # key -> (expiry, track)
_music_cache_lock = threading.Lock()
_music_inflight: dict = {}                        # key -> asyncio.Task
_music_negative_cache: dict = {}                  # key -> (expiry, error)
_youtube_state_lock = threading.Lock()
_youtube_verification_failures = 0
_youtube_cooldown_until = 0.0
_extraction_semaphore = threading.BoundedSemaphore(MUSIC_EXTRACTION_CONCURRENCY)


class YouTubeVerificationError(RuntimeError):
    """YouTube ne bot-verification manga; is par retry kabhi nahi."""


class YouTubeRateLimitError(YouTubeVerificationError):
    """YouTube ne 429 / too many requests kaha; foran cooldown.

    VerificationError ki subclass hai taake purani except wali jagah
    isay bhi pakar kar retries band kar dein aur JioSaavn chalaye.
    """


_YOUTUBE_VERIFICATION_MARKERS = (
    "sign in to confirm", "not a bot", "confirm you're not a bot",
    "confirm you’re not a bot", "unusual traffic",
    "verify you are human", "captcha",
)

_YOUTUBE_RATE_LIMIT_MARKERS = (
    "http error 429", "429: too many requests", "too many requests",
    "rate limit", "rate-limit", "ratelimit",
)


def _is_youtube_verification_error(err) -> bool:
    text = str(err or "").lower()
    return any(marker in text for marker in _YOUTUBE_VERIFICATION_MARKERS)


def _is_youtube_rate_limit_error(err) -> bool:
    text = str(err or "").lower()
    return any(marker in text for marker in _YOUTUBE_RATE_LIMIT_MARKERS)


def _is_youtube_block_error(err) -> bool:
    """Verification ya 429: dono par YouTube retry band, JioSaavn chalega."""
    return (_is_youtube_verification_error(err)
            or _is_youtube_rate_limit_error(err))


def _youtube_block_error(err, fallback_query=None):
    """Error ko sahi type mein badlo: 429 alag, verification alag.

    fallback_query: search se mila exact song title (agar ho), taake
    caller JioSaavn par user ki query ke bajaye exact title dhoondhe.
    """
    if _is_youtube_rate_limit_error(err):
        wrapped = YouTubeRateLimitError(str(err))
    else:
        wrapped = YouTubeVerificationError(str(err))
    wrapped.fallback_query = (str(fallback_query).strip()
                              if fallback_query else None)
    return wrapped


def _youtube_cooldown_remaining(now=None) -> float:
    now = time.monotonic() if now is None else now
    with _youtube_state_lock:
        return max(0.0, _youtube_cooldown_until - now)


def _record_youtube_verification_failure(now=None, immediate=False) -> float:
    """Ek block failure note karo; threshold par cooldown shuru.

    Verification par threshold (default 2) ke baad cooldown lagta hai.
    429 / too many requests par immediate=True: YouTube khud keh raha
    hai ruk jao, is liye pehli baar par hi cooldown, warna har agla
    song bhi wahi failed request bhej kar user ko wait karaye ga.
    Return: cooldown ke baqi seconds (0 = abi cooldown nahi laga).
    """
    global _youtube_verification_failures, _youtube_cooldown_until
    now = time.monotonic() if now is None else now
    with _youtube_state_lock:
        if _youtube_cooldown_until > now:
            return _youtube_cooldown_until - now
        _youtube_verification_failures += 1
        if immediate or (_youtube_verification_failures
                         >= YOUTUBE_VERIFICATION_THRESHOLD):
            _youtube_verification_failures = 0
            _youtube_cooldown_until = now + YOUTUBE_COOLDOWN_SECONDS
            return float(YOUTUBE_COOLDOWN_SECONDS)
        return 0.0


def _record_youtube_success() -> None:
    global _youtube_verification_failures, _youtube_cooldown_until
    with _youtube_state_lock:
        _youtube_verification_failures = 0
        _youtube_cooldown_until = 0.0


def _music_cache_key(query: str) -> str:
    text = str(query or "").strip()
    if text.lower().startswith(("http://", "https://")):
        return "url:" + text
    # Alias-normalized key: "sakoon rajveer" aur "sukoon rajvir" ek hi
    # song hain, duplicate search/extraction nahi chalegi.
    return "search:" + _norm_music_text(text)


def _music_cache_get(key: str):
    if MUSIC_SEARCH_CACHE_TTL <= 0:
        return None
    now = time.monotonic()
    with _music_cache_lock:
        item = _music_search_cache.get(key)
        if item is None:
            return None
        expiry, track = item
        if expiry <= now:
            _music_search_cache.pop(key, None)
            return None
        _music_search_cache.move_to_end(key)
        # Copy do: caller track mein local_path waghera add karta hai,
        # cached/original dict share ho to queue entries apas mein bigren gi.
        return copy.deepcopy(track)


def _music_cache_put(key: str, track: dict) -> None:
    if MUSIC_SEARCH_CACHE_TTL <= 0 or not isinstance(track, dict):
        return
    with _music_cache_lock:
        _music_search_cache[key] = (
            time.monotonic() + MUSIC_SEARCH_CACHE_TTL, copy.deepcopy(track))
        _music_search_cache.move_to_end(key)
        while len(_music_search_cache) > MUSIC_SEARCH_CACHE_MAX:
            _music_search_cache.popitem(last=False)


def _run_limited_extraction(fn, arg):
    """Extraction (yt-dlp) ek waqt mein limited: free host CPU/UDP bache
    aur ek hi IP se YouTube par requests ki bheed na lage."""
    with _extraction_semaphore:
        return fn(arg)


# Default network rasta (source_address ke baghair) fail ho to ek baar
# purani IPv4 setting se try. Sirf network error par: verification/429
# par dusra rasta try karna bypass hoga, is liye wahan kabhi nahi.
# Fallback kamyab ho jaye to is process ke liye wahi rasta yaad rahega
# taake har song pehle fail ho kar wait na karaye; bot restart par
# default rasta dobara test hoga.
_NETWORK_ERROR_MARKERS = (
    "timed out", "timeout", "connection", "network is unreachable",
    "name or service not known", "temporary failure in name resolution",
    "getaddrinfo failed", "urlopen error", "remote end closed",
    "eof occurred", "errno 101", "errno 110", "errno 111",
    "cannot assign requested address", "address family not supported",
)
_ytdlp_ipv4_fallback_ok = False
_ytdlp_route_lock = threading.Lock()


def _is_network_error(err) -> bool:
    if _is_youtube_block_error(err):
        return False
    text = str(err or "").lower()
    return any(marker in text for marker in _NETWORK_ERROR_MARKERS)


def _is_format_unavailable_error(err) -> bool:
    return "requested format is not available" in str(err or "").lower()


def _ytdlp_extract_once(target: str, opts: dict):
    """Ek yt-dlp extraction, default network rasta pehle.

    Network error aaye aur opts mein source_address na ho to ek baar
    source_address="0.0.0.0" (purani IPv4 setting) se fallback.
    Verification/429 ya video unavailable jaisay error par koi
    network fallback nahi, error seedha wapas jayega.
    """
    global _ytdlp_ipv4_fallback_ok
    with _ytdlp_route_lock:
        prefer_ipv4 = _ytdlp_ipv4_fallback_ok
    use_opts = opts
    if prefer_ipv4 and "source_address" not in opts:
        use_opts = {**opts, "source_address": "0.0.0.0"}
    try:
        with yt_dlp.YoutubeDL(use_opts) as ydl:
            return ydl.extract_info(target, download=False)
    except Exception as e:  # noqa: BLE001
        if "source_address" in use_opts or not _is_network_error(e):
            raise
        print(f"Default network route failed ({e}); "
              f"retrying once with source_address=0.0.0.0", flush=True)
        fallback_opts = {**opts, "source_address": "0.0.0.0"}
        with yt_dlp.YoutubeDL(fallback_opts) as ydl:
            info = ydl.extract_info(target, download=False)
        with _ytdlp_route_lock:
            _ytdlp_ipv4_fallback_ok = True
        print("IPv4 fallback route works; using it until restart",
              flush=True)
        return info


def _ytdlp_extract_chain(target: str, opts: dict):
    """yt-dlp extraction with one-by-one format chain fallback.

    Formats YTDL_FORMAT_CHAIN ki tartib mein ek ek karke try hote
    hain (opts wala format pehle, phir baqi chain, aakhir mein
    yt-dlp default). Har step log hota hai. Agla format sirf
    "Requested format is not available" par try hoga; doosre
    errors par foran ruk jayega. Har try mein network fallback
    (_ytdlp_extract_once) waisa hi rahega. Cookies opts bilkul
    waisay hi har try mein jate hain, change nahi hote.
    """
    if "format" not in opts:
        return _ytdlp_extract_once(target, opts)
    chain = [opts["format"]]
    chain += [f for f in YTDL_FORMAT_CHAIN if f not in chain]
    total = len(chain) + 1  # +1 = yt-dlp default aakhri step
    last_err = None
    for step, fmt in enumerate(chain, start=1):
        print(f"Format try {step}/{total}: {fmt}", flush=True)
        try:
            info = _ytdlp_extract_once(target, {**opts, "format": fmt})
            print(f"Format OK {step}/{total}: {fmt}", flush=True)
            return info
        except Exception as e:  # noqa: BLE001
            if not _is_format_unavailable_error(e):
                raise
            last_err = e
            print(f"Format fail {step}/{total}: {fmt} "
                  f"(Requested format is not available)", flush=True)
    # Aakhri step: yt-dlp default format (selector hata kar).
    print(f"Format try {total}/{total}: yt-dlp default", flush=True)
    default_opts = {k: v for k, v in opts.items() if k != "format"}
    try:
        info = _ytdlp_extract_once(target, default_opts)
        print(f"Format OK {total}/{total}: yt-dlp default", flush=True)
        return info
    except Exception as e:  # noqa: BLE001
        if not _is_format_unavailable_error(e):
            raise
        print(f"Format fail {total}/{total}: yt-dlp default "
              f"(Requested format is not available)", flush=True)
        raise e from last_err


def _alt_get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=4) as resp:
        return json.load(resp)


def _alt_audio_info(video_id: str) -> dict:
    """Piped/Invidious se audio, sab servers ek saath (parallel).

    Pehla jawab jis ke paas audio ho wahi liya jata hai; total max 6
    second. Wahi video_id (YouTube API ka chuna hua exact song) chalta
    hai, is liye ghalat song ka khatra nahi.
    """
    import concurrent.futures as cf
    global _alt_failed_until
    if time.monotonic() < _alt_failed_until:
        raise RuntimeError("alt audio sources cooling down")

    def _fmt(i, url, mime, bitrate_bps):
        is_webm = "webm" in str(mime or "").lower()
        return {"format_id": f"alt-{i}", "url": url,
                "ext": "webm" if is_webm else "m4a",
                "acodec": "opus" if is_webm else "mp4a.40.2",
                "vcodec": "none", "protocol": "https",
                "abr": (float(bitrate_bps or 0) / 1000.0) or None}

    def _info(data, fmts, duration):
        return {"title": data.get("title") or video_id,
                "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
                "duration": duration, "formats": fmts, "http_headers": {}}

    def _piped(base):
        data = _alt_get_json(f"{base}/streams/{video_id}")
        fmts = [_fmt(i, x["url"], x.get("mimeType"), x.get("bitrate"))
                for i, x in enumerate(data.get("audioStreams") or [])
                if x.get("url") and not x.get("videoOnly")]
        if not fmts:
            raise RuntimeError("no audio")
        return base, _info(data, fmts, data.get("duration"))

    def _invidious(base):
        data = _alt_get_json(f"{base}/api/v1/videos/{video_id}?local=true")
        fmts = [_fmt(i, x["url"], x.get("type"), x.get("bitrate"))
                for i, x in enumerate(data.get("adaptiveFormats") or [])
                if x.get("url") and str(x.get("type") or "").startswith("audio/")]
        if not fmts:
            raise RuntimeError("no audio")
        return base, _info(data, fmts, data.get("lengthSeconds"))

    jobs = ([(_piped, b) for b in _PIPED_INSTANCES]
            + [(_invidious, b) for b in _INVIDIOUS_INSTANCES])
    if not jobs:
        raise RuntimeError("no alt instances configured")
    pool = cf.ThreadPoolExecutor(max_workers=min(8, len(jobs)))
    try:
        futures = [pool.submit(fn, base) for fn, base in jobs]
        try:
            for fut in cf.as_completed(futures, timeout=6):
                try:
                    base, info = fut.result()
                except Exception:  # noqa: BLE001
                    continue
                print(f"Alt audio OK via {base}", flush=True)
                return info
        except cf.TimeoutError:
            pass
    finally:
        pool.shutdown(wait=False)
    _alt_failed_until = time.monotonic() + _ALT_FAILED_COOLDOWN
    raise RuntimeError("alt audio sources failed")


def _ytdlp_extract(target: str, opts: dict):
    """Entry point. YouTube video par client rotation + alt fallback,
    baqi (search, SoundCloud) par purani format chain."""
    global _yt_good_client, _yt_all_failed_until
    video_id = (None if opts.get("extract_flat")
                else _youtube_video_id(target))
    if not video_id:
        return _ytdlp_extract_chain(target, opts)

    base = dict(opts)
    base.setdefault("format", YTDL_FORMAT_CHAIN[0])
    last_err = None
    now = time.monotonic()
    if now >= _yt_all_failed_until:
        order = list(_YT_CLIENT_ORDER)
        good = _yt_good_client
        if good in order:
            order.remove(good)
            order.insert(0, good)
        deadline = now + _YT_CLIENT_BUDGET_SECONDS
        for client in order:
            if time.monotonic() > deadline:
                print("YouTube client budget khatam", flush=True)
                break
            attempt = dict(base)
            if client in _YT_NO_COOKIE_CLIENTS:
                attempt.pop("cookiefile", None)
            _yt_args = {"skip": ["dash", "translated_subs"]}  # extra requests bachao
            if client != "default":
                _yt_args["player_client"] = [client]
            attempt["extractor_args"] = {"youtube": _yt_args}
            print(f"YouTube client try: {client}", flush=True)
            try:
                info = _ytdlp_extract_once(target, attempt)
                _track_from_info(info, "")  # audio hai? warna exception
                _yt_good_client = client
                _yt_all_failed_until = 0.0
                print(f"YouTube client OK: {client}", flush=True)
                return info
            except Exception as e:  # noqa: BLE001
                last_err = e
                print(f"YouTube client fail: {client} ({str(e)[:120]})",
                      flush=True)
                if _is_youtube_rate_limit_error(e):
                    break  # 429: aur clients se halat kharab hogi
        else:
            _yt_all_failed_until = (time.monotonic()
                                    + _YT_ALL_FAILED_COOLDOWN)
            print("Sab YouTube clients fail; 5 min seedha alt fallback",
                  flush=True)
    try:
        return _alt_audio_info(video_id)
    except Exception as alt_err:  # noqa: BLE001
        print(f"Alt audio fallback failed ({alt_err})", flush=True)
    if last_err is None:
        last_err = RuntimeError("Requested format is not available")
    raise last_err


def _score_youtube_entry(query: str, entry: dict, rank: int = 0) -> float:
    """Rank YouTube results like a listener expects: exact title/artist first.

    YouTube's own order is a signal, not the decision. Exact title and
    artist/channel matches win; covers/remixes/sped versions are pushed
    down unless the user explicitly asked for that version.
    """
    q_norm = _norm_music_text(query)
    q_tokens = _music_tokens(query)
    title = _norm_music_text(entry.get("title"))
    artist = _norm_music_text(" ".join(str(entry.get(k) or "") for k in
                                      ("artist", "creator", "uploader", "channel")))
    title_words, artist_words = set(title.split()), set(artist.split())
    score = max(0.0, 30.0 - rank * 3.0)  # preserve some YouTube ordering
    if q_norm and q_norm == title:
        score += 220
    elif q_norm and q_norm in title:
        score += 150
    if q_tokens:
        title_hits = sum(t in title_words for t in q_tokens)
        artist_hits = sum(t in artist_words for t in q_tokens)
        score += 55 * title_hits / len(q_tokens)
        score += 45 * artist_hits / len(q_tokens)
        # Every query word accounted for across title + artist/channel.
        if all(t in title_words or t in artist_words for t in q_tokens):
            score += 70
        # Short exact titles beat long compilation-style titles.
        extra = max(0, len(title_words) - len(q_tokens))
        score -= min(45, extra * 3)
    if "official audio" in title or "official video" in title:
        score += 28
    if artist.endswith(" topic") or "vevo" in artist:
        score += 24
    if "official" in artist:
        score += 12
    asked_bad = _BAD_VERSION_WORDS.intersection(q_tokens)
    present_bad = _BAD_VERSION_WORDS.intersection(title_words)
    score -= 85 * len(present_bad - asked_bad)
    if "live" in title_words and "live" not in q_tokens:
        score -= 35
    duration = entry.get("duration") or 0
    try:
        duration = float(duration)
    except (TypeError, ValueError):
        duration = 0
    if 90 <= duration <= 600:
        score += 18
    elif 0 < duration < 60:
        score -= 55  # Shorts/status clips
    elif duration > 900:
        score -= 45  # compilations / long mixes
    try:
        import math
        score += min(25.0, math.log10(max(1, int(entry.get("view_count") or 1))) * 3)
    except Exception:  # noqa: BLE001
        pass
    return score

# --- Optional YouTube Data API v3 search ----------------------------------
# Sirf search/metadata: search.list (100 quota units) + videos.list
# (1 unit, duration/views ranking ke liye). Default free quota
# 10,000 units/day hai, yani takreeban 100 API searches/day; upar se
# music cache (15 minute) same song ki repeat search rokta hai.
# Audio is se nahi milta, is liye ye bot-verification ka bypass nahi hai.
YOUTUBE_DATA_API = "https://www.googleapis.com/youtube/v3"


def _youtube_api_key() -> str:
    if not YOUTUBE_API_SEARCH:
        return ""
    return str(YOUTUBE_API_KEY or "").strip()


def _sanitize_youtube_api_error(err) -> str:
    """Error text se API key hamesha hatao, log mein kabhi na jaye."""
    text = str(err or "")
    key = str(YOUTUBE_API_KEY or "").strip()
    if key:
        text = text.replace(key, "***")
    return re.sub(r"([?&]key=)[^&\s]+", r"\1***", text)


def _youtube_api_get(path: str, params: dict) -> dict:
    query = urllib.parse.urlencode({**params, "key": _youtube_api_key()})
    req = urllib.request.Request(
        f"{YOUTUBE_DATA_API}/{path}?{query}",
        headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=6) as resp:
            data = json.load(resp)
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            payload = json.loads(e.read().decode("utf-8", "replace"))
            error = payload.get("error") or {}
            reasons = [str(x.get("reason") or "")
                       for x in error.get("errors") or [] if isinstance(x, dict)]
            detail = " ".join(x for x in reasons if x) or str(
                error.get("message") or "")
        except Exception:  # noqa: BLE001
            detail = ""
        raise RuntimeError(_sanitize_youtube_api_error(
            f"YouTube Data API HTTP {e.code} {detail}".strip())) from None
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(_sanitize_youtube_api_error(
            f"YouTube Data API request failed: {e}")) from None
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(_sanitize_youtube_api_error(
            f"YouTube Data API error: {data['error']}"))
    return data if isinstance(data, dict) else {}


def _parse_iso8601_duration(value) -> float:
    match = re.fullmatch(
        r"P(?:(\d+)D)?T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?",
        str(value or "").strip())
    if not match:
        return 0.0
    days, hours, minutes, seconds = (
        float(x or 0) for x in match.groups())
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


def _youtube_data_api_search(variant: str) -> list:
    """Ek variant ki API search; entries yt-dlp flat entries jaisi shape mein."""
    data = _youtube_api_get("search", {
        "part": "snippet", "type": "video", "maxResults": 8,
        "q": variant,
    })
    entries = []
    for item in data.get("items") or []:
        if not isinstance(item, dict):
            continue
        video_id = str((item.get("id") or {}).get("videoId") or "").strip()
        snippet = item.get("snippet") or {}
        if not video_id or snippet.get("liveBroadcastContent") not in (None, "none"):
            continue
        channel = html.unescape(str(snippet.get("channelTitle") or ""))
        entries.append({
            "id": video_id,
            "title": html.unescape(str(snippet.get("title") or "")),
            "channel": channel, "uploader": channel,
            "webpage_url": f"https://www.youtube.com/watch?v={video_id}",
            "ie_key": "Youtube",
        })
    if entries:
        # Duration/views ranking ko behtar karte hain (Shorts/compilation
        # neeche). Ye call fail ho jaye to search results phir bhi chalenge.
        try:
            details = _youtube_api_get("videos", {
                "part": "contentDetails,statistics",
                "id": ",".join(e["id"] for e in entries),
            })
            by_id = {str(x.get("id")): x for x in details.get("items") or []
                     if isinstance(x, dict)}
            for entry in entries:
                extra = by_id.get(entry["id"]) or {}
                entry["duration"] = _parse_iso8601_duration(
                    (extra.get("contentDetails") or {}).get("duration"))
                try:
                    entry["view_count"] = int(
                        (extra.get("statistics") or {}).get("viewCount") or 0)
                except (TypeError, ValueError):
                    entry["view_count"] = 0
        except Exception as e:  # noqa: BLE001
            print(f"YouTube Data API details failed "
                  f"({_sanitize_youtube_api_error(e)}); "
                  f"ranking without duration/views", flush=True)
    return entries


def _track_from_info(info: dict, query: str) -> dict:
    # Jo format source de, wahi accept (Umair, 2026-12-19): sirf-audio
    # ho ya combined video+audio, dono chalenge (ffmpeg -vn audio nikal
    # lega). Sirf ek shart: format mein audio ho. Image/storyboard
    # (acodec none, sb* id, mhtml/jpg ext) kabhi song nahi banegi;
    # waisa hi mile to error, caller JioSaavn/SoundCloud fallback
    # chalaye ga.
    def _playable(fmt) -> bool:
        if not isinstance(fmt, dict) or not fmt.get("url"):
            return False
        if fmt.get("acodec") == "none":
            return False
        if str(fmt.get("format_id") or "").startswith("sb"):
            return False
        if str(fmt.get("ext") or "").lower() in (
                "jpg", "jpeg", "png", "webp", "gif", "mhtml"):
            return False
        if str(fmt.get("protocol") or "").lower() == "mhtml":
            return False
        return True

    def _audio_only(fmt) -> bool:
        return fmt.get("vcodec") in (None, "none")

    candidates = [f for f in (info.get("requested_formats") or [])
                  if _playable(f)]
    if not candidates and _playable(info):
        # yt-dlp ne jo format chuna hai wahi lo (SoundCloud waghera par
        # purana behaviour bilkul waisa hi rahe).
        candidates = [info]
    if not candidates:
        candidates = [f for f in (info.get("formats") or [])
                      if _playable(f)]
    if not candidates:
        raise RuntimeError("no playable audio url")
    audio_only = [f for f in candidates if _audio_only(f)]
    if audio_only:
        # Sirf-audio formats mein sab se achhi bitrate wali, lekin
        # MUSIC_SOURCE_MAX_KBPS se upar nahi (koi cap-ke-andar na ho to
        # purana behaviour: sab se achhi).
        pool = audio_only
        if MUSIC_SOURCE_MAX_KBPS:
            capped = [f for f in audio_only
                      if 0 < (f.get("abr") or f.get("tbr") or 0)
                      <= MUSIC_SOURCE_MAX_KBPS]
            if capped:
                pool = capped
        chosen = max(pool,
                     key=lambda f: f.get("abr") or f.get("tbr") or 0)
    else:
        # Sirf combined format mila: sab se chhoti height/bitrate wali
        # lo, audio wahi hai, host ki bandwidth/CPU bachegi.
        chosen = min(candidates,
                     key=lambda f: (f.get("height") or 9999,
                                    f.get("tbr") or f.get("abr") or 9999))
    print(f"Audio source: format={chosen.get('format_id')} "
          f"abr={chosen.get('abr') or chosen.get('tbr')} "
          f"codec={chosen.get('acodec')} cap={MUSIC_SOURCE_MAX_KBPS or 'off'}",
          flush=True)
    return {"title": info.get("title", query), "url": chosen["url"],
            "webpage": info.get("webpage_url", ""), "duration": info.get("duration"),
            "http_headers": (chosen.get("http_headers")
                             or info.get("http_headers") or {})}

def _fetch_youtube_exact(query: str) -> dict:
    """Search YouTube, rank 10 results, return exact best.

    YOUTUBE_API_KEY ho to search official Data API se (audio phir bhi
    yt-dlp se); key na ho ya API fail ho to purani yt-dlp ytsearch.
    """
    variants = [query]
    normalized = " ".join(_MUSIC_ALIASES.get(w, w)
                          for w in _norm_music_text(query).split())
    if normalized and normalized != query.lower():
        variants.append(normalized)
    entries, seen = [], set()
    last_err = None
    if _youtube_api_key():
        for variant in variants:
            try:
                api_entries = _youtube_data_api_search(variant)
            except Exception as e:  # noqa: BLE001
                # Quota/key/network: dusra variant quota zaya karega,
                # seedha purani yt-dlp search par jao.
                print(f"YouTube Data API search failed "
                      f"({_sanitize_youtube_api_error(e)}); "
                      f"using yt-dlp search", flush=True)
                entries = []
                break
            for entry in api_entries:
                if entry.get("id") in seen:
                    continue
                seen.add(entry.get("id"))
                entries.append(entry)
            if entries:
                print(f"YouTube Data API search {query!r} -> "
                      f"{len(entries)} results", flush=True)
                break
    for variant in variants if not entries else []:
        try:
            # Flat search first: rank metadata fast, extract only the winner.
            # Format selector flat search mein kaam ka nahi, hata kar
            # search halki/tez rakho; winner par poora format lagega.
            flat_opts = {k: v for k, v in YTDL_OPTS.items()
                         if k != "format"}
            flat_opts["extract_flat"] = "in_playlist"
            info = _ytdlp_extract(f"ytsearch10:{variant}", flat_opts)
        except Exception as e:  # noqa: BLE001
            if _is_youtube_block_error(e):
                # Verification/429: dusra variant/retry bilkul nahi,
                # foran ruk kar caller JioSaavn fallback chalaye ga.
                raise _youtube_block_error(e) from e
            last_err = e
            continue
        for entry in (info or {}).get("entries") or []:
            if not entry:
                continue
            key = entry.get("id") or entry.get("webpage_url") or entry.get("title")
            if key in seen:
                continue
            seen.add(key)
            entries.append(entry)
        if entries:
            break
    if not entries:
        raise RuntimeError(f"no YouTube results: {last_err}")
    ranked = sorted(enumerate(entries),
                    key=lambda pair: _score_youtube_entry(query, pair[1], pair[0]),
                    reverse=True)
    # Audio na mile/block ho to caller isi exact title se JioSaavn
    # dhoondhega (user ki adhoori query se behtar match).
    fallback_query = _jiosaavn_query_from_youtube_title(
        ranked[0][1].get("title")) or None
    # Extract ranked candidates until one gives playable audio.
    for rank, candidate in ranked[:3]:
        target = candidate.get("webpage_url") or candidate.get("url") or candidate.get("id")
        if not target:
            continue
        if candidate.get("ie_key") == "Youtube" and not str(target).startswith("http"):
            target = f"https://www.youtube.com/watch?v={target}"
        try:
            info = _ytdlp_extract(target, YTDL_OPTS)
            track = _track_from_info(info, query)
        except Exception as e:  # noqa: BLE001
            if _is_youtube_block_error(e):
                # Verification/429: baqi candidates bhi try nahi honge.
                raise _youtube_block_error(
                    e, fallback_query=fallback_query) from e
            last_err = e
            if _is_format_unavailable_error(e):
                # Host/IP masla: agle candidates bhi wahi fail honge,
                # waqt zaya na karo, seedha fallback_query se JioSaavn.
                break
            continue
        print(f"YouTube exact search {query!r} -> {track.get('title')!r} "
              f"score={_score_youtube_entry(query, candidate, rank):.1f}", flush=True)
        return track
    failed = RuntimeError(f"no playable YouTube results: {last_err}")
    failed.fallback_query = fallback_query
    raise failed

def _youtube_api_metadata(query: str):
    """API search se exact title + winner link, audio try kiye baghair.

    Fast path ke liye: title se JioSaavn seedha chalega. Key na ho ya
    result na mile to None; API fail ho to exception (caller purane
    yt-dlp search par jayega)."""
    if not _youtube_api_key():
        return None
    variants = [query]
    normalized = " ".join(_MUSIC_ALIASES.get(w, w)
                          for w in _norm_music_text(query).split())
    if normalized and normalized != query.lower():
        variants.append(normalized)
    entries, seen = [], set()
    for variant in variants:
        for entry in _youtube_data_api_search(variant):
            if entry.get("id") not in seen:
                seen.add(entry.get("id"))
                entries.append(entry)
        if entries:
            break
    if not entries:
        return None
    ranked = sorted(enumerate(entries),
                    key=lambda pair: _score_youtube_entry(query, pair[1], pair[0]),
                    reverse=True)
    winner = ranked[0][1]
    return {
        "title": winner.get("title") or "",
        "fallback_query": _jiosaavn_query_from_youtube_title(
            winner.get("title")) or query,
        "target": winner.get("webpage_url")
                  or f"https://www.youtube.com/watch?v={winner.get('id')}",
    }


def _fetch_youtube_candidate(target: str, query: str, fallback_query=None):
    """Ek tay video ka audio; block par fallback title sath jayega."""
    try:
        info = _ytdlp_extract(target, YTDL_OPTS)
        return _track_from_info(info, query)
    except Exception as e:  # noqa: BLE001
        if _is_youtube_block_error(e):
            raise _youtube_block_error(
                e, fallback_query=fallback_query) from e
        raise


def _fetch_with_ytdlp(target: str):
    return _ytdlp_extract(target, YTDL_OPTS)


def _fetch_soundcloud(query: str) -> dict:
    """SoundCloud fallback: pehla result DRM/unavailable ho to agla.

    2026-12-18: "xyz by real boss" ka pehla SoundCloud result exact
    song tha lekin DRM protected, purana scsearch1 wahi ruk kar
    "Song Not Found" de deta tha halanke dusra result wahi song
    playable tha. Ab 10 results rank hote hain aur top 5 ek ek
    karke try hote hain; jo extract fail ho (DRM waghera) skip.
    Match gate: query ke kam az kam aadhe lafz title/uploader mein
    hon, warna bilkul alag song nahi chalega.
    """
    flat_opts = {k: v for k, v in YTDL_OPTS.items() if k != "format"}
    flat_opts["extract_flat"] = True
    info = _ytdlp_extract(f"scsearch10:{query}", flat_opts)
    entries = [e for e in (info or {}).get("entries") or [] if e]
    if not entries:
        raise RuntimeError("no SoundCloud results")
    q_tokens = _music_tokens(query)
    ranked = sorted(
        enumerate(entries),
        key=lambda pair: _score_youtube_entry(query, pair[1], pair[0]),
        reverse=True)
    last_err = None
    for _rank, candidate in ranked[:5]:
        words = set(_norm_music_text(
            f"{candidate.get('title', '')} "
            f"{candidate.get('uploader', '')}").split())
        if q_tokens and sum(t in words for t in q_tokens) * 2 < len(q_tokens):
            continue
        target = (candidate.get("webpage_url") or candidate.get("url"))
        if not target:
            continue
        try:
            full = _ytdlp_extract(target, YTDL_OPTS)
            track = _track_from_info(full, query)
        except Exception as e:  # noqa: BLE001
            last_err = e
            print(f"SoundCloud candidate "
                  f"{candidate.get('title')!r} failed ({e}); "
                  f"trying next", flush=True)
            continue
        print(f"SoundCloud fallback {query!r} -> "
              f"{track.get('title')!r}", flush=True)
        return track
    raise RuntimeError(f"no playable SoundCloud results: {last_err}")


_YOUTUBE_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _youtube_video_id(url: str):
    """YouTube link se video ID nikalo, playlist/radio link se bhi.

    Forms: watch?v=ID, youtu.be/ID, shorts/ID, live/ID, embed/ID,
    aur playlist?list=RD<ID> (radio/mix link, ID list ke andar hota
    hai). Sirf playlist (list=PL...) mein koi ek song tay nahi, is
    liye wahan None milega.
    """
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
    except Exception:  # noqa: BLE001
        return None
    host = (parsed.netloc or "").lower().split("@")[-1].split(":")[0]
    if host not in ("youtube.com", "www.youtube.com", "m.youtube.com",
                    "music.youtube.com", "youtu.be", "www.youtu.be",
                    "youtube-nocookie.com", "www.youtube-nocookie.com"):
        return None
    params = urllib.parse.parse_qs(parsed.query)
    candidates = []
    if host.endswith("youtu.be"):
        candidates.append(parsed.path.strip("/").split("/")[0])
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) >= 2 and parts[0] in ("shorts", "live", "embed", "v"):
        candidates.append(parts[1])
    candidates.extend(params.get("v") or [])
    for list_id in params.get("list") or []:
        # RD = radio/mix jo ek video se shuru hota hai: RD + video ID.
        if list_id.startswith("RD") and len(list_id) > 2:
            candidates.append(list_id[2:13])
    for candidate in candidates:
        candidate = urllib.parse.unquote(str(candidate or "")).strip()
        if _YOUTUBE_VIDEO_ID_RE.match(candidate):
            return candidate
    return None


def _youtube_oembed_title(video_id: str) -> str:
    """Video ka title YouTube ke official oEmbed se lo (koi key nahi).

    Ye sirf title hai taake song JioSaavn par naam se dhoondha ja
    sake; YouTube audio/download is se nahi milta, bot-check bypass
    nahi hota.
    """
    watch = f"https://www.youtube.com/watch?v={video_id}"
    url = ("https://www.youtube.com/oembed?format=json&url="
           + urllib.parse.quote(watch, safe=""))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=6) as resp:
        data = json.load(resp)
    title = str(data.get("title") or "").strip()
    if not title:
        raise RuntimeError("no oEmbed title")
    return title


def _jiosaavn_query_from_youtube_title(title: str) -> str:
    """YouTube title ko search query banao.

    Bracket/hashtag/junk descriptor (Official Video, Full Song, HD,
    Lyrical...) hatao, lekin female/male version ki maloomat rakho:
    "Mohabbat si zamana si (FEMALE VOICE) - ye dil tera dewana si"
    -> "Mohabbat si zamana si female - ye dil tera dewana si".
    Dash wala dusra hissa rehne do: _fetch_jiosaavn segment match
    se pehla hissa pehchan lega, aur SoundCloud par poora title
    exact version dhoondhne mein kaam aata hai.
    """
    text = str(title or "")
    lowered = text.lower()
    keep = [w for w in ("female", "male")
            if re.search(rf"\b{w}\b", lowered)]
    query = re.sub(r"\([^)]*\)|\[[^\]]*\]|\{[^}]*\}", " ", text)
    query = re.sub(r"#\S+", " ", query)
    query = re.sub(
        r"\b(official\s+(music\s+)?(video|audio)|full\s+(song|video|audio)|"
        r"lyrical\s*(video)?|lyrics?|audio\s+song|video\s+song|"
        r"new\s+song|latest\s+song|hd|4k|8k|hq|mp3|mp4)\b",
        " ", query, flags=re.I)
    query = re.sub(r"\b(female|male)\s+voice\b", r"\1", query, flags=re.I)
    query = re.sub(r"\s+", " ", query).strip(" -|")
    # Khali/junk segments hatao: "Song | | Artist",
    # "Song | New Punjabi Song 2024" -> "Song".
    _junk = {"new", "latest", "punjabi", "hindi", "bollywood",
             "song", "songs", "hit", "superhit", "video", "audio"}
    kept_segments = []
    for seg in re.split(r"\s+[-\u2013\u2014|]\s+", query):
        seg = re.sub(r"\b(19|20)\d{2}\b", " ", seg)
        seg = re.sub(r"\s+", " ", seg).strip(" -|")
        words = _norm_music_text(seg).split()
        if seg and not all(w in _junk for w in words):
            kept_segments.append(seg)
    if kept_segments:
        query = " - ".join(kept_segments)
    for word in keep:
        if not re.search(rf"\b{word}\b", query, flags=re.I):
            # Version pehle segment ke sath lagao taake segment
            # match aur scoring dono ko pasand maloom ho.
            parts = re.split(r"(\s+[-\u2013\u2014|]\s+)", query, maxsplit=1)
            parts[0] = f"{parts[0]} {word}".strip()
            query = "".join(parts)
    return re.sub(r"\s+", " ", query).strip(" -|")


def _fetch_fallback_for_youtube_url(url: str) -> dict:
    """YouTube link ka song title se JioSaavn, na mile to SoundCloud.

    Link par pehle sirf JioSaavn try hota tha: wahan match na mile
    to "Song Not Found" aa jata tha halanke wahi exact version
    SoundCloud par hota tha (2026-12-19, Umair ka link test).
    Ab JioSaavn ke baad SoundCloud bhi title se try hoga.
    """
    video_id = _youtube_video_id(url)
    if not video_id:
        raise RuntimeError("no video id in YouTube link")
    title = _youtube_oembed_title(video_id)
    query = _jiosaavn_query_from_youtube_title(title)
    if not query:
        raise RuntimeError("empty song title from YouTube link")
    print(f"YouTube link title {title!r}; fallback search {query!r}",
          flush=True)
    try:
        return _fetch_jiosaavn(query)
    except Exception as js_err:  # noqa: BLE001
        print(f"JioSaavn link search failed ({js_err}); "
              f"trying SoundCloud", flush=True)
    # SoundCloud par poora cleaned title pehle (exact version wahi
    # milta hai), na mile to pehla segment.
    try:
        return _fetch_soundcloud(query)
    except Exception as sc_err:  # noqa: BLE001
        first = re.split(r"\s+[-\u2013\u2014|]\s+", query)[0].strip()
        if first and first.lower() != query.lower():
            print(f"SoundCloud full title failed ({sc_err}); "
                  f"trying {first!r}", flush=True)
            return _fetch_soundcloud(first)
        raise


# Purana naam compatibility ke liye (tests/callers).
_fetch_jiosaavn_for_youtube_url = _fetch_fallback_for_youtube_url


async def _fetch_track_uncached(query: str) -> dict:
    loop = asyncio.get_running_loop()
    if query.startswith(("http://", "https://")):
        # Explicit link user ne khud diya hai: ek hi try, retry nahi.
        # Verification/429 aaye to cooldown note hoga, aur link ka song
        # title se JioSaavn par dhoondha jayega (playlist/radio link
        # mein bhi video ID hota hai, wahan se title mil jata hai).
        # Cooldown chal raha ho to YouTube try hi nahi hoga, seedha
        # title -> JioSaavn. Sirf YouTube link par: kisi aur site ka
        # 429 YouTube cooldown nahi lagaye ga.
        is_youtube_link = "youtube." in query or "youtu.be" in query
        video_id = _youtube_video_id(query) if is_youtube_link else None
        if video_id and _youtube_cooldown_remaining() > 0:
            # YouTube first (Umair, 2026-12-19): link seedha YouTube
            # se chalega. Sirf cooldown ke dauran title se JioSaavn,
            # warna neeche YouTube audio pehle try hoga.
            print("YouTube link title se direct JioSaavn for "
                  f"{query!r}", flush=True)
            try:
                return await loop.run_in_executor(
                    _music_io_executor, _fetch_fallback_for_youtube_url, query)
            except Exception as js_err:  # noqa: BLE001
                print(f"Link title fast path failed ({js_err}); "
                      f"trying YouTube audio", flush=True)
                if _youtube_cooldown_remaining() > 0:
                    raise
        # Playlist/radio link ko usi ek video par rakho jis se wo
        # shuru hota hai; poori playlist queue nahi hogi.
        target = (f"https://www.youtube.com/watch?v={video_id}"
                  if video_id else query)
        try:
            info = await loop.run_in_executor(
                _music_io_executor, _run_limited_extraction,
                _fetch_with_ytdlp, target)
        except Exception as e:  # noqa: BLE001
            if is_youtube_link and _is_youtube_block_error(e):
                _record_youtube_verification_failure(
                    immediate=_is_youtube_rate_limit_error(e))
            if video_id:
                # Block ho ya koi aur YouTube error: link ka song
                # title se JioSaavn/SoundCloud par dhoondho, seedha
                # "Song Not Found" mat do.
                print(f"YouTube link failed ({e}); title se "
                      "JioSaavn/SoundCloud fallback", flush=True)
                try:
                    return await loop.run_in_executor(
                        _music_io_executor,
                        _fetch_fallback_for_youtube_url, query)
                except Exception as fb_err:  # noqa: BLE001
                    print(f"Link title fallback failed "
                          f"({fb_err})", flush=True)
            if is_youtube_link and _is_youtube_block_error(e):
                raise _youtube_block_error(e) from e
            raise
        if is_youtube_link:
            _record_youtube_success()
    else:
        jiosaavn_query = query
        cooldown = _youtube_cooldown_remaining()
        if cooldown > 0:
            print(f"YouTube cooldown active ({cooldown:.0f}s left); "
                  f"direct JioSaavn for {query!r}", flush=True)
        else:
            try:  # YouTube exact search first: exact title/artist ranking
                track = await loop.run_in_executor(
                    _music_io_executor, _run_limited_extraction,
                    _fetch_youtube_exact, query)
                _record_youtube_success()
                return track
            except YouTubeVerificationError as yt_err:
                # Retries yahin band: seedha JioSaavn. Repeated
                # verification par cooldown, 429 par foran cooldown.
                # Search se exact title mila ho to JioSaavn usi se.
                jiosaavn_query = (getattr(yt_err, "fallback_query", None)
                                  or query)
                rate_limited = isinstance(yt_err, YouTubeRateLimitError)
                remaining = _record_youtube_verification_failure(
                    immediate=rate_limited)
                print(f"YouTube {'rate limit 429' if rate_limited else 'bot verification'} "
                      f"({yt_err}); stopping YouTube retries, "
                      f"trying JioSaavn"
                      + (f"; YouTube cooldown {remaining:.0f}s"
                         if remaining > 0 else ""), flush=True)
            except Exception as yt_err:  # noqa: BLE001
                jiosaavn_query = (getattr(yt_err, "fallback_query", None)
                                  or query)
                print(f"YouTube exact fetch failed ({yt_err}); "
                      f"trying JioSaavn", flush=True)
        try:
            return await loop.run_in_executor(
                _music_io_executor, _fetch_jiosaavn, jiosaavn_query)
        except Exception as js_err:  # noqa: BLE001
            print(f"JioSaavn fetch failed ({js_err})", flush=True)
            if jiosaavn_query != query:
                # Exact title na mile to user ki asal query bhi try karo.
                try:
                    return await loop.run_in_executor(
                        _music_io_executor, _fetch_jiosaavn, query)
                except Exception as js_err2:  # noqa: BLE001
                    print(f"JioSaavn query fetch failed ({js_err2}); "
                          f"trying SoundCloud", flush=True)
            else:
                print("Trying SoundCloud", flush=True)
        return await loop.run_in_executor(
            _music_io_executor, _run_limited_extraction,
            _fetch_soundcloud, query)
    if not info:
        raise RuntimeError("no track info")
    if "entries" in info:
        entries = [e for e in info["entries"] if e and (e.get("url") or e.get("formats"))]
        if not entries:
            raise RuntimeError("no playable entry in search results")
        info = entries[0]
    return _track_from_info(info, query)


def _forget_inflight(key: str, task) -> None:
    if _music_inflight.get(key) is task:
        _music_inflight.pop(key, None)
    if not task.cancelled():
        task.exception()  # retrieve: "exception never retrieved" warning na aaye


async def fetch_track(query: str) -> dict:
    """Cached + deduped track fetch.

    Same song dobara manga jaye to cache se milega; ek hi waqt mein
    same song ki duplicate requests ek hi extraction share karengi.
    Har caller ko apni copy milti hai (queue/local_path alag rahe).
    """
    key = _music_cache_key(query)
    cached = _music_cache_get(key)
    if cached is not None:
        return cached
    # Na mila hua song bar bar manga jaye to 30s tak wahi jawab foran:
    # poori search chain dobara chal kar sab ko wait nahi karayegi.
    negative = _music_negative_cache.get(key)
    if negative and negative[0] > time.monotonic():
        raise RuntimeError(negative[1])
    task = _music_inflight.get(key)
    if task is None:
        async def _fetch_and_cache() -> dict:
            try:
                track = await _fetch_track_uncached(query)
            except Exception as e:  # noqa: BLE001
                _music_negative_cache[key] = (
                    time.monotonic() + 30, str(e) or "song not found")
                if len(_music_negative_cache) > 200:
                    _music_negative_cache.clear()
                raise
            _music_negative_cache.pop(key, None)
            _music_cache_put(key, track)
            return track
        task = asyncio.ensure_future(_fetch_and_cache())
        _music_inflight[key] = task
        task.add_done_callback(lambda t, k=key: _forget_inflight(k, t))
    return copy.deepcopy(await asyncio.shield(task))


def _delete_track_file(track) -> None:
    path = track.get("local_path") if isinstance(track, dict) else None
    if path:
        track.pop("local_path", None)
        try:
            os.remove(path)
        except OSError:
            pass


def _clear_queue_files(guild_id: int) -> None:
    while queues[guild_id]:
        _delete_track_file(queues[guild_id].popleft())


def _download_track_file(track) -> str:
    """Song ko local file mein download + validate karo. 1 MB ke tukron
    (Range) mein: har tukra tootay to sirf wahi dobara (3 baar tak), poora
    download dobara shuru nahi hota. YouTube bhi bari single request ko
    slow karta hai, chhote tukron par nahi."""
    fd, path = tempfile.mkstemp(prefix="enigma-music-", suffix=".audio")
    os.close(fd)
    CH = 1024 * 1024
    try:
        headers = {"User-Agent": "Mozilla/5.0"}
        extra = track.get("http_headers")
        if isinstance(extra, dict):
            headers.update({str(k): str(v) for k, v in extra.items()
                            if str(k).lower() != "range"})
        url = track["url"]
        total = 0
        size = None
        checked_type = False
        deadline = time.monotonic() + MUSIC_DOWNLOAD_TIMEOUT
        with open(path, "wb") as f:
            while size is None or total < size:
                last_err = None
                for _attempt in range(4):
                    if time.monotonic() > deadline:
                        raise RuntimeError("download timed out")
                    try:
                        h = dict(headers)
                        h["Range"] = f"bytes={total}-{total + CH - 1}"
                        req = urllib.request.Request(url, headers=h)
                        with urllib.request.urlopen(req, timeout=10) as resp:
                            if not checked_type:
                                ctype = (resp.headers.get_content_type() or "").lower()
                                if "mpegurl" in ctype or "text/html" in ctype:
                                    raise RuntimeError(f"not audio content-type: {ctype}")
                                checked_type = True
                            status = getattr(resp, "status", 200)
                            if status == 206:
                                cr = resp.headers.get("Content-Range", "")
                                tail = cr.rsplit("/", 1)[-1] if "/" in cr else ""
                                if tail.isdigit():
                                    size = int(tail)
                                    if size > MAX_DOWNLOAD_BYTES:
                                        raise RuntimeError("download too large")
                                data = resp.read()
                                if not data:
                                    raise OSError("empty chunk")
                                f.write(data)
                                total += len(data)
                                if size is None and len(data) < CH:
                                    size = total  # akhri tukra
                            else:
                                # Server Range nahi mantta: poori body ek baar.
                                if total != 0:
                                    raise RuntimeError("range unsupported mid-download")
                                while True:
                                    if time.monotonic() > deadline:
                                        raise RuntimeError("download timed out")
                                    chunk = resp.read(131072)
                                    if not chunk:
                                        break
                                    total += len(chunk)
                                    if total > MAX_DOWNLOAD_BYTES:
                                        raise RuntimeError("download too large")
                                    f.write(chunk)
                                size = total
                        last_err = None
                        break
                    except urllib.error.HTTPError as e:
                        if e.code in (400, 401, 403, 404, 410):
                            raise  # URL expire/dead: retry bekar
                        last_err = e
                    except RuntimeError:
                        raise
                    except (OSError, urllib.error.URLError) as e:
                        last_err = e  # reset/timeout: wahi tukra dobara
                if last_err is not None:
                    raise last_err
                if total > MAX_DOWNLOAD_BYTES:
                    raise RuntimeError("download too large")
        probe = subprocess.run(
            [_ffmpeg_exe(), "-v", "error", "-i", path,
             "-t", "2", "-f", "null", "-"],
            capture_output=True, timeout=15)
        if probe.returncode != 0 or total == 0:
            raise RuntimeError("downloaded file is not valid audio")
        print(f"Downloaded {track.get('title')!r}: {total} bytes",
              flush=True)
        return path
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        raise


def _remember_music_channel(ctx) -> None:
    if getattr(ctx, "guild", None) and getattr(ctx, "channel", None):
        music_text_channels[ctx.guild.id] = ctx.channel.id
        author = getattr(ctx, "author", None)
        if author is not None and getattr(author, "id", None):
            music_last_users[ctx.guild.id] = author.id


def _humans_in_voice(vc) -> list:
    channel = getattr(vc, "channel", None)
    members = getattr(channel, "members", []) or []
    return [m for m in members if not getattr(m, "bot", False)]




def _send_voice_pause_warning(guild, text: str) -> None:
    """Auto pause/resume par warning message, 1 minute baad khud delete.

    Music wale text channel mein jayega; channel na mile ya send fail
    ho to khamoshi se guzar jao, music rukna nahi chahiye.
    """
    ch_id = music_text_channels.get(guild.id)
    ch = guild.get_channel(ch_id) if ch_id else None
    if ch is None:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    async def _send() -> None:
        try:
            await ch.send(
                text,
                delete_after=60,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except Exception:  # noqa: BLE001 - warning fail ho to bhi music chale
            pass

    loop.create_task(_send())


def _sync_voice_auto_pause(guild, humans_present: bool | None = None) -> bool:
    """Khali voice par playing song auto-pause, user wapas aaye to resume.

    Sirf wahi pause resume hoga jo bot ne khali channel ki wajah se kiya
    tha. User ne khud !pause kiya ho to join par song khud nahi chalega.
    Har guild alag hai, is liye har server/channel par same rule chalega.
    """
    vc = getattr(guild, "voice_client", None)
    if not vc or not vc.is_connected():
        _voice_auto_paused.discard(guild.id)
        return False
    if humans_present is None:
        humans_present = bool(_humans_in_voice(vc))
    if humans_present:
        _voice_alone_since.pop(guild.id, None)
        if guild.id in _voice_auto_paused:
            _voice_auto_paused.discard(guild.id)
            if vc.is_paused():
                vc.resume()
                print(f"Voice auto-resumed guild={guild.id}", flush=True)
                _send_voice_pause_warning(
                    guild,
                    "⚠️ Someone joined the voice channel. Music resumed.")
                return True
        return False
    # Koi human nahi: 5-minute alone timer bhi yahin se shuru rakho.
    _voice_alone_since.setdefault(guild.id, time.monotonic())
    if vc.is_playing():
        vc.pause()
        _voice_auto_paused.add(guild.id)
        print(f"Voice auto-paused guild={guild.id}", flush=True)
        _send_voice_pause_warning(
            guild,
            "⚠️ Everyone left the voice channel. Music paused.")
        return True
    return False


def _cleanup_guild_voice_state(guild_id: int) -> None:
    """Unexpected disconnect: queue + current temp files saaf karo."""
    _clear_queue_files(guild_id)
    _delete_track_file(now_playing.pop(guild_id, None))
    _voice_alone_since.pop(guild_id, None)
    _voice_auto_paused.discard(guild_id)


async def _leave_voice(guild, reason: str) -> None:
    """Warning message bhej kar voice channel leave karo (koi user nahi)."""
    vc = guild.voice_client
    if not vc or guild.id in _voice_leaving:
        return
    _voice_leaving.add(guild.id)
    try:
        warning = "⚠️ No one in voice for 5 minutes. Leaving."
        ch_id = music_text_channels.get(guild.id)
        ch = guild.get_channel(ch_id) if ch_id else None
        if ch is not None:
            try:
                await ch.send(
                    warning,
                    delete_after=5,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except Exception:  # noqa: BLE001 - warning fail ho to bhi leave karo
                pass
        _clear_queue_files(guild.id)
        current = now_playing.get(guild.id)
        if isinstance(current, dict):
            current["_intentional_stop"] = True
        if vc.is_playing() or vc.is_paused():
            vc.stop()  # _after temp file delete karega; play_next guard hai
        _delete_track_file(now_playing.pop(guild.id, None))
        try:
            await asyncio.wait_for(vc.disconnect(), timeout=10)
        except Exception:  # noqa: BLE001
            try:
                await vc.disconnect(force=True)
            except Exception:  # noqa: BLE001
                pass
    finally:
        _voice_leaving.discard(guild.id)
        _voice_alone_since.pop(guild.id, None)
        _voice_auto_paused.discard(guild.id)


async def _voice_watcher(guild_id: int) -> None:
    """Har 5 second verify: 5 minute koi user na ho to warning + leave.
    User voice mein ho to bot stay karega, music idle ho tab bhi."""
    try:
        while True:
            await asyncio.sleep(5)
            guild = bot.get_guild(guild_id)
            vc = guild.voice_client if guild else None
            if not guild or not vc or not vc.is_connected():
                if guild_id not in _voice_leaving:
                    _cleanup_guild_voice_state(guild_id)
                return
            now = time.monotonic()
            if _humans_in_voice(vc):
                # User voice mein hai: auto-pause resume, leave timer reset.
                _sync_voice_auto_pause(guild, humans_present=True)
                continue
            # Backup sync: koi voice event miss ho jaye to bhi pause ho.
            # Alone timer chalta rahega; 5 minute koi na aaye to leave.
            _sync_voice_auto_pause(guild, humans_present=False)
            since = _voice_alone_since.setdefault(guild_id, now)
            if now - since >= VOICE_ALONE_SECONDS:
                # Leave se pehle dobara verify: ab bhi koi user nahi?
                if not _humans_in_voice(vc):
                    await _leave_voice(guild, "alone")
                    return
                _voice_alone_since.pop(guild_id, None)
    except asyncio.CancelledError:
        raise
    finally:
        if _voice_watch_tasks.get(guild_id) is asyncio.current_task():
            _voice_watch_tasks.pop(guild_id, None)


def _ensure_voice_watcher(guild) -> None:
    task = _voice_watch_tasks.get(guild.id)
    if task is None or task.done():
        _voice_watch_tasks[guild.id] = asyncio.create_task(_voice_watcher(guild.id))


def _stop_voice_watcher(guild_id: int) -> None:
    task = _voice_watch_tasks.pop(guild_id, None)
    if task is not None and not task.done() and task is not asyncio.current_task():
        task.cancel()
    _voice_alone_since.pop(guild_id, None)
    _voice_auto_paused.discard(guild_id)


@bot.event
async def on_voice_state_update(member, before, after):
    guild = member.guild
    if bot.user is not None and member.id == bot.user.id:
        if after.channel is None:      # bot disconnect ho gaya: state saaf
            _stop_voice_watcher(guild.id)
            if guild.id not in _voice_leaving:
                _cleanup_guild_voice_state(guild.id)
            print(f"Voice disconnected guild={guild.id}", flush=True)
        else:                          # bot join/move hua: watcher chalao
            _ensure_voice_watcher(guild)
            # Bot khali channel mein move ho to pause, user walay mein resume.
            _sync_voice_auto_pause(guild)
            _vs = getattr(member, "voice", None)
            print(f"Voice state guild={guild.id} channel={after.channel.id} "
                  f"mute={getattr(_vs, 'mute', None)} "
                  f"suppress={getattr(_vs, 'suppress', None)} "
                  f"self_mute={getattr(_vs, 'self_mute', None)} "
                  f"self_deaf={getattr(_vs, 'self_deaf', None)}", flush=True)
        return
    vc = guild.voice_client
    if vc and vc.is_connected():
        _ensure_voice_watcher(guild)
        if getattr(member, "bot", False):
            return  # dusra bot aaye/jaye to human count nahi badalta
        bot_channel = getattr(vc, "channel", None)
        if after.channel is not None and after.channel == bot_channel:
            # User bot walay channel mein aaya: auto-pause resume foran.
            _sync_voice_auto_pause(guild, humans_present=True)
        elif before.channel is not None and before.channel == bot_channel:
            # User bot walay channel se gaya. Cache update ka wait kiye
            # baghair baqi humans gin lo; akhri user gaya to pause foran.
            remaining = [m for m in _humans_in_voice(vc)
                         if getattr(m, "id", None) != member.id]
            _sync_voice_auto_pause(guild, humans_present=bool(remaining))


def _ffmpeg_exe() -> str:
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # noqa: BLE001
        return "ffmpeg"


_FFMPEG_NET_FLAGS = None


def _ffmpeg_net_flags() -> str:
    """Stream tootne par ffmpeg khud dobara jude: connection reset /
    network error / 5xx par reconnect, aur atki hui (stall) connection
    15s baad tod kar reconnect. Flags sirf tab jab ffmpeg build support
    kare (probe ek baar chalta hai), warna purani settings hi rehti hain."""
    global _FFMPEG_NET_FLAGS
    if _FFMPEG_NET_FLAGS is not None:
        return _FFMPEG_NET_FLAGS
    flags = ""
    if os.environ.get("MUSIC_FFMPEG_NET_FLAGS", "1").strip().lower() in (
            "0", "off", "false", "no"):
        _FFMPEG_NET_FLAGS = ""
        print("ffmpeg reconnect flags: off (env), purani settings", flush=True)
        return ""
    try:
        out = subprocess.run(
            [_ffmpeg_exe(), "-hide_banner", "-h", "protocol=http"],
            capture_output=True, text=True, timeout=10)
        text = (out.stdout or "") + (out.stderr or "")
        if "reconnect_on_network_error" in text:
            flags += " -reconnect_on_network_error 1"
        if "reconnect_on_http_error" in text:
            flags += " -reconnect_on_http_error 5xx"
        if flags:
            flags += " -rw_timeout 15000000"
    except Exception:  # noqa: BLE001
        flags = ""
    _FFMPEG_NET_FLAGS = flags
    print(f"ffmpeg reconnect flags:{flags or ' (support nahi, default)'}",
          flush=True)
    return flags


def _stream_before_options(track) -> str:
    opts = FFMPEG_OPTS["before_options"] + _ffmpeg_net_flags()
    try:
        _resume_at = float(track.get("_resume_offset") or 0) if isinstance(track, dict) else 0
    except (TypeError, ValueError):
        _resume_at = 0
    if _resume_at > 0:
        # Stream beech mein toot gayi thi: wahin se dobara shuru.
        opts += f" -ss {_resume_at:.2f}"
    headers = track.get("http_headers") if isinstance(track, dict) else None
    if isinstance(headers, dict) and headers:
        lines = []
        for key, value in headers.items():
            key, value = str(key).strip(), str(value).strip()
            if key and value and "\n" not in key and "\r" not in value and "\n" not in value:
                lines.append(f"{key}: {value}")
        if lines:
            opts += " -headers " + shlex.quote("\r\n".join(lines) + "\r\n")
    return opts


def _start_background_download(loop, track, use_local) -> None:
    """Stream chal rahi hai: saath mein file download karo. Stream toote to
    resume local file se hota hai (_after + _resume_offset). Gaana khatam
    ya skip ho gaya to download poora hone par file foran delete."""
    track["_finished"] = False
    if (use_local or not MUSIC_BACKGROUND_DOWNLOAD or track.get("local_path")
            or track.get("_no_predownload") or track.get("_bg_started")):
        return
    try:
        dur = float(track.get("duration") or 0)
    except (TypeError, ValueError):
        dur = 0
    if not (0 < dur <= MUSIC_DOWNLOAD_MAX_SECONDS):
        return
    if ".m3u8" in str(track.get("url", "")).lower():
        return
    track["_bg_started"] = True
    fut = loop.run_in_executor(_music_io_executor, _download_track_file, track)

    def _done(f, _t=track):
        _t.pop("_bg_started", None)
        try:
            path = f.result()
        except Exception as e:  # noqa: BLE001 - backup hai, play na roko
            _t["_no_predownload"] = True
            print(f"Background download failed ({type(e).__name__}); "
                  f"sirf stream+reconnect", flush=True)
            return
        if _t.get("_finished") or _t.get("local_path"):
            try:
                os.remove(path)  # gaana khatam ya file pehle se hai
            except OSError:
                pass
            return
        _t["local_path"] = path

    fut.add_done_callback(_done)


def _schedule_play_next(guild) -> None:
    """_after audio thread se aata hai; play_next event loop par chalao."""
    global _music_loop
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None
    if running is not None:
        _music_loop = running
        play_next(guild)
    elif _music_loop is not None and _music_loop.is_running():
        _music_loop.call_soon_threadsafe(play_next, guild)
    else:
        play_next(guild)


class BufferedOpusSource(discord.AudioSource):
    """FFmpeg audio ke aage packet/frame buffer (default 6 seconds).

    Bina buffer ke discord.py ka player thread har 20ms ffmpeg pipe se
    packet parhta hai; ffmpeg/CPU ki zara si dair par packet late hota hai
    aur player catch-up burst bhejta hai, jis se awaz stuck/break hoti hai.
    Reader thread pehle se packets bhar kar rakhta hai, player ko packet
    hamesha foran milta hai. Prebuffer ke baad hi play shuru hota hai.
    """

    def __init__(self, source, max_packets: int = MUSIC_BUFFER_PACKETS,
                 prebuffer_packets: int = MUSIC_PREBUFFER_PACKETS,
                 is_opus: bool = True):
        self._source = source
        self._is_opus = is_opus
        self._prebuffer = max(0, min(prebuffer_packets, max_packets))
        self._queue: _queue.Queue = _queue.Queue(maxsize=max_packets)
        self._stopped = threading.Event()
        self._eof = threading.Event()
        self._ready = threading.Event()
        self._error = None
        self.underruns = 0
        self.packets_read = 0   # player ne kitne 20ms packets liye (resume position)
        self.max_read_wait_ms = 0.0
        if self._prebuffer == 0:
            self._ready.set()
        self._thread = threading.Thread(target=self._reader, daemon=True,
                                        name="music-buffer")
        self._thread.start()

    def _reader(self):
        try:
            while not self._stopped.is_set():
                data = self._source.read()
                if not data:
                    break
                while not self._stopped.is_set():
                    try:
                        self._queue.put(data, timeout=0.5)
                        break
                    except _queue.Full:
                        continue
                if self._queue.qsize() >= self._prebuffer:
                    self._ready.set()
        except BaseException as e:  # noqa: BLE001 - player thread ko batao
            self._error = e
        finally:
            self._eof.set()
            self._ready.set()

    def wait_ready(self, timeout: float = 8.0) -> int:
        """Prebuffer bharne ka wait (executor thread par chalao, loop par nahi)."""
        self._ready.wait(timeout)
        return self._queue.qsize()

    @property
    def buffered_packets(self) -> int:
        return self._queue.qsize()

    @property
    def error(self):
        return self._error

    @property
    def finished(self) -> bool:
        return self._eof.is_set()

    def read(self) -> bytes:
        started = time.monotonic()
        while True:
            try:
                data = self._queue.get(timeout=0.5)
                waited_ms = (time.monotonic() - started) * 1000
                if waited_ms > 40:  # 2 packet se zyada dair = underrun
                    self.underruns += 1
                    self.max_read_wait_ms = max(self.max_read_wait_ms, waited_ms)
                self.packets_read += 1
                return data
            except _queue.Empty:
                if self._stopped.is_set():
                    return b""
                if self._eof.is_set() and self._queue.empty():
                    if self._error is not None:
                        raise self._error
                    return b""

    def is_opus(self) -> bool:
        return self._is_opus

    def cleanup(self):
        self._stopped.set()
        try:
            self._source.cleanup()
        except Exception:  # noqa: BLE001
            pass
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=2)


def play_next(guild: discord.Guild):
    """Queue se agla song chalao. Prebuffer wait event loop par nahi hota,
    is liye asal kaam async task mein hai; ye sirf schedule karta hai."""
    global _music_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = _music_loop if _music_loop is not None and _music_loop.is_running() else None
        if loop is None:
            return
        loop.call_soon_threadsafe(play_next, guild)
        return
    _music_loop = loop
    if guild.id in _music_starting:
        return  # ek song pehle se prebuffer ho raha hai
    _music_starting.add(guild.id)
    task = loop.create_task(_play_next_async(guild))
    _music_start_tasks[guild.id] = task

    def _done(t, gid=guild.id):
        _music_starting.discard(gid)
        if _music_start_tasks.get(gid) is t:
            _music_start_tasks.pop(gid, None)
        if not t.cancelled() and t.exception() is not None:
            print(f"play_next failed: {type(t.exception()).__name__}: "
                  f"{t.exception()}", flush=True)

    task.add_done_callback(_done)


async def _prefetch_next_task(query: str):
    await asyncio.sleep(6)  # abhi chalne wale song / user ki search ko pehle jagah do
    try:
        await fetch_track(query)  # cache + dedupe: baad mein fetch_track foran cache se dega
    except Exception:  # noqa: BLE001
        pass


def _prefetch_next(guild_id: int):
    q = queues.get(guild_id)
    if q and q[0].get("_lazy") and q[0].get("webpage_url"):
        asyncio.ensure_future(_prefetch_next_task(q[0]["webpage_url"]))


async def _play_next_async(guild: discord.Guild):
    loop = asyncio.get_running_loop()
    while True:  # iterative: lambi failing queue recursion se crash nahi hogi
        vc = guild.voice_client
        if guild.id in _voice_leaving:
            _clear_queue_files(guild.id)
            _delete_track_file(now_playing.pop(guild.id, None))
            return
        if not vc or not vc.is_connected():
            _clear_queue_files(guild.id)
            _delete_track_file(now_playing.pop(guild.id, None))
            return
        if vc.is_playing() or vc.is_paused():
            return  # pehle se chal raha hai: queued track delete/pop mat karo
        if not queues[guild.id]:
            now_playing.pop(guild.id, None)
            return
        track = queues[guild.id].popleft()
        if track.get("_lazy"):
            try:
                _resolved = await fetch_track(track["webpage_url"])
                _resolved["title"] = track["title"]
                track = _resolved
            except Exception as _e:  # noqa: BLE001
                print(f"Playlist song failed {track.get('title')!r}: {_e}",
                      flush=True)
                continue
        now_playing[guild.id] = track
        _prefetch_next(guild.id)
        ffmpeg_exe = _ffmpeg_exe()
        # Channel bitrate se zyada opus bhejna Discord drop/clamp kar sakta
        # hai; 128k default 64k channel par match karo.
        try:
            _chan_kbps = int(getattr(vc.channel, "bitrate", 64000) or 64000) // 1000
        except (TypeError, ValueError):
            _chan_kbps = 64
        # Channel cap ke sath apna low cap bhi: default 48kbps.
        opus_kbps = max(32, min(_chan_kbps, MUSIC_OPUS_KBPS))
        _conn = getattr(vc, "_connection", None)
        _dave = getattr(_conn, "dave_session", None)
        _me_voice = getattr(getattr(guild, "me", None), "voice", None)
        _diag = (f"Playing {track['title']!r} ffmpeg={ffmpeg_exe} "
              f"opus_loaded={discord.opus.is_loaded()} opus_kbps={opus_kbps} "
              f"davey={_pkg_version('davey')} "
              f"dave_ready={getattr(_dave, 'ready', None)} "
              f"can_encrypt={getattr(_conn, 'can_encrypt', None)} "
              f"mode={getattr(vc, 'mode', None)} "
              f"endpoint={getattr(vc, 'endpoint', None)} "
              f"latency={getattr(vc, 'average_latency', None)} "
              f"channel={getattr(vc.channel, 'id', None)} "
              f"mute={getattr(_me_voice, 'mute', None)} "
              f"suppress={getattr(_me_voice, 'suppress', None)}")
        # Download the audio first, then play the local file. Streaming
        # straight from the CDN can stall silently on some hosting networks.
        local_path = track.get("local_path")
        use_local = bool(local_path and os.path.exists(local_path))
        _want_dl = bool(track.pop("_download_first", False))
        if (not _want_dl and MUSIC_DOWNLOAD_FIRST and not use_local
                and not track.get("_no_predownload")):
            try:
                _dur = float(track.get("duration") or 0)
            except (TypeError, ValueError):
                _dur = 0
            if 0 < _dur <= MUSIC_DOWNLOAD_MAX_SECONDS:
                _want_dl = True  # pehle download: bajte waqt stream tootay hi nahi
        if (_want_dl and not use_local
                and ".m3u8" not in str(track.get("url", "")).lower()):
            try:
                track["local_path"] = await loop.run_in_executor(
                    _music_io_executor, _download_track_file, track)
                local_path = track["local_path"]
                use_local = True
            except Exception as dl_err:  # noqa: BLE001
                track["_no_predownload"] = True
                print(f"Download failed ({type(dl_err).__name__}: {dl_err}); "
                      f"streaming instead (auto-reconnect backup)", flush=True)
        source = None
        buffered = None

        def _make_source(use_filter=True):
            _af = (f" -af {shlex.quote(MUSIC_AUDIO_FILTER)}"
                   if (use_filter and MUSIC_AUDIO_FILTER) else "")
            # PCM source: !vol live badalne ke liye PCMVolumeTransformer
            # chahiye, opus packets par volume nahi lagta. Buffer pehle
            # jaisa hai, opus encode discord.py player karega (bitrate
            # vc.play par diya hai).
            if use_local:
                try:
                    _lss = float(track.get("_resume_offset") or 0)
                except (TypeError, ValueError):
                    _lss = 0
                raw = discord.FFmpegPCMAudio(
                    local_path, executable=ffmpeg_exe,
                    before_options="-threads 1" + (f" -ss {_lss:.2f}" if _lss > 0 else ""),
                    options="-vn -sn -dn -threads 1" + _af)
            else:
                raw = discord.FFmpegPCMAudio(
                    track["url"], executable=ffmpeg_exe,
                    before_options=_stream_before_options(track),
                    options="-vn -sn -dn -threads 1" + _af)
            buf = BufferedOpusSource(raw, is_opus=False)
            # Prebuffer (1.5s frames) bhar kar hi play shuru karo taake
            # ffmpeg startup ki dair par player catch-up burst na bheje.
            buf.wait_ready(timeout=8)
            if buf.buffered_packets == 0 and _af:
                # Filter ffmpeg build par na chale to bina filter ke dobara.
                print("Audio filter ke sath packets nahi bane; "
                      "bina filter dobara", flush=True)
                try:
                    buf.cleanup()
                except Exception:  # noqa: BLE001
                    pass
                return _make_source(use_filter=False)
            transformer = discord.PCMVolumeTransformer(
                buf, volume=_volume_fraction(guild.id))
            return transformer, buf

        try:
            # Source banana + prebuffer wait executor par: loop free rehta hai.
            source, buffered = await loop.run_in_executor(
                _music_playback_executor, _make_source)
            if buffered.buffered_packets == 0:
                err = buffered.error
                source.cleanup()
                raise RuntimeError(
                    f"no audio packets buffered ({type(err).__name__}: {err})"
                    if err else "no audio packets buffered (ffmpeg/stream stall)")
        except Exception as e:  # noqa: BLE001
            print(f"Audio source failed for {track.get('title')!r}: "
                  f"{type(e).__name__}: {e}", flush=True)
            if use_local and not track.get("_retried_stream"):
                # Corrupt download: file hata kar stream se dobara try karo.
                track["_retried_stream"] = True
                _delete_track_file(track)
                queues[guild.id].appendleft(track)
                if now_playing.get(guild.id) is track:
                    now_playing.pop(guild.id, None)
                continue
            if (not use_local and not track.get("_retried_download")
                    and ".m3u8" not in str(track.get("url", "")).lower()):
                # Stream shuru hi nahi hua: download karke ek baar aur.
                track["_retried_download"] = True
                track["_download_first"] = True
                queues[guild.id].appendleft(track)
                if now_playing.get(guild.id) is track:
                    now_playing.pop(guild.id, None)
                continue
            _delete_track_file(track)
            if now_playing.get(guild.id) is track:
                now_playing.pop(guild.id, None)
            continue

        # Prebuffer ke dauran skip/stop/leave/disconnect ho sakta hai.
        vc = guild.voice_client
        if (track.get("_intentional_stop") or guild.id in _voice_leaving
                or now_playing.get(guild.id) is not track
                or not vc or not vc.is_connected()):
            source.cleanup()
            _delete_track_file(track)
            if now_playing.get(guild.id) is track:
                now_playing.pop(guild.id, None)
            if guild.id in _voice_leaving or not vc or not vc.is_connected():
                _clear_queue_files(guild.id)
                return
            continue  # skip hua tha: agla track
        if vc.is_playing() or vc.is_paused():
            source.cleanup()
            queues[guild.id].appendleft(track)
            if now_playing.get(guild.id) is track:
                now_playing.pop(guild.id, None)
            return

        started = time.monotonic()

        def _after(err, _track=track, _started=started, _local=use_local,
                   _source=buffered, _transformer=source):
            if _volume_sources.get(guild.id) is _transformer:
                _volume_sources.pop(guild.id, None)
            if err:
                print(f"Voice playback error: {err!r}", flush=True)
            elapsed = time.monotonic() - _started
            print(f"Voice finished {_track.get('title')!r} "
                  f"elapsed={elapsed:.1f}s err={err!r} "
                  f"underruns={getattr(_source, 'underruns', None)} "
                  f"max_read_wait_ms={getattr(_source, 'max_read_wait_ms', 0):.0f}",
                  flush=True)
            try:
                duration = float(_track.get("duration") or 0)
            except (TypeError, ValueError):
                duration = 0
            # Stream foran khatam/error ho aur song lamba tha: download retry.
            if (not _local and not _track.get("_retried_download")
                    and not _track.get("_intentional_stop")
                    and guild.id not in _voice_leaving
                    and ".m3u8" not in str(_track.get("url", "")).lower()
                    and elapsed < 3 and (duration > 10 or err)):
                _track["_retried_download"] = True
                _track["_download_first"] = True
                if now_playing.get(guild.id) is _track:
                    now_playing.pop(guild.id, None)
                queues[guild.id].appendleft(_track)
                _schedule_play_next(guild)
                return
            # Local file foran khatam/error ho aur song lamba tha: stream retry.
            if (_local and not _track.get("_retried_stream")
                    and not _track.get("_intentional_stop")
                    and guild.id not in _voice_leaving
                    and elapsed < 3 and (duration > 10 or err)):
                _track["_retried_stream"] = True
                _delete_track_file(_track)
                if now_playing.get(guild.id) is _track:
                    now_playing.pop(guild.id, None)
                queues[guild.id].appendleft(_track)
                _schedule_play_next(guild)
                return
            # Stream gaane ke BEECH mein toot gayi (ffmpeg reconnect ke baad
            # bhi): jahan tak baja wahin se dobara reconnect (max 3 baar).
            try:
                _played = float(getattr(_source, "packets_read", 0)) * 0.02
            except (TypeError, ValueError):
                _played = 0
            _pos = float(_track.get("_resume_offset") or 0) + _played
            if (not _local and duration > 0
                    and not _track.get("_intentional_stop")
                    and guild.id not in _voice_leaving
                    and ".m3u8" not in str(_track.get("url", "")).lower()
                    and elapsed >= 3 and _pos < duration - 8
                    and _track.get("_resume_tries", 0) < 3):
                _track["_resume_tries"] = _track.get("_resume_tries", 0) + 1
                _track["_resume_offset"] = _pos
                print(f"Stream toot gayi {_track.get('title')!r} at "
                      f"{_pos:.0f}s/{duration:.0f}s: reconnect "
                      f"{_track['_resume_tries']}/3", flush=True)
                if now_playing.get(guild.id) is _track:
                    now_playing.pop(guild.id, None)
                queues[guild.id].appendleft(_track)
                _schedule_play_next(guild)
                return
            _track.pop("_resume_offset", None)
            _track.pop("_resume_tries", None)
            _track["_finished"] = True
            _delete_track_file(_track)
            if now_playing.get(guild.id) is _track:
                now_playing.pop(guild.id, None)
            _schedule_play_next(guild)

        try:
            _volume_sources[guild.id] = source
            try:
                vc.play(source, after=_after, bitrate=opus_kbps,
                        bandwidth="full", signal_type="music",
                        expected_packet_loss=MUSIC_PACKET_LOSS)
            except TypeError:
                # Purane discord.py mein ye options nahi hote.
                vc.play(source, after=_after, bitrate=opus_kbps)
            # Track badalte waqt sab ja chuke hon to naya song bhi pause.
            _sync_voice_auto_pause(guild)
            print(_diag + f" buffered_packets={buffered.buffered_packets} "
                  f"buffer_max={MUSIC_BUFFER_PACKETS} "
                  f"volume={_guild_volume_level(guild.id)}/{VOLUME_MAX}",
                  flush=True)
            _start_background_download(loop, track, use_local)
            return
        except Exception as e:  # noqa: BLE001 - queue must not stall silently
            print(f"Voice play failed for {track.get('title')!r}: "
                  f"{type(e).__name__}: {e}", flush=True)
            if _volume_sources.get(guild.id) is source:
                _volume_sources.pop(guild.id, None)
            try:
                source.cleanup()
            except Exception:  # noqa: BLE001
                pass
            if vc.is_playing() or vc.is_paused():
                # Koi aur track chal pada: isay queue mein wapas rakho.
                queues[guild.id].appendleft(track)
                if now_playing.get(guild.id) is track:
                    now_playing.pop(guild.id, None)
                return
            if use_local and not track.get("_retried_stream"):
                track["_retried_stream"] = True
                _delete_track_file(track)
                queues[guild.id].appendleft(track)
                if now_playing.get(guild.id) is track:
                    now_playing.pop(guild.id, None)
                continue
            _delete_track_file(track)
            if now_playing.get(guild.id) is track:
                now_playing.pop(guild.id, None)
            continue

voice_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)



def _channel_mention(channel) -> str:
    mention = getattr(channel, "mention", None)
    if isinstance(mention, str) and mention:
        return mention
    return f"<#{channel.id}>"


def _suggested_voice_channel(ctx):
    """Bot voice mein na ho to user ko kis channel mein aana hai (mention ke liye).

    Music naam wala channel pehle, warna pehla non-AFK voice channel jahan
    user connect kar sakta hai."""
    guild = ctx.guild
    channels = list(getattr(guild, "voice_channels", None) or [])
    afk_id = getattr(getattr(guild, "afk_channel", None), "id", None)
    usable = []
    for ch in channels:
        if afk_id is not None and getattr(ch, "id", None) == afk_id:
            continue
        try:
            perms = ch.permissions_for(ctx.author)
            if perms is not None and not perms.connect:
                continue
        except Exception:  # noqa: BLE001 - permission check fail ho to channel rakho
            pass
        usable.append(ch)
    for ch in usable:
        if "music" in str(getattr(ch, "name", "")).lower():
            return ch
    return usable[0] if usable else None


def _music_embed(ctx, title: str, description: str, color=None) -> discord.Embed:
    """Musico-style music reply: command dene wale ka naam/avatar sath."""
    embed = discord.Embed(
        title=str(title)[:256],
        description=str(description)[:4096],
        color=color if color is not None else discord.Color.from_rgb(139, 92, 246),
    )
    author = getattr(ctx, "author", None)
    if author is not None:
        name = str(getattr(author, "display_name", None)
                   or getattr(author, "name", None) or author)[:256]
        avatar = getattr(author, "display_avatar", None) or getattr(author, "avatar", None)
        icon_url = str(getattr(avatar, "url", "") or "")
        if icon_url:
            embed.set_author(name=name, icon_url=icon_url)
        else:
            embed.set_author(name=name)
    return embed


_CARD_METADATA_TIMEOUT = 4.0  # card ki tasveer/link ke liye zyada wait nahi


def _voice_mention_for_ctx(ctx) -> str:
    """Bot jis voice channel mein hai us ka mention (green Join Voice
    wala channel), warna command dene wale ka voice channel."""
    vc = getattr(ctx, "voice_client", None)
    channel = getattr(vc, "channel", None) if vc is not None else None
    if channel is None:
        voice = getattr(getattr(ctx, "author", None), "voice", None)
        channel = getattr(voice, "channel", None)
    return _channel_mention(channel) if channel is not None else ""


async def _send_music_text_fallback(ctx, title: str, description: str, exc):
    """Embed/card fail ho (Embed Links permission na ho, 429, waghera)
    to plain-text message bhej do — song baj raha ho aur card bilkul
    na aaye, ye nahi hona chahiye (Umair, 2026-12-24). Plain bhi fail
    ho to console + Recent Errors mein wajah record karo, raise nahi
    karo taake play command error mein na jaye."""
    guild = getattr(ctx, "guild", None)
    channel = getattr(ctx, "channel", None)
    print(f"Music card/embed failed guild={getattr(guild, 'id', 0)} "
          f"channel={getattr(channel, 'id', 0)} "
          f"({getattr(channel, 'name', '')}) "
          f"user={getattr(getattr(ctx, 'author', None), 'id', 0)}: "
          f"{type(exc).__name__}: {exc}", flush=True)
    _record_recent_error(
        f"Music card failed: {type(exc).__name__}: {exc}",
        getattr(guild, "name", ""), getattr(channel, "name", ""),
        str(getattr(ctx, "author", "") or ""), "play")
    try:
        return await ctx.send(
            f"\U0001f3b5 **{title}**\n{description}"[:1900],
            allowed_mentions=discord.AllowedMentions.none())
    except Exception as exc2:  # noqa: BLE001
        print(f"Music plain-text fallback also failed "
              f"guild={getattr(guild, 'id', 0)} "
              f"channel={getattr(channel, 'id', 0)}: "
              f"{type(exc2).__name__}: {exc2}", flush=True)
        _record_recent_error(
            f"Music message failed: {type(exc2).__name__}: {exc2}",
            getattr(guild, "name", ""), getattr(channel, "name", ""),
            str(getattr(ctx, "author", "") or ""), "play")
        return None


async def _send_music_embed(ctx, title: str, description: str, color=None):
    try:
        return await ctx.send(
            embed=_music_embed(ctx, title, description, color=color),
            allowed_mentions=discord.AllowedMentions.none(),
        )
    except Exception as exc:  # noqa: BLE001
        return await _send_music_text_fallback(ctx, title, description, exc)

async def _send_now_playing_card(ctx, track):
    """YouTube-style Now Playing card: blue clickable title + thumbnail.

    Sirf message ki shakal hai, song play flow ko haath nahi lagta.
    Thumbnail/link na mile ya embed fail ho to purana embed bhej do.
    """
    title = str(track.get("title") or "Unknown song")[:200]
    webpage = str(track.get("webpage") or "")
    video_id = _youtube_video_id(webpage) if webpage else None
    if not video_id:
        # Name search / fallback source par webpage YouTube ka nahi hota;
        # card ke liye title se YouTube video dhoondo (sirf tasveer/link).
        video_id = track.get("_card_video_id")
        if not video_id:
            try:
                meta = await asyncio.wait_for(
                    asyncio.to_thread(_youtube_api_metadata, title),
                    timeout=_CARD_METADATA_TIMEOUT)
                if meta and meta.get("target"):
                    video_id = _youtube_video_id(meta["target"])
                    if video_id:
                        track["_card_video_id"] = video_id
            except Exception:
                video_id = None
    _voice_mention = _voice_mention_for_ctx(ctx)
    _where = f" in {_voice_mention}" if _voice_mention else ""
    try:
        embed = discord.Embed(
            title=f"\U0001f3b5 {title}"[:256],
            description=(f"Now playing{_where}. Use `{PREFIX}pause` to pause "
                         f"or `{PREFIX}skip` to skip."),
            color=discord.Color.from_rgb(62, 166, 255),
            url=(f"https://www.youtube.com/watch?v={video_id}"
                 if video_id else None),
        )
        if video_id:
            embed.set_thumbnail(
                url=f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg")
        author = getattr(ctx, "author", None)
        if author is not None:
            name = str(getattr(author, "display_name", None)
                       or getattr(author, "name", None) or author)[:256]
            avatar = (getattr(author, "display_avatar", None)
                      or getattr(author, "avatar", None))
            icon_url = str(getattr(avatar, "url", "") or "")
            if icon_url:
                embed.set_author(name=name, icon_url=icon_url)
            else:
                embed.set_author(name=name)
        sent = await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none())
        print(f"Now Playing card sent guild="
              f"{getattr(getattr(ctx, 'guild', None), 'id', 0)} "
              f"channel={getattr(getattr(ctx, 'channel', None), 'id', 0)} "
              f"title={title!r}", flush=True)
        return sent
    except Exception as exc:  # noqa: BLE001
        return await _send_music_text_fallback(
            ctx, "Now Playing",
            f"Now playing **{discord.utils.escape_markdown(title)}**"
            f"{_where}. "
            f"Use `{PREFIX}pause` to pause or `{PREFIX}skip` to skip.",
            exc)




async def _send_queue_card(ctx, track, position):
    """Added to Queue bhi Now Playing jaisa YouTube card."""
    title = str(track.get("title") or "Unknown song")[:200]
    webpage = str(track.get("webpage") or "")
    video_id = _youtube_video_id(webpage) if webpage else track.get("_card_video_id")
    if not video_id:
        try:
            meta = await asyncio.wait_for(
                asyncio.to_thread(_youtube_api_metadata, title),
                timeout=_CARD_METADATA_TIMEOUT)
            if meta and meta.get("target"):
                video_id = _youtube_video_id(meta["target"])
                if video_id:
                    track["_card_video_id"] = video_id
        except Exception:
            video_id = None
    try:
        embed = discord.Embed(
            title=f"\U0001f3b5 {title}"[:256],
            description=(f"Added to Queue at position {position}. "
                         f"Use `{PREFIX}queue` to see the queue."),
            color=discord.Color.from_rgb(140, 90, 255),
            url=(f"https://www.youtube.com/watch?v={video_id}"
                 if video_id else None),
        )
        if video_id:
            embed.set_thumbnail(
                url=f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg")
        author = getattr(ctx, "author", None)
        if author is not None:
            name = str(getattr(author, "display_name", None)
                       or getattr(author, "name", None) or author)[:256]
            avatar = (getattr(author, "display_avatar", None)
                      or getattr(author, "avatar", None))
            icon_url = str(getattr(avatar, "url", "") or "")
            if icon_url:
                embed.set_author(name=name, icon_url=icon_url)
            else:
                embed.set_author(name=name)
        return await ctx.send(
            embed=embed,
            allowed_mentions=discord.AllowedMentions.none())
    except Exception as exc:  # noqa: BLE001
        return await _send_music_text_fallback(
            ctx, "Added to Queue",
            f"Added **{discord.utils.escape_markdown(title)}** to the queue "
            f"at position {position}. Use `{PREFIX}queue` to see the queue.",
            exc)


async def _music_voice_guard(ctx) -> bool:
    """Music command sirf usi voice channel se chalegi jahan bot hai.

    User voice mein na ho ya dusre channel mein ho to baqi music commands
    jaisi hi embed style mein mana karo, channel mention (blue) embed ke
    andar hoga:
    "⛔ You must be in <#channel> to use this command"
    Bot abhi voice mein na ho to music/pehla voice channel mention hoga."""
    if not ctx.guild:
        await _send_music_embed(
            ctx, "Music Commands",
            "Music commands work in a server voice channel, not in DM.")
        return False
    user_voice = getattr(ctx.author, "voice", None)
    user_channel = getattr(user_voice, "channel", None)
    vc = ctx.voice_client
    bot_channel = getattr(vc, "channel", None) if vc is not None else None
    if bot_channel is not None and vc.is_connected():
        if user_channel is not None and user_channel.id == bot_channel.id:
            return True
        await _send_music_embed(
            ctx, "Already Playing",
            f"⚠️ Bot is already playing in 🔊 {bot_channel.name}.",
            color=discord.Color.yellow())
        return False
    afk_id = getattr(getattr(ctx.guild, "afk_channel", None), "id", None)
    if user_channel is not None and user_channel.id != afk_id:
        return True
    suggested = _suggested_voice_channel(ctx)
    if suggested is not None:
        await _send_music_embed(
            ctx, "Voice Channel Required",
            f"⛔ You must be in {_channel_mention(suggested)} to use this command",
            color=discord.Color.yellow())
    else:
        await _send_music_embed(
            ctx, "Voice Channel Required",
            "⛔ You must be in a voice channel to use this command",
            color=discord.Color.yellow())
    return False


async def ensure_voice(ctx) -> bool:
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return False
    channel = ctx.author.voice.channel
    # AFK channel mein bot bol nahi sakta: green bhi nahi, awaz bhi nahi.
    if getattr(ctx.guild, "afk_channel", None) is not None \
            and channel.id == ctx.guild.afk_channel.id:
        await _send_music_embed(
            ctx, "AFK Channel",
            f"This is the AFK channel. Join a normal voice channel, then use "
            f"`{PREFIX}play <song>`.")
        return False
    me = getattr(ctx.guild, "me", None)
    if me is not None:
        try:
            perms = channel.permissions_for(me)
        except Exception:  # noqa: BLE001
            perms = None
        if perms is not None and not (perms.connect and perms.speak):
            print(f"Voice permission missing guild={ctx.guild.id} "
                  f"channel={channel.id} connect={perms.connect} "
                  f"speak={perms.speak}", flush=True)
            _record_recent_error("Permission missing: Connect/Speak in voice channel", ctx.guild.name, getattr(channel, "name", ""), str(ctx.author), "play")
            await _send_music_embed(
                ctx, "Permission Needed",
                "I need Connect and Speak permission in this voice channel.",
                color=discord.Color.red())
            return False
    async with voice_locks[ctx.guild.id]:  # one connect attempt at a time
        vc = ctx.voice_client
        try:
            if vc is not None and vc.is_connected():
                if vc.channel != channel:
                    await vc.move_to(channel)
            else:
                if vc is not None:  # stale/half-open connection: clear first
                    try:
                        await vc.disconnect(force=True)
                    except Exception:  # noqa: BLE001
                        pass
                # self_deaf: bot sunta nahi, sirf bajata hai (bandwidth kam).
                # reconnect=False: DAVE/permission error par loop nahi hoga;
                # drop ho to queue cleanup + user dobara !play karega.
                await channel.connect(timeout=20, reconnect=False, self_deaf=True)
        except Exception as e:  # noqa: BLE001
            print(f"Voice connect failed: {type(e).__name__}: {e}", flush=True)
            if ctx.voice_client is not None and ctx.voice_client.is_connected():
                _ensure_voice_watcher(ctx.guild)
                return True  # connected despite the stale attempt error
            await _send_music_embed(
                ctx, "Could Not Join",
                "Could not join the voice channel. "
                "Please try again in a few seconds.")
            return False
        vc = ctx.voice_client
        if vc is None or not vc.is_connected():
            await _send_music_embed(
                ctx, "Could Not Join",
                "Could not join the voice channel. "
                "Please try again in a few seconds.")
            return False
        # Stage channel: suppressed bot ki awaz nahi jati, unsuppress try karo.
        me_voice = getattr(me, "voice", None) if me is not None else None
        if getattr(me_voice, "suppress", False):
            try:
                await me.edit(suppress=False)
                me_voice = getattr(me, "voice", None)
            except Exception as e:  # noqa: BLE001
                print(f"Voice unsuppress failed: {type(e).__name__}: {e}", flush=True)
            if getattr(me_voice, "suppress", False):
                await _send_music_embed(
                    ctx, "Suppressed in Stage",
                    "I am suppressed in this stage channel. "
                    "Please invite me to speak, then try again.")
                return False
        if getattr(me_voice, "mute", False):
            await _send_music_embed(
                ctx, "Server Muted",
                "I am server-muted in this voice channel. "
                "Please unmute me, then try again.")
            return False
        _ensure_voice_watcher(ctx.guild)
        print(f"Voice ready guild={ctx.guild.id} channel={channel.id} "
              f"mode={getattr(vc, 'mode', None)} "
              f"endpoint={getattr(vc, 'endpoint', None)}", flush=True)
        return True


def _fetch_playlist(query: str):
    """Playlist link se saaray songs ki list (title + link) lao.
    Sirf naam/link ate hain, audio har song ke time par ayega,
    is liye load nahi parta."""
    opts = dict(YTDL_OPTS)
    opts.update({"noplaylist": False, "extract_flat": "in_playlist",
                 "playlistend": MAX_QUEUE})
    opts.pop("format", None)
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(query, download=False)
    tracks = []
    for e in (info or {}).get("entries") or []:
        if not e:
            continue
        vid = e.get("id")
        url = e.get("url") or (f"https://www.youtube.com/watch?v={vid}" if vid else "")
        if not url:
            continue
        tracks.append({"title": str(e.get("title") or "Unknown title")[:200],
                       "webpage_url": url, "url": url, "_lazy": True})
    return str((info or {}).get("title") or "Playlist"), tracks


@bot.command(help="Play a song by name or YouTube link")
@commands.guild_only()
async def play(ctx, *, query: str):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    if len(queues[ctx.guild.id]) >= MAX_QUEUE:
        await _send_music_embed(
            ctx, "Queue Full",
            f"The queue is full ({MAX_QUEUE} songs). Please wait for a song "
            f"to finish, then use `{PREFIX}play <song>` again.")
        return
    # SPEED: voice join aur song search ek sath parallel. Pehle dono
    # ek ke baad ek hote thay, phir poora song download hota tha,
    # tab ja kar awaz aati thi. Ab search ke sath hi bot voice mein
    # aata hai aur song stream se foran bajta hai (buffer sath hai;
    # stream fail ho to download fallback khud chalega).
    if "list=" in query or "/playlist" in query:
        voice_task = asyncio.ensure_future(ensure_voice(ctx))
        try:
            _pl_title, _pl_tracks = await asyncio.get_running_loop().run_in_executor(
                _music_io_executor, _fetch_playlist, query)
        except Exception as _e:  # noqa: BLE001
            print(f"Playlist fetch failed: {_e}", flush=True)
            _pl_title, _pl_tracks = "Playlist", []
        if not await voice_task:
            return
        if not _pl_tracks:
            await _send_music_embed(ctx, "Playlist Not Found",
                "Playlist could not be loaded. Please check the link.")
            return
        _room = MAX_QUEUE - len(queues[ctx.guild.id])
        _added = _pl_tracks[:max(0, _room)]
        queues[ctx.guild.id].extend(_added)
        _lines = [f"**{discord.utils.escape_markdown(_pl_title)[:120]}** — "
                  f"{len(_added)} song(s) added to the queue."]
        _lines += [f"{i}. {discord.utils.escape_markdown(t['title'])[:120]}"
                   for i, t in enumerate(_added[:20], 1)]
        if len(_added) > 20:
            _lines.append(f"…and {len(_added) - 20} more. Use `{PREFIX}queue` to see all.")
        await _send_music_embed(ctx, "🎵 Playlist Added", "\n".join(_lines))
        if not (ctx.voice_client.is_playing() or ctx.voice_client.is_paused()):
            play_next(ctx.guild)
        return
    voice_task = asyncio.ensure_future(ensure_voice(ctx))
    fetch_task = asyncio.ensure_future(fetch_track(query))
    voice_ok, track = await asyncio.gather(
        voice_task, fetch_task, return_exceptions=True)
    if isinstance(track, Exception):
        print(f"fetch_track failed for {query!r}: "
              f"{type(track).__name__}: {track}", flush=True)
        await _send_music_embed(
            ctx, "Song Not Found",
            f"Song not found. Try another name with `{PREFIX}play <song>`.")
        return
    if voice_ok is not True:
        # ensure_voice apna warning bhej chuka hai.
        return
    if not ctx.guild or not ctx.voice_client or not ctx.voice_client.is_connected():
        await _send_music_embed(
            ctx, "Voice Disconnected",
            f"The voice channel disconnected. Join a voice channel and use "
            f"`{PREFIX}play <song>` again.")
        return
    if len(queues[ctx.guild.id]) >= MAX_QUEUE:  # fetch ke dauran race
        await _send_music_embed(
            ctx, "Queue Full",
            f"The queue is full ({MAX_QUEUE} songs). Please wait for a song "
            f"to finish, then use `{PREFIX}play <song>` again.")
        return
    queues[ctx.guild.id].append(track)
    _safe_title = discord.utils.escape_markdown(str(track["title"]))[:200]
    if (ctx.guild.id in _music_starting or ctx.voice_client.is_playing()
            or ctx.voice_client.is_paused()):
        await _send_queue_card(ctx, track, len(queues[ctx.guild.id]))
    else:
        play_next(ctx.guild)
        await _send_now_playing_card(ctx, track)


@bot.command(help="Skip current song")
async def skip(ctx):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    if ctx.voice_client and (ctx.voice_client.is_playing() or ctx.voice_client.is_paused()):
        current = now_playing.get(ctx.guild.id)
        if isinstance(current, dict):
            current["_intentional_stop"] = True
        ctx.voice_client.stop()
        await _send_music_embed(
            ctx, "Playback Skipped",
            f"Skipped the current song. Use `{PREFIX}stop` to stop playback.")
    elif ctx.guild.id in _music_starting and now_playing.get(ctx.guild.id):
        # Song abhi prebuffer ho raha hai: flag lagao, start task agla chalaye ga.
        now_playing[ctx.guild.id]["_intentional_stop"] = True
        await _send_music_embed(
            ctx, "Playback Skipped",
            f"Skipped the current song. Use `{PREFIX}stop` to stop playback.")
    else:
        await _send_music_embed(
            ctx, "Nothing Playing",
            f"Nothing is playing right now. Use `{PREFIX}play <song>` "
            f"to start music.")


@bot.command(help="Pause music")
async def pause(ctx):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    if ctx.voice_client and ctx.voice_client.is_playing():
        _voice_auto_paused.discard(ctx.guild.id)  # manual pause
        ctx.voice_client.pause()
        await _send_music_embed(
            ctx, "Playback Paused",
            f"Music has been paused. Use `{PREFIX}resume` to continue.")
    elif ctx.voice_client and ctx.voice_client.is_paused():
        _voice_auto_paused.discard(ctx.guild.id)  # manual pause confirm
        await _send_music_embed(
            ctx, "Playback Paused",
            f"Music is already paused. Use `{PREFIX}resume` to continue.")
    else:
        await _send_music_embed(
            ctx, "Nothing Playing",
            f"Nothing is playing right now. Use `{PREFIX}play <song>` "
            f"to start music.")


@bot.command(help="Resume music")
async def resume(ctx):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    if ctx.voice_client and ctx.voice_client.is_paused():
        _voice_auto_paused.discard(ctx.guild.id)
        ctx.voice_client.resume()
        await _send_music_embed(
            ctx, "Playback Resumed",
            f"Music has resumed. Use `{PREFIX}pause` to pause.")
    elif ctx.voice_client and ctx.voice_client.is_playing():
        await _send_music_embed(
            ctx, "Already Playing",
            f"Music is already playing. Use `{PREFIX}pause` to pause.")
    else:
        await _send_music_embed(
            ctx, "Nothing Paused",
            f"Nothing is paused. Use `{PREFIX}play <song>` to start music.")


@bot.command(help="Stop music and clear queue")
async def stop(ctx):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    _voice_auto_paused.discard(ctx.guild.id)
    _clear_queue_files(ctx.guild.id)
    current = now_playing.get(ctx.guild.id)
    if isinstance(current, dict):
        current["_intentional_stop"] = True
    if ctx.voice_client and (ctx.voice_client.is_playing()
                             or ctx.voice_client.is_paused()):
        ctx.voice_client.stop()  # _after deletes the current temp file
    else:
        _delete_track_file(now_playing.pop(ctx.guild.id, None))
    await _send_music_embed(
        ctx, "Playback Stopped",
        f"Music has stopped and the queue has been cleared. "
        f"Use `{PREFIX}play <song>` to start again.")


@bot.command(help="Show music queue")
async def queue(ctx):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    q = queues[ctx.guild.id]
    current = now_playing.get(ctx.guild.id)
    lines = [f"Now playing: **{discord.utils.escape_markdown(str(current['title']))[:200]}**"] if current else ["Nothing is playing right now."]
    lines += [f"{i}. {discord.utils.escape_markdown(str(t['title']))[:200]}" for i, t in enumerate(q, 1)]
    if not q:
        lines.append(f"The queue is empty. Use `{PREFIX}play <song>` to add a song.")
    chunks, chunk = [], ""
    for line in lines:
        if len(chunk) + len(line) + 1 > 3800:
            chunks.append(chunk)
            chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        chunks.append(chunk)
    for i, chunk in enumerate(chunks):
        await _send_music_embed(
            ctx, "Music Queue" if i == 0 else "Music Queue (continued)",
            chunk.strip())


def _guild_volume_level(guild_id: int) -> int:
    """Guild ka volume level 0 (mute) .. 15 (full), default full."""
    try:
        level = int(music_volumes.get(guild_id, VOLUME_MAX))
    except (TypeError, ValueError):
        level = VOLUME_MAX
    return max(0, min(VOLUME_MAX, level))


def _volume_fraction(guild_id: int) -> float:
    return _guild_volume_level(guild_id) / VOLUME_MAX


@bot.command(help="Set music volume 1-15, mute or full")
async def vol(ctx, level: str = None):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    usage = (f"Use `{PREFIX}vol <1-15>`, `{PREFIX}vol mute` or "
             f"`{PREFIX}vol full`.")
    if level is None:
        current = _guild_volume_level(ctx.guild.id)
        label = "muted" if current == 0 else f"{current}/{VOLUME_MAX}"
        await _send_music_embed(
            ctx, "Volume", f"Current volume: **{label}**. {usage}")
        return
    text = str(level).strip().lower()
    if text == "mute":
        new_level = 0
    elif text == "full":
        new_level = VOLUME_MAX
    elif text.isdigit() and 1 <= int(text) <= VOLUME_MAX:
        new_level = int(text)
    else:
        await _send_music_embed(
            ctx, "Volume", f"Volume must be 1-{VOLUME_MAX}, mute or full. {usage}")
        return
    music_volumes[ctx.guild.id] = new_level
    live = _volume_sources.get(ctx.guild.id)
    if live is not None:
        try:
            live.volume = new_level / VOLUME_MAX
        except Exception:  # noqa: BLE001 - setting next song par lag jayegi
            pass
    playing = bool(ctx.voice_client and (ctx.voice_client.is_playing()
                                          or ctx.voice_client.is_paused()))
    suffix = "" if playing else " It will apply to the next song."
    if new_level == 0:
        await _send_music_embed(
            ctx, "Volume Muted",
            f"Music muted.{suffix} Use `{PREFIX}vol full` or "
            f"`{PREFIX}vol <1-15>` to unmute.")
    elif new_level == VOLUME_MAX:
        await _send_music_embed(
            ctx, "Volume Full",
            f"Volume set to full ({VOLUME_MAX}/{VOLUME_MAX}).{suffix} "
            f"Use `{PREFIX}vol mute` to mute.")
    else:
        await _send_music_embed(
            ctx, "Volume",
            f"Volume set to **{new_level}/{VOLUME_MAX}**.{suffix} {usage}")


@bot.command(help="Bot leaves voice channel")
async def leave(ctx):
    _remember_music_channel(ctx)
    if not await _music_voice_guard(ctx):
        return
    if ctx.voice_client:
        _voice_auto_paused.discard(ctx.guild.id)
        _voice_leaving.add(ctx.guild.id)
        try:
            _clear_queue_files(ctx.guild.id)
            current = now_playing.get(ctx.guild.id)
            if isinstance(current, dict):
                current["_intentional_stop"] = True
            if ctx.voice_client.is_playing() or ctx.voice_client.is_paused():
                ctx.voice_client.stop()
            try:
                await asyncio.wait_for(ctx.voice_client.disconnect(), timeout=10)
            except Exception:  # noqa: BLE001
                await ctx.voice_client.disconnect(force=True)
            _delete_track_file(now_playing.pop(ctx.guild.id, None))
        finally:
            _voice_leaving.discard(ctx.guild.id)
            _stop_voice_watcher(ctx.guild.id)
        await _send_music_embed(
            ctx, "Left Voice Channel",
            f"I have left the voice channel. Use `{PREFIX}play <song>` "
            f"to bring me back.")
    else:
        await _send_music_embed(
            ctx, "Not in Voice Channel",
            f"I am not in a voice channel. Join a voice channel and use "
            f"`{PREFIX}play <song>`.")


async def _send_long(ctx, text: str, allowed_mentions=None):
    """Send text in <=1900-char chunks; long single lines are split too."""
    chunks, chunk = [], ""
    for line in str(text).splitlines() or [""]:
        while len(line) > 1900:
            if chunk:
                chunks.append(chunk); chunk = ""
            chunks.append(line[:1900]); line = line[1900:]
        if len(chunk) + len(line) + 1 > 1900:
            chunks.append(chunk); chunk = ""
        chunk += line + "\n"
    if chunk.strip():
        chunks.append(chunk)
    for c in chunks:
        if c.strip():
            await ctx.send(c, allowed_mentions=allowed_mentions)


# ---------------- general ----------------
@bot.command(help="Ask the AI anything", aliases=["ai", "chat"])
async def ask(ctx, *, text: str = ""):
    if not OPENAI_API_KEY:
        await ctx.send("⚠️ AI chat is not set up yet. Please try again later.")
        return
    if not text.strip():
        await ctx.send(f"Ask me something 😄 `{PREFIX}ask <message>`")
        return
    await ai_reply(ctx.message, text)


@bot.command(help="Clear your AI chat history", aliases=["aiforget"])
async def forgetme(ctx):
    # Bot/local history clear hoti hai; remote archive clear NAHI hota.
    _ai_memory.pop(str(ctx.author.id), None)
    suffix = f":user:{ctx.author.id}"
    for scope in [k for k in _ai_server_memory if k.endswith(suffix)]:
        _ai_server_memory.pop(scope, None)
    _ai_save()
    await ctx.send("Done ✅ Your AI chat history has been cleared.")


@bot.command(help="AI tone: list / set / save new tone")
async def tone(ctx, *, text: str = ""):
    """!tone list | !tone <name> | !tone <name> <prompt> (nayi tone save).
    Tone har user ki apni hai aur har channel mein alag set hoti hai."""
    text = text.strip()
    _send = ctx.send
    async def send(*a, **kw):
        return await _send(*a, allowed_mentions=NO_PING, **kw)
    _gid = str(ctx.guild.id) if ctx.guild else ""
    tones = all_tones(_gid)
    if not text:
        cur = tones[current_tone_key(ctx.message)][0]
        await send(f"🎭 Your tone in this channel: **{cur}**\n"
                       f"`{PREFIX}tone list` — all tones • `{PREFIX}tone <name>` — change your tone")
        return
    if text.lower() == "list":
        cur = current_tone_key(ctx.message)
        lines = ["🎭 **AI Tones**"]
        lines += [f"{i}. **{name}**" + (" ✅" if key == cur else "")
                  for i, (key, (name, _prompt)) in enumerate(tones.items(), 1)]
        lines.append(f"`{PREFIX}tone <name>` — change • `{PREFIX}tone <name> <prompt>` — save new")
        for chunk in _chunks("\n".join(lines)):
            await send(chunk)
        return
    if text.lower() in ("delete", "remove"):
        await send(f"⚠️ Usage: `{PREFIX}tone delete <name>`")
        return
    delete_match = re.match(r"(?:delete|remove)\s+(.+)$", text, re.I)
    if delete_match:
        name = delete_match.group(1).strip()
        key = _tone_key(name)
        if key not in tones:
            key = next((k for k in tones
                        if k.replace("_", "") == key.replace("_", "")), key)
        if key in _server_tones.get(_gid, {}):
            await send(f"⚠️ **{_server_tones[_gid][key][0]}** is this server's tone. "
                       "The server owner can delete it from the server dashboard.")
            return
        if key in BUILTIN_TONES and key in tones:
            await send(f"⚠️ **{BUILTIN_TONES[key][0]}** is a built-in tone and cannot be deleted here.")
            return
        if key not in _custom_tones:
            await send(f"❌ Tone **{name}** not found. See `{PREFIX}tone list`.")
            return
        if _custom_tone_owners.get(key) != ctx.author.id:
            await send(f"⚠️ Tone **{_custom_tones[key][0]}** belongs to another user and cannot be deleted by you.")
            return
        if len(all_tones()) <= 1:
            await send("⚠️ At least one tone must remain.")
            return
        display = _custom_tones[key][0]
        del _custom_tones[key]
        _custom_tone_owners.pop(key, None)
        for slot, chosen in list(_tone_choice.items()):
            if chosen == key:
                _tone_choice[slot] = _fallback_tone_key(slot.split(":", 1)[0])
        for _g in list(_server_deleted_tones):
            _server_deleted_tones[_g].discard(key)
            if not _server_deleted_tones[_g]:
                _server_deleted_tones.pop(_g, None)
        _tones_save()
        await send(f"🗑️ Tone deleted: **{display}**")
        return
    # Spaced tone names bhi chalein: "!tone flirty female", "!tone boy friend".
    spaced = _tone_key(text)
    if spaced not in tones:  # "boy friend" -> boyfriend
        spaced = next((k for k in tones if k.replace("_", "") == spaced.replace("_", "")), spaced)
    if spaced in tones:
        _tone_choice[_tone_slot(ctx.message)] = spaced
        _tones_save()
        await send(f"🎭 Tone set: **{tones[spaced][0]}** (only yours, for this channel)")
        return
    parts = text.split(None, 1)
    key = _tone_key(parts[0])
    if len(parts) == 1:
        if key not in tones:
            await send(f"❌ Tone **{parts[0]}** not found. See `{PREFIX}tone list`.")
            return
        _tone_choice[_tone_slot(ctx.message)] = key
        _tones_save()
        await send(f"🎭 Tone set: **{tones[key][0]}** (only yours, for this channel)")
        return
    prompt = parts[1].strip()
    if len(parts[0]) > 32:
        await send("⚠️ Warning: Tone name is too long. Maximum 32 characters.")
        return
    if not re.fullmatch(r"[^\W_][\w-]{0,31}", parts[0]):
        await send("⚠️ Tone name: letters, numbers, `_` or `-` only (max 32).")
        return
    if key in ("list", "delete", "remove"):
        await send(f"⚠️ **{parts[0]}** is a reserved tone name. Use a new name.")
        return
    if key in BUILTIN_TONES:
        if key in _deleted_builtin_tones:
            await send(f"⚠️ **{BUILTIN_TONES[key][0]}** is deleted. The owner can restore it from the dashboard.")
        else:
            await send(f"⚠️ **{BUILTIN_TONES[key][0]}** is a built-in tone and cannot be overwritten. "
                           "Use a new name.")
        return
    if len(prompt) < 10:
        await send(f"⚠️ Prompt is too short. Usage: `{PREFIX}tone <name> <prompt>`")
        return
    if len(prompt) > MAX_TONE_PROMPT_CHARS:
        await send("⚠️ Warning: Tone prompt is too long. "
                       f"Maximum {MAX_TONE_PROMPT_CHARS} characters. "
                       "Please shorten it and save again.")
        return
    if key in _custom_tones and _custom_tone_owners.get(key) != ctx.author.id:
        await send(f"⚠️ Tone **{_custom_tones[key][0]}** already exists and "
                       "belongs to another user. Use a new name.")
        return
    if any(key in rows for rows in _server_tones.values()):
        await send(f"⚠️ Tone **{parts[0]}** already exists. Use a new name.")
        return
    if key not in _custom_tones:
        owned = sum(1 for owner in _custom_tone_owners.values()
                    if owner == ctx.author.id)
        if owned >= MAX_CUSTOM_TONES_PER_USER:
            await send("⚠️ Warning: Your tone limit is full "
                           f"({MAX_CUSTOM_TONES_PER_USER} personal tones). "
                           "Delete an old tone to save a new one.\n"
                           f"Use: `{PREFIX}tone delete <name>`",
                           delete_after=10)
            return
        if len(_custom_tones) >= MAX_CUSTOM_TONES:
            await send("⚠️ The custom tone limit has been reached. "
                           "Please use an existing tone.")
            return
    is_update = key in _custom_tones
    _custom_tones[key] = (parts[0], prompt)
    _custom_tone_owners[key] = ctx.author.id
    _tone_choice[_tone_slot(ctx.message)] = key
    _tones_save()
    await send(f"✅ Tone {'updated' if is_update else 'saved'}: **{parts[0]}** — set as your tone.")


@bot.command(help="Check bot speed")
async def ping(ctx):
    latency = bot.latency
    ms = round(latency * 1000) if latency == latency and latency != float("inf") else 0
    await ctx.send(f"🏓 Pong! {ms}ms")


_help_embed_cache: dict = {}


@bot.command(help="Show all commands")
async def help(ctx):
    _cache_key = ctx.guild is None
    if _cache_key in _help_embed_cache:
        await ctx.send(embed=copy.deepcopy(_help_embed_cache[_cache_key]))
        return
    if ctx.guild is None:
        embed = discord.Embed(title="🎭 Enigma Bot", description="Private AI Chat", color=discord.Color.green())
        embed.add_field(name="🤖 AI Chat", inline=False, value=(
            f"`{PREFIX}ask` `{PREFIX}ai` `{PREFIX}chat` • `{PREFIX}forgetme`\n"
            "Just type a message to chat"))
        embed.add_field(name="🎭 Tones", inline=False, value=(
            f"`{PREFIX}tone` `{PREFIX}tone list` `{PREFIX}tone <name>`\n"
            f"`{PREFIX}tone <name> <prompt>` `{PREFIX}tone delete <name>`"))
        embed.add_field(name="⚙️ General", inline=False, value=(
            f"`{PREFIX}help` `{PREFIX}ping`"))
        embed.set_footer(text="Developed by Gujjar")
        _help_embed_cache[_cache_key] = embed
        await ctx.send(embed=copy.deepcopy(embed))
        return
    embed = discord.Embed(title="🎭 Enigma Bot Commands", description="Music • AI Chat • Moderation", color=discord.Color.blurple())
    embed.add_field(name="🎵 Music", inline=False, value=(
        f"`{PREFIX}play <song/link>` Play • `@Bot play` Without !\n"
        f"`{PREFIX}skip` `{PREFIX}pause` `{PREFIX}resume` `{PREFIX}stop` `{PREFIX}queue` `{PREFIX}leave`\n"
        f"`{PREFIX}vol 1-15` `{PREFIX}vol mute` `{PREFIX}vol full`"))
    embed.add_field(name="🤖 AI Chat", inline=False, value=(
        f"`{PREFIX}ask` `{PREFIX}ai` `{PREFIX}chat` • `{PREFIX}forgetme`\n"
        "Mention bot / call by name / DM to chat"))
    embed.add_field(name="🎭 Tones", inline=False, value=(
        f"`{PREFIX}tone` `{PREFIX}tone list` `{PREFIX}tone <name>`\n"
        f"`{PREFIX}tone <name> <prompt>` `{PREFIX}tone delete <name>`"))
    embed.add_field(name="🛡️ Moderation (mods only)", inline=False, value=(
        f"👤 `{PREFIX}kick` `{PREFIX}ban` `{PREFIX}unban` `{PREFIX}mute` `{PREFIX}unmute`\n"
        f"💬 `{PREFIX}clear` `{PREFIX}slowmode` `{PREFIX}lock` `{PREFIX}unlock`\n"
        f"🚫 `{PREFIX}spamword add/remove/list`"))
    embed.add_field(name="⚙️ General", inline=False, value=(
        f"`{PREFIX}help` `{PREFIX}ping` • 👋 Welcome + anti-spam"))
    embed.set_footer(text="Developed by Gujjar")
    _help_embed_cache[_cache_key] = embed
    await ctx.send(embed=copy.deepcopy(embed))

@bot.event
async def on_command_error(ctx, error):
    _err = {
        "error": f"{type(error).__name__}: {error}"[:160],
        "guild": ctx.guild.name if ctx.guild else "DM",
        "channel": getattr(ctx.channel, "name", "DM"),
        "user": str(ctx.author),
        "command": str(getattr(ctx, "invoked_with", "") or ""),
        "ts": int(time.time()),
    }
    _RECENT_ERRORS.append(_err)
    print(f"Command error: {_err['error']} | server={_err['guild']} "
          f"channel=#{_err['channel']} user={_err['user']} "
          f"command={_err['command']}", flush=True)
    del _RECENT_ERRORS[:-20]
    # Wrong-use / permission / DM: har command par clear English warning,
    # bot chup nahi rahega. Unknown command sirf tab warn hoga jab wo
    # hamari command se milti-julti ho, taake dusre bots ki !commands
    # par hamara bot beech mein na bole.
    usage = {
        "kick": f"`{PREFIX}kick <user> [reason]`",
        "ban": f"`{PREFIX}ban <user> [reason]`",
        "unban": f"`{PREFIX}unban <user ID>`",
        "mute": f"`{PREFIX}mute <user> <minutes> [reason]`",
        "unmute": f"`{PREFIX}unmute <user>`",
        "clear": f"`{PREFIX}clear <number>`",
        "slowmode": f"`{PREFIX}slowmode <seconds>`",
        "lock": f"`{PREFIX}lock`", "unlock": f"`{PREFIX}unlock`",
        "spamword": f"`{PREFIX}spamword add/remove/list <word>`",
        "play": f"`{PREFIX}play <song or link>`",
        "skip": f"`{PREFIX}skip`", "pause": f"`{PREFIX}pause`",
        "resume": f"`{PREFIX}resume`", "stop": f"`{PREFIX}stop`",
        "queue": f"`{PREFIX}queue`", "leave": f"`{PREFIX}leave`",
        "vol": f"`{PREFIX}vol <1-15>` / `{PREFIX}vol mute` / `{PREFIX}vol full`",
        "ask": f"`{PREFIX}ask <message>`", "forgetme": f"`{PREFIX}forgetme`",
        "tone": f"`{PREFIX}tone list` / `{PREFIX}tone <name>` / `{PREFIX}tone delete <name>`",
        "ping": f"`{PREFIX}ping`", "help": f"`{PREFIX}help`",
        "block": f"`{PREFIX}block <user ID>`", "unblock": f"`{PREFIX}unblock <user ID>`",
        "approve": f"`{PREFIX}approve <server ID>`", "unapprove": f"`{PREFIX}unapprove <server ID>`",
    }
    cmd_name = getattr(getattr(ctx, "command", None), "name", None)
    if isinstance(error, commands.CommandNotFound):
        invoked = str(getattr(ctx, "invoked_with", "") or "").lower()
        known = {}
        for cmd in bot.commands:
            known[cmd.name.lower()] = cmd.name
            for alias in cmd.aliases:
                known[alias.lower()] = alias
        close = difflib.get_close_matches(invoked, known, n=1, cutoff=0.72)
        if not close:
            return  # dusre bot ki command ho sakti hai; chup raho
        text = (f"⚠️ Unknown command `{PREFIX}{invoked}`. "
                f"Did you mean `{PREFIX}{known[close[0]]}`? See `{PREFIX}help`.")
        cmd_name = known[close[0]]
    else:
        original = getattr(error, "original", None)
        if isinstance(original, discord.Forbidden):
            text = "🚫 I do not have permission to do that. Please check my role permissions."
        elif isinstance(original, discord.NotFound):
            text = "⚠️ That was not found."
        elif isinstance(error, commands.NoPrivateMessage):
            text = "🚫 This command works in a server, not in DM."
        elif isinstance(error, commands.MissingPermissions):
            missing = ", ".join(p.replace("_", " ").title()
                                for p in getattr(error, "missing_permissions", []))
            text = ("🚫 Only moderators can use this command."
                    + (f" Missing permission: {missing}." if missing else ""))
        elif isinstance(error, commands.BotMissingPermissions):
            missing = ", ".join(p.replace("_", " ").title()
                                for p in getattr(error, "missing_permissions", []))
            text = ("🚫 I do not have permission to do that. Please check my role permissions."
                    + (f" Missing permission: {missing}." if missing else ""))
        elif isinstance(error, commands.CheckFailure):
            text = "🚫 You do not have permission to use this command."
        elif isinstance(error, commands.DisabledCommand):
            text = "⚠️ This command is disabled right now."
        elif isinstance(error, (commands.MemberNotFound, commands.UserNotFound)):
            text = "⚠️ That user was not found. Please mention a valid member."
        elif isinstance(error, commands.ChannelNotFound):
            text = "⚠️ That channel was not found. Please mention a valid channel."
        elif isinstance(error, commands.CommandOnCooldown):
            text = f"⏳ Please wait {error.retry_after:.0f} seconds and try again."
        elif isinstance(error, (commands.MissingRequiredArgument,
                                commands.BadArgument,
                                commands.TooManyArguments,
                                commands.UserInputError)):
            text = f"⚠️ Wrong use. Usage: {usage.get(cmd_name, f'`{PREFIX}help`')}"
        else:
            text = f"⚠️ Command failed. Please check the command and try again. See `{PREFIX}help`."
    try:
        # Music commands ka har reply ek hi embed style mein hoga.
        if cmd_name in ("play", "skip", "pause", "resume", "stop", "queue", "leave", "vol"):
            await _send_music_embed(ctx, "Music Command", text)
        else:
            await ctx.send(text)
    except discord.HTTPException:
        pass

def _strip_to_music_only() -> None:
    """MUSIC_ONLY=1: music/help/ping aur owner ke hidden commands ke ilawa
    saari commands (AI, tone, moderation) hata do."""
    removed = []
    for cmd in list(bot.commands):
        if cmd.name in _MUSIC_ONLY_KEEP or getattr(cmd, "hidden", False):
            continue
        bot.remove_command(cmd.name)
        removed.append(cmd.name)
    print(f"MUSIC ONLY: removed commands: {', '.join(sorted(removed)) or '-'}",
          flush=True)


if __name__ == "__main__":
    if MUSIC_ONLY:
        _strip_to_music_only()
    if not TOKEN or TOKEN == "YOUR_TOKEN_HERE":
        raise SystemExit("Put your token in TOKEN above, or set the DISCORD_TOKEN environment variable first.")
    bot.run(TOKEN)
