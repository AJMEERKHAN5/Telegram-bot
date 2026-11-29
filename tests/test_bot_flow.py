"""Mocked tests for the bot.py branding conversation flow.

Run with a Python that has python-telegram-bot installed:
    python3 tests/test_bot_flow.py

No network and no real tokens: GitHub helpers are monkeypatched
with recorders, Telegram objects are small fakes.
"""

import asyncio
import io
import json
import os
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("GITHUB_TOKEN", "test-token")
os.environ.setdefault("GITHUB_OWNER", "AJMEERKHAN5")
os.environ.setdefault("GITHUB_REPO", "Telegram-bot")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
from telegram.ext import ConversationHandler  # noqa: E402

END = ConversationHandler.END

passed = 0
failed = 0


def check(label, condition):
    global passed, failed

    if condition:
        passed += 1
        print(f"  PASS {label}")
    else:
        failed += 1
        print(f"  FAIL {label}")


# ---------------- fakes ----------------


class FakeFile:
    def __init__(self, data):
        self._data = data

    async def download_as_bytearray(self):
        return bytearray(self._data)


class FakeBot:
    def __init__(self, files=None):
        self._files = files or {}

    async def get_file(self, file_id):
        return FakeFile(self._files[file_id])


class FakeStatus:
    def __init__(self, text):
        self.text = text
        self.edits = []

    async def edit_text(self, text, **kwargs):
        self.edits.append(text)
        self.text = text


class FakeMessage:
    def __init__(self, text=None, document=None, photo=None):
        self.text = text
        self.document = document
        self.photo = photo
        self.chat_id = 555
        self.replies = []
        self.statuses = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        status = FakeStatus(text)
        self.statuses.append(status)
        return status


class FakeCallbackQuery:
    def __init__(self, message):
        self.message = message
        self.answered = False

    async def answer(self):
        self.answered = True


class FakeUpdate:
    def __init__(self, message=None, callback_query=None):
        self.message = message
        self.callback_query = callback_query
        self.effective_user = SimpleNamespace(id=42)

    @property
    def effective_message(self):
        if self.callback_query is not None:
            return self.callback_query.message
        return self.message

    @property
    def effective_chat(self):
        return SimpleNamespace(id=555)


def make_context(files=None):
    return SimpleNamespace(user_data={}, bot=FakeBot(files))


def make_document(name, size=100, file_id="doc1", mime=None):
    return SimpleNamespace(
        file_name=name,
        file_size=size,
        file_id=file_id,
        mime_type=mime,
    )


def make_zip(members):
    buffer = io.BytesIO()

    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)

    return buffer.getvalue()


# ---------------- github recorders ----------------

CALLS = []


def install_recorders():
    CALLS.clear()

    def fake_upload(path, content, message=None):
        CALLS.append(("upload", path, bytes(content)))
        return {}

    def fake_trigger(archive_path):
        CALLS.append(("dispatch", archive_path, None))

    def fake_pending(job_id, chat_id, filename, epoch, app_name=None):
        CALLS.append(("pending", job_id, app_name))
        return {}

    async def fake_deliver(*args, **kwargs):
        CALLS.append(("deliver", args, kwargs))

    bot.upload_to_github = fake_upload
    bot.trigger_workflow = fake_trigger
    bot.save_pending_delivery = fake_pending
    bot.deliver_and_cleanup = fake_deliver


def call_kinds():
    return [kind for kind, _, _ in CALLS]


def uploaded_config():
    for kind, path, content in CALLS:
        if kind == "upload" and path.endswith(".json"):
            return json.loads(content.decode("utf-8"))
    return None


# ---------------- pure helper tests ----------------


def test_sanitize():
    print("sanitize_app_name")
    check("collapse whitespace", bot.sanitize_app_name("  My   Cool\tApp \n") == "My Cool App")
    check("empty string", bot.sanitize_app_name("") == "")
    check("only spaces", bot.sanitize_app_name("   ") == "")
    check("control chars stripped", bot.sanitize_app_name("A\x00B\x7fC") == "ABC")
    check("separator control collapses", bot.sanitize_app_name("A\x1fB") == "A B")
    check("capped at 40", len(bot.sanitize_app_name("X" * 50)) == 40)
    check("none input", bot.sanitize_app_name(None) == "")


