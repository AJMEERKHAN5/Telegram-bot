"""Mocked tests for the force-join gate in bot.py.

Run: python3 tests/test_force_join.py
No network, no real tokens.
"""

import asyncio
import os
import sys
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("BOT_TOKEN", "test-token")
os.environ.setdefault("GITHUB_TOKEN", "test-token")
os.environ.setdefault("GITHUB_OWNER", "AJMEERKHAN5")
os.environ.setdefault("GITHUB_REPO", "Telegram-bot")

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bot  # noqa: E402
from telegram.ext import ApplicationHandlerStop  # noqa: E402

passed = failed = 0


def check(label, condition):
    global passed, failed
    if condition:
        passed += 1
        print(f"  PASS {label}")
    else:
        failed += 1
        print(f"  FAIL {label}")


class FakeBot:
    def __init__(self, statuses):
        self.statuses = statuses  # chat_id -> status or Exception
        self.calls = 0

    async def get_chat_member(self, chat_id, user_id):
        self.calls += 1
        value = self.statuses[chat_id]
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(
            status=value, is_member=(value == "member")
        )


def all_status(status):
    return {cid: status for cid, _n, _u in bot.FORCE_JOIN_CHANNELS}


async def main():
    uid = 111222333

    # joined all
    bot._membership_cache.clear()
    joined, missing, err = await bot.check_membership(
        FakeBot(all_status("member")), uid, force=True
    )
    check("joined all passes", joined and not missing and not err)

    # creator/administrator count
    bot._membership_cache.clear()
    statuses = all_status("administrator")
    statuses[bot.FORCE_JOIN_CHANNELS[0][0]] = "creator"
    joined, missing, err = await bot.check_membership(
        FakeBot(statuses), uid, force=True
    )
    check("creator/admin count as joined", joined)

    # missing one
    bot._membership_cache.clear()
    statuses = all_status("member")
    statuses[bot.FORCE_JOIN_CHANNELS[2][0]] = "left"
    joined, missing, err = await bot.check_membership(
        FakeBot(statuses), uid, force=True
    )
    check(
        "missing one locks with that channel listed",
        not joined and len(missing) == 1
        and missing[0][1] == "Web Tool Hub" and not err,
    )

    # kicked / restricted non-member lock
    bot._membership_cache.clear()
    statuses = all_status("member")
    statuses[bot.FORCE_JOIN_CHANNELS[1][0]] = "kicked"
    joined, missing, _ = await bot.check_membership(
        FakeBot(statuses), uid, force=True
    )
    check("kicked locks", not joined and len(missing) == 1)

    # API error (bot not admin) locks but flags error
    bot._membership_cache.clear()
    statuses = all_status("member")
    statuses[bot.FORCE_JOIN_CHANNELS[3][0]] = Exception(
        "member list is inaccessible"
    )
    joined, missing, err = await bot.check_membership(
        FakeBot(statuses), uid, force=True
    )
    check("API error locks + flagged", not joined and err)

    # owner bypass, no API calls
    fake = FakeBot({})
    joined, missing, err = await bot.check_membership(
        fake, bot.OWNER_USER_ID, force=True
    )
    check("owner bypasses", joined and fake.calls == 0)

    # cache: second check within TTL makes no new calls
    bot._membership_cache.clear()
    fake = FakeBot(all_status("member"))
    await bot.check_membership(fake, uid)
    calls = fake.calls
    await bot.check_membership(fake, uid)
    check("cache avoids repeat API calls", fake.calls == calls)

    # gate handler: non-joined message is stopped + buttons sent
    bot._membership_cache.clear()
    sent = {}

    async def reply_text(text, reply_markup=None):
        sent["text"] = text
        sent["markup"] = reply_markup

    update = SimpleNamespace(
        effective_user=SimpleNamespace(id=uid),
        effective_chat=SimpleNamespace(type="private"),
        effective_message=SimpleNamespace(reply_text=reply_text),
        callback_query=None,
    )
    context = SimpleNamespace(
        bot=FakeBot(all_status("left"))
    )
    stopped = False
    try:
        await bot.force_join_gate(update, context)
    except ApplicationHandlerStop:
        stopped = True
    buttons = [
        b for row in sent["markup"].inline_keyboard for b in row
    ]
    check("gate stops non-joined user", stopped)
    check(
        "gate shows 4 join buttons + check button",
        len(buttons) == 5
        and buttons[-1].callback_data == "check_join"
        and all(b.url for b in buttons[:4]),
    )
    check(
        "gate text has brand + lock notice",
        "AJMEER KHAN — THE DIGITAL MIND" in sent["text"]
        and "Bot Locked" in sent["text"],
    )

    # gate handler: joined user passes through untouched
    bot._membership_cache.clear()
    context = SimpleNamespace(bot=FakeBot(all_status("member")))
    result = await bot.force_join_gate(update, context)
    check("gate passes joined user", result is None)

    # gate handler: owner passes even if not joined
    update.effective_user = SimpleNamespace(id=bot.OWNER_USER_ID)
    context = SimpleNamespace(bot=FakeBot(all_status("left")))
    result = await bot.force_join_gate(update, context)
    check("gate passes owner", result is None)

    print(f"\n{passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
