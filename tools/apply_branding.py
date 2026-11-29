#!/usr/bin/env python3
"""Apply per-job branding to the prepared Android project.

The Telegram bot uploads a small job config next to every build
input: for an input at ``builds/<job_id><ext>`` the config lives at
``builds/<job_id>.json`` and looks like::

    {
      "app_name": "My App",
      "package_name": "com.ajmeer.my_app.b<job_id>" | null,
      "icon": "builds/<job_id>.icon.png" | null,
      "mode": "files" | "url",
      "url": "https://example.com" | null,
      "project_type": "static" | "php" | "node" | "python" | ...,
      "web_root": "public" | null,
      "source_filename": "project.zip"
    }

This script runs in the GitHub Actions workflow after the
"Prepare Android Project" step and applies, when a config exists:

  * app_name -> ``android:label`` in AndroidManifest.xml
  * package_name -> ``applicationId`` in app/build.gradle, so
                every build is a distinct app to Android and two
                built apps install side by side. When the config
                carries no (valid) package_name, one is derived
                from the app name + job id instead.
  * icon     -> generated ``mipmap-*/ic_launcher.png`` files at the
                five standard densities + ``android:icon``
  * mode=url -> MainActivity's WEBSITE_URL is patched to the given
                URL (and the https-only check is relaxed to http);
                the INTERNET permission is ensured and cleartext
                traffic is allowed when the URL is http://
  * web_root -> when the site's index file lives in a sub-folder of
                assets/www (e.g. a project ZIP with a top folder, or
                a Node ``public/`` folder), that folder's contents
                are hoisted to the www root so the WebView entry
                point resolves.

No config file -> complete no-op, so old-style dispatches build
exactly as before.
"""

import json
import os
import re
import shutil
import sys
from pathlib import Path
from xml.sax.saxutils import escape as xml_escape

ICON_SIZES = {
    "mdpi": 48,
    "hdpi": 72,
    "xhdpi": 96,
    "xxhdpi": 144,
    "xxxhdpi": 192,
}

APPLICATION_TAG_RE = re.compile(r"<application\b[^>]*>", re.DOTALL)


class BrandingError(RuntimeError):
    """Raised when a required branding patch cannot be applied."""


PACKAGE_NAME_RE = re.compile(
    r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$"
)

