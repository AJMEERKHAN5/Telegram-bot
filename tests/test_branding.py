"""Unit tests for tools/apply_branding.py.

Run: python3 tests/test_branding.py
Needs: Pillow (for the icon tests).
"""

import io
import json
import os
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(
    0,
    str(Path(__file__).resolve().parent.parent / "tools"),
)

import apply_branding as branding  # noqa: E402

REPO = Path(__file__).resolve().parent.parent
ANDROID_NS = "{http://schemas.android.com/apk/res/android}"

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


def make_project(root):
    """Create a fixture repo + prepared app/ project from the
    real wrapper files."""
    root = Path(root)
    app = root / "app"
    main_dir = app / "src" / "main"
    java_dir = main_dir / "java" / "com" / "ajmeer" / "apkbuilder"
    java_dir.mkdir(parents=True)
    (main_dir / "assets" / "www").mkdir(parents=True)

    shutil.copy(
        REPO / "android-wrapper/app/build.gradle",
        app / "build.gradle",
    )
    shutil.copy(
        REPO
        / "android-wrapper/app/src/main/AndroidManifest.xml",
        main_dir / "AndroidManifest.xml",
    )
    shutil.copy(
        REPO
        / (
            "android-wrapper/app/src/main/java/com/ajmeer/"
            "apkbuilder/MainActivity.java"
        ),
        java_dir / "MainActivity.java",
    )

    (root / "builds").mkdir()
    return root, app


def manifest_label(manifest_path):
    tree = ET.parse(manifest_path)
    application = tree.getroot().find("application")
    return application.get(ANDROID_NS + "label")


def manifest_attr(manifest_path, name):
    tree = ET.parse(manifest_path)
    application = tree.getroot().find("application")
    return application.get(ANDROID_NS + name)


def test_label_escaping():
    print("label patching")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        name = 'Tom & "Jerry" <App>'
        config = {"app_name": name, "mode": "files", "icon": None}
        branding.apply_branding(config, root, app)

        manifest = app / "src/main/AndroidManifest.xml"
        text = manifest.read_text(encoding="utf-8")
        check("label attribute present", "android:label=" in text)
        check(
            "label XML-escaped",
            'Tom &amp; &quot;Jerry&quot; &lt;App&gt;' in text,
        )
        check(
            "label round-trips through XML parser",
            manifest_label(manifest) == name,
        )


def test_icon_generation():
    print("icon generation")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)

        from PIL import Image

        icon_path = root / "builds" / "job1.icon.png"
        Image.new("RGB", (300, 200), (200, 30, 30)).save(icon_path)

        config = {
            "app_name": "Icon App",
            "mode": "files",
            "icon": "builds/job1.icon.png",
        }
        branding.apply_branding(config, root, app)

        res = app / "src/main/res"
        expected = {
            "mdpi": 48,
            "hdpi": 72,
            "xhdpi": 96,
            "xxhdpi": 144,
            "xxxhdpi": 192,
        }
        all_ok = True

        for density, size in expected.items():
            target = res / f"mipmap-{density}" / "ic_launcher.png"

            if not target.is_file():
                all_ok = False
                break

            with Image.open(target) as generated:
                if generated.size != (size, size):
                    all_ok = False
                    break

        check("five mipmap icons at exact sizes", all_ok)
        check(
            "manifest icon attribute set",
            manifest_attr(
                app / "src/main/AndroidManifest.xml", "icon"
            )
            == "@mipmap/ic_launcher",
        )


def test_url_mode_https():
    print("url mode (https)")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        config = {
            "app_name": "Site App",
            "mode": "url",
            "url": "https://example.com/shop?x=1",
            "icon": None,
        }
        branding.apply_branding(config, root, app)

        activity = (
            app
            / "src/main/java/com/ajmeer/apkbuilder/MainActivity.java"
        ).read_text(encoding="utf-8")
        check(
            "WEBSITE_URL patched",
            'WEBSITE_URL = "https://example.com/shop?x=1";'
            in activity,
        )
        check(
            "https-only check relaxed to http",
            'WEBSITE_URL.startsWith("http")' in activity,
        )

        manifest = (
            app / "src/main/AndroidManifest.xml"
        ).read_text(encoding="utf-8")
        check(
            "https keeps cleartext off",
            'android:usesCleartextTraffic="false"' in manifest,
        )


