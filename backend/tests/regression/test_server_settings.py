"""設定の画面、NG 単語、低速モードのテストです。"""
import time

import pytest

from bot.services.word_filter import ALLOW, NG, normalize
from bot.ui.settings import (ApplyView, ServerSettingsView, SlowmodeModal, ThresholdModal, WeeklyModal, WordsModal,
                             WordsView)
from bot.ui.views import PostButtonView
from tests.interactions import UiInteraction, button

OWNER, USER = 1, 910010


async def press(view, label, uid):
    ia = UiInteraction(uid)
    await button(view, label).callback(ia)
    return ia


async def open_from_button(world, uid):
    ia = UiInteraction(uid)
    await PostButtonView(world).settings_button.callback(ia)
    assert ia.all_private()
    return ia.messages[0][1]


async def submit(modal, uid, **values):
    for name, value in values.items():
        item = getattr(modal, name)
        if hasattr(item, "_values"):
            item._values = [value]
        else:
            item._value = value
    ia = UiInteraction(uid)
    await modal.on_submit(ia)
    assert ia.all_private()
    return ia


async def test_server_settings_are_only_for_admins(world):
    mine = (await open_from_button(world, USER))["view"]
    assert not any(getattr(i, "label", "") == "サーバーの設定" for i in mine.children)
    view = (await open_from_button(world, OWNER))["view"]
    ia = await press(view, "サーバーの設定", OWNER)
    assert isinstance(ia.messages[0][1]["view"], ServerSettingsView) and ia.all_private()


@pytest.mark.parametrize("label", ["開示の数", "週次開示", "低速モード", "ルール", "NG"])
async def test_every_operation_checks_the_role_again(world, label):
    ia = await press(ServerSettingsView(world, USER), label, USER)
    assert ia.modal is None and "権限がありません" in ia.text


async def test_threshold_is_applied_only_after_confirmation(world):
    before = await world.conditions.threshold()
    ia = await submit(ThresholdModal(world, before), OWNER, number="12")
    view = ia.messages[0][1]["view"]
    assert isinstance(view, ApplyView) and await world.conditions.threshold() == before
    done = await press(view, "反映する", OWNER)
    assert "12" in done.text and await world.conditions.threshold() == 12
    assert await world.changes.changes.current_rev() > 0
    low = await submit(ThresholdModal(world, 12), OWNER, number="1")
    assert "以上の値" in low.text and await world.conditions.threshold() == 12


async def test_weekly_is_changed_from_the_screen(world):
    current = await world.repos.settings.weekly_settings()
    ia = await submit(WeeklyModal(world, current), OWNER, enabled="1", count="2", weekday="4", time="20:30")
    await press(ia.messages[0][1]["view"], "反映する", OWNER)
    new = await world.repos.settings.weekly_settings()
    assert (new["weekly_reveal_enabled"], new["weekly_reveal_count"], new["weekly_reveal_weekday"],
            new["weekly_reveal_hour"], new["weekly_reveal_minute"]) == (1, 2, 4, 20, 30)
    bad = await submit(WeeklyModal(world, new), OWNER, enabled="1", count="2", weekday="4", time="25:00")
    assert "hour" in bad.text


async def test_slowmode_stops_the_next_post_before_the_form_and_survives_restart(world):
    assert (await world.post.create(USER, "ひとつめ")).ok
    assert "60秒" in (await submit(SlowmodeModal(world, 0), OWNER, number="60")).text
    ia = UiInteraction(USER)
    await PostButtonView(world).post_button.callback(ia)
    assert ia.modal is None and "低速モード" in ia.text
    assert (await world.post.create(USER, "ふたつめ")).error == "slow"
    assert (await world.post.create(USER + 1, "別の人")).ok
    await world.db.execute("UPDATE posts SET timestamp=?", (time.time() - 61,))
    assert (await world.post.create(USER, "時間が経った")).ok
    assert "0〜" in (await submit(SlowmodeModal(world, 0), OWNER, number="99999")).text


def test_normalize_ignores_width_case_kana_and_spaces():
    assert normalize("Ａ b\u200bカ") == normalize("aBか")


async def test_ng_words_are_empty_at_first_and_block_without_saving_text(world, caplog):
    assert await world.words.words(NG) == []
    assert (await world.post.create(USER, "ばかな話")).ok
    await submit(WordsModal(world, NG, True), OWNER, text="バカ\n\n")
    res = await world.post.create(USER, "お ば か")
    assert res.error == "ng" and "ばか" not in res.message
    assert len(world.fake.post.messages) == 1
    await submit(WordsModal(world, ALLOW, True), OWNER, text="バカンス")
    assert (await world.post.create(USER, "ばかんすに行く")).ok
    assert (await world.post.create(USER, "バカンスはバカ")).error == "ng"
    listing = await press(WordsView(world, OWNER), "一覧", OWNER)
    assert "バカンス" in listing.text and listing.all_private()
    await submit(WordsModal(world, NG, False), OWNER, text="ばか")
    assert (await world.post.create(USER, "バカ")).ok
    dump = "".join(str(tuple(r)) for r in await world.db.fetchall("SELECT * FROM audit_logs"))
    assert "バカ" not in dump and "ばか" not in caplog.text


async def test_blocked_post_can_be_resumed(world):
    from bot.ui.views import AnonModal
    await submit(WordsModal(world, NG, True), OWNER, text="禁句")
    modal = AnonModal(world)
    modal.content._value = "これは禁句です"
    ia = UiInteraction(USER)
    await modal.on_submit(ia)
    assert "使えない言葉" in ia.text and world.drafts.get(USER).text == "これは禁句です"
