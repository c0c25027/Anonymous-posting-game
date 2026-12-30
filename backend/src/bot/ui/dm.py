"""Bot への DM を匿名投稿にする処理です。利用者が設定で選んだ場合だけ動きます。

本文と添付は、送信を確認する画面のメモリ上だけで扱い、DB とログに残しません。
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import ui

from ..services.drafts import PendingPost
from ..services.post_service import PostResult
from ..services.user_settings import DM_CONFIRM, DM_OFF
from .views import ERROR_TEXT, POST_MAX_CHARS, OwnerOnlyView, post_with_media

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
NOT_MEMBER = "❌ サーバーのメンバーであることを確かめられないため、投稿できません。"
NEED_CONSENT = "投稿の前に、同意や設定の変更の確認が必要です。サーバーの投稿ボタンから進んでください。"


async def handle_dm(app: "App", message: discord.Message) -> None:
    """DM を1件受け取り、設定に応じて、確認を出すか投稿します。

    Args:
        app: App です。
        message: Bot への DM です。
    """
    user_id = message.author.id
    mode = (await app.user_settings.get(user_id)).dm_forward
    if mode == DM_OFF:
        return
    problem = await _problem(app, user_id, message)
    if problem:
        await _say(message.channel, problem)
        return
    post = PendingPost(message.content, "", list(message.attachments),
                       sticker_ids=[s.id for s in getattr(message, "stickers", [])])
    if mode == DM_CONFIRM:
        files = f"（添付 {len(post.files)}個）" if post.files else ""
        await _say(message.channel, f"この DM を匿名で投稿しますか。{files}",
                   view=DmConfirmView(app, user_id, post))
        return
    res = await send_post(app, user_id, post)
    if not res.ok or (await app.user_settings.get(user_id)).posted_notice:
        await _say(message.channel, result_text(res))


async def _problem(app: "App", user_id: int, message: Any) -> str:
    """投稿できない理由を返します。なければ空文字です。確認を出す前にも、同じ判定をします。"""
    if not await app.is_member(user_id):
        return NOT_MEMBER
    ids = [s.id for s in getattr(message, "stickers", [])]
    if len(app.assets.stickers(ids)) != len(ids):
        return "❌ このサーバーのスタンプだけを投稿できます。"
    if not message.content.strip():
        return "❌ 本文がありません。添付だけでは投稿できません。"
    if len(message.content) > POST_MAX_CHARS:
        return f"❌ 本文は{POST_MAX_CHARS}文字までです。"
    allowed = await app.gate.check(user_id)
    if not allowed.ok:
        return allowed.message or NEED_CONSENT
    return ""


async def send_post(app: "App", user_id: int, post: PendingPost) -> PostResult:
    """投稿します。停止・連投・同意・NG 単語は、ふだんの投稿と同じ処理が確かめます。"""
    if post.files:
        return await post_with_media(app, user_id, post)
    return await app.post.create(user_id, post.text.strip(), sticker_ids=post.sticker_ids)


def result_text(res: PostResult) -> str:
    """投稿の結果を、本人に返す文にします。"""
    if res.ok:
        return f"✅ No.{res.post_id:04} 投稿が完了しました。\n{res.url}".rstrip()
    return res.message or (NEED_CONSENT if res.error == "consent" else ERROR_TEXT)


async def _say(channel: Any, text: str, **kwargs: Any) -> None:
    """DM に返信します。送れなければ、種類だけを記録します。"""
    try:
        await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), **kwargs)
    except discord.HTTPException as e:
        log.info("dm reply failed: %s", type(e).__name__)


class DmConfirmView(OwnerOnlyView):
    """DM の内容を投稿するかの確認です。5分で使えなくなります。"""

    def __init__(self, app: "App", user_id: int, post: PendingPost):
        """投稿する人と内容を受け取ります。"""
        super().__init__(app, user_id, timeout=300)
        self.post = post

    @ui.button(label="匿名で投稿する", style=discord.ButtonStyle.primary)
    async def send(self, interaction: discord.Interaction, button: ui.Button):
        """メンバーかを確かめ直して、投稿します。"""
        self.stop()
        await interaction.response.edit_message(content="送信しています…", view=None)
        if not await self.app.is_member(self.user_id):
            await interaction.followup.send(NOT_MEMBER)
            return
        res = await send_post(self.app, self.user_id, self.post)
        await interaction.followup.send(result_text(res), allowed_mentions=discord.AllowedMentions.none())

    @ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        """投稿せずに閉じます。"""
        self.stop()
        await interaction.response.edit_message(content="投稿をやめました。", view=None)