def test_url_mode_http_cleartext():
    print("url mode (http)")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        config = {
            "app_name": "Site App",
            "mode": "url",
            "url": "http://192.168.1.5:8000/page",
            "icon": None,
        }
        branding.apply_branding(config, root, app)

        manifest = (
            app / "src/main/AndroidManifest.xml"
        ).read_text(encoding="utf-8")
        check(
            "http allows cleartext",
            'android:usesCleartextTraffic="true"' in manifest,
        )
        check(
            "INTERNET permission present",
            "android.permission.INTERNET" in manifest,
        )


def test_ensure_internet_permission():
    print("internet permission insertion")
    text = (
        '<manifest xmlns:android="http://schemas.android.com/'
        'apk/res/android">\n    <application '
        'android:label="X">\n    </application>\n</manifest>'
    )
    patched = branding.ensure_internet_permission(text)
    check(
        "permission inserted when missing",
        "android.permission.INTERNET" in patched,
    )
    already = branding.ensure_internet_permission(patched)
    check(
        "permission not duplicated",
        already.count("android.permission.INTERNET") == 1,
    )


def test_hoist_web_root():
    print("web root hoisting")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        www = app / "src/main/assets/www"
        (www / "mysite").mkdir(parents=True)
        (www / "mysite" / "index.html").write_text("<h1>hi</h1>")
        (www / "mysite" / "style.css").write_text("body{}")
        (www / "keep.txt").write_text("keep")

        config = {
            "app_name": "Hoist App",
            "mode": "files",
            "icon": None,
            "web_root": "mysite",
        }
        branding.apply_branding(config, root, app)

        check("index hoisted to www root", (www / "index.html").is_file())
        check("css hoisted too", (www / "style.css").is_file())
        check("existing root file kept", (www / "keep.txt").is_file())


def test_no_config_is_noop():
    print("missing config")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        manifest_before = (
            app / "src/main/AndroidManifest.xml"
        ).read_bytes()

        config = branding.load_config("builds/does-not-exist.html")
        check("load_config returns None", config is None)

        result = branding.main(
            [
                "--repo-root",
                str(root),
                "--app-dir",
                str(app),
                "builds/does-not-exist.html",
            ]
        )
        check("main() exits 0 without config", result == 0)
        check(
            "manifest untouched",
            (app / "src/main/AndroidManifest.xml").read_bytes()
            == manifest_before,
        )
        check(
            "config path derivation",
            branding.config_path_for("builds/abc123.zip")
            == "builds/abc123.json",
        )


def test_url_patch_failure_is_loud():
    print("url patch failure")
    try:
        branding.patch_activity_url(
            "public class MainActivity {}", "https://example.com"
        )
        check("missing WEBSITE_URL raises", False)
    except branding.BrandingError:
        check("missing WEBSITE_URL raises", True)


def test_config_file_roundtrip():
    print("config via main()")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        config = {
            "app_name": "Roundtrip App",
            "mode": "files",
            "icon": None,
            "web_root": None,
        }
        (root / "builds" / "job9.json").write_text(
            json.dumps(config), encoding="utf-8"
        )
        (root / "builds" / "job9.html").write_text("<html></html>")

        result = branding.main(
            [
                "--repo-root",
                str(root),
                "--app-dir",
                str(app),
                "builds/job9.html",
            ]
        )
        check("main() applies config", result == 0)
        check(
            "label applied from config file",
            manifest_label(app / "src/main/AndroidManifest.xml")
            == "Roundtrip App",
        )


