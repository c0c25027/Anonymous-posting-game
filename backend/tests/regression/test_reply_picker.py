"""返信先の一覧と、投稿画面の統合のテストです。"""
import discord

from bot.services.recent_posts import LIMIT, WINDOW_SECONDS, RecentPost, RecentPosts, clean
from bot.ui.views import AdminCustomModal, AnonModal, PostButtonView, ReplyNumberModal, ResumeView
from tests.interactions import UiInteraction, button
from tests.media_files import attachment, image_bytes


def choices(modal):
    """返信先の選択肢の値を、上から順に返します。"""
    return [o.value for o in modal.reply.select.options]


async def send(world, text="返事", chosen=None, typed="", files=(), uid=10):
    """入力画面を開いて送信します。typed があれば、「番号を入力」から番号も送ります。"""
    modal = AnonModal(world)
    modal.content._value = text
    modal.reply.select._values = [chosen] if chosen else []
    modal.files._values = list(files)
    ia = UiInteraction(uid)
    await modal.on_submit(ia)
    assert ia.all_private()
    if not typed:
        return ia
    return await type_number(ia, typed, uid)


async def type_number(ia, typed, uid=10):
    """「番号を入力」を押して、番号を送ります。"""
    press = UiInteraction(uid)
    await button(ia.messages[-1][1]["view"], "番号を入力").callback(press)
    number = press.modal
    assert isinstance(number, ReplyNumberModal)
    number.number._value = typed
    done = UiInteraction(uid)
    await number.on_submit(done)
    assert done.all_private()
    return done


def messages(world):
    """投稿チャンネルのメッセージです。"""
    return list(world.fake.post.messages.values())


def test_form_fits_in_a_discord_modal_and_defaults_to_no_reply(world):
    for modal in (AnonModal(world, "条件"), AdminCustomModal(world, "条件")):
        assert len(modal.children) <= 5 and modal.to_dict()["components"]
        first = modal.reply.select.options[0]
        assert (first.value, first.default) == ("none", True)
        assert choices(modal) == ["none", "older"]


def test_form_order_is_notice_text_files_reply(world):
    modal = AnonModal(world, "条件")
    notice, content, files, reply = modal.children
    assert isinstance(notice, discord.ui.TextDisplay)
    assert (content.component, files.component, reply.component) == (modal.content, modal.files, modal.reply.select)


async def test_recent_posts_are_listed_newest_first_and_can_be_replied_to(world):
    first = await world.post.create(10, "ひとつめ")
    second = await world.post.create(11, "ふたつめ")
    assert choices(AnonModal(world)) == ["none", str(second.post_id), str(first.post_id), "older"]
    await send(world, chosen=str(first.post_id))
    target, _, reply = messages(world)
    assert reply.reference.message_id == target.id


async def test_older_post_is_replied_to_by_number(world):
    first = await world.post.create(10, "ひとつめ")
    world.recent.remove(first.post_id)  # 一覧にない投稿
    await send(world, chosen="older", typed=str(first.post_id))
    assert messages(world)[-1].reference.message_id == messages(world)[0].id


async def test_no_choice_means_no_reply(world):
    await world.post.create(10, "ひとつめ")
    await send(world)
    assert messages(world)[-1].reference is None


async def test_other_waits_for_the_number_and_bad_numbers_are_asked_again(world):
    await world.post.create(10, "ひとつめ")
    ia = await send(world, "書いた文", chosen="older")
    assert len(messages(world)) == 1
    again = await type_number(ia, "abc")
    assert "数字で入力" in again.text and len(messages(world)) == 1
    ok = await type_number(again, "9999")
    assert "返信なしで投稿しました" in ok.text and len(messages(world)) == 2


async def press_post(world, uid=10):
    ia = UiInteraction(uid)
    await PostButtonView(world).post_button.callback(ia)
    return ia


async def test_unfinished_post_can_be_resumed_only_when_something_is_left(world):
    assert isinstance((await press_post(world)).modal, AnonModal)
    await send(world, "書きかけ", chosen="older")  # 番号を入力せずにやめる
    ask = await press_post(world)
    assert ask.modal is None and "続きから書きますか" in ask.text and ask.all_private()
    assert isinstance(ask.messages[0][1]["view"], ResumeView)
    cont = UiInteraction(10)
    await button(ask.messages[0][1]["view"], "続きから書く").callback(cont)
    assert cont.modal.content.default == "書きかけ"
    assert [o.value for o in cont.modal.reply.select.options if o.default] == ["older"]
    assert isinstance((await press_post(world, uid=11)).modal, AnonModal)  # 他の人には出ません
    fresh = UiInteraction(10)
    await button(ask.messages[0][1]["view"], "新しく書く").callback(fresh)
    assert fresh.modal.content.default is None
    assert isinstance((await press_post(world)).modal, AnonModal)


