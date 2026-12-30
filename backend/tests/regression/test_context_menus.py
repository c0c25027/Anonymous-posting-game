"""右クリック(長押し)のメニューのテストです。"""
import types

import pytest

from bot.cogs.menu_cog import MENUS
from bot.ui import context_menus as menus
from bot.ui.manage import NOT_DISCORD, DeleteConfirmView, ReportModal
from bot.ui.views import AnonModal, ResumeView
from tests.interactions import UiInteraction, button

OWNER, AUTHOR, OTHER = 1, 910001, 910002


async def posted(world, uid=AUTHOR, text="元の投稿"):
    res = await world.post.create(uid, text)
    row = await world.repos.posts.get(res.post_id)
    return res.post_id, types.SimpleNamespace(id=int(row["message_id"]))


async def use(handler, world, uid, message):
    ia = UiInteraction(uid)
    await handler(world, ia, message)
    assert ia.all_private()
    return ia


def test_menu_names_fit_discord_limits_and_avoid_report_words():
    names = [name for name, _ in MENUS]
    assert len(names) == len(set(names)) <= 5 and all(1 <= len(n) <= 32 for n in names)
    assert not any("通報" in n or "報告" in n for n in names)


@pytest.mark.parametrize("handler", [menus.reply, menus.delete, menus.tell, menus.manage])
async def test_other_messages_are_refused(world, handler):
    ia = await use(handler, world, OWNER, types.SimpleNamespace(id=123456))
    assert ia.modal is None and ia.text == menus.NOT_ANON


async def test_reply_fixes_the_target_and_posts(world):
    number, message = await posted(world)
    modal = (await use(menus.reply, world, OTHER, message)).modal
    assert isinstance(modal, AnonModal) and modal.reply is None and len(modal.children) <= 5
    assert any(f"No.{number:04}" in str(getattr(c, "content", "")) for c in modal.children)
    modal.content._value = "返信です"
    ia = UiInteraction(OTHER)
    await modal.on_submit(ia)
    sent = list(world.fake.post.messages.values())[-1]
    assert sent.reference.message_id == message.id and ia.all_private()


async def test_reply_keeps_the_target_when_resuming_a_draft(world):
    number, message = await posted(world)
    world.drafts.put(OTHER, menus_draft("書きかけ"))
    view = (await use(menus.reply, world, OTHER, message)).messages[0][1]["view"]
    assert isinstance(view, ResumeView)
    ia = UiInteraction(OTHER)
    await button(view, "続きから書く").callback(ia)
    assert ia.modal.reply_to == number and ia.modal.content.default == "書きかけ"


def menus_draft(text):
    from bot.services.drafts import PendingPost
    return PendingPost(text, "")


async def test_delete_is_for_the_author_only(world):
    _, message = await posted(world)
    other = await use(menus.delete, world, OTHER, message)
    assert "他人の投稿は削除できません" in other.text and "view" not in other.messages[0][1]
    view = (await use(menus.delete, world, AUTHOR, message)).messages[0][1]["view"]
    assert isinstance(view, DeleteConfirmView)


async def test_tell_says_it_is_not_a_discord_report(world):
    _, message = await posted(world)
    modal = (await use(menus.tell, world, OTHER, message)).modal
    assert isinstance(modal, ReportModal)
    assert any(NOT_DISCORD in str(getattr(c, "content", "")) for c in modal.children)


async def test_manage_is_for_admins_and_never_shows_the_author(world):
    number, message = await posted(world)
    assert "権限がありません" in (await use(menus.manage, world, AUTHOR, message)).text
    ia = await use(menus.manage, world, OWNER, message)
    view = ia.messages[0][1]["view"]
    assert str(AUTHOR) not in ia.text

    stop = UiInteraction(OWNER)
    await button(view, "止める").callback(stop)
    stop.modal.period._values = ["24"]
    stop.modal.reason._value = "理由"
    done = UiInteraction(OWNER)
    await stop.modal.on_submit(done)
    assert str(AUTHOR) not in done.text and done.all_private()
    assert (await world.post.create(AUTHOR, "止まるはず")).error == "restricted"

    delete = UiInteraction(OWNER)
    await button(view, "投稿を削除").callback(delete)
    delete.modal.reason._value = "理由"
    done = UiInteraction(OWNER)
    await delete.modal.on_submit(done)
    assert "削除しました" in done.text and (await world.repos.posts.get(number))["deleted"]


async def test_admin_operations_check_the_role_again(world):
    number, _ = await posted(world)
    view = menus.AdminPostView(world, OTHER, number)
    for label in ("投稿を削除", "止める"):
        ia = UiInteraction(OTHER)
        await button(view, label).callback(ia)
        assert ia.modal is None and "権限がありません" in ia.text
    modal = menus.AdminDeleteModal(world, number)
    modal.reason._value = "理由"
    ia = UiInteraction(OTHER)
    await modal.on_submit(ia)
    assert not (await world.repos.posts.get(number))["deleted"]
