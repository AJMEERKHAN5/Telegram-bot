
import os
import io
import re
import json
import time
import uuid
import base64
import zipfile
import logging
import asyncio
import datetime
import urllib.parse
import urllib.request
import urllib.error
from xml.sax.saxutils import escape as xml_escape

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    MessageHandler,
    ContextTypes,
    TypeHandler,
    filters,
)

# ==========================================
# AJMEER KHAN HACKER KING
# AUTOMATIC APK BUILDER
# ==========================================

BOT_TOKEN = os.environ.get('BOT_TOKEN')
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]

GITHUB_OWNER = os.environ["GITHUB_OWNER"]
GITHUB_REPO = os.environ["GITHUB_REPO"]
GITHUB_BRANCH = os.getenv("GITHUB_BRANCH", "main")

# Optional: comma-separated Telegram user IDs
ALLOWED_USERS = {
    int(x.strip())
    for x in os.getenv("ALLOWED_USERS", "").split(",")
    if x.strip()
}

MAX_FILE_SIZE = 20 * 1024 * 1024

API = "https://api.github.com"
WORKFLOW = "build-apk.yml"

# Artifact produced by the "Automatic APK Builder" workflow
# (see .github/workflows/build-apk.yml, step "Upload APK Artifact").
ARTIFACT_NAME = "Ajmeer-Website-APK"

# Telegram bots can upload documents up to 50 MB.
TELEGRAM_MAX_DOCUMENT = 50 * 1024 * 1024

# APK delivery: how long to wait for a build, and how often to check.
BUILD_TIMEOUT = 20 * 60
RUN_POLL_INTERVAL = 20
RUN_FIND_INTERVAL = 10

# Keeps references to background delivery tasks so they are not
# garbage-collected while running.
_BACKGROUND_TASKS = set()

# Pending APK deliveries are recorded as small JSON files in this
# directory of the repo itself. Railway restarts the bot on every
# push to the deployment branch — including the bot's own build
# input uploads — which used to kill the in-memory delivery task
# silently. With the record stored in the repo, a restarted bot
# finds the pending delivery on startup and finishes it.
PENDING_DIR = "pending-deliveries"

# Every project a user submits for a build is also archived into
# this folder of the repo, so the owner can download the projects
# back from GitHub and rebuild them whenever he wants. When the
# archived file count crosses a multiple of ARCHIVE_NOTIFY_EVERY,
# the bot notifies the owner once per threshold; the highest
# notified threshold is persisted in a small state file inside
# the folder so restarts/redeploys never re-notify.
ARCHIVE_DIR = "user-projects"
ARCHIVE_STATE_NAME = ".archive-state.json"
ARCHIVE_NOTIFY_EVERY = 100

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)


def authorized(user_id):
    return not ALLOWED_USERS or user_id in ALLOWED_USERS


# ==========================================
# FORCE-JOIN GATE (owner order 2026-12-15)
# Every new user must join ALL four channels before the bot
# activates. Until then nothing is processed (no APK builds).
# The bot must be an ADMIN in each channel, otherwise Telegram
# refuses getChatMember ("member list is inaccessible") and
# every non-owner user stays locked with a clear message.
# ==========================================

OWNER_USER_ID = 8294672994

FORCE_JOIN_CHANNELS = (
    (-1004302707726, "Free App Explorer", "https://t.me/Ajmeerkhan12"),
    (-1005924233086, "Article Hacking Course",
     "https://t.me/ModAPKUpdatesPK"),
    (-1006067300063, "Web Tool Hub", "https://t.me/WobToolHub"),
    (-1005893154710, "Cartoon Prompt Factory",
     "https://t.me/CartoonPromptFactory"),
)

JOINED_STATUSES = {"creator", "administrator", "member"}
MEMBERSHIP_CACHE_TTL = 60  # seconds
_membership_cache = {}


async def check_membership(bot, user_id, force=False):
    """Return (joined_all, missing_channels, had_error).

    missing_channels is a list of (chat_id, name, url) tuples the
    user has not joined. had_error is True when Telegram refused
    a check (usually: this bot is not an admin in that channel).
    """
    if user_id == OWNER_USER_ID:
        return True, [], False

    now = time.time()
    cached = _membership_cache.get(user_id)
    if not force and cached and now - cached[0] < MEMBERSHIP_CACHE_TTL:
        return cached[1]

    missing = []
    had_error = False
    for chat_id, name, url in FORCE_JOIN_CHANNELS:
        try:
            member = await bot.get_chat_member(chat_id, user_id)
        except Exception as error:
            had_error = True
            logger.warning(
                "Force-join check failed for channel %s user %s: %s",
                chat_id, user_id, error,
            )
            missing.append((chat_id, name, url))
            continue
        status = getattr(member, "status", "")
        joined = status in JOINED_STATUSES or (
            status == "restricted"
            and bool(getattr(member, "is_member", False))
        )
        if not joined:
            missing.append((chat_id, name, url))

    result = (not missing, missing, had_error)
    _membership_cache[user_id] = (now, result)
    return result


def force_join_keyboard(missing):
    rows = []
    for index, (_chat_id, name, url) in enumerate(
        FORCE_JOIN_CHANNELS, start=1
    ):
        rows.append([
            InlineKeyboardButton(
                f"📢 Join Channel {index} — {name}", url=url
            )
        ])
    rows.append([
        InlineKeyboardButton(
            "✅ I Joined — Check", callback_data="check_join"
        )
    ])
    return InlineKeyboardMarkup(rows)


def force_join_text(missing, had_error=False):
    lines = [
        "👑 AJMEER KHAN — THE DIGITAL MIND",
        "",
        "🔒 Bot Locked — Join Our Channels First!",
        "",
        "To activate this APK Builder bot, join ALL 4 official "
        "channels below, then tap ✅ I Joined — Check.",
        "",
    ]
    if missing:
        lines.append("Still to join:")
        for _chat_id, name, _url in missing:
            lines.append(f"• {name}")
        lines.append("")
    if had_error:
        lines.append(
            "⚠️ Membership could not be verified right now. "
            "Please join all channels and tap Check again in a "
            "moment."
        )
        lines.append("")
    lines.append("Without joining, the bot will not work.")
    return "\n".join(lines)


async def force_join_gate(update, context):
    """Runs before every other handler (group -1).

    Non-joined users get the join buttons and nothing else is
    processed. The owner always passes. Private chats only.
    """
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None or chat.type != "private":
        return
    if user.id == OWNER_USER_ID:
        return

    query = update.callback_query
    if query is not None and query.data == "check_join":
        joined, missing, had_error = await check_membership(
            context.bot, user.id, force=True
        )
        if joined:
            await query.answer("✅ Verified! Welcome!")
            await query.message.edit_text(
                "✅ All channels joined — bot activated!\n\n"
                "👑 AJMEER KHAN — THE DIGITAL MIND\n\n"
                "Send your HTML / PHP / ZIP project file, or a "
                "website link, and I will build your APK."
            )
        else:
            await query.answer(
                "❌ Not joined yet. Join all 4 channels first.",
                show_alert=True,
            )
            try:
                await query.message.edit_text(
                    force_join_text(missing, had_error),
                    reply_markup=force_join_keyboard(missing),
                )
            except Exception:
                pass
        raise ApplicationHandlerStop

    joined, missing, had_error = await check_membership(
        context.bot, user.id
    )
    if joined:
        return

    message = update.effective_message
    if message is not None:
        await message.reply_text(
            force_join_text(missing, had_error),
            reply_markup=force_join_keyboard(missing),
        )
    raise ApplicationHandlerStop



def github_request(method, endpoint, data=None):
    url = API + endpoint

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Ajmeer-Apk-Builder",
    }

    body = None

    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = "application/json"

    request = urllib.request.Request(
        url,
        data=body,
        headers=headers,
        method=method,
    )

    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            result = response.read()

            if result:
                return json.loads(result.decode("utf-8"))

            return {}

    except urllib.error.HTTPError as error:
        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"GitHub error {error.code}: {details[:1000]}"
        ) from error


def upload_to_github(path, content, message=None):
    encoded = base64.b64encode(content).decode("ascii")

    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{path}"
    )

    return github_request(
        "PUT",
        endpoint,
        {
            "message": message or f"Upload APK build input: {path}",
            "content": encoded,
            "branch": GITHUB_BRANCH,
        },
    )