async def test_resumed_post_keeps_the_attachment_and_is_forgotten_after_posting(world):
    picture = attachment(image_bytes("PNG"), "a.png")
    ia = await send(world, "写真つき", chosen="older", files=[picture])
    assert not messages(world)
    draft = world.drafts.get(10)
    modal = AnonModal(world, draft=draft)
    modal.content._value = "写真つき"
    modal.reply.select._values = []
    done = UiInteraction(10)
    await modal.on_submit(done)
    assert "投稿が完了しました" in done.text and len(messages(world)) == 1
    assert messages(world)[0].attachments and world.drafts.get(10) is None
    assert ia.all_private()


async def test_drafts_expire(world):
    now = [0.0]
    from bot.services.drafts import DRAFT_SECONDS, DraftStore, PendingPost
    store = DraftStore(clock=lambda: now[0])
    store.put(1, PendingPost("本文"))
    now[0] = DRAFT_SECONDS + 1
    assert store.get(1) is None


async def test_success_message_links_to_the_post(world):
    ia = await send(world, "本文")
    assert messages(world)[0].jump_url in ia.text


async def test_deleted_posts_leave_the_list(world):
    own = await world.post.create(10, "自分で消す")
    by_admin = await world.post.create(11, "管理者が消す")
    assert (await world.post.delete_own(10, str(own.post_id))).ok
    assert (await world.post.delete_by_admin(1, by_admin.post_id, "理由")).ok
    assert choices(AnonModal(world)) == ["none", "older"]


async def test_list_is_rebuilt_from_the_channel_and_database(world):
    kept = await world.post.create(10, "残る")
    gone = await world.post.create(11, "消した")
    await world.post.delete_own(11, str(gone.post_id))
    await world.fake.post.send(content="投稿ではないメッセージ")
    world.recent = RecentPosts()
    await world.load_recent_posts()
    assert [(p.post_id, p.text) for p in world.recent.items()] == [(kept.post_id, "残る")]


def test_list_drops_old_posts_and_keeps_the_limit():
    now = [1_000_000.0]
    recent = RecentPosts(clock=lambda: now[0])
    for i in range(1, LIMIT + 6):
        recent.add(i, "本文", False)
    assert [p.post_id for p in recent.items()] == list(range(LIMIT + 5, 5, -1))
    now[0] += WINDOW_SECONDS + 1
    assert recent.items() == []


def test_full_text_of_a_normal_post_fits_in_one_choice():
    text = "あ" * 140
    label, description = RecentPost(12345, text, True, 0).parts()
    assert len(label) <= 100 and len(description) <= 100
    assert (label + description).endswith(text) and label.startswith("No.12345 📎 ")


def test_long_admin_post_is_cut_within_the_limit():
    label, description = RecentPost(1, "😀" * 4000, False, 0).parts()
    assert len(label.encode("utf-16-le")) // 2 <= 100
    assert len(description.encode("utf-16-le")) // 2 <= 100 and description.endswith("…")


def test_spoilers_and_mentions_are_not_shown_in_the_list():
    assert clean("これは||犯人||です\n<@123456> <:ok:999>") == "これは(伏せ字)です @… :ok:"
    assert clean("閉じない||秘密") == "閉じない(伏せ字)"


async def test_attachment_can_be_added_to_a_normal_post_and_a_reply(world):
    first = await world.post.create(10, "ひとつめ")
    ia = await send(world, "写真です", str(first.post_id),
                    files=[attachment(image_bytes("PNG"), "a.png")])
    msg = messages(world)[-1]
    assert "完了しました" in ia.text and msg.embeds[0].description == "写真です"
    assert [a.filename for a in msg.attachments] == ["image_1.png"]
    assert msg.reference.message_id == messages(world)[0].id
    assert AnonModal(world).reply.select.options[1].label.startswith(f"No.{first.post_id + 1:04} 📎 ")


async def test_new_messages_have_no_media_button_but_old_ones_still_open_the_form(world):
    assert "anon_image_post_btn" not in {i.custom_id for i in PostButtonView.for_message(world).children}
    ia = UiInteraction(10)
    await PostButtonView(world).media_button.callback(ia)
    assert isinstance(ia.modal, AnonModal) and isinstance(ia.modal.files, discord.ui.FileUpload)
