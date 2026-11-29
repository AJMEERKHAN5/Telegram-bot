
import os
import io
import json
import time
import uuid
import base64
import zipfile
import logging
import asyncio
import datetime
import urllib.request
import urllib.error

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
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

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)

logger = logging.getLogger(__name__)


def authorized(user_id):
    return not ALLOWED_USERS or user_id in ALLOWED_USERS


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


def upload_to_github(path, content):
    encoded = base64.b64encode(content).decode("ascii")

    endpoint = (
        f"/repos/{GITHUB_OWNER}/{GITHUB_REPO}"
        f"/contents/{path}"
    )

    return github_request(
        "PUT",
        endpoint,
        {
            "message": f"Upload APK build input: {path}",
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


def save_pending_delivery(job_id, chat_id, filename, dispatch_epoch):
    """Record a pending APK delivery in the repo so it survives a
    bot restart (see PENDING_DIR note above)."""
    payload = {
        "job_id": job_id,
        "chat_id": chat_id,
        "filename": filename,
        "dispatch_epoch": dispatch_epoch,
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
                }
            )
        except Exception:
            logger.exception(
                "Could not read pending delivery %s", item.get("path")
            )

    return jobs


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


async def deliver_apk(bot, chat_id, job_id, filename, dispatch_epoch):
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

        base_name = os.path.splitext(filename)[0]
        base_name = "".join(
            char if char.isalnum() or char in "-_" else "_"
            for char in base_name
        ).strip("_") or "app"
        apk_filename = f"{base_name}.apk"

        # 8. Send the APK directly in this chat.
        await bot.send_document(
            chat_id=chat_id,
            document=io.BytesIO(apk_bytes),
            filename=apk_filename,
            caption=(
                "📱 Your APK is ready!\n"
                f"🆔 Build ID: {job_id}\n\n"
                "👑 AJMEER KHAN HACKER KING"
            ),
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


async def deliver_and_cleanup(bot, chat_id, job_id, filename, dispatch_epoch):
    """Deliver the APK, then remove its pending-delivery record so
    a later restart does not deliver it a second time."""
    try:
        await deliver_apk(bot, chat_id, job_id, filename, dispatch_epoch)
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


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🚀 AJMEER KHAN HACKER KING\n\n"
        "Welcome to Automatic APK Builder!\n\n"
        "📤 Send an HTML, PHP or ZIP project.\n"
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
        "Supported files:\n"
        "• .html\n"
        "• .php\n"
        "• .zip\n\n"
        "For a ZIP project, include index.html.\n"
        "PHP needs a hosted PHP server to execute.\n\n"
        "Maximum upload: 20 MB."
    )


async def apk_command(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    await update.message.reply_text(
        "⚡ AUTOMATIC APK BUILDER\n\n"
        "1. Upload your website file.\n"
        "2. Wait here while GitHub Actions builds.\n"
        "3. The finished APK is sent back to you in this chat.\n"
        "4. Download it and install.\n\n"
        "Supported: HTML / PHP / ZIP."
    )


async def process_file(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    user = update.effective_user
    message = update.message

    if not authorized(user.id):
        await message.reply_text("⛔ You are not authorized.")
        return

    document = message.document

    if not document:
        return

    filename = document.file_name or "website.html"
    extension = os.path.splitext(filename)[1].lower()

    if extension not in (".html", ".php", ".zip"):
        await message.reply_text(
            "❌ Unsupported file.\n"
            "Upload HTML, PHP or ZIP."
        )
        return

    if document.file_size and document.file_size > MAX_FILE_SIZE:
        await message.reply_text("❌ Maximum file size is 20 MB.")
        return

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

        job_id = uuid.uuid4().hex[:12]

        safe_extension = extension
        archive_path = f"builds/{job_id}{safe_extension}"

        await status.edit_text(
            "📤 Uploading project to GitHub..."
        )

        await asyncio.to_thread(
            upload_to_github,
            archive_path,
            data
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
            f"📁 File: {filename}\n\n"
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
                message.chat_id,
                filename,
                dispatch_epoch,
            )
        except Exception:
            logger.exception("Could not record pending APK delivery")

        # Watch the build in the background and deliver the APK
        # back to this chat when it is ready.
        task = asyncio.create_task(
            deliver_and_cleanup(
                context.bot,
                message.chat_id,
                job_id,
                filename,
                dispatch_epoch,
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

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("help", help_command))
    app.add_handler(CommandHandler("apk", apk_command))

    app.add_handler(
        MessageHandler(
            filters.Document.ALL,
            process_file
        )
    )

    app.add_error_handler(error_handler)

    logger.info("Ajmeer APK Builder started.")

    app.run_polling()


if __name__ == "__main__":
    main()
