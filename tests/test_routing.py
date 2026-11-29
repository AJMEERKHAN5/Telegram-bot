"""Routing checks: build the real ConversationHandler exactly as
main() does and verify, with fabricated telegram.Update objects,
that each update type lands on the intended handler — especially
that state handlers beat entry points while a conversation is
active (allow_reentry is off).

Run: python3 tests/test_routing.py  (needs python-telegram-bot)
"""

import datetime
import os
import sys
from pathlib import Path

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("GITHUB_TOKEN", "test-token")
os.environ.setdefault("GITHUB_OWNER", "AJMEERKHAN5")
os.environ.setdefault("GITHUB_REPO", "Telegram-bot")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
from telegram import (  # noqa: E402
    CallbackQuery,
    Chat,
    Document,
    Message,
    MessageEntity,
    PhotoSize,
    Update,
    User,
)
from telegram.ext import (  # noqa: E402
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    MessageHandler,
    filters,
)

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


USER = User(id=42, first_name="Tester", is_bot=False)
CHAT = Chat(id=555, type="private")
NOW = datetime.datetime.now(datetime.timezone.utc)

_update_id = [0]


def make_update(message=None, callback_query=None):
    _update_id[0] += 1
    return Update(
        update_id=_update_id[0],
        message=message,
        callback_query=callback_query,
    )


def make_message(**kwargs):
    kwargs.setdefault("message_id", _update_id[0] + 100)
    kwargs.setdefault("date", NOW)
    kwargs.setdefault("chat", CHAT)
    kwargs.setdefault("from_user", USER)
    return Message(**kwargs)


def build_conversation():
    """Mirror of the handler built in bot.main()."""
    return ConversationHandler(
        entry_points=[
            CommandHandler("start", bot.restart_start),
            MessageHandler(filters.Document.ALL, bot.receive_file),
            MessageHandler(filters.Regex(bot.URL_PATTERN), bot.receive_url),
        ],
        states={
            bot.ASK_SERVER_URL: [
                CallbackQueryHandler(
                    bot.server_no_server_callback,
                    pattern=r"^server_no_server$",
                ),
                CallbackQueryHandler(
                    bot.server_frontend_only_callback,
                    pattern=r"^server_frontend_only$",
                ),
                CallbackQueryHandler(
                    bot.server_give_up_callback,
                    pattern=r"^server_give_up$",
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND,
                    bot.receive_server_url,
                ),
                MessageHandler(
                    filters.ALL & ~filters.COMMAND,
                    bot.server_url_other,
                ),
            ],
            bot.ASK_NAME: [
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, bot.receive_name
                ),
                MessageHandler(
                    filters.ALL & ~filters.COMMAND, bot.name_other
                ),
            ],
            bot.ASK_LOGO: [
                CommandHandler("skip", bot.skip_logo),
                CallbackQueryHandler(
                    bot.skip_logo_callback, pattern=r"^skip_logo$"
                ),
                MessageHandler(filters.PHOTO, bot.receive_logo_photo),
                MessageHandler(
                    filters.Document.ALL, bot.receive_logo_document
                ),
                MessageHandler(
                    filters.TEXT & ~filters.COMMAND, bot.logo_text
                ),
                MessageHandler(
                    filters.ALL & ~filters.COMMAND, bot.logo_other
                ),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", bot.cancel_build),
            CommandHandler("start", bot.restart_start),
        ],
    )


def handler_of(conv, update):
    result = conv.check_update(update)

    if result is None:
        return None

    return result[2].callback


def seed_state(conv, update, state):
    key = conv._get_key(update)
    conv._conversations[key] = state