def trigger_workflow(archive_path):
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/actions/workflows/{WORKFLOW}/dispatches"
    )

    github_request(
        "POST",
        endpoint,
        {
            "ref": GITHUB_BRANCH,
            "inputs": {
                "archive_path": archive_path,
            },
        },
    )


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Stops urllib from following redirects automatically.

    The GitHub artifact download endpoint answers with a redirect to a
    short-lived signed URL. The Authorization header must not be sent
    to that second host, so the redirect is handled manually in
    github_download().
    """

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def github_download(endpoint):
    """Download raw bytes from the GitHub API (used for artifacts)."""
    url = API + endpoint

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Ajmeer-Apk-Builder",
    }

    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(_NoRedirectHandler())

    try:
        with opener.open(request, timeout=60) as response:
            return response.read()

    except urllib.error.HTTPError as error:
        if error.code in (301, 302, 303, 307, 308):
            location = error.headers.get("Location")

            if location:
                plain = urllib.request.Request(
                    location,
                    headers={"User-Agent": "Ajmeer-Apk-Builder"},
                    method="GET",
                )

                with urllib.request.urlopen(plain, timeout=180) as response:
                    return response.read()

        details = error.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"GitHub error {error.code}: {details[:1000]}"
        ) from error


def _parse_github_time(value):
    try:
        parsed = datetime.datetime.fromisoformat(
            value.replace("Z", "+00:00")
        )
        return parsed.timestamp()
    except (ValueError, AttributeError):
        return None


def find_new_run(dispatch_epoch):
    """Find the workflow run created by our dispatch.

    Returns the earliest run of this workflow created at or just after
    the dispatch moment, or None if it has not appeared yet.
    """
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/actions/workflows/{WORKFLOW}/runs"
        f"?event=workflow_dispatch&branch={GITHUB_BRANCH}&per_page=10"
    )

    result = github_request("GET", endpoint)

    candidates = []

    for run in result.get("workflow_runs", []):
        created = _parse_github_time(run.get("created_at", ""))

        if created is not None and created >= dispatch_epoch - 5:
            candidates.append((created, run))

    if not candidates:
        return None

    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]


def get_run(run_id):
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/actions/runs/{run_id}"
    )

    return github_request("GET", endpoint)


def list_run_artifacts(run_id):
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/actions/runs/{run_id}/artifacts"
    )

    result = github_request("GET", endpoint)
    return result.get("artifacts", [])


def download_artifact(artifact_id):
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/actions/artifacts/{artifact_id}/zip"
    )

    return github_download(endpoint)


def _pending_path(job_id):
    return f"{PENDING_DIR}/{job_id}.json"


def save_pending_delivery(
    job_id, chat_id, filename, dispatch_epoch, app_name=None
):
    """Record a pending APK delivery in the repo so it survives a
    bot restart (see PENDING_DIR note above)."""
    payload = {
        "job_id": job_id,
        "chat_id": chat_id,
        "filename": filename,
        "dispatch_epoch": dispatch_epoch,
        "app_name": app_name,
    }

    encoded = base64.b64encode(
        json.dumps(payload).encode("utf-8")
    ).decode("ascii")

    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{_pending_path(job_id)}"
    )

    return github_request(
        "PUT",
        endpoint,
        {
            "message": f"Track APK delivery: {job_id}",
            "content": encoded,
            "branch": GITHUB_BRANCH,
        },
    )


def delete_pending_delivery(job_id):
    """Remove the pending-delivery record once delivery is over."""
    path = _pending_path(job_id)

    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{path}?ref={GITHUB_BRANCH}"
    )

    try:
        info = github_request("GET", endpoint)
    except RuntimeError:
        return  # Record already gone — nothing to clean up.

    sha = info.get("sha")

    if not sha:
        return

    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{path}"
    )

    github_request(
        "DELETE",
        endpoint,
        {
            "message": f"APK delivery finished: {job_id}",
            "sha": sha,
            "branch": GITHUB_BRANCH,
        },
    )


def list_pending_deliveries():
    """Return all recorded pending deliveries (empty list if the
    directory does not exist yet)."""
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{PENDING_DIR}?ref={GITHUB_BRANCH}"
    )

    try:
        items = github_request("GET", endpoint)
    except RuntimeError:
        return []

    if not isinstance(items, list):
        return []

    jobs = []

    for item in items:
        if item.get("type") != "file":
            continue

        if not item.get("name", "").endswith(".json"):
            continue

        try:
            file_endpoint = (
                f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
                f"/contents/{item['path']}?ref={GITHUB_BRANCH}"
            )

            info = github_request("GET", file_endpoint)
            raw = base64.b64decode(info.get("content", ""))
            payload = json.loads(raw.decode("utf-8"))

            jobs.append(
                {
                    "job_id": payload["job_id"],
                    "chat_id": payload["chat_id"],
                    "filename": payload.get("filename", "website.html"),
                    "dispatch_epoch": float(payload["dispatch_epoch"]),
                    "app_name": payload.get("app_name"),
                }
            )
        except Exception:
            logger.exception(
                "Could not read pending delivery %s", item.get("path")
            )

    return jobs


# ---------------- project archive (owner's copies) ----------------


def owner_chat_ids():
    """Telegram chats that receive owner notifications.

    The only owner/authorized identity the bot has is the
    ALLOWED_USERS set from the environment — the same set
    authorized() checks. In the owner's deployment it holds his
    own Telegram user ID. When it is empty the bot is open to
    everyone and there is no identifiable owner chat, so
    notifications are skipped."""
    return sorted(ALLOWED_USERS)


def sanitize_archive_component(text, fallback="file", max_len=48):
    """Make one component of an archive file name safe:
    lowercase ASCII letters/digits and a few separators only."""
    cleaned = re.sub(
        r"[^a-z0-9._-]+", "-", (text or "").strip().lower()
    )
    cleaned = re.sub(r"-{2,}", "-", cleaned).strip("-._")

    if not cleaned:
        return fallback

    return cleaned[:max_len].strip("-._") or fallback


def archive_sender_label(sender_id, sender_username):
    """Who sent the project: @username when known, else the
    numeric Telegram user ID."""
    if sender_username:
        return "@" + str(sender_username).strip().lstrip("@")

    if sender_id is not None:
        return f"user-{sender_id}"

    return "user-unknown"


def archive_entry_name(
    date_str,
    sender_label,
    app_name,
    job_id,
    original_filename=None,
):
    """File name for one archived project, e.g.
    2026-11-29_ajmeer-khan_cool-app_bc3d92e25aa1_project.zip

    Date, sender, app name and job ID are all in the name so the
    owner can find a project again; the original file name is
    kept at the end where practical. URL-mode jobs (no submitted
    file) get the same base name with a .url.txt suffix."""
    parts = [
        date_str,
        sanitize_archive_component(sender_label, "user"),
        sanitize_archive_component(app_name, "app", max_len=40),
        sanitize_archive_component(job_id, "job", max_len=16),
    ]

    base = "_".join(parts)

    if not original_filename:
        return base + ".url.txt"

    stem, dot, ext = str(original_filename).rpartition(".")
    ext = ext.lower() if dot else ""

    if not re.fullmatch(r"[a-z0-9]{1,10}", ext or ""):
        stem, ext = str(original_filename), ""

    stem = sanitize_archive_component(stem, "project", max_len=60)

    name = f"{base}_{stem}"

    if ext:
        name += f".{ext}"

    return name[:200]


def build_url_record(
    url, app_name, job_id, package_name, date_str, sender_label
):
    """Text record archived for URL-mode jobs (no submitted
    file): everything the owner needs to rebuild the same app
    later."""
    lines = [
        "AJMEER KHAN APK BUILDER - archived project (URL mode)",
        "",
        f"Date (UTC): {date_str}",
        f"From: {sender_label}",
        f"App name: {app_name}",
        f"Job ID: {job_id}",
        f"Package: {package_name}",
        f"URL: {url}",
        "",
        "Rebuild: send this URL to the bot again with the same "
        "app name.",
    ]

    return "\n".join(lines) + "\n"


def _archive_state_path():
    return f"{ARCHIVE_DIR}/{ARCHIVE_STATE_NAME}"


def list_archive_entries():
    """Direct children of the archive folder (empty list when
    the folder does not exist yet)."""
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{ARCHIVE_DIR}?ref={GITHUB_BRANCH}"
    )

    try:
        items = github_request("GET", endpoint)
    except RuntimeError:
        return []

    if not isinstance(items, list):
        return []

    return items


def count_archive_files():
    """How many projects are archived (the state file is not a
    project and is never counted)."""
    return sum(
        1
        for item in list_archive_entries()
        if item.get("type") == "file"
        and item.get("name") != ARCHIVE_STATE_NAME
    )


def read_archive_state():
    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{_archive_state_path()}?ref={GITHUB_BRANCH}"
    )

    try:
        info = github_request("GET", endpoint)
    except RuntimeError:
        return {}

    try:
        raw = base64.b64decode(info.get("content", ""))
        state = json.loads(raw.decode("utf-8"))
    except Exception:
        return {}

    return state if isinstance(state, dict) else {}


def write_archive_state(state):
    path = _archive_state_path()

    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{path}"
    )

    sha = None

    try:
        info = github_request(
            "GET", endpoint + f"?ref={GITHUB_BRANCH}"
        )
        sha = info.get("sha")
    except RuntimeError:
        sha = None

    payload = {
        "message": f"Update project archive state: {path}",
        "content": base64.b64encode(
            json.dumps(state).encode("utf-8")
        ).decode("ascii"),
        "branch": GITHUB_BRANCH,
    }

    if sha:
        payload["sha"] = sha

    return github_request("PUT", endpoint, payload)


def crossed_archive_threshold(count, notified):
    """The newest multiple of ARCHIVE_NOTIFY_EVERY that `count`
    has reached beyond the already-notified threshold, or
    None."""
    latest = (count // ARCHIVE_NOTIFY_EVERY) * ARCHIVE_NOTIFY_EVERY

    if latest > notified:
        return latest

    return None


def archive_milestone_message(count):
    return (
        "📁 PROJECT ARCHIVE UPDATE\n\n"
        f"GitHub folder `{ARCHIVE_DIR}/` mein ab {count} project "
        "files jama ho gayi hain.\n\n"
        "📥 Download / dekhen:\n"
        f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/tree/{GITHUB_BRANCH}/{ARCHIVE_DIR}\n\n"
        "👑 AJMEER KHAN HACKER KING"
    )


async def archive_build(
    bot,
    *,
    mode,
    app_name,
    job_id,
    package_name=None,
    url=None,
    archive_data=None,
    archive_filename=None,
    sender_id=None,
    sender_username=None,
):
    """Save the owner's archive copy of one build into
    user-projects/ on GitHub, and notify the owner when the
    archive crosses a multiple of ARCHIVE_NOTIFY_EVERY files.

    File jobs archive the ORIGINAL submitted bytes (stashed at
    receive time, before any server-file stripping or URL
    conversion); URL jobs archive a small text record instead.

    This is the owner's copy only: it NEVER raises, so a failure
    here can never break or block the user's build or APK
    delivery."""
    try:
        date_str = datetime.datetime.now(
            datetime.timezone.utc
        ).strftime("%Y-%m-%d")
        sender_label = archive_sender_label(
            sender_id, sender_username
        )

        if archive_data is not None:
            entry = archive_entry_name(
                date_str,
                sender_label,
                app_name,
                job_id,
                original_filename=archive_filename,
            )
            content = archive_data
        elif url:
            entry = archive_entry_name(
                date_str, sender_label, app_name, job_id
            )
            content = build_url_record(
                url,
                app_name,
                job_id,
                package_name,
                date_str,
                sender_label,
            ).encode("utf-8")
        else:
            logger.warning(
                "Nothing to archive for job %s "
                "(no submitted file and no URL)",
                job_id,
            )
            return

        path = f"{ARCHIVE_DIR}/{entry}"

        await asyncio.to_thread(
            upload_to_github,
            path,
            content,
            f"Archive user project: {path}",
        )

        count = await asyncio.to_thread(count_archive_files)
        state = await asyncio.to_thread(read_archive_state)

        try:
            notified = int(state.get("notified_threshold") or 0)
        except (TypeError, ValueError):
            notified = 0

        threshold = crossed_archive_threshold(count, notified)

        if threshold is None:
            return

        targets = owner_chat_ids()

        if not targets:
            logger.info(
                "Project archive reached %d files but "
                "ALLOWED_USERS is empty - no owner chat to "
                "notify.",
                threshold,
            )
            return

        text = archive_milestone_message(threshold)
        sent = False

        for chat_id in targets:
            try:
                await bot.send_message(chat_id, text)
                sent = True
            except Exception:
                logger.exception(
                    "Could not send archive milestone to %s",
                    chat_id,
                )

        if sent:
            state["notified_threshold"] = threshold
            await asyncio.to_thread(write_archive_state, state)
    except Exception:
        logger.exception(
            "Project archive step failed (build unaffected)"
        )


def extract_apk(zip_bytes):
    """Return (entry_name, apk_bytes) for the .apk inside an artifact
    zip, or None if the zip holds no APK."""
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        for item in archive.infolist():
            if item.is_dir():
                continue

            if item.filename.lower().endswith(".apk"):
                return item.filename, archive.read(item.filename)

    return None


async def deliver_apk(
    bot, chat_id, job_id, filename, dispatch_epoch, app_name=None
):
    """Watch the dispatched build and send the finished APK back to
    the same Telegram chat. Runs as a background task; every failure
    is reported to the user with the GitHub Actions link as fallback
    and never crashes the bot."""
    actions_url = (
        f"https://github.com/{GITHUB_OWNER}/"
        f"{GITHUB_REPO}/actions"
    )
    run_url = actions_url
    deadline = dispatch_epoch + BUILD_TIMEOUT

    try:
        # 1. Find the run our dispatch created. Always try at least
        # once, even if the deadline has already passed — a delivery
        # recovered after a restart may belong to a build that
        # finished long ago, and it should still be delivered.
        run = await asyncio.to_thread(find_new_run, dispatch_epoch)

        while not run and time.time() < deadline:
            await asyncio.sleep(RUN_FIND_INTERVAL)

            run = await asyncio.to_thread(find_new_run, dispatch_epoch)

        if not run:
            await bot.send_message(
                chat_id,
                "⚠️ BUILD TRACKING FAILED\n\n"
                f"🆔 Build ID: {job_id}\n"
                "The build was started but its run could not be "
                "tracked. Please check GitHub Actions:\n"
                f"{actions_url}\n\n"
                "👑 AJMEER KHAN HACKER KING",
            )
            return

        run_url = run.get("html_url") or run_url

        # 2. Wait until the run finishes.
        while run.get("status") != "completed":
            if time.time() >= deadline:
                await bot.send_message(
                    chat_id,
                    "⏰ BUILD IS TAKING TOO LONG\n\n"
                    f"🆔 Build ID: {job_id}\n"
                    "The build did not finish in time. Please check "
                    "GitHub Actions:\n"
                    f"{run_url}\n\n"
                    "👑 AJMEER KHAN HACKER KING",
                )
                return

            await asyncio.sleep(RUN_POLL_INTERVAL)

            run = await asyncio.to_thread(get_run, run["id"]) or run
            run_url = run.get("html_url") or run_url

        # 3. Build failed -> tell the user, with the run link.
        if run.get("conclusion") != "success":
            await bot.send_message(
                chat_id,
                "❌ BUILD FAILED\n\n"
                f"🆔 Build ID: {job_id}\n"
                f"📁 File: {filename}\n\n"
                "معاف کریں، APK نہیں بن سکا۔ تفصیل کے لیے "
                "GitHub Actions دیکھیں:\n"
                f"{run_url}\n\n"
                "👑 AJMEER KHAN HACKER KING",
            )
            return

        # 4. Find the APK artifact of this run.
        artifacts = await asyncio.to_thread(list_run_artifacts, run["id"])

        artifact = None

        for item in artifacts:
            if item.get("expired"):
                continue

            if item.get("name") == ARTIFACT_NAME:
                artifact = item
                break

            if artifact is None:
                artifact = item

        if not artifact:
            await bot.send_message(
                chat_id,
                "⚠️ APK ARTIFACT NOT FOUND\n\n"
                f"🆔 Build ID: {job_id}\n"
                "The build succeeded but no APK artifact was found. "
                "Please download it from GitHub Actions:\n"
                f"{run_url}\n\n"
                "👑 AJMEER KHAN HACKER KING",
            )
            return

        # 5. Download the artifact zip.
        try:
            zip_bytes = await asyncio.to_thread(
                download_artifact, artifact["id"]
            )
        except RuntimeError as error:
            if "GitHub error 403" in str(error):
                await bot.send_message(
                    chat_id,
                    "⚠️ APK DOWNLOAD NOT PERMITTED\n\n"
                    f"🆔 Build ID: {job_id}\n"
                    "The build succeeded, but the bot is not allowed "
                    "to download the APK from GitHub (permission "
                    "denied). Please download it from GitHub Actions:\n"
                    f"{run_url}\n\n"
                    "👑 AJMEER KHAN HACKER KING",
                )
            else:
                await bot.send_message(
                    chat_id,
                    "⚠️ APK DOWNLOAD FAILED\n\n"
                    f"🆔 Build ID: {job_id}\n"
                    f"Reason: {str(error)[:500]}\n\n"
                    "Please download the APK from GitHub Actions:\n"
                    f"{run_url}\n\n"
                    "👑 AJMEER KHAN HACKER KING",
                )
            return

        # 6. Extract the .apk from the artifact zip.
        found = extract_apk(zip_bytes)

        if not found:
            await bot.send_message(
                chat_id,
                "⚠️ APK NOT FOUND IN ARTIFACT\n\n"
                f"🆔 Build ID: {job_id}\n"
                "The downloaded artifact does not contain an APK. "
                "Please check GitHub Actions:\n"
                f"{run_url}\n\n"
                "👑 AJMEER KHAN HACKER KING",
            )
            return

        entry_name, apk_bytes = found

        # 7. Telegram's 50 MB bot upload limit.
        if len(apk_bytes) > TELEGRAM_MAX_DOCUMENT:
            await bot.send_message(
                chat_id,
                "⚠️ APK TOO LARGE FOR TELEGRAM\n\n"
                f"🆔 Build ID: {job_id}\n"
                "Your APK is larger than 50 MB, so Telegram cannot "
                "receive it here. Please download it from GitHub "
                "Actions:\n"
                f"{run_url}\n\n"
                "👑 AJMEER KHAN HACKER KING",
            )
            return

        # The delivered file carries the app name the user chose
        # when there is one; otherwise it is named after the
        # uploaded file, as before.
        base_source = app_name or os.path.splitext(filename)[0]
        base_name = "".join(
            char if char.isalnum() or char in "-_" else "_"
            for char in base_source
        ).strip("_") or "app"
        apk_filename = f"{base_name}.apk"

        caption = "📱 Your APK is ready!\n"

        if app_name:
            caption += f"🏷️ App: {app_name}\n"

        caption += (
            f"🆔 Build ID: {job_id}\n\n"
            "👑 AJMEER KHAN HACKER KING"
        )

        # 8. Send the APK directly in this chat.
        await bot.send_document(
            chat_id=chat_id,
            document=io.BytesIO(apk_bytes),
            filename=apk_filename,
            caption=caption,
        )

        await bot.send_message(
            chat_id,
            "✅ APK تیار ہے!\n\n"
            "اوپر والی فائل ڈاؤن لوڈ کریں اور انسٹال کر لیں۔ 🎉\n\n"
            "👑 AJMEER KHAN HACKER KING",
        )

    except Exception:
        logger.exception("APK delivery failed")

        try:
            await bot.send_message(
                chat_id,
                "⚠️ APK DELIVERY FAILED\n\n"
                f"🆔 Build ID: {job_id}\n"
                "Something went wrong while sending the APK here. "
                "Please check GitHub Actions:\n"
                f"{run_url}\n\n"
                "👑 AJMEER KHAN HACKER KING",
            )
        except Exception:
            logger.exception("Could not send APK delivery failure notice")


async def deliver_and_cleanup(
    bot, chat_id, job_id, filename, dispatch_epoch, app_name=None
):
    """Deliver the APK, then remove its pending-delivery record so
    a later restart does not deliver it a second time."""
    try:
        await deliver_apk(
            bot, chat_id, job_id, filename, dispatch_epoch,
            app_name=app_name,
        )
    finally:
        try:
            await asyncio.to_thread(delete_pending_delivery, job_id)
        except Exception:
            logger.exception(
                "Could not remove pending delivery record %s", job_id
            )


async def recover_pending_deliveries(application):
    """post_init hook: resume any delivery that was interrupted by
    a bot restart (Railway redeploys on every push to main,
    including this bot's own build-input uploads)."""
    try:
        jobs = await asyncio.to_thread(list_pending_deliveries)
    except Exception:
        logger.exception("Pending delivery recovery scan failed")
        return

    for job in jobs:
        logger.info(
            "Recovering interrupted APK delivery %s", job["job_id"]
        )

        task = asyncio.create_task(
            deliver_and_cleanup(
                application.bot,
                job["chat_id"],
                job["job_id"],
                job["filename"],
                job["dispatch_epoch"],
                app_name=job.get("app_name"),
            )
        )
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)


