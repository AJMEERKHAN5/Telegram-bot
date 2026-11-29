"""Mocked tests for the bot.py branding conversation flow.

Run with a Python that has python-telegram-bot installed:
    python3 tests/test_bot_flow.py

No network and no real tokens: GitHub helpers are monkeypatched
with recorders, Telegram objects are small fakes.
"""

import asyncio
import base64
import datetime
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

# The flow recorders replace these with fakes; the dedicated
# archive tests restore the real ones.
REAL_ARCHIVE_BUILD = bot.archive_build
REAL_UPLOAD_TO_GITHUB = bot.upload_to_github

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
        self.markups = []

    async def edit_text(self, text, **kwargs):
        self.edits.append(text)
        self.markups.append(kwargs.get("reply_markup"))
        self.text = text


class FakeMessage:
    def __init__(self, text=None, document=None, photo=None):
        self.text = text
        self.document = document
        self.photo = photo
        self.chat_id = 555
        self.replies = []
        self.reply_markups = []
        self.statuses = []

    async def reply_text(self, text, **kwargs):
        self.replies.append(text)
        self.reply_markups.append(kwargs.get("reply_markup"))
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

    async def fake_archive(bot_, **kwargs):
        CALLS.append(("archive", kwargs.get("job_id"), kwargs))

    bot.upload_to_github = fake_upload
    bot.trigger_workflow = fake_trigger
    bot.save_pending_delivery = fake_pending
    bot.deliver_and_cleanup = fake_deliver
    bot.archive_build = fake_archive


def call_kinds():
    return [kind for kind, _, _ in CALLS]


def button_data(markup):
    if markup is None:
        return []

    return [
        button.callback_data
        for row in markup.inline_keyboard
        for button in row
    ]


def uploaded_config():
    for kind, path, content in CALLS:
        if kind == "upload" and path.endswith(".json"):
            return json.loads(content.decode("utf-8"))
    return None


def archived_call():
    for kind, _, payload in CALLS:
        if kind == "archive":
            return payload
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