def test_package_name():
    print("package name / applicationId")
    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        config = {
            "app_name": "My Test App",
            "package_name": "com.ajmeer.my_test_app.b5bd5bbb0aac0",
            "mode": "files",
            "icon": None,
        }
        branding.apply_branding(config, root, app)

        gradle = (app / "build.gradle").read_text(encoding="utf-8")
        check(
            "applicationId replaced from config",
            "applicationId 'com.ajmeer.my_test_app.b5bd5bbb0aac0'"
            in gradle,
        )
        check(
            "shared default package gone",
            "applicationId 'com.ajmeer.apkbuilder'" not in gradle,
        )
        check(
            "namespace untouched",
            "namespace 'com.ajmeer.apkbuilder'" in gradle,
        )

    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        config = {"app_name": "My Test App", "mode": "files"}
        branding.apply_branding(
            config, root, app, job_id="abc123def456"
        )

        gradle = (app / "build.gradle").read_text(encoding="utf-8")
        check(
            "package derived from app name + job id",
            "applicationId 'com.ajmeer.my_test_app.babc123def456'"
            in gradle,
        )

    with tempfile.TemporaryDirectory() as tmp:
        root, app = make_project(tmp)
        config = {
            "app_name": "My Test App",
            "package_name": "Not A Valid Package!",
            "mode": "files",
        }
        branding.apply_branding(
            config, root, app, job_id="abc123def456"
        )

        gradle = (app / "build.gradle").read_text(encoding="utf-8")
        check(
            "invalid config package falls back to derived",
            "applicationId 'com.ajmeer.my_test_app.babc123def456'"
            in gradle,
        )

    check(
        "same name, different jobs -> different packages",
        branding.make_package_name("My App", "aaaaaaaaaaaa")
        != branding.make_package_name("My App", "bbbbbbbbbbbb"),
    )
    check(
        "urdu-only name still valid",
        branding.make_package_name("میری ایپ", "5bd5bbb0aac0")
        == "com.ajmeer.app.b5bd5bbb0aac0",
    )
    check(
        "digit-leading name gets letter prefix",
        branding.make_package_name("123 Go!", "5bd5bbb0aac0")
        == "com.ajmeer.app_123_go.b5bd5bbb0aac0",
    )
    check(
        "generated names match the Android package pattern",
        all(
            branding.PACKAGE_NAME_RE.match(
                branding.make_package_name(name, "5bd5bbb0aac0")
            )
            for name in (
                "My Test App",
                "میری ایپ",
                "123 Go!",
                "!!!",
                "UPPER Case App",
            )
        ),
    )

    try:
        branding.patch_application_id(
            "android { }", "com.ajmeer.x.b123"
        )
        raised = False
    except branding.BrandingError:
        raised = True
    check("missing applicationId line is loud", raised)


def test_watermark():
    print("watermark badge in the wrapper activity")
    activity = (
        REPO
        / "android-wrapper/app/src/main/java/com/ajmeer/"
        "apkbuilder/MainActivity.java"
    ).read_text(encoding="utf-8")

    check(
        "exact watermark text present",
        '"AJMEER KHAN APK BUILD"' in activity,
    )
    check(
        "badge built by createWatermarkBadge",
        "createWatermarkBadge" in activity,
    )
    check(
        "pill styling (GradientDrawable)",
        "GradientDrawable" in activity,
    )
    check(
        "brand gold lettering",
        "Color.rgb(212, 175, 55)" in activity,
    )
    check(
        "badge floats in a FrameLayout above the WebView",
        "FrameLayout" in activity
        and activity.index("root.addView(")
        < activity.index("root.addView(createWatermarkBadge())"),
    )
    check(
        "badge cannot steal touches",
        "setClickable(false)" in activity,
    )
    check(
        "WEBSITE_URL patch anchor intact",
        'WEBSITE_URL = "";' in activity
        and 'WEBSITE_URL.startsWith("https://")' in activity,
    )


def main():
    test_watermark()
    test_label_escaping()
    test_icon_generation()
    test_url_mode_https()
    test_url_mode_http_cleartext()
    test_ensure_internet_permission()
    test_hoist_web_root()
    test_no_config_is_noop()
    test_url_patch_failure_is_loud()
    test_config_file_roundtrip()
    test_package_name()

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
