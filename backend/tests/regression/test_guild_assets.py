"""サーバーの絵文字とスタンプのテストです。"""
import types

import pytest

from bot.services.drafts import PendingPost
from bot.ui.views import AnonModal
from tests.interactions import UiInteraction

USER = 910001


class Emoji(types.SimpleNamespace):
    """サーバーの絵文字の代わりです。"""

    def __str__(self):
        """Discord と同じ書式にします。"""
        return f"<:{self.name}:{self.id}>"


@pytest.fixture
def guild(world):
    """絵文字とスタンプを1つずつ持つサーバーです。"""
    value = types.SimpleNamespace(emojis=[Emoji(name="neko", id=11, available=True, roles=[])],
                                  stickers=[types.SimpleNamespace(name="wave", id=22, available=True)])
    world.client.get_guild = lambda guild_id: value
    return value


def last_message(world):
    """投稿チャンネルの、最後のメッセージです。"""
    return list(world.fake.post.messages.values())[-1]


@pytest.mark.parametrize("text, shown", [
    (":neko: です", "<:neko:11> です"),
    (":none: と `:neko:`", ":none: と `:neko:`"),
    ("<:neko:11>", "<:neko:11>"),
])
async def test_emoji_names_are_replaced_only_outside_code(world, guild, text, shown):
    assert world.assets.expand(text) == shown


async def test_sticker_is_sent_and_unknown_ids_are_dropped(world, guild):
    await world.post.create(USER, ":neko:", sticker_ids=[22, 999])
    sent = world.fake.post.sent[-1]
    assert [s.id for s in sent["stickers"]] == [22]
    assert last_message(world).embeds[0].description == "<:neko:11>"


async def test_form_offers_stickers_within_the_component_limit(world, guild):
    modal = AnonModal(world, "条件", PendingPost("本文", sticker_ids=[22]))
    assert len(modal.children) == 5 and [o.default for o in modal.sticker.options] == [True]
    modal.sticker._values = ["22"]
    modal.content._value = "本文"
    await modal.on_submit(UiInteraction(USER))
    assert [s.id for s in world.fake.post.sent[-1]["stickers"]] == [22]


async def test_form_has_no_sticker_field_without_stickers(world):
    assert AnonModal(world).sticker is None