def test_server_helpers():
    print("server-type helpers")
    check("php single file", bot.project_server_types(["index.php"]) == ("php",))
    check(
        "php uppercase extension",
        bot.project_server_types(["SRC/INDEX.PHP"]) == ("php",),
    )
    check(
        "python via .py",
        bot.project_server_types(["app.py", "templates/index.html"]) == ("python",),
    )
    check(
        "python via requirements.txt",
        bot.project_server_types(["requirements.txt", "main.py"]) == ("python",),
    )
    check(
        "node via package.json",
        bot.project_server_types(["package.json", "server.js"]) == ("node",),
    )
    check(
        "all three, stable order",
        bot.project_server_types(
            ["package.json", "app.py", "index.php", "index.html"]
        )
        == ("php", "python", "node"),
    )
    check(
        "php not masked by node marker",
        bot.project_server_types(["package.json", "api.php"]) == ("php", "node"),
    )
    check(
        "static project has no server types",
        bot.project_server_types(["index.html", "style.css", "app.js"]) == (),
    )
    check(
        "php substring is not a marker",
        bot.project_server_types(["notes.php.txt"]) == (),
    )
    check(
        "label joins types",
        bot.server_type_label(("php", "python", "node"))
        == "PHP + Python + Node.js",
    )
    check(
        "frontend html counts",
        bot.project_has_static_frontend(["index.php", "index.html"]) is True,
    )
    check(
        "css alone is not a frontend",
        bot.project_has_static_frontend(["index.php", "s.css"]) is False,
    )
    check(
        "server js is not a frontend",
        bot.project_has_static_frontend(
            ["package.json", "server.js"], ("node",)
        )
        is False,
    )
    check(
        "page under web root is a frontend",
        bot.project_has_static_frontend(
            ["package.json", "server.js", "public/index.html"],
            ("node",),
            "public",
        )
        is True,
    )
    check(
        "no frontend in php-only",
        bot.project_has_static_frontend(["index.php", "db.php"]) is False,
    )
    check(
        "zip entry names skip directories",
        bot.zip_entry_names(make_zip({"a/index.php": "x", "b/": ""}))
        == ["a/index.php"],
    )

    stripped = bot.strip_server_files_from_zip(
        make_zip(
            {
                "index.php": "<?php",
                "lib.PHP": "y",
                "index.html": "<html>",
                "css/s.css": "x",
            }
        ),
        ("php",),
    )
    check(
        "strip removes php (any case)",
        bot.zip_entry_names(stripped) == ["index.html", "css/s.css"],
    )
    with zipfile.ZipFile(io.BytesIO(stripped)) as archive:
        check(
            "strip keeps other bytes intact",
            archive.read("index.html") == b"<html>",
        )

    stripped = bot.strip_server_files_from_zip(
        make_zip(
            {
                "app.py": "x",
                "requirements.txt": "flask",
                "templates/index.html": "<html>",
            }
        ),
        ("python",),
    )
    check(
        "strip removes python backend",
        bot.zip_entry_names(stripped) == ["templates/index.html"],
    )

    stripped = bot.strip_server_files_from_zip(
        make_zip(
            {
                "package.json": "{}",
                "server.js": "// backend",
                "public/index.html": "<html>",
                "public/app.js": "// frontend",
            }
        ),
        ("node",),
        web_root="public",
    )
    check(
        "strip removes node backend outside web root",
        bot.zip_entry_names(stripped)
        == ["public/index.html", "public/app.js"],
    )

    stripped = bot.strip_server_files_from_zip(
        make_zip(
            {
                "package.json": "{}",
                "server.js": "// backend",
                "app.js": "// frontend",
                "index.html": "<html>",
            }
        ),
        ("node",),
        web_root="",
    )
    check(
        "strip at root drops only server entrypoints",
        bot.zip_entry_names(stripped) == ["app.js", "index.html"],
    )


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
        "github order input<icon<config<dispatch<pending<archive<deliver",
        call_kinds()
        == [
            "upload", "upload", "upload",
            "dispatch", "pending", "archive", "deliver",
        ],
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
    archived = archived_call()
    check("archive step ran", archived is not None)
    check(
        "archive got the submitted file bytes",
        archived["archive_data"] == html,
    )
    check(
        "archive got the original filename",
        archived["archive_filename"] == "site.html",
    )
    check("archive got the sender id", archived["sender_id"] == 42)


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
        call_kinds()
        == [
            "upload", "upload",
            "dispatch", "pending", "archive", "deliver",
        ],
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
    archived = archived_call()
    check(
        "url job archived as a record (no file bytes)",
        archived is not None and archived["archive_data"] is None,
    )
    check(
        "url record carries the url",
        archived["url"] == "https://example.com/shop",
    )
    uploads = {path: content for kind, path, content in CALLS if kind == "upload"}
    html_uploads = [c for p, c in uploads.items() if p.endswith(".html")]
    check(
        "placeholder html carries the url",
        html_uploads and b"https://example.com/shop" in html_uploads[0],
    )