def test_make_package_name():
    print("make_package_name")
    first = bot.make_package_name("My App", "aaaaaaaaaaaa")
    second = bot.make_package_name("My App", "bbbbbbbbbbbb")
    check("same name, different jobs -> unique", first != second)
    check(
        "shape is com.ajmeer.<slug>.b<job>",
        first == "com.ajmeer.my_app.baaaaaaaaaaaa",
    )
    check(
        "urdu-only name falls back to 'app' slug",
        bot.make_package_name("میری ایپ", "5bd5bbb0aac0")
        == "com.ajmeer.app.b5bd5bbb0aac0",
    )
    check(
        "digit-leading name gets letter prefix",
        bot.make_package_name("123 Go!", "5bd5bbb0aac0")
        == "com.ajmeer.app_123_go.b5bd5bbb0aac0",
    )
    check(
        "symbols-only name falls back",
        bot.make_package_name("!!!", "5bd5bbb0aac0")
        == "com.ajmeer.app.b5bd5bbb0aac0",
    )
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789._")
    check(
        "only package-safe characters",
        all(
            set(bot.make_package_name(name, "5bd5bbb0aac0"))
            <= allowed
            for name in ("My Test App", "میری ایپ", "A B\tC", "X" * 60)
        ),
    )
    check(
        "bot and branding derive identical names",
        bot.make_package_name("My Test App", "abc123def456")
        == "com.ajmeer.my_test_app.babc123def456",
    )


def test_extract_url():
    print("extract_url")
    check("https ok", bot.extract_url("https://example.com") == "https://example.com")
    check(
        "http with path/query",
        bot.extract_url("http://sub.example.co.uk/a?b=1") == "http://sub.example.co.uk/a?b=1",
    )
    check("localhost ok", bot.extract_url("https://localhost:8080") == "https://localhost:8080")
    check("bare domain rejected", bot.extract_url("example.com") is None)
    check("sentence rejected", bot.extract_url("visit https://x.com now") is None)
    check("ftp rejected", bot.extract_url("ftp://example.com") is None)
    check("no host rejected", bot.extract_url("https://") is None)
    check("filename is not a url", bot.extract_url("index.html") is None)
    check("plain text rejected", bot.extract_url("My App") is None)
    check(
        "URL_PATTERN does not match filename",
        bot.URL_PATTERN.match("index.html") is None,
    )


def test_detect_project():
    print("detect_project")
    check(
        "static root",
        bot.detect_project(["index.html", "style.css"]) == ("static", "", True),
    )
    check(
        "static in folder",
        bot.detect_project(["mysite/index.html", "mysite/a.css"]) == ("static", "mysite", True),
    )
    check(
        "php project",
        bot.detect_project(["index.php", "db.php"]) == ("php", "", True),
    )
    check(
        "node with frontend",
        bot.detect_project(["package.json", "server.js", "public/index.html"]) == ("node", "public", True),
    )
    check(
        "python with templates",
        bot.detect_project(["app.py", "requirements.txt", "templates/index.html"]) == ("python", "templates", True),
    )
    check(
        "python server only",
        bot.detect_project(["app.py", "requirements.txt"]) == ("python", None, False),
    )
    check(
        "node server only",
        bot.detect_project(["server.js", "package.json"]) == ("node", None, False),
    )
    check("empty listing", bot.detect_project([]) == ("empty", None, False))
    check(
        "no web content",
        bot.detect_project(["readme.txt", "logo.png"]) == ("empty", None, False),
    )
    check(
        "composer php in src",
        bot.detect_project(["composer.json", "src/index.php"]) == ("php", "src", True),
    )
    check(
        "root index beats nested",
        bot.detect_project(["index.html", "sub/index.html"]) == ("static", "", True),
    )


def test_placeholder():
    print("build_placeholder_html")
    html = bot.build_placeholder_html("https://example.com/?a=1&b=2", "My App").decode("utf-8")
    check("url escaped in placeholder", "a=1&amp;b=2" in html)
    check("title present", "<title>My App</title>" in html)