def validate_zip(data):
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()

            if len(entries) > 500:
                raise ValueError("Too many files in ZIP.")

            total_size = 0

            for item in entries:
                name = item.filename.replace("\\", "/")

                if (
                    name.startswith("/")
                    or ".." in name.split("/")
                    or "\x00" in name
                ):
                    raise ValueError("Unsafe ZIP file path.")

                if item.file_size > MAX_FILE_SIZE:
                    raise ValueError("A ZIP entry is too large.")

                total_size += item.file_size

                if total_size > 100 * 1024 * 1024:
                    raise ValueError("Extracted ZIP is too large.")

                if item.flag_bits & 0x1:
                    raise ValueError("Encrypted ZIP files are unsupported.")

                if item.file_size > 0:
                    if item.compress_size == 0:
                        raise ValueError("Invalid ZIP entry.")

                    if item.file_size > item.compress_size * 100:
                        raise ValueError("Suspicious compression ratio.")

    except zipfile.BadZipFile as error:
        raise ValueError("Invalid ZIP file.") from error


# ==========================================
# Branding conversation (name + logo) and
# project / URL intake helpers
# ==========================================

# Conversation states for the build flow: the user sends a file or
# a website link, then answers two questions (app name, logo), and
# only then is anything uploaded to GitHub. All state lives in
# context.user_data, so a bot restart mid-conversation only loses
# the conversation itself — never a half-submitted build.
# ASK_SERVER_URL is the extra step for projects containing
# server-side code (PHP, Python, Node.js, ...): the bot first
# asks where the project is hosted — a backend runs on a
# server, never inside the phone.
ASK_NAME, ASK_LOGO, ASK_SERVER_URL = range(3)