def main():
    conv = build_conversation()
    check("conversation builds", isinstance(conv, ConversationHandler))

    # Not in a conversation:
    doc = Document(
        file_id="f1", file_unique_id="u1", file_name="site.html"
    )
    update = make_update(make_message(document=doc))
    check(
        "document -> receive_file entry",
        handler_of(conv, update) is bot.receive_file,
    )

    update = make_update(make_message(text="https://example.com"))
    check(
        "bare URL text -> receive_url entry",
        handler_of(conv, update) is bot.receive_url,
    )

    update = make_update(make_message(text="hello bot"))
    check(
        "plain text not consumed by conversation",
        handler_of(conv, update) is None,
    )

    update = make_update(make_message(text="index.html"))
    check(
        "filename text not mistaken for URL",
        handler_of(conv, update) is None,
    )

    # In ASK_SERVER_URL:
    update = make_update(make_message(text="https://example.com"))
    seed_state(conv, update, bot.ASK_SERVER_URL)
    check(
        "ASK_SERVER_URL text -> receive_server_url",
        handler_of(conv, update) is bot.receive_server_url,
    )

    photo = PhotoSize(
        file_id="p1", file_unique_id="pu1", width=10, height=10
    )
    update = make_update(make_message(photo=[photo]))
    seed_state(conv, update, bot.ASK_SERVER_URL)
    check(
        "ASK_SERVER_URL photo -> server_url_other hint",
        handler_of(conv, update) is bot.server_url_other,
    )

    for data, expected in (
        ("server_no_server", bot.server_no_server_callback),
        ("server_frontend_only", bot.server_frontend_only_callback),
        ("server_give_up", bot.server_give_up_callback),
    ):
        query = CallbackQuery(
            id="q-" + data,
            from_user=USER,
            chat_instance="ci",
            data=data,
            message=make_message(text="hosting?"),
        )
        update = make_update(callback_query=query)
        seed_state(conv, update, bot.ASK_SERVER_URL)
        check(
            f"ASK_SERVER_URL {data} button -> its callback",
            handler_of(conv, update) is expected,
        )

    # In ASK_NAME:
    update = make_update(make_message(text="My App"))
    seed_state(conv, update, bot.ASK_NAME)
    check(
        "ASK_NAME text -> receive_name",
        handler_of(conv, update) is bot.receive_name,
    )

    photo = PhotoSize(
        file_id="p1", file_unique_id="pu1", width=10, height=10
    )
    update = make_update(make_message(photo=[photo]))
    seed_state(conv, update, bot.ASK_NAME)
    check(
        "ASK_NAME photo -> name_other hint",
        handler_of(conv, update) is bot.name_other,
    )

    # In ASK_LOGO:
    update = make_update(make_message(photo=[photo]))
    seed_state(conv, update, bot.ASK_LOGO)
    check(
        "ASK_LOGO photo -> receive_logo_photo",
        handler_of(conv, update) is bot.receive_logo_photo,
    )

    logo_doc = Document(
        file_id="f2", file_unique_id="u2", file_name="logo.png"
    )
    update = make_update(make_message(document=logo_doc))
    seed_state(conv, update, bot.ASK_LOGO)
    check(
        "ASK_LOGO document -> logo document (not new file)",
        handler_of(conv, update) is bot.receive_logo_document,
    )

    zip_doc = Document(
        file_id="f3", file_unique_id="u3", file_name="proj.zip"
    )
    update = make_update(make_message(document=zip_doc))
    seed_state(conv, update, bot.ASK_LOGO)
    check(
        "ASK_LOGO zip document -> logo document reject path",
        handler_of(conv, update) is bot.receive_logo_document,
    )

    update = make_update(make_message(text="skip"))
    seed_state(conv, update, bot.ASK_LOGO)
    check(
        "ASK_LOGO 'skip' text -> logo_text",
        handler_of(conv, update) is bot.logo_text,
    )

    bot_message = make_message(text="logo?")
    query = CallbackQuery(
        id="q1",
        from_user=USER,
        chat_instance="ci",
        data="skip_logo",
        message=bot_message,
    )
    update = make_update(callback_query=query)
    seed_state(conv, update, bot.ASK_LOGO)
    check(
        "ASK_LOGO skip button -> skip callback",
        handler_of(conv, update) is bot.skip_logo_callback,
    )

    cancel_message = make_message(
        text="/cancel",
        entities=[
            MessageEntity(
                type="bot_command", offset=0, length=7
            )
        ],
    )
    # PTB's CommandHandler asks the message for its bot (only
    # .username is read, to check /command@BotName mentions); the
    # Application attaches it in production, so attach a stub.
    from types import SimpleNamespace

    cancel_message.set_bot(SimpleNamespace(username="TestBot"))
    update = make_update(cancel_message)
    seed_state(conv, update, bot.ASK_LOGO)
    check(
        "ASK_LOGO /cancel -> fallback",
        handler_of(conv, update) is bot.cancel_build,
    )

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