# ---------------- flow tests ----------------


async def test_files_flow_with_photo_logo():
    print("flow: file -> name -> photo logo")
    install_recorders()

    html = b"<html><body>hi</body></html>"
    context = make_context({"doc1": html, "photo1": b"\xff\xd8fake-jpeg"})

    message = FakeMessage(document=make_document("site.html", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("file accepted -> ASK_NAME", state == bot.ASK_NAME)
    check("no github calls after file", CALLS == [])

    message = FakeMessage(text="  My   Test App ")
    state = await bot.receive_name(FakeUpdate(message), context)
    check("name accepted -> ASK_LOGO", state == bot.ASK_LOGO)
    check("name sanitized in stash", context.user_data["build_job"]["app_name"] == "My Test App")
    check("still no github calls after name", CALLS == [])

    photo = [SimpleNamespace(file_id="photo1")]
    message = FakeMessage(photo=photo)
    state = await bot.receive_logo_photo(FakeUpdate(message), context)
    await asyncio.sleep(0.05)
    check("photo logo -> END (finalized)", state == END)
    check(
        "github order input<icon<config<dispatch<pending<deliver",
        call_kinds()
        == ["upload", "upload", "upload", "dispatch", "pending", "deliver"],
    )
    paths = [path for kind, path, _ in CALLS if kind == "upload"]
    check("input uploaded first", paths[0].startswith("builds/") and paths[0].endswith(".html"))
    check("icon uploaded second", paths[1].endswith(".icon.png"))
    check("config uploaded third", paths[2].endswith(".json"))
    config = uploaded_config()
    check("config app_name", config["app_name"] == "My Test App")
    check(
        "config package_name unique per build",
        config["package_name"].startswith(
            "com.ajmeer.my_test_app.b"
        )
        and len(config["package_name"].rsplit(".b", 1)[-1]) == 12,
    )
    check("config mode files", config["mode"] == "files")
    check("config icon path", config["icon"] == paths[1])
    check("config project type", config["project_type"] == "static")
    check("stash cleaned after finalize", "build_job" not in context.user_data)


async def test_skip_via_callback():
    print("flow: skip logo via button")
    install_recorders()

    context = make_context({"doc1": b"<html></html>"})
    message = FakeMessage(document=make_document("a.html", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    message = FakeMessage(text="Skip App")
    await bot.receive_name(FakeUpdate(message), context)

    button_message = FakeMessage()
    query = FakeCallbackQuery(button_message)
    state = await bot.skip_logo_callback(FakeUpdate(callback_query=query), context)
    await asyncio.sleep(0.05)
    check("callback answered", query.answered)
    check("skip -> END", state == END)
    check(
        "no icon upload on skip",
        call_kinds() == ["upload", "upload", "dispatch", "pending", "deliver"],
    )
    config = uploaded_config()
    check("config icon is null on skip", config["icon"] is None)


async def test_non_image_reask_then_default():
    print("flow: non-image logo twice -> default icon")
    install_recorders()

    context = make_context({"doc1": b"<html></html>", "doc2": b"zipdata"})
    message = FakeMessage(document=make_document("a.html", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    message = FakeMessage(text="Reask App")
    await bot.receive_name(FakeUpdate(message), context)

    message = FakeMessage(
        document=make_document("notes.zip", file_id="doc2", mime="application/zip")
    )
    state = await bot.receive_logo_document(FakeUpdate(message), context)
    check("first non-image -> re-ask (ASK_LOGO)", state == bot.ASK_LOGO)
    check("no github calls during re-ask", CALLS == [])

    message = FakeMessage(text="here is my logo")
    state = await bot.logo_text(FakeUpdate(message), context)
    await asyncio.sleep(0.05)
    check("second non-image -> finalize with default icon", state == END)
    config = uploaded_config()
    check("config icon null after rejects", config is not None and config["icon"] is None)


async def test_logo_document_image():
    print("flow: logo as image document")
    install_recorders()

    context = make_context({"doc1": b"<html></html>", "img1": b"\x89PNG\r\n"})
    message = FakeMessage(document=make_document("a.html", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    message = FakeMessage(text="Doc Logo App")
    await bot.receive_name(FakeUpdate(message), context)

    message = FakeMessage(
        document=make_document("logo.png", file_id="img1", mime="image/png")
    )
    state = await bot.receive_logo_document(FakeUpdate(message), context)
    await asyncio.sleep(0.05)
    check("image document accepted -> END", state == END)
    paths = [path for kind, path, _ in CALLS if kind == "upload"]
    check("icon uploaded", any(p.endswith(".icon.png") for p in paths))


async def test_url_flow():
    print("flow: website URL -> name -> skip")
    install_recorders()

    context = make_context()
    message = FakeMessage(text="https://example.com/shop")
    state = await bot.receive_url(FakeUpdate(message), context)
    check("url accepted -> ASK_NAME", state == bot.ASK_NAME)
    check("url stash mode", context.user_data["build_job"]["mode"] == "url")
    check("no github calls after url", CALLS == [])

    message = FakeMessage(text="not a url at all")
    fresh = make_context()
    state = await bot.receive_url(FakeUpdate(message), fresh)
    check("non-url text does not start url mode", state == END and "build_job" not in fresh.user_data)

    message = FakeMessage(text="My Site")
    state = await bot.receive_name(FakeUpdate(message), context)
    check("name -> ASK_LOGO", state == bot.ASK_LOGO)

    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    check("skip -> END", state == END)
    config = uploaded_config()
    check("config mode url", config["mode"] == "url")
    check("config url recorded", config["url"] == "https://example.com/shop")
    uploads = {path: content for kind, path, content in CALLS if kind == "upload"}
    html_uploads = [c for p, c in uploads.items() if p.endswith(".html")]
    check(
        "placeholder html carries the url",
        html_uploads and b"https://example.com/shop" in html_uploads[0],
    )


async def test_server_only_zip_rejected():
    print("flow: server-only ZIP rejected honestly")
    install_recorders()

    data = make_zip({"app.py": "print('hi')", "requirements.txt": "flask"})
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("backend.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("server-only zip -> END (no conversation)", state == END)
    check("no stash kept", "build_job" not in context.user_data)
    check("no github calls", CALLS == [])
    edits = message.statuses[0].edits if message.statuses else []
    check(
        "user told clearly in chat",
        any("STANDALONE APP NAHI BAN SAKTA" in e for e in edits),
    )


async def test_project_zip_detection_in_flow():
    print("flow: node project ZIP")
    install_recorders()

    data = make_zip(
        {
            "package.json": "{}",
            "server.js": "// server",
            "public/index.html": "<html></html>",
        }
    )
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("proj.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("project zip -> ASK_NAME", state == bot.ASK_NAME)
    job = context.user_data["build_job"]
    check("detected node", job["project_type"] == "node")
    check("detected web_root public", job["web_root"] == "public")

    message = FakeMessage(text="Node App")
    await bot.receive_name(FakeUpdate(message), context)
    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    config = uploaded_config()
    check("config carries web_root", config["web_root"] == "public")
    check("config carries project_type", config["project_type"] == "node")


async def test_empty_name_reask():
    print("flow: empty name re-ask")
    install_recorders()

    context = make_context({"doc1": b"<html></html>"})
    message = FakeMessage(document=make_document("a.html", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    message = FakeMessage(text="   ")
    state = await bot.receive_name(FakeUpdate(message), context)
    check("blank name -> stay in ASK_NAME", state == bot.ASK_NAME)
    check("app_name not set", "app_name" not in context.user_data["build_job"])
    check("no github calls", CALLS == [])


async def run_flow_tests():
    await test_files_flow_with_photo_logo()
    await test_skip_via_callback()
    await test_non_image_reask_then_default()
    await test_logo_document_image()
    await test_url_flow()
    await test_server_only_zip_rejected()
    await test_project_zip_detection_in_flow()
    await test_empty_name_reask()


def main():
    test_sanitize()
    test_make_package_name()
    test_extract_url()
    test_detect_project()
    test_placeholder()
    asyncio.run(run_flow_tests())

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
