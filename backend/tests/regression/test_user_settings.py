"""利用者の設定、返信の通知、DM の投稿、開示後の書き足しのテストです。"""
import types

import pytest

from bot.services.reveal_service import REVEALED_FIELD
from bot.services.user_settings import DM_CONFIRM, DM_IMMEDIATE, DM_OFF
from bot.ui.dm import NOT_MEMBER, handle_dm
from bot.ui.settings import UserSettingsView, WithdrawView
from bot.ui.views import AnonModal
from tests.interactions import UiInteraction, button

AUTHOR, OTHER = 910001, 910002


class DmChannel:
    """DM に送られた返信を記録します。"""

    def __init__(self):
        """送った内容の一覧を用意します。"""
        self.sent = []

    async def send(self, content=None, **kw):
        """返信を記録します。"""
        self.sent.append((content, kw))


def dm(uid, content, attachments=(), stickers=()):
    """DM のメッセージの代わりを作ります。"""
    return types.SimpleNamespace(author=types.SimpleNamespace(id=uid, bot=False), content=content, guild=None,
                                 attachments=list(attachments), stickers=list(stickers), channel=DmChannel())


@pytest.fixture
def member(world):
    """メンバーの確認が、常に成功する App です。"""
    async def yes(user_id):
        return True

    world.is_member = yes
    return world


def posted_messages(world):
    """投稿チャンネルのメッセージです。"""
    return list(world.fake.post.messages.values())


async def send_modal(world, uid, text):
    """投稿の画面から送ります。"""
    modal = AnonModal(world)
    modal.content._value = text
    ia = UiInteraction(uid)
    await modal.on_submit(ia)
    return ia


async def test_posted_notice_can_be_turned_off_but_errors_stay(world):
    await world.user_settings.set_posted_notice(AUTHOR, False)
    ia = await send_modal(world, AUTHOR, "本文")
    assert ia.deleted_original and not ia.messages and len(posted_messages(world)) == 1
    await world.words.add(1, "ng", "禁止語")
    blocked = await send_modal(world, AUTHOR, "禁止語です")
    assert not blocked.deleted_original and blocked.messages


async def test_reply_is_notified_only_to_the_author_without_details(world):
    first = await world.post.create(AUTHOR, "元の投稿")
    await world.post.create(OTHER, "返信の本文", str(first.post_id))
    await world.post.create(AUTHOR, "自分への返信", str(first.post_id))
    await world.reply_notice.drain()
    author = await world.fake.fetch_user(AUTHOR)
    assert len(author.dms) == 1 and "返信の本文" not in author.dms[0] and str(OTHER) not in author.dms[0]


@pytest.mark.parametrize("stop", ["setting", "withdraw"])
async def test_reply_notice_can_be_stopped(world, stop):
    first = await world.post.create(AUTHOR, "元の投稿")
    if stop == "setting":
        await world.user_settings.set_reply_dm(AUTHOR, False)
    else:
        await world.consent.withdraw(AUTHOR)
    await world.post.create(OTHER, "返信", str(first.post_id))
    await world.reply_notice.drain()
    assert not (await world.fake.fetch_user(AUTHOR)).dms


async def reveal(world, post_id):
    """投稿を開示します。"""
    row = await world.repos.posts.get(post_id)
    message = world.fake.post.messages[int(row["message_id"])]
    outcome = await world.reveal.reveal(post_id, "reaction")
    return outcome, message


async def test_original_post_gets_the_author_after_reveal(world):
    res = await world.post.create(AUTHOR, "本文")
    _, message = await reveal(world, res.post_id)
    field = next(f for f in message.embeds[0].fields if f.name == REVEALED_FIELD)
    assert f"<@{AUTHOR}>" in field.value


async def test_older_posts_are_not_rewritten(world):
    res = await world.post.create(AUTHOR, "本文")
    await world.repos.posts.db.execute("UPDATE posts SET show_author=0 WHERE post_id=?", (res.post_id,))
    _, message = await reveal(world, res.post_id)
    assert not any(f.name == REVEALED_FIELD for f in message.embeds[0].fields)
    assert world.fake.reveal.messages


async def test_settings_screen_changes_values_and_withdraws(world):
    view = await UserSettingsView.create(world, AUTHOR)
    await world.consent.agree(AUTHOR, await world.changes.changes.current_rev())
    view = await UserSettingsView.create(world, AUTHOR)
    ia = UiInteraction(AUTHOR)
    await button(view, "返信の DM").callback(ia)
    assert not (await world.user_settings.get(AUTHOR)).reply_dm and ia.edits
    confirm = UiInteraction(AUTHOR)
    await button(view, "同意を取り消す").callback(confirm)
    assert isinstance(confirm.messages[0][1]["view"], WithdrawView)
    await button(confirm.messages[0][1]["view"], "取り消す").callback(UiInteraction(AUTHOR))
    assert (await world.repos.consents.get(AUTHOR))["withdrawn_at"] is not None


async def test_dm_is_ignored_unless_enabled(member):
    message = dm(AUTHOR, "DM の本文")
    assert (await member.user_settings.get(AUTHOR)).dm_forward == DM_OFF
    await handle_dm(member, message)
    assert not message.channel.sent and not posted_messages(member)


async def test_dm_posts_after_confirmation(member):
    await member.user_settings.set_dm_forward(AUTHOR, DM_CONFIRM)
    message = dm(AUTHOR, "DM の本文")
    await handle_dm(member, message)
    view = message.channel.sent[0][1]["view"]
    assert not posted_messages(member)
    await button(view, "匿名で投稿する").callback(UiInteraction(AUTHOR))
    assert len(posted_messages(member)) == 1


@pytest.mark.parametrize("content, stickers", [("", []), ("あ" * 141, []), ("本文", [types.SimpleNamespace(id=1)])])
async def test_dm_rules_match_the_form(member, content, stickers):
    await member.user_settings.set_dm_forward(AUTHOR, DM_IMMEDIATE)
    message = dm(AUTHOR, content, stickers=stickers)
    await handle_dm(member, message)
    assert message.channel.sent[0][0].startswith("❌") and not posted_messages(member)


async def test_dm_from_non_member_is_refused(member):
    async def no(user_id):
        return False

    member.is_member = no
    await member.user_settings.set_dm_forward(AUTHOR, DM_IMMEDIATE)
    message = dm(AUTHOR, "本文")
    await handle_dm(member, message)
    assert message.channel.sent[0][0] == NOT_MEMBER and not posted_messages(member)


async def test_dm_cannot_skip_consent(strict_world):
    async def yes(user_id):
        return True

    strict_world.is_member = yes
    await strict_world.user_settings.set_dm_forward(AUTHOR, DM_IMMEDIATE)
    message = dm(AUTHOR, "本文")
    await handle_dm(strict_world, message)
    assert message.channel.sent and not posted_messages(strict_world)


async def test_erase_removes_the_settings(world):
    await world.user_settings.set_dm_forward(AUTHOR, DM_IMMEDIATE)
    await world.my_data.erase(AUTHOR)
    assert await world.repos.user_settings.get(AUTHOR) is None