URL_PATTERN = re.compile(r"^https?://\S+$", re.IGNORECASE)

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")

APP_NAME_MAX_LENGTH = 40

# Folder names that commonly hold the web root of a project ZIP.
_PREFERRED_WEB_DIRS = (
    "public",
    "htdocs",
    "www",
    "web",
    "dist",
    "build",
    "templates",
    "static",
    "site",
    "frontend",
)


def sanitize_app_name(raw):
    """Clean a user-supplied app name: collapse all whitespace to
    single spaces, strip control characters, cap the length.
    Returns "" when nothing usable remains."""
    if not raw:
        return ""

    name = " ".join(str(raw).split())
    name = "".join(
        char for char in name if ord(char) >= 0x20 and ord(char) != 0x7F
    )

    return name[:APP_NAME_MAX_LENGTH].strip()


_PACKAGE_SEGMENT_CLEAN_RE = re.compile(r"[^a-z0-9]+")


def _package_slug(app_name):
    """Turn an app name into one safe Android package segment:
    lowercase ASCII letters/digits/underscores, starting with a
    letter. Non-ASCII text (Urdu, emoji) and symbols drop out;
    returns "" when nothing usable remains."""
    slug = _PACKAGE_SEGMENT_CLEAN_RE.sub(
        "_", (app_name or "").lower()
    )
    slug = slug.strip("_")[:20].rstrip("_")

    if slug and slug[0].isdigit():
        slug = "app_" + slug

    return slug


def make_package_name(app_name, job_id):
    """Unique, valid Android package name for one build:
    com.ajmeer.<name-slug>.b<job_id>. The job id suffix (12 hex
    chars, prefixed with 'b' so the segment starts with a letter)
    makes every build a different app to Android, so two built
    apps install side by side instead of colliding as "updates"
    of each other. Keep in sync with tools/apply_branding.py,
    which derives the same name when a config lacks one."""
    slug = _package_slug(app_name) or "app"
    suffix = (
        re.sub(r"[^a-z0-9]", "", str(job_id).lower()) or "0"
    )

    return f"com.ajmeer.{slug}.b{suffix}"


def extract_url(text):
    """Return the URL when a message is exactly one http/https
    website link with a real host, else None."""
    if not text:
        return None

    candidate = text.strip()

    if not URL_PATTERN.match(candidate):
        return None

    try:
        parsed = urllib.parse.urlparse(candidate)
    except ValueError:
        return None

    if parsed.scheme not in ("http", "https"):
        return None

    host = parsed.netloc.split("@")[-1].split(":")[0]

    if not host or ("." not in host and host != "localhost"):
        return None

    return candidate


def _clean_archive_names(names):
    cleaned = []

    for raw in names:
        name = raw.replace("\\", "/")

        while name.startswith("./"):
            name = name[2:]

        name = name.lstrip("/")

        if not name or name.endswith("/"):
            continue

        if name.split("/")[0] == "__MACOSX":
            continue

        cleaned.append(name)

    return cleaned


def detect_project(names):
    """Classify a project from its file listing.

    Returns (project_type, web_root, has_web):
      * project_type: "static", "php", "node", "python", "mixed"
        or "empty" — marker based (package.json -> node,
        requirements.txt/*.py -> python, *.php -> php).
      * web_root: the folder ("" for the archive root) holding the
        site entry page, or None when there is no web content.
      * has_web: True when the project has any HTML/PHP content
        that can sensibly be shown in the app's WebView.
    """
    files = _clean_archive_names(names)

    if not files:
        return "empty", None, False

    lower = [name.lower() for name in files]
    basenames = [name.rsplit("/", 1)[-1] for name in lower]

    web_indexes = [
        i
        for i, name in enumerate(lower)
        if name.endswith((".html", ".htm", ".php"))
    ]
    has_web = bool(web_indexes)

    has_node = "package.json" in basenames
    has_python = "requirements.txt" in basenames or any(
        name.endswith(".py") for name in lower
    )
    has_php = any(name.endswith(".php") for name in lower)

    web_root = None

    if has_web:
        def dirname(index):
            name = lower[index]
            return name.rsplit("/", 1)[0] if "/" in name else ""

        index_dirs = {
            dirname(i)
            for i in web_indexes
            if basenames[i] in ("index.html", "index.htm", "index.php")
        }

        if index_dirs:
            def rank(folder):
                depth = 0 if folder == "" else folder.count("/") + 1
                leaf = folder.rsplit("/", 1)[-1] if folder else ""
                pref = (
                    _PREFERRED_WEB_DIRS.index(leaf)
                    if leaf in _PREFERRED_WEB_DIRS
                    else len(_PREFERRED_WEB_DIRS)
                )
                return (depth, pref, folder)

            web_root = sorted(index_dirs, key=rank)[0]
        else:
            counts = {}

            for i in web_indexes:
                folder = dirname(i)
                counts[folder] = counts.get(folder, 0) + 1

            def rank2(item):
                folder, count = item
                depth = 0 if folder == "" else folder.count("/") + 1
                return (-count, depth, folder)

            web_root = sorted(counts.items(), key=rank2)[0][0]

    if has_node and has_python:
        project_type = "mixed"
    elif has_node:
        project_type = "node"
    elif has_python:
        project_type = "python"
    elif has_php:
        project_type = "php"
    elif has_web:
        project_type = "static"
    else:
        project_type = "empty"

    return project_type, web_root, has_web