async def test_python_server_only_branch():
    print("flow: python server-only ZIP -> hosting branch")
    install_recorders()

    data = make_zip({"app.py": "print('hi')", "requirements.txt": "flask"})
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("backend.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("python server-only zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    job = context.user_data["build_job"]
    check("server types recorded", job["server_types"] == ["python"])
    check("no static frontend", job["has_static_frontend"] is False)
    check("no github calls", CALLS == [])
    edits = message.statuses[0].edits if message.statuses else []
    check(
        "hosting explained in chat",
        any("PROJECT MIL GAYA" in e for e in edits),
    )
    check(
        "no-server button offered",
        button_data(message.statuses[0].markups[0]) == ["server_no_server"],
    )

    # No server -> free Python hosting guidance, no build.
    button_message = FakeMessage()
    query = FakeCallbackQuery(button_message)
    state = await bot.server_no_server_callback(
        FakeUpdate(callback_query=query), context
    )
    check("no-server -> END", state == END)
    check("no dispatch after guidance", CALLS == [])
    check("stash dropped", "build_job" not in context.user_data)
    check(
        "python hosting options named",
        any("PythonAnywhere" in r for r in button_message.replies),
    )


async def test_project_zip_detection_in_flow():
    print("flow: node project ZIP -> hosting branch -> URL build")
    install_recorders()
    bot.check_url_reachable = lambda url, timeout=8: True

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
    check("project zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    job = context.user_data["build_job"]
    check("detected node", job["project_type"] == "node")
    check("detected web_root public", job["web_root"] == "public")

    message = FakeMessage(text="https://node-app.example.com")
    state = await bot.receive_server_url(FakeUpdate(message), context)
    check("hosting url -> ASK_NAME", state == bot.ASK_NAME)

    message = FakeMessage(text="Node App")
    await bot.receive_name(FakeUpdate(message), context)
    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    config = uploaded_config()
    check("config mode url", config["mode"] == "url")
    check("config url recorded", config["url"] == "https://node-app.example.com")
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


async def test_php_single_file_url_flow():
    print("flow: single .php -> hosting URL -> url build")
    install_recorders()
    bot.check_url_reachable = lambda url, timeout=8: True

    context = make_context({"doc1": b"<?php echo 'hi';"})
    message = FakeMessage(document=make_document("index.php", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("php file -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    check("no github calls after php file", CALLS == [])
    job = context.user_data["build_job"]
    check("php job server types", job["server_types"] == ["php"])
    check("php job has no static frontend", job["has_static_frontend"] is False)
    check(
        "no-server button offered",
        button_data(message.statuses[0].markups[0]) == ["server_no_server"],
    )
    edits = message.statuses[0].edits
    check(
        "hosting explained in chat",
        any("PROJECT MIL GAYA" in e for e in edits),
    )

    message = FakeMessage(text="ye link nahi hai")
    state = await bot.receive_server_url(FakeUpdate(message), context)
    check("invalid url -> re-ask", state == bot.ASK_SERVER_URL)
    check("still no github calls", CALLS == [])

    message = FakeMessage(text="https://myphp.example.com")
    state = await bot.receive_server_url(FakeUpdate(message), context)
    check("valid url -> ASK_NAME", state == bot.ASK_NAME)
    job = context.user_data["build_job"]
    check("job converted to url mode", job["mode"] == "url")
    check("job url recorded", job["url"] == "https://myphp.example.com")

    message = FakeMessage(text="PHP Shop")
    state = await bot.receive_name(FakeUpdate(message), context)
    check("name -> ASK_LOGO", state == bot.ASK_LOGO)

    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    check("skip -> END", state == END)
    config = uploaded_config()
    check("config mode url", config["mode"] == "url")
    check("config url recorded", config["url"] == "https://myphp.example.com")
    check("config project type php", config["project_type"] == "php")
    archived = archived_call()
    check(
        "php file archived despite url conversion",
        archived["archive_data"] == b"<?php echo 'hi';",
    )
    check(
        "php archive filename kept",
        archived["archive_filename"] == "index.php",
    )
    check(
        "archive also carries the hosting url",
        archived["url"] == "https://myphp.example.com",
    )
    uploads = {path: content for kind, path, content in CALLS if kind == "upload"}
    html_uploads = [c for p, c in uploads.items() if p.endswith(".html")]
    check(
        "placeholder html carries the url",
        html_uploads and b"https://myphp.example.com" in html_uploads[0],
    )


async def test_php_url_unreachable_reask():
    print("flow: php hosting URL unreachable -> re-ask")
    install_recorders()
    bot.check_url_reachable = lambda url, timeout=8: False

    context = make_context({"doc1": b"<?php"})
    message = FakeMessage(document=make_document("site.php", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    message = FakeMessage(text="https://dead.example.com")
    state = await bot.receive_server_url(FakeUpdate(message), context)
    check("unreachable url -> re-ask", state == bot.ASK_SERVER_URL)
    check("no github calls for dead link", CALLS == [])
    check(
        "job not converted",
        context.user_data["build_job"]["mode"] == "files",
    )


async def test_php_only_zip_no_server():
    print("flow: php-only ZIP -> no server -> hosting advice")
    install_recorders()

    data = make_zip({"index.php": "<?php", "db.php": "<?php"})
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("shop.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("php zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)

    button_message = FakeMessage()
    query = FakeCallbackQuery(button_message)
    state = await bot.server_no_server_callback(
        FakeUpdate(callback_query=query), context
    )
    check("no-server php-only -> END", state == END)
    check("no dispatch", CALLS == [])
    check("stash dropped", "build_job" not in context.user_data)
    check(
        "free php hosting named",
        any(
            "InfinityFree" in r and "AwardSpace" in r
            for r in button_message.replies
        ),
    )


async def test_php_mixed_frontend_only():
    print("flow: mixed php+html ZIP -> frontend-only build")
    install_recorders()

    data = make_zip(
        {
            "index.php": "<?php echo 1;",
            "index.html": "<html>front</html>",
            "style.css": "body{}",
            "admin/panel.php": "<?php",
        }
    )
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("mixed.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("mixed zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    check(
        "static frontend detected",
        context.user_data["build_job"]["has_static_frontend"] is True,
    )

    button_message = FakeMessage()
    query = FakeCallbackQuery(button_message)
    state = await bot.server_no_server_callback(
        FakeUpdate(callback_query=query), context
    )
    check("frontend exists -> confirm offered", state == bot.ASK_SERVER_URL)
    check(
        "explicit warning shown",
        any("KAAM NAHI" in r for r in button_message.replies),
    )
    check(
        "confirm buttons offered",
        set(button_data(button_message.reply_markups[0]))
        == {"server_frontend_only", "server_give_up"},
    )

    state = await bot.server_frontend_only_callback(
        FakeUpdate(callback_query=FakeCallbackQuery(FakeMessage())),
        context,
    )
    check("frontend-only confirm -> ASK_NAME", state == bot.ASK_NAME)
    job = context.user_data["build_job"]
    check(
        "php stripped from stashed zip",
        bot.zip_entry_names(job["data"]) == ["index.html", "style.css"],
    )
    check("project type re-detected static", job["project_type"] == "static")
    check("server types cleared", job["server_types"] == [])

    message = FakeMessage(text="Front App")
    await bot.receive_name(FakeUpdate(message), context)
    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    check("frontend-only build finalized", state == END)
    uploads = {path: content for kind, path, content in CALLS if kind == "upload"}
    zip_uploads = [c for p, c in uploads.items() if p.endswith(".zip")]
    check("one zip uploaded", len(zip_uploads) == 1)
    check(
        "uploaded zip contains no php",
        bot.zip_entry_names(zip_uploads[0]) == ["index.html", "style.css"],
    )
    archived = archived_call()
    check(
        "archive kept the ORIGINAL zip bytes",
        archived["archive_data"] == data,
    )
    check(
        "archived zip still contains the php files",
        "index.php" in bot.zip_entry_names(archived["archive_data"]),
    )
    config = uploaded_config()
    check("config mode files", config["mode"] == "files")
    check("config project type static", config["project_type"] == "static")


async def test_python_with_templates_url_flow():
    print("flow: python + templates -> hosting URL build")
    install_recorders()
    bot.check_url_reachable = lambda url, timeout=8: True

    data = make_zip(
        {
            "app.py": "from flask import Flask",
            "requirements.txt": "flask",
            "templates/index.html": "<html></html>",
        }
    )
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("flask.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("python web zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    check(
        "server types python",
        context.user_data["build_job"]["server_types"] == ["python"],
    )

    message = FakeMessage(text="https://flask-app.example.com")
    state = await bot.receive_server_url(FakeUpdate(message), context)
    check("hosting url -> ASK_NAME", state == bot.ASK_NAME)

    message = FakeMessage(text="Flask App")
    await bot.receive_name(FakeUpdate(message), context)
    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    config = uploaded_config()
    check("config mode url", config["mode"] == "url")
    check("config project type python", config["project_type"] == "python")
    check(
        "config url recorded",
        config["url"] == "https://flask-app.example.com",
    )


async def test_node_frontend_only():
    print("flow: node project -> frontend-only build")
    install_recorders()

    data = make_zip(
        {
            "package.json": "{}",
            "server.js": "// backend",
            "public/index.html": "<html></html>",
            "public/app.js": "// frontend",
        }
    )
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("node.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("node zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)

    state = await bot.server_no_server_callback(
        FakeUpdate(callback_query=FakeCallbackQuery(FakeMessage())),
        context,
    )
    check("frontend exists -> confirm offered", state == bot.ASK_SERVER_URL)

    state = await bot.server_frontend_only_callback(
        FakeUpdate(callback_query=FakeCallbackQuery(FakeMessage())),
        context,
    )
    check("frontend-only confirm -> ASK_NAME", state == bot.ASK_NAME)
    job = context.user_data["build_job"]
    check(
        "backend stripped, frontend kept",
        bot.zip_entry_names(job["data"])
        == ["public/index.html", "public/app.js"],
    )
    check("project type re-detected static", job["project_type"] == "static")
    check("web root kept", job["web_root"] == "public")

    message = FakeMessage(text="Node Front")
    await bot.receive_name(FakeUpdate(message), context)
    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    uploads = {path: content for kind, path, content in CALLS if kind == "upload"}
    zip_uploads = [c for p, c in uploads.items() if p.endswith(".zip")]
    check(
        "uploaded zip has no backend files",
        len(zip_uploads) == 1
        and bot.zip_entry_names(zip_uploads[0])
        == ["public/index.html", "public/app.js"],
    )
    config = uploaded_config()
    check("config mode files", config["mode"] == "files")
    check("config project type static", config["project_type"] == "static")


async def test_node_server_only_no_server():
    print("flow: node server-only ZIP -> no server -> guidance")
    install_recorders()

    data = make_zip({"package.json": "{}", "server.js": "// api"})
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("api.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("node server-only -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    check(
        "no static frontend",
        context.user_data["build_job"]["has_static_frontend"] is False,
    )

    button_message = FakeMessage()
    state = await bot.server_no_server_callback(
        FakeUpdate(callback_query=FakeCallbackQuery(button_message)),
        context,
    )
    check("no-server -> END", state == END)
    check("no dispatch", CALLS == [])
    check(
        "node hosting options named",
        any("Railway" in r for r in button_message.replies),
    )


async def test_server_give_up():
    print("flow: give up at the frontend-only confirm")
    install_recorders()

    data = make_zip({"index.php": "x", "index.html": "y"})
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("m.zip", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    state = await bot.server_give_up_callback(
        FakeUpdate(callback_query=FakeCallbackQuery(FakeMessage())),
        context,
    )
    check("give up -> END", state == END)
    check(
        "give up -> no calls, no stash",
        CALLS == [] and "build_job" not in context.user_data,
    )


async def test_mixed_all_server_types():
    print("flow: php+python+node ZIP caught as server project")
    install_recorders()

    data = make_zip(
        {
            "package.json": "{}",
            "app.py": "x",
            "index.php": "x",
            "index.html": "<html>",
        }
    )
    context = make_context({"doc1": data})
    message = FakeMessage(document=make_document("all.zip", file_id="doc1"))
    state = await bot.receive_file(FakeUpdate(message), context)
    check("mixed zip -> ASK_SERVER_URL", state == bot.ASK_SERVER_URL)
    check(
        "all server types recorded",
        context.user_data["build_job"]["server_types"]
        == ["php", "python", "node"],
    )
    edits = message.statuses[0].edits
    check(
        "label names all backends",
        any("PHP + Python + Node.js" in e for e in edits),
    )


# ---------------- archive tests ----------------


class FakeGitHubRepo:
    """In-memory stand-in for the GitHub contents API — just
    enough for the archive helpers: PUT/GET one file and GET a
    directory listing. The real upload_to_github() runs against
    it unchanged."""

    def __init__(self):
        self.files = {}

    def request(self, method, endpoint, data=None):
        path = endpoint.split("/contents/", 1)[1].split("?", 1)[0]

        if method == "PUT":
            self.files[path] = base64.b64decode(data["content"])
            return {}

        if method == "GET":
            if path in self.files:
                return {
                    "name": path.rsplit("/", 1)[-1],
                    "path": path,
                    "sha": f"sha:{path}",
                    "content": base64.b64encode(
                        self.files[path]
                    ).decode("ascii"),
                    "type": "file",
                }

            prefix = path.rstrip("/") + "/"
            children = {}

            for stored in self.files:
                if stored.startswith(prefix):
                    rest = stored[len(prefix):]
                    name = rest.split("/", 1)[0]
                    children[name] = {
                        "name": name,
                        "path": prefix + name,
                        "type": "file" if "/" not in rest else "dir",
                    }

            if children:
                return list(children.values())

            raise RuntimeError("GitHub error 404: not found")

        raise AssertionError(f"unexpected method {method}")


class ArchiveNotifyBot:
    def __init__(self):
        self.sent = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


def install_archive_github():
    """Restore the real archive code and point the bot's GitHub
    layer at a fresh in-memory repo."""
    bot.archive_build = REAL_ARCHIVE_BUILD
    bot.upload_to_github = REAL_UPLOAD_TO_GITHUB
    repo = FakeGitHubRepo()
    bot.github_request = repo.request
    return repo


def test_archive_helpers():
    print("archive helpers")
    check(
        "threshold: 99 not reached",
        bot.crossed_archive_threshold(99, 0) is None,
    )
    check(
        "threshold: 100 reached",
        bot.crossed_archive_threshold(100, 0) == 100,
    )
    check(
        "threshold: 101 already notified",
        bot.crossed_archive_threshold(101, 100) is None,
    )
    check(
        "threshold: 199 still below next",
        bot.crossed_archive_threshold(199, 100) is None,
    )
    check(
        "threshold: 200 reached",
        bot.crossed_archive_threshold(200, 100) == 200,
    )
    check(
        "threshold: jump lands on latest multiple",
        bot.crossed_archive_threshold(350, 200) == 300,
    )
    check(
        "sanitize spaces and symbols",
        bot.sanitize_archive_component("My Project!!")
        == "my-project",
    )
    check(
        "sanitize removes path separators",
        "/" not in bot.sanitize_archive_component("a/b\\c")
        and "\\" not in bot.sanitize_archive_component("a/b\\c"),
    )
    check(
        "sanitize falls back on non-ascii",
        bot.sanitize_archive_component("اردو") == "file",
    )
    check(
        "entry name shape (file job)",
        bot.archive_entry_name(
            "2026-11-29",
            "@Ajmeer_Khan",
            "Cool App",
            "bc3d92e25aa1",
            "My Project.zip",
        )
        == "2026-11-29_ajmeer_khan_cool-app_"
        "bc3d92e25aa1_my-project.zip",
    )
    check(
        "entry name shape (url job)",
        bot.archive_entry_name(
            "2026-11-29", "user-7", "My Site", "fbd96cd3a452"
        )
        == "2026-11-29_user-7_my-site_fbd96cd3a452.url.txt",
    )
    saved = bot.ALLOWED_USERS
    bot.ALLOWED_USERS = {3, 1, 2}
    try:
        check(
            "owner chats come from ALLOWED_USERS",
            bot.owner_chat_ids() == [1, 2, 3],
        )
    finally:
        bot.ALLOWED_USERS = saved


async def test_archive_files_mode():
    print("archive: files-mode job archived with original bytes")
    repo = install_archive_github()
    saved = bot.ALLOWED_USERS
    bot.ALLOWED_USERS = {42}
    try:
        notify_bot = ArchiveNotifyBot()
        await bot.archive_build(
            notify_bot,
            mode="files",
            app_name="Cool App",
            job_id="bc3d92e25aa1",
            package_name="com.ajmeer.cool_app.bbc3d92e25aa1",
            archive_data=b"ORIGINAL-BYTES",
            archive_filename="My Project.zip",
            sender_id=42,
            sender_username="ajmeer_khan",
        )
        paths = [
            p for p in repo.files if p.startswith("user-projects/")
        ]
        check("exactly one archive entry", len(paths) == 1)
        name = paths[0].split("/", 1)[1]
        today = datetime.datetime.now(
            datetime.timezone.utc
        ).strftime("%Y-%m-%d")
        check("entry name has the date", name.startswith(today + "_"))
        check("entry name has the sender", "_ajmeer_khan_" in name)
        check(
            "entry name has app and job id",
            "cool-app" in name and "bc3d92e25aa1" in name,
        )
        check(
            "entry name keeps the original filename",
            name.endswith("_my-project.zip"),
        )
        check(
            "archived bytes are the exact originals",
            repo.files[paths[0]] == b"ORIGINAL-BYTES",
        )
        check("no milestone at one file", notify_bot.sent == [])
    finally:
        bot.ALLOWED_USERS = saved


async def test_archive_url_record():
    print("archive: url-mode job archived as a text record")
    repo = install_archive_github()
    saved = bot.ALLOWED_USERS
    bot.ALLOWED_USERS = {42}
    try:
        notify_bot = ArchiveNotifyBot()
        await bot.archive_build(
            notify_bot,
            mode="url",
            app_name="My Site",
            job_id="fbd96cd3a452",
            package_name="com.ajmeer.my_site.bfbd96cd3a452",
            url="https://example.com/shop",
            sender_id=7,
            sender_username=None,
        )
        paths = [
            p for p in repo.files if p.startswith("user-projects/")
        ]
        check("exactly one archive entry", len(paths) == 1)
        check(
            "url entry uses the .url.txt suffix",
            paths[0].endswith(".url.txt"),
        )
        record = repo.files[paths[0]].decode("utf-8")
        check("record contains the url", "https://example.com/shop" in record)
        check("record contains the app name", "My Site" in record)
        check("record contains the sender", "user-7" in record)
        today = datetime.datetime.now(
            datetime.timezone.utc
        ).strftime("%Y-%m-%d")
        check("record contains the date", today in record)
    finally:
        bot.ALLOWED_USERS = saved


async def test_archive_thresholds():
    print("archive: owner notified once per 100 files")
    repo = install_archive_github()
    saved = bot.ALLOWED_USERS
    bot.ALLOWED_USERS = {42}
    try:
        notify_bot = ArchiveNotifyBot()

        async def add_one(job_id):
            await bot.archive_build(
                notify_bot,
                mode="files",
                app_name="App",
                job_id=job_id,
                archive_data=b"data",
                archive_filename="p.zip",
                sender_id=42,
                sender_username=None,
            )

        for i in range(99):
            repo.files[f"user-projects/seed-{i:03d}.zip"] = b"x"

        check("count before crossing", bot.count_archive_files() == 99)

        await add_one("job000000100")
        check(
            "notified once at 100",
            len(notify_bot.sent) == 1
            and notify_bot.sent[0][0] == 42
            and "100" in notify_bot.sent[0][1],
        )
        check(
            "state persisted at 100",
            bot.read_archive_state().get("notified_threshold") == 100,
        )
        check(
            "state file itself is not counted",
            bot.count_archive_files() == 100,
        )

        await add_one("job000000101")
        check("no repeat notification at 101", len(notify_bot.sent) == 1)

        for i in range(98):
            repo.files[f"user-projects/fill-{i:03d}.zip"] = b"x"

        check("count at 199", bot.count_archive_files() == 199)

        await add_one("job000000200")
        check(
            "notified again at 200",
            len(notify_bot.sent) == 2
            and "200" in notify_bot.sent[1][1],
        )
        check(
            "state persisted at 200",
            bot.read_archive_state().get("notified_threshold") == 200,
        )
    finally:
        bot.ALLOWED_USERS = saved


async def test_archive_failure_never_breaks():
    print("archive: failures never break a build")
    repo = install_archive_github()
    saved = bot.ALLOWED_USERS
    bot.ALLOWED_USERS = {42}
    try:
        def boom(path, content, message=None):
            raise RuntimeError("github is down")

        bot.upload_to_github = boom
        result = await bot.archive_build(
            ArchiveNotifyBot(),
            mode="files",
            app_name="App",
            job_id="deadbeef0000",
            archive_data=b"x",
            archive_filename="p.zip",
            sender_id=42,
        )
        check("archive_build swallows upload failure", result is None)
    finally:
        bot.upload_to_github = REAL_UPLOAD_TO_GITHUB
        bot.ALLOWED_USERS = saved

    # Finalize level: the archive step explodes, the build must
    # still be dispatched and delivered.
    install_recorders()

    async def exploding_archive(bot_, **kwargs):
        raise RuntimeError("archive exploded")

    bot.archive_build = exploding_archive

    context = make_context({"doc1": b"<html></html>"})
    message = FakeMessage(document=make_document("a.html", file_id="doc1"))
    await bot.receive_file(FakeUpdate(message), context)

    message = FakeMessage(text="Safe App")
    await bot.receive_name(FakeUpdate(message), context)

    state = await bot.skip_logo(FakeUpdate(FakeMessage()), context)
    await asyncio.sleep(0.05)
    check("finalize survives archive failure", state == END)
    check("build still dispatched", "dispatch" in call_kinds())
    check("delivery still started", "deliver" in call_kinds())


async def run_flow_tests():
    await test_files_flow_with_photo_logo()
    await test_skip_via_callback()
    await test_non_image_reask_then_default()
    await test_logo_document_image()
    await test_url_flow()
    await test_python_server_only_branch()
    await test_project_zip_detection_in_flow()
    await test_empty_name_reask()
    await test_php_single_file_url_flow()
    await test_php_url_unreachable_reask()
    await test_php_only_zip_no_server()
    await test_php_mixed_frontend_only()
    await test_python_with_templates_url_flow()
    await test_node_frontend_only()
    await test_node_server_only_no_server()
    await test_server_give_up()
    await test_mixed_all_server_types()
    await test_archive_files_mode()
    await test_archive_url_record()
    await test_archive_thresholds()
    await test_archive_failure_never_breaks()


def main():
    test_sanitize()
    test_make_package_name()
    test_extract_url()
    test_detect_project()
    test_placeholder()
    test_server_helpers()
    test_archive_helpers()
    asyncio.run(run_flow_tests())

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
