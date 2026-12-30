"""一般ユーザー向けコマンドです。"""
from __future__ import annotations

import logging

import discord
from discord import app_commands
from discord.ext import commands

from ..ui.views import MyDataView

log = logging.getLogger(__name__)


class PostCog(commands.Cog):
    """投稿の削除・添付付き投稿・通報・自分のデータ・ボタンの再設置。"""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @property
    def app(self):
        """App への参照。"""
        return self.bot.app  # type: ignore[attr-defined]

    @app_commands.command(name="delete_post", description="自分の投稿を削除します（番号指定）")
    @app_commands.guild_only()
    @app_commands.describe(post_number="削除する投稿番号")
    async def delete_post(self, interaction: discord.Interaction, post_number: str):
        """投稿者本人の投稿を削除表示にする。"""
        if not await self.app.guard(interaction, None, "post.delete"):
            return
        await interaction.response.defer(ephemeral=True)
        res = await self.app.post.delete_own(interaction.user.id, post_number)
        await interaction.followup.send(res.message, ephemeral=True)

    @app_commands.command(name="my_data", description="自分のデータの確認・同意の取り消し・削除をします")
    @app_commands.guild_only()
    async def my_data(self, interaction: discord.Interaction):
        """Bot が自分について保存している情報を、本人にだけ見せる。"""
        if not await self.app.guard(interaction, None, "my_data"):
            return
        await interaction.response.send_message(
            await self.app.my_data.summary(interaction.user.id), view=MyDataView(self.app, interaction.user.id),
            ephemeral=True, suppress_embeds=True)

    @app_commands.command(name="report", description="不適切な投稿を管理者に通報します")
    @app_commands.guild_only()
    @app_commands.describe(post_number="通報する投稿番号", reason="理由（200文字まで）")
    async def report(self, interaction: discord.Interaction, post_number: str, reason: str):
        """通報を受け付ける。通報者は一覧に表示されない。"""
        if not await self.app.guard(interaction, None, "report.submit"):
            return
        await interaction.response.defer(ephemeral=True)
        res = await self.app.reports.submit(interaction.user.id, post_number, reason)
        await interaction.followup.send(res.message, ephemeral=True)

    async def _forget(self, message_id: int) -> None:
        """Discord の画面で消された投稿を、返信先の一覧から外します。"""
        row = await self.app.repos.posts.get_by_message(message_id)
        if row is not None:
            self.app.recent.remove(int(row["post_id"]))

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        """まとめて消されたメッセージも、返信先の一覧から外します。"""
        if payload.channel_id == self.app.config.post_channel_id:
            for message_id in payload.message_ids:
                await self._forget(message_id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        """削除されたメッセージを返信先の一覧から外し、最新のボタン付きなら、投稿ボタンを再設置する。"""
        app = self.app
        if payload.channel_id != app.config.post_channel_id:
            return
        await self._forget(payload.message_id)
        last = await app.repos.settings.get_int("last_active_message_id", 0)
        if last and payload.message_id == last:
            from .admin_cog import post_start_message
            await post_start_message(app, reason="reinstall")