APPLICATION_ID_RE = re.compile(
    r"(applicationId\s+['\"])[^'\"]*(['\"])"
)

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
    com.ajmeer.<name-slug>.b<job_id>. Keep in sync with bot.py,
    which generates the name the config normally carries."""
    slug = _package_slug(app_name) or "app"
    suffix = (
        re.sub(r"[^a-z0-9]", "", str(job_id).lower()) or "0"
    )

    return f"com.ajmeer.{slug}.b{suffix}"


def patch_application_id(gradle_text, package_name):
    """Replace the applicationId value in a build.gradle text.
    Raises BrandingError on an invalid package name or when no
    applicationId line exists — silently shipping the shared
    default package again would recreate the install collision
    this patch exists to fix."""
    if not PACKAGE_NAME_RE.match(package_name or ""):
        raise BrandingError(
            f"Invalid package name {package_name!r}"
        )

    if not APPLICATION_ID_RE.search(gradle_text):
        raise BrandingError(
            "applicationId not found in build.gradle"
        )

    return APPLICATION_ID_RE.sub(
        lambda m: m.group(1) + package_name + m.group(2),
        gradle_text,
        count=1,
    )


def config_path_for(archive_path):
    """builds/<job_id><ext> -> builds/<job_id>.json"""
    return os.path.splitext(archive_path)[0] + ".json"


def load_config(archive_path):
    path = Path(config_path_for(archive_path))

    if not path.is_file():
        return None

    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def _application_tag_span(text):
    match = APPLICATION_TAG_RE.search(text)

    if not match:
        raise BrandingError("No <application> tag found in manifest")

    return match.span(), match.group(0)


def _patch_application_tag(text, patcher):
    (start, end), tag = _application_tag_span(text)
    return text[:start] + patcher(tag) + text[end:]


def _set_tag_attribute(tag, attribute, value):
    """Set an attribute inside one XML tag string, inserting it
    right after the tag name when it is not present yet."""
    pattern = re.compile(
        r"(" + re.escape(attribute) + r'=")[^"]*(")'
    )

    if pattern.search(tag):
        return pattern.sub(
            lambda m: m.group(1) + value + m.group(2), tag, count=1
        )

    return re.sub(
        r"(<\w+)",
        lambda m: m.group(1) + f'\n        {attribute}="{value}"',
        tag,
        count=1,
    )


def patch_manifest_label(text, app_name):
    escaped = xml_escape(app_name, {'"': "&quot;"})
    return _patch_application_tag(
        text, lambda tag: _set_tag_attribute(tag, "android:label", escaped)
    )


def patch_manifest_icon(text):
    return _patch_application_tag(
        text,
        lambda tag: _set_tag_attribute(
            tag, "android:icon", "@mipmap/ic_launcher"
        ),
    )


def ensure_internet_permission(text):
    if "android.permission.INTERNET" in text:
        return text

    permission = (
        '\n    <uses-permission '
        'android:name="android.permission.INTERNET" />\n'
    )

    match = re.search(r"<manifest\b[^>]*>", text, re.DOTALL)

    if not match:
        raise BrandingError("No <manifest> tag found")

    return text[: match.end()] + permission + text[match.end():]


def allow_cleartext(text):
    if 'android:usesCleartextTraffic="true"' in text:
        return text

    if 'android:usesCleartextTraffic="false"' in text:
        return text.replace(
            'android:usesCleartextTraffic="false"',
            'android:usesCleartextTraffic="true"',
            1,
        )

    return _patch_application_tag(
        text,
        lambda tag: _set_tag_attribute(
            tag, "android:usesCleartextTraffic", "true"
        ),
    )


def generate_icons(icon_path, res_dir):
    """Generate the five standard launcher icon sizes from any
    image (center-cropped to a square first). Returns the list of
    written file paths."""
    from PIL import Image  # lazy: only needed when an icon is set

    res_dir = Path(res_dir)
    written = []

    with Image.open(icon_path) as image:
        image = image.convert("RGBA")

        side = min(image.size)
        left = (image.size[0] - side) // 2
        top = (image.size[1] - side) // 2
        image = image.crop((left, top, left + side, top + side))

        for density, size in ICON_SIZES.items():
            target_dir = res_dir / f"mipmap-{density}"
            target_dir.mkdir(parents=True, exist_ok=True)
            target = target_dir / "ic_launcher.png"

            resized = image.resize((size, size), Image.LANCZOS)
            resized.save(target, format="PNG")
            written.append(target)

    return written


def patch_activity_url(text, url):
    """Point MainActivity at a remote URL.

    Patches the WEBSITE_URL constant and relaxes its https-only
    check to http so http:// sites work too. Raises BrandingError
    when the constant cannot be found — shipping an app that opens
    the wrong thing silently would be worse than a failed build.
    """
    java_url = url.replace("\\", "\\\\").replace('"', '\\"')

    pattern = re.compile(
        r'(private\s+static\s+final\s+String\s+WEBSITE_URL\s*=\s*")'
        r'[^"]*(";)'
    )

    if not pattern.search(text):
        raise BrandingError(
            "WEBSITE_URL constant not found in MainActivity.java"
        )

    text = pattern.sub(
        lambda m: m.group(1) + java_url + m.group(2), text, count=1
    )

    text = text.replace(
        'WEBSITE_URL.startsWith("https://")',
        'WEBSITE_URL.startsWith("http")',
    )

    return text


def hoist_web_root(www_dir, web_root):
    """Move a nested web folder's contents up to the www root when
    the entry page only exists inside that folder. Never overwrites
    files that already exist at the root. Returns True when files
    were moved."""
    www = Path(www_dir)

    if not web_root:
        return False

    sub = www / web_root

    if not sub.is_dir():
        return False

    if (www / "index.html").exists() or (www / "index.php").exists():
        return False

    if not (sub / "index.html").exists() and not (
        sub / "index.php"
    ).exists():
        return False

    for entry in list(sub.iterdir()):
        target = www / entry.name

        if target.exists():
            if target.is_dir() and entry.is_dir():
                for child in list(entry.iterdir()):
                    if not (target / child.name).exists():
                        shutil.move(
                            str(child), str(target / child.name)
                        )
            continue

        shutil.move(str(entry), str(target))

    return True


def apply_branding(config, repo_root, app_dir, job_id=None):
    """Apply one job config. ``repo_root`` is where builds/ and
    tools/ live (the workflow checkout); ``app_dir`` is the prepared
    Android project (``app/`` in the workflow). ``job_id`` is the
    build input's file stem, used to derive a unique package name
    when the config carries none. Returns a list of
    human-readable notes about what was applied."""
    repo_root = Path(repo_root)
    app_dir = Path(app_dir)
    main_dir = app_dir / "src" / "main"
    manifest_path = main_dir / "AndroidManifest.xml"
    activity_path = (
        main_dir
        / "java"
        / "com"
        / "ajmeer"
        / "apkbuilder"
        / "MainActivity.java"
    )
    www_dir = main_dir / "assets" / "www"
    res_dir = main_dir / "res"

    notes = []

    web_root = config.get("web_root")

    if web_root and hoist_web_root(www_dir, web_root):
        notes.append(f"web root hoisted from {web_root}/")

    manifest_text = manifest_path.read_text(encoding="utf-8")

    app_name = (config.get("app_name") or "").strip()

    if app_name:
        manifest_text = patch_manifest_label(manifest_text, app_name)
        notes.append(f"app label set to {app_name!r}")

    icon = config.get("icon")

    if icon:
        icon_path = repo_root / icon

        if icon_path.is_file():
            written = generate_icons(icon_path, res_dir)
            manifest_text = patch_manifest_icon(manifest_text)
            notes.append(
                f"launcher icon generated ({len(written)} sizes)"
            )
        else:
            notes.append(
                f"WARNING: icon file {icon} not found — "
                "default icon kept"
            )

    if config.get("mode") == "url":
        url = (config.get("url") or "").strip()

        if not url:
            raise BrandingError("URL mode selected but no URL given")

        manifest_text = ensure_internet_permission(manifest_text)

        if url.lower().startswith("http://"):
            manifest_text = allow_cleartext(manifest_text)

        activity_text = activity_path.read_text(encoding="utf-8")
        activity_text = patch_activity_url(activity_text, url)
        activity_path.write_text(activity_text, encoding="utf-8")
        notes.append(f"start URL set to {url}")

    package_name = (config.get("package_name") or "").strip()

    if package_name and not PACKAGE_NAME_RE.match(package_name):
        notes.append(
            f"WARNING: config package_name {package_name!r} is "
            "not a valid Android package name — deriving one"
        )
        package_name = ""

    if not package_name and job_id:
        package_name = make_package_name(app_name, job_id)

    if package_name:
        gradle_path = app_dir / "build.gradle"

        if gradle_path.is_file():
            gradle_text = gradle_path.read_text(encoding="utf-8")
            gradle_path.write_text(
                patch_application_id(gradle_text, package_name),
                encoding="utf-8",
            )
            notes.append(
                f"applicationId set to {package_name}"
            )
        else:
            notes.append(
                f"WARNING: {gradle_path} not found — "
                "applicationId not patched"
            )

    manifest_path.write_text(manifest_text, encoding="utf-8")

    return notes


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)

    archive_path = None
    app_dir = Path("app")
    repo_root = Path(__file__).resolve().parent.parent

    args = list(argv)

    while args:
        item = args.pop(0)

        if item == "--app-dir" and args:
            app_dir = Path(args.pop(0))
        elif item == "--repo-root" and args:
            repo_root = Path(args.pop(0))
        elif not item.startswith("--"):
            archive_path = item

    archive_path = archive_path or os.environ.get("ARCHIVE_PATH")

    if not archive_path:
        print("apply_branding: no archive path given — skipping")
        return 0

    # Config and icon paths are repo-relative; resolve them from
    # the repo root regardless of the current directory.
    os.chdir(repo_root)

    config = load_config(archive_path)

    if config is None:
        print(
            "apply_branding: no job config at "
            f"{config_path_for(archive_path)} — building as before"
        )
        return 0

    job_id = Path(os.path.splitext(archive_path)[0]).name

    notes = apply_branding(
        config, repo_root, app_dir, job_id=job_id
    )

    for note in notes:
        print(f"apply_branding: {note}")

    if not notes:
        print("apply_branding: config found, nothing to apply")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