def zip_entry_names(data):
    """Names of the non-directory entries of a ZIP archive."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        return [
            item.filename
            for item in archive.infolist()
            if not item.is_dir()
        ]


def detect_zip_project(data):
    """detect_project() for the bytes of a ZIP archive."""
    return detect_project(zip_entry_names(data))


def project_server_types(names):
    """Server runtimes present in the project, as a tuple in
    ("php", "python", "node") order — from the same markers
    detect_project() uses (any *.php file; requirements.txt or
    any *.py file; package.json). detect_project() cannot
    answer this on its own: its project_type collapses
    everything to a single label and prefers the node/python
    markers, which would mask the other runtimes."""
    files = _clean_archive_names(names)
    lower = [name.lower() for name in files]
    basenames = [name.rsplit("/", 1)[-1] for name in lower]

    found = []

    if any(name.endswith(".php") for name in lower):
        found.append("php")

    if "requirements.txt" in basenames or any(
        name.endswith(".py") for name in lower
    ):
        found.append("python")

    if "package.json" in basenames:
        found.append("node")

    return tuple(found)


def project_has_static_frontend(names, server_types=(), web_root=None):
    """True when the project has a real static frontend: at
    least one HTML page that is not a server-side file. CSS/JS
    assets alone are not a frontend (the WebView would have no
    page to open), and backend files — a Node server.js, a
    Python script — never count as frontend evidence."""
    root = (web_root or "").lower().strip("/")
    types = tuple(server_types)

    for name in _clean_archive_names(names):
        if _is_server_file(name, types, root):
            continue

        if name.lower().endswith((".html", ".htm")):
            return True

    return False


# Root-level JavaScript filenames that are server entrypoints
# (only used when a project's static frontend sits at the
# archive root, where server and frontend .js files cannot be
# told apart by location). Only server.js qualifies: app.js,
# main.js and index.js are at least as common as frontend
# filenames, so dropping them could break the very frontend
# the user asked to keep.
_NODE_SERVER_ENTRYPOINTS = ("server.js",)


def _is_server_file(name, server_types, web_root):
    """True when an archive entry is server-side code/config
    for one of the given runtimes — never a WebView asset."""
    lowered = name.lower()
    base = lowered.rsplit("/", 1)[-1]

    if "php" in server_types and lowered.endswith(".php"):
        return True

    if "python" in server_types and (
        lowered.endswith((".py", ".pyc"))
        or base in ("requirements.txt", "pipfile", "pyproject.toml")
    ):
        return True

    if "node" in server_types:
        if base in ("package.json", "package-lock.json"):
            return True

        if lowered.endswith(".js"):
            if web_root:
                # Server JS lives outside the static web root
                # in every standard layout (public/, dist/...).
                return not lowered.startswith(web_root + "/")

            # Static files at the archive root: only the
            # well-known server entrypoint names are dropped —
            # any other root .js file may be frontend code.
            return (
                "/" not in lowered
                and base in _NODE_SERVER_ENTRYPOINTS
            )

    return False


def strip_server_files_from_zip(data, server_types, web_root=None):
    """Rebuild a project ZIP without any server-side files,
    for a user-confirmed frontend-only build. The remaining
    entries are copied byte-for-byte."""
    root = (web_root or "").lower().strip("/")
    buffer = io.BytesIO()

    with zipfile.ZipFile(io.BytesIO(data)) as source:
        with zipfile.ZipFile(
            buffer, "w", zipfile.ZIP_DEFLATED
        ) as target:
            for item in source.infolist():
                if item.is_dir():
                    continue

                name = item.filename.replace("\\", "/")

                if _is_server_file(name, server_types, root):
                    continue

                target.writestr(
                    item.filename, source.read(item.filename)
                )

    return buffer.getvalue()


def build_placeholder_html(url, app_name):
    """Tiny bundled page for URL-mode builds. The workflow patches
    MainActivity to open the URL directly; this page is only a
    fallback that redirects there."""
    safe_url = xml_escape(url, {'"': "&quot;"})
    safe_name = xml_escape(app_name or "App")

    html = (
        "<!DOCTYPE html><html><head><meta charset='utf-8'>"
        f"<meta http-equiv='refresh' content='0; url={safe_url}'>"
        "<meta name='viewport' "
        "content='width=device-width, initial-scale=1'>"
        f"<title>{safe_name}</title></head>"
        f"<body><p>Opening <a href='{safe_url}'>"
        f"{safe_name}</a>...</p></body></html>"
    )

    return html.encode("utf-8")


def server_only_message(filename, project_type):
    return (
        "⚠️ YE PROJECT STANDALONE APP NAHI BAN SAKTA\n\n"
        f"📁 File: {filename}\n"
        f"🔍 Detected: {project_type} (server project)\n\n"
        "Ye project ek server par chalta hai — phone ke andar "
        "server code (Python/Node backend) run nahi hota, is liye "
        "iska APK khaali/broken banta. Main aap ko kharab APK nahi "
        "doon ga.\n\n"
        "✅ Hal:\n"
        "• Agar is project ki website kahin host hai, to us ka "
        "LINK yahin bhejen — bot usi ka APK bana de ga.\n"
        "• Ya project ka frontend (HTML/CSS/JS) alag ZIP mein "
        "bhejen.\n\n"
        "👑 AJMEER KHAN HACKER KING"
    )


# Seconds to wait for a hosting URL to answer before telling the
# user the link looks dead and asking again.
URL_CHECK_TIMEOUT = 8


def check_url_reachable(url, timeout=URL_CHECK_TIMEOUT):
    """Best-effort probe of a user-supplied hosting URL.

    True when a server answers like a live site — a success
    status, or an auth/forbidden response that still proves a
    running app. False on connection/DNS/timeout failures and
    on error pages. HEAD first (cheap); some hosts refuse HEAD,
    so fall back to GET for those.
    """
    headers = {"User-Agent": "Mozilla/5.0 (AjmeerAPKBuilder)"}

    for method in ("HEAD", "GET"):
        try:
            request = urllib.request.Request(
                url, method=method, headers=headers
            )

            with urllib.request.urlopen(
                request, timeout=timeout
            ) as response:
                return response.status < 400

        except urllib.error.HTTPError as error:
            if method == "HEAD" and error.code in (405, 501):
                continue

            return error.code in (401, 403)

        except Exception:
            if method == "HEAD":
                continue

            return False

    return False


_SERVER_TYPE_LABELS = {
    "php": "PHP",
    "python": "Python",
    "node": "Node.js",
}

_SERVER_HOSTING_OPTIONS = {
    "php": (
        "• InfinityFree — infinityfree.com\n"
        "• Freehostia — freehostia.com\n"
        "• AwardSpace — awardspace.com"
    ),
    "python": (
        "• PythonAnywhere — pythonanywhere.com\n"
        "• Railway — railway.app\n"
        "• Render — render.com"
    ),
    "node": (
        "• Railway — railway.app\n"
        "• Render — render.com\n"
        "• Glitch — glitch.com"
    ),
}


def server_type_label(server_types):
    """Human-readable backend label, e.g. "PHP + Node.js"."""
    return (
        " + ".join(
            _SERVER_TYPE_LABELS.get(kind, kind)
            for kind in server_types
        )
        or "Server"
    )


def server_hosting_url_message(filename, project_type, server_types):
    label = server_type_label(server_types)

    return (
        f"🖥️ {label} PROJECT MIL GAYA — EK STEP AUR\n\n"
        f"📁 File: {filename}\n"
        f"🔍 Detected: {project_type} ({label} backend)\n\n"
        f"{label} code phone ke andar run nahi hota — ye "
        "hamesha ek server (hosting) par chalta hai. Is liye "
        "is project ka APK tabhi kaam kare ga jab app us "
        "hosting se jude gi jahan ye project live hai.\n\n"
        "🔗 Apne project ka LIVE LINK yahin bhejen — masalan:\n"
        "https://myproject.example.com\n\n"
        "Bot usi link ka APK bana de ga — app mein aap ki "
        "website poori tarah chale gi.\n\n"
        "Agar project abhi kahin host nahi hai, to neeche wala "
        "button dabayen.\n\n"
        "👑 AJMEER KHAN HACKER KING"
    )


def server_no_hosting_message(filename, server_types):
    label = server_type_label(server_types)
    options = "\n".join(
        _SERVER_HOSTING_OPTIONS[kind]
        for kind in server_types
        if kind in _SERVER_HOSTING_OPTIONS
    )

    return (
        "⚠️ BINA HOSTING KE YE APP NAHI BAN SAKTA\n\n"
        f"📁 File: {filename}\n"
        f"🖥️ Backend: {label}\n\n"
        "Is project mein koi HTML/CSS/JS frontend nahi jo "
        "phone mein chal sake, aur backend chalane ke liye "
        "server lazmi hai. Main aap ko khaali/broken APK nahi "
        "doon ga.\n\n"
        "✅ Pehle project ko kisi FREE hosting par upload "
        "karen:\n"
        f"{options}\n\n"
        "Hosting par project live kar ke us ka LINK yahan "
        "bhejen — bot foran usi ka working APK bana de ga.\n\n"
        "👑 AJMEER KHAN HACKER KING"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.effective_message.reply_text(
        "🚀 AJMEER KHAN HACKER KING\n\n"
        "Welcome to Automatic APK Builder!\n\n"
        "📤 Send an HTML, PHP or ZIP project — kisi bhi type ka "
        "project ZIP (HTML, PHP, Python, Node.js...).\n"
        "🔗 Ya kisi website ka LINK bhejen — us ka APK ban jaye "
        "ga.\n"
        "🏷️ Phir bot aap se app ka NAAM aur LOGO pooche ga.\n"
        "⚙️ GitHub Actions will build your APK.\n\n"
        "Commands:\n"
        "/start - Start bot\n"
        "/apk - APK builder information\n"
        "/help - Help"
    )


async def help_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "📱 APK BUILDER HELP\n\n"
        "Supported:\n"
        "• .html / .php files\n"
        "• .zip — any project (HTML, PHP, Python, Node.js...)\n"
        "• Website link (https://...)\n\n"
        "Flow: file/link bhejen → app ka naam bhejen → logo "
        "bhejen (ya Skip) → APK isi chat mein mil jaye ga.\n\n"
        "Note: jo project sirf server par chalta hai (sirf "
        "Python/Node backend, koi web page nahi) us ka standalone "
        "APK nahi ban sakta — bot waisa project pehchan kar aap ko "
        "wazeh bata de ga.\n"
        "PHP needs a hosted PHP server to execute.\n\n"
        "Maximum upload: 20 MB."
    )


async def apk_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "⚡ AUTOMATIC APK BUILDER\n\n"
        "1. Upload your project file — ya website ka link bhejen.\n"
        "2. Bot aap se app ka naam pooche ga — apni marzi ka naam "
        "den.\n"
        "3. Phir logo bhejen (ya Skip kar den) — wahi logo app ka "
        "icon bane ga.\n"
        "4. Wait here while GitHub Actions builds.\n"
        "5. The finished APK is sent back to you in this chat.\n"
        "6. Download it and install.\n\n"
        "Supported: HTML / PHP / any project ZIP / website link."
    )


async def receive_file(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """Conversation entry point: the user sends a project file.
    The file is validated and downloaded, but NOT uploaded to
    GitHub yet — first the bot asks for the app name and logo."""
    user = update.effective_user
    message = update.message

    if not authorized(user.id):
        await message.reply_text("⛔ You are not authorized.")
        return ConversationHandler.END

    document = message.document

    if not document:
        return ConversationHandler.END

    filename = document.file_name or "website.html"
    extension = os.path.splitext(filename)[1].lower()

    if extension not in (".html", ".php", ".zip"):
        await message.reply_text(
            "❌ Unsupported file.\n"
            "Upload HTML, PHP or ZIP — ya website ka link bhejen."
        )
        return ConversationHandler.END

    if document.file_size and document.file_size > MAX_FILE_SIZE:
        await message.reply_text("❌ Maximum file size is 20 MB.")
        return ConversationHandler.END

    status = await message.reply_text(
        "⏳ Downloading your project..."
    )

    try:
        telegram_file = await context.bot.get_file(document.file_id)

        data = await telegram_file.download_as_bytearray()
        data = bytes(data)

        if len(data) > MAX_FILE_SIZE:
            raise ValueError("File exceeds the 20 MB limit.")

        if extension == ".zip":
            validate_zip(data)
            names = zip_entry_names(data)
        else:
            names = [filename]

        project_type, web_root, has_web = detect_project(names)

        server_types = project_server_types(names)

        if server_types:
            # Server-side code (PHP/Python/Node.js) never runs
            # inside the phone — a files-mode build would only
            # bundle the backend sources into the app, where the
            # WebView cannot execute them (the user just sees a
            # placeholder page or a dead shell). Ask where the
            # project is hosted instead, and build through URL
            # mode (see ASK_SERVER_URL).
            context.user_data["build_job"] = {
                "mode": "files",
                "data": data,
                "filename": filename,
                "archive_data": data,
                "archive_filename": filename,
                "extension": extension,
                "project_type": project_type,
                "web_root": web_root,
                "server_types": list(server_types),
                "has_static_frontend": (
                    project_has_static_frontend(
                        names, server_types, web_root
                    )
                ),
                "logo_attempts": 0,
            }

            keyboard = InlineKeyboardMarkup(
                [
                    [
                        InlineKeyboardButton(
                            "❓ Mere paas server nahi hai",
                            callback_data="server_no_server",
                        )
                    ]
                ]
            )

            await status.edit_text(
                server_hosting_url_message(
                    filename, project_type, server_types
                ),
                reply_markup=keyboard,
            )

            return ASK_SERVER_URL

        if not has_web:
            await status.edit_text(
                server_only_message(filename, project_type)
            )
            return ConversationHandler.END

        context.user_data["build_job"] = {
            "mode": "files",
            "data": data,
            "filename": filename,
            "archive_data": data,
            "archive_filename": filename,
            "extension": extension,
            "project_type": project_type,
            "web_root": web_root,
            "logo_attempts": 0,
        }

        await status.edit_text(
            f"✅ File mil gayi: {filename}\n"
            f"🔍 Project type: {project_type}\n\n"
            "📝 Ab apni app ka NAAM bhejen — jo naam aap likhen "
            "ge, app ka wahi naam hoga."
        )

        return ASK_NAME

    except ValueError as error:
        await status.edit_text(f"❌ {error}")
        return ConversationHandler.END

    except Exception as error:
        logger.exception("Project download failed")

        await status.edit_text(
            "❌ DOWNLOAD FAILED\n\n"
            f"Reason: {str(error)[:700]}"
        )
        return ConversationHandler.END


async def receive_url(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """Conversation entry point: the user sends a website link.
    The built APK will open that URL directly."""
    user = update.effective_user
    message = update.message

    if not authorized(user.id):
        await message.reply_text("⛔ You are not authorized.")
        return ConversationHandler.END

    url = extract_url(message.text or "")

    if not url:
        await message.reply_text(
            "⚠️ Ye sahi website link nahi laga.\n"
            "Poora link bhejen, masalan: https://example.com\n"
            "Ya apni project file (HTML/PHP/ZIP) bhejen."
        )
        return ConversationHandler.END

    context.user_data["build_job"] = {
        "mode": "url",
        "url": url,
        "filename": "website.html",
        "extension": ".html",
        "project_type": "website-url",
        "web_root": None,
        "logo_attempts": 0,
    }

    await message.reply_text(
        f"🔗 Website mil gayi: {url}\n\n"
        "📝 Ab apni app ka NAAM bhejen — jo naam aap likhen ge, "
        "app ka wahi naam hoga."
    )

    return ASK_NAME


async def receive_server_url(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """ASK_SERVER_URL state: the user answers with the live URL
    of their hosted backend project. The job is converted to
    URL mode — the built app opens the hosted site, where the
    backend actually runs — and the normal name/logo flow
    continues."""
    job = context.user_data.get("build_job")

    if not job:
        await update.message.reply_text(
            "⚠️ Session khatam ho gaya hai. Pehle apni file ya "
            "website ka link bhejen."
        )
        return ConversationHandler.END

    url = extract_url(update.message.text or "")

    if not url:
        await update.message.reply_text(
            "⚠️ Ye sahi website link nahi laga.\n"
            "Apne hosted project ka poora link bhejen, "
            "masalan: https://example.com\n"
            "Ya agar server nahi hai to '❓ Mere paas server nahi "
            "hai' wala button dabayen."
        )
        return ASK_SERVER_URL

    reachable = await asyncio.to_thread(check_url_reachable, url)

    if not reachable:
        await update.message.reply_text(
            f"⚠️ Ye link abhi khul nahi raha: {url}\n"
            "Check karen ke hosting live hai aur link bilkul sahi "
            "likha hai — phir dobara bhejen.\n"
            "Main dead link ka APK nahi banaoon ga, warna app "
            "khaali khule gi."
        )
        return ASK_SERVER_URL

    job["mode"] = "url"
    job["url"] = url
    job["filename"] = "website.html"
    job["extension"] = ".html"
    job["data"] = None

    await update.message.reply_text(
        f"🔗 Hosting link mil gaya: {url}\n"
        "✅ Link live hai — app isi hosted site ko khole gi.\n\n"
        "📝 Ab apni app ka NAAM bhejen — jo naam aap likhen ge, "
        "app ka wahi naam hoga."
    )

    return ASK_NAME


async def server_url_other(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "🔗 Hosting ka LINK text mein bhejen — masalan: "
        "https://example.com\n"
        "Agar server nahi hai to '❓ Mere paas server nahi hai' "
        "wala button dabayen."
    )
    return ASK_SERVER_URL


async def server_no_server_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """The user has no hosting for their backend project. When
    the project also has a static frontend, offer a
    clearly-warned frontend-only build; a backend-only project
    is not built at all — the user gets free hosting options
    instead of a broken APK."""
    await update.callback_query.answer()

    job = context.user_data.get("build_job")
    message = update.effective_message

    if not job:
        await message.reply_text(
            "⚠️ Session khatam ho gaya hai. File dobara bhejen."
        )
        return ConversationHandler.END

    label = server_type_label(job.get("server_types") or [])

    if job.get("has_static_frontend"):
        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✅ Frontend-only build kar do",
                        callback_data="server_frontend_only",
                    )
                ],
                [
                    InlineKeyboardButton(
                        "❌ Nahi, rehne do",
                        callback_data="server_give_up",
                    )
                ],
            ]
        )

        await message.reply_text(
            "⚠️ FRONTEND-ONLY BUILD?\n\n"
            f"Is project mein {label} backend ke saath "
            "HTML/CSS/JS frontend bhi hai. Agar aap kahen to "
            f"bot {label} hisse NIKAAL kar sirf frontend ka "
            "APK bana de ga.\n\n"
            f"⚠️ Khabardar: {label} wale features — forms, "
            "login, database, dynamic pages — app mein KAAM "
            "NAHI karen ge. Sirf static pages chalen ge.\n\n"
            "Poori tarah working app ke liye behtar hai: project "
            "ko hosting par live kar ke us ka link bhejen.",
            reply_markup=keyboard,
        )

        return ASK_SERVER_URL

    filename = job.get("filename") or "project"
    server_types = job.get("server_types") or []
    context.user_data.pop("build_job", None)

    await message.reply_text(
        server_no_hosting_message(filename, server_types)
    )

    return ConversationHandler.END


async def server_frontend_only_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """Confirmed frontend-only build: strip every server-side
    file from the project ZIP bot-side, then continue the
    normal files flow (name -> logo -> build)."""
    await update.callback_query.answer()

    job = context.user_data.get("build_job")
    message = update.effective_message

    if not job:
        await message.reply_text(
            "⚠️ Session khatam ho gaya hai. File dobara bhejen."
        )
        return ConversationHandler.END

    data = job.get("data")

    if job.get("extension") != ".zip" or not data:
        # Frontend-only is only ever offered for ZIP projects
        # with a static frontend; anything else landing here is
        # inconsistent — refuse rather than bundle PHP sources.
        logger.error(
            "frontend-only confirm for non-ZIP job: %r",
            job.get("filename"),
        )
        context.user_data.pop("build_job", None)

        await message.reply_text(
            "❌ Is project ka frontend-only build nahi ho sakta. "
            "Build rok di gayi hai — kharab APK nahi bheja jaye "
            "ga."
        )

        return ConversationHandler.END

    server_types = job.get("server_types") or []

    try:
        job["data"] = strip_server_files_from_zip(
            data, server_types, job.get("web_root")
        )

        remaining = project_server_types(
            zip_entry_names(job["data"])
        )

        if remaining:
            # The strip must leave a purely static project —
            # if any backend marker survived, refuse rather
            # than bundle server code into the app.
            raise ValueError(
                f"server files survived the strip: {remaining}"
            )

        project_type, web_root, _has_web = detect_zip_project(
            job["data"]
        )
        job["project_type"] = project_type
        job["web_root"] = web_root
        job["server_types"] = []
    except Exception:
        logger.exception("Could not strip server files")
        context.user_data.pop("build_job", None)

        await message.reply_text(
            "❌ Project se server hisse alag nahi ho sake. Build "
            "rok di gayi hai — kharab APK nahi bheja jaye ga."
        )

        return ConversationHandler.END

    label = server_type_label(server_types)

    await message.reply_text(
        f"✅ Theek hai — {label} hisse nikaal diye gaye hain, "
        "sirf frontend (HTML/CSS/JS) build hoga.\n\n"
        "📝 Ab apni app ka NAAM bhejen — jo naam aap likhen ge, "
        "app ka wahi naam hoga."
    )

    return ASK_NAME


async def server_give_up_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.callback_query.answer()
    context.user_data.pop("build_job", None)

    await update.effective_message.reply_text(
        "❌ Build rok di gayi.\n"
        "Jab project kahin host ho jaye, us ka link ya file "
        "dobara bhejen — bot working APK bana de ga."
    )

    return ConversationHandler.END


async def receive_name(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    job = context.user_data.get("build_job")

    if not job:
        await update.message.reply_text(
            "⚠️ Session khatam ho gaya hai. Pehle apni file ya "
            "website ka link bhejen."
        )
        return ConversationHandler.END

    name = sanitize_app_name(update.message.text or "")

    if not name:
        await update.message.reply_text(
            "⚠️ Naam khaali hai — app ka naam text mein likh kar "
            "bhejen."
        )
        return ASK_NAME

    job["app_name"] = name

    keyboard = InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "⏭ Skip — bina logo ke",
                    callback_data="skip_logo",
                )
            ]
        ]
    )

    await update.message.reply_text(
        f"✅ App name: {name}\n\n"
        "🖼️ Ab apni app ka LOGO bhejen — photo ya image file. "
        "Wahi logo app ka icon bane ga.\n"
        "Logo na ho to Skip daba den — default icon lag jaye ga.",
        reply_markup=keyboard,
    )

    return ASK_LOGO


async def name_other(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "✍️ App ka naam text mein likh kar bhejen — masalan: "
        "My Shop App"
    )
    return ASK_NAME


async def _accept_logo(update, context, data):
    job = context.user_data.get("build_job")

    if job is None:
        await update.effective_message.reply_text(
            "⚠️ Session khatam ho gaya hai. File dobara bhejen."
        )
        return ConversationHandler.END

    job["icon_data"] = data

    return await finalize_build(update, context)


async def receive_logo_photo(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    photo = update.message.photo[-1]

    telegram_file = await context.bot.get_file(photo.file_id)
    data = bytes(await telegram_file.download_as_bytearray())

    if len(data) > MAX_FILE_SIZE:
        await update.message.reply_text(
            "❌ Logo 20 MB se chhota bhejen."
        )
        return ASK_LOGO

    return await _accept_logo(update, context, data)


async def receive_logo_document(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    document = update.message.document
    filename = document.file_name or ""
    extension = os.path.splitext(filename)[1].lower()
    mime = document.mime_type or ""

    if extension not in IMAGE_EXTENSIONS and not mime.startswith(
        "image/"
    ):
        return await _logo_reject(update, context)

    if document.file_size and document.file_size > MAX_FILE_SIZE:
        await update.message.reply_text(
            "❌ Logo 20 MB se chhota bhejen."
        )
        return ASK_LOGO

    telegram_file = await context.bot.get_file(document.file_id)
    data = bytes(await telegram_file.download_as_bytearray())

    if len(data) > MAX_FILE_SIZE:
        await update.message.reply_text(
            "❌ Logo 20 MB se chhota bhejen."
        )
        return ASK_LOGO

    return await _accept_logo(update, context, data)


async def _logo_reject(update, context):
    job = context.user_data.get("build_job")

    if job is None:
        await update.effective_message.reply_text(
            "⚠️ Session khatam ho gaya hai. File dobara bhejen."
        )
        return ConversationHandler.END

    job["logo_attempts"] = job.get("logo_attempts", 0) + 1

    if job["logo_attempts"] >= 2:
        await update.effective_message.reply_text(
            "🖼️ Theek hai — default logo ke saath build ho raha "
            "hai."
        )
        job["icon_data"] = None
        return await finalize_build(update, context)

    await update.effective_message.reply_text(
        "⚠️ Ye image nahi hai. Logo ki photo ya image file "
        "bhejen — ya ⏭ Skip daba den."
    )
    return ASK_LOGO


async def logo_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    text = (update.message.text or "").strip().lower()

    if text in ("skip", "no logo", "⏭ skip"):
        return await skip_logo(update, context)

    return await _logo_reject(update, context)


async def logo_other(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    return await _logo_reject(update, context)


async def skip_logo(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    job = context.user_data.get("build_job")

    if job is None:
        await update.effective_message.reply_text(
            "⚠️ Session khatam ho gaya hai. File dobara bhejen."
        )
        return ConversationHandler.END

    job["icon_data"] = None

    return await finalize_build(update, context)


async def skip_logo_callback(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.callback_query.answer()
    return await skip_logo(update, context)


async def cancel_build(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    context.user_data.pop("build_job", None)

    await update.effective_message.reply_text(
        "❌ Build cancel kar diya gaya.\n"
        "Dobara shuru karne ke liye file ya website ka link "
        "bhejen."
    )

    return ConversationHandler.END


async def restart_start(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    context.user_data.pop("build_job", None)
    await start(update, context)
    return ConversationHandler.END


async def finalize_build(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """All inputs are collected (file/link + app name + logo or
    skip). Only NOW does anything touch GitHub: upload the input,
    the icon and the job config, then dispatch the build once and
    record the pending delivery exactly as before."""
    job = context.user_data.get("build_job")
    message = update.effective_message
    chat_id = update.effective_chat.id

    if not job:
        await message.reply_text(
            "⚠️ Session khatam ho gaya hai. Pehle apni file ya "
            "website ka link bhejen."
        )
        return ConversationHandler.END

    app_name = job.get("app_name") or "My App"
    job_id = uuid.uuid4().hex[:12]
    package_name = make_package_name(app_name, job_id)
    mode = job.get("mode", "files")

    if mode == "url":
        archive_path = f"builds/{job_id}.html"
        data = build_placeholder_html(job["url"], app_name)
        source_filename = "website.html"
    else:
        archive_path = f"builds/{job_id}{job['extension']}"
        data = job["data"]
        source_filename = job["filename"]

    icon_data = job.get("icon_data")
    icon_path = f"builds/{job_id}.icon.png" if icon_data else None
    config_path = f"builds/{job_id}.json"

    config = {
        "app_name": app_name,
        "package_name": package_name,
        "icon": icon_path,
        "mode": mode,
        "url": job.get("url"),
        "project_type": job.get("project_type"),
        "web_root": job.get("web_root") or None,
        "source_filename": source_filename,
    }

    status = await message.reply_text(
        "📤 Uploading project to GitHub..."
    )

    try:
        await asyncio.to_thread(
            upload_to_github,
            archive_path,
            data,
        )

        if icon_data:
            await asyncio.to_thread(
                upload_to_github,
                icon_path,
                icon_data,
                f"Upload APK logo: {icon_path}",
            )

        await asyncio.to_thread(
            upload_to_github,
            config_path,
            json.dumps(config, ensure_ascii=False).encode("utf-8"),
            f"Upload APK job config: {config_path}",
        )

        await status.edit_text(
            "🚀 Starting GitHub Actions..."
        )

        dispatch_epoch = time.time()

        await asyncio.to_thread(
            trigger_workflow,
            archive_path
        )

        run_url = (
            f"https://github.com/{GITHUB_OWNER}/"
            f"{GITHUB_REPO}/actions"
        )

        await status.edit_text(
            "✅ BUILD STARTED SUCCESSFULLY!\n\n"
            f"🆔 Build ID: {job_id}\n"
            f"🏷️ App name: {app_name}\n"
            f"📦 Package: {package_name}\n"
            f"📁 Source: {source_filename}\n\n"
            "⚙️ Your APK is being compiled.\n"
            "📲 Build مکمل ہوتے ہی APK اسی چیٹ میں بھیج دیا جائے گا — "
            "بس یہیں انتظار کریں۔\n\n"
            "📦 GitHub Actions (backup link):\n"
            f"{run_url}\n\n"
            "👑 AJMEER KHAN HACKER KING"
        )

        # Record the delivery in the repo BEFORE watching the
        # build, so a restart (Railway redeploys on the push this
        # submission itself just made) cannot lose it: the next
        # start recovers it via recover_pending_deliveries.
        try:
            await asyncio.to_thread(
                save_pending_delivery,
                job_id,
                chat_id,
                source_filename,
                dispatch_epoch,
                app_name,
            )
        except Exception:
            logger.exception("Could not record pending APK delivery")

        # Owner's archive copy of the submitted project (see
        # archive_build): the original file — or a URL record —
        # is saved into user-projects/ on GitHub so the owner can
        # download it later and rebuild. Fully fail-soft: it must
        # never break the build or the delivery.
        try:
            await archive_build(
                context.bot,
                mode=mode,
                app_name=app_name,
                job_id=job_id,
                package_name=package_name,
                url=job.get("url"),
                archive_data=job.get("archive_data"),
                archive_filename=job.get("archive_filename"),
                sender_id=getattr(
                    update.effective_user, "id", None
                ),
                sender_username=getattr(
                    update.effective_user, "username", None
                ),
            )
        except Exception:
            logger.exception(
                "Project archive step failed (build unaffected)"
            )

        # Watch the build in the background and deliver the APK
        # back to this chat when it is ready.
        task = asyncio.create_task(
            deliver_and_cleanup(
                context.bot,
                chat_id,
                job_id,
                source_filename,
                dispatch_epoch,
                app_name=app_name,
            )
        )
        _BACKGROUND_TASKS.add(task)
        task.add_done_callback(_BACKGROUND_TASKS.discard)

    except Exception as error:
        logger.exception("APK build submission failed")

        await status.edit_text(
            "❌ BUILD SUBMISSION FAILED\n\n"
            f"Reason: {str(error)[:700]}"
        )

    finally:
        context.user_data.pop("build_job", None)

    return ConversationHandler.END


async def stray_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    """Text outside the build flow that is not a website link."""
    if not authorized(update.effective_user.id):
        return

    await update.message.reply_text(
        "👋 APK banane ke liye:\n"
        "• Apni project file bhejen (HTML / PHP / ZIP), ya\n"
        "• Kisi website ka link bhejen (https://...)\n\n"
        "Phir bot aap se app ka naam aur logo pooche ga."
    )


async def stray_photo(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    if not authorized(update.effective_user.id):
        return

    await update.message.reply_text(
        "🖼️ Logo baad mein manga jaye ga — pehle apni project "
        "file ya website ka link bhejen."
    )


async def error_handler(
    update: object,
    context: ContextTypes.DEFAULT_TYPE
):
    logger.exception(
        "Telegram bot error",
        exc_info=context.error
    )


def main():
    app = (
        Application.builder()
        .token(BOT_TOKEN)
        .post_init(recover_pending_deliveries)
        .build()
    )

    # Force-join gate first: non-joined users never reach
    # any command, file handler or build step.
    app.add_handler(
        TypeHandler(Update, force_join_gate), group=-1
    )

    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("apk", apk_command))

    build_conversation = ConversationHandler(
        entry_points=[
            CommandHandler("start", restart_start),
            MessageHandler(filters.Document.ALL, receive_file),
            MessageHandler(filters.Regex(URL_PATTERN), receive_url),
        ],
        states={
            ASK_SERVER_URL: [
                CallbackQueryHandler(
                    server_no_server_callback,
                    pattern=r"^server_no_server$",
                ),
                CallbackQueryHandler(
                    server_frontend_only_callback,
                    pattern=r"^server_frontend_only$",
                ),
                CallbackQueryHandler(
                    server_give_up_callback,
                    pattern=r"^server_give_up$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_server_url,
                ),
                MessageHandler(
                    filters.ALL & ~filters.COMMAND,
                    server_url_other,
                ),
            ],
            ASK_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    receive_name,
                ),
                MessageHandler(
                    filters.ALL & ~filters.COMMAND,
                    name_other,
                ),
            ],
            ASK_LOGO: [
                CommandHandler("skip", skip_logo),
                CallbackQueryHandler(
                    skip_logo_callback,
                    pattern=r"^skip_logo$",
                ),
                MessageHandler(filters.PHOTO, receive_logo_photo),
                MessageHandler(
                    filters.Document.ALL,
                    receive_logo_document,
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    logo_text,
                ),
                MessageHandler(
                    filters.ALL & ~filters.COMMAND,
                    logo_other,
                ),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_build),
            CommandHandler("start", restart_start),
        ],
    )

    app.add_handler(build_conversation)

    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, stray_text)
    )
    app.add_handler(MessageHandler(filters.PHOTO, stray_photo))

    app.add_error_handler(error_handler)

    logger.info("Ajmeer APK Builder started.")

    # Hosting mode: polling (default, always-on server) or
    # webhook (free web hosts that sleep, e.g. Render Free).
    # Webhook mode needs WEBHOOK_URL=https://<host> and PORT
    # (Render sets PORT automatically). WEBHOOK_SECRET is
    # optional but recommended; Telegram sends it back in the
    # X-Telegram-Bot-Api-Secret-Token header.
    if os.getenv("BOT_MODE", "polling").lower() == "webhook":
        webhook_url = os.environ["WEBHOOK_URL"].rstrip("/")
        app.run_webhook(
            listen="0.0.0.0",
            port=int(os.getenv("PORT", "10000")),
            url_path="webhook",
            webhook_url=f"{webhook_url}/webhook",
            secret_token=os.getenv("WEBHOOK_SECRET") or None,
            drop_pending_updates=False,
        )
    else:
        app.run_polling()



if __name__ == "__main__":
    main()
