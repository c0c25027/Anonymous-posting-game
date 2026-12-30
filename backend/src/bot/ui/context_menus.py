"""匿名投稿を右クリック(長押し)して使うメニューの処理です。

結果はすべて、操作した本人にだけ返します。投稿者を調べる操作は作りません。
"""
from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord import ui

from ..services.restriction_service import PERIODS, REASON_MAX
from .manage import ReportModal, _Modal, confirm_delete
from .views import OwnerOnlyView, open_post_form, pass_gate

if TYPE_CHECKING:
    from ..app import App

NOT_ANON = "❌ このメニューは、匿名投稿の Bot が投稿したメッセージで使えます。"


async def anon_post_number(app: "App", interaction: discord.Interaction, message: discord.Message) -> int | None:
    """右クリックしたメッセージの投稿番号を返します。匿名投稿でなければ、断って None を返します。

    Args:
        app: App です。
        interaction: まだ応答していないインタラクションです。
        message: 右クリックしたメッセージです。
    """
    row = await app.repos.posts.get_by_message(message.id)
    if row is None or row["state"] != 1:
        await interaction.response.send_message(NOT_ANON, ephemeral=True)
        return None
    return int(row["post_id"])


async def reply(app: "App", interaction: discord.Interaction, message: discord.Message) -> None:
    """「匿名で返信」です。返信先を固定した入力画面を開きます。同意などの確認は投稿ボタンと同じです。"""
    if not await app.guard(interaction, None, "menu.reply"):
        return
    number = await anon_post_number(app, interaction, message)
    if number is None:
        return

    async def proceed(i: discord.Interaction) -> None:
        await open_post_form(app, i, reply_to=number)
    await pass_gate(app, interaction, proceed)


async def delete(app: "App", interaction: discord.Interaction, message: discord.Message) -> None:
    """「自分の匿名投稿を削除」です。本人の投稿なら、確認の画面を出します。"""
    if not await app.guard(interaction, None, "menu.delete"):
        return
    number = await anon_post_number(app, interaction, message)
    if number is not None:
        await confirm_delete(app, interaction, str(number))


async def tell(app: "App", interaction: discord.Interaction, message: discord.Message) -> None:
    """「匿名Botの管理者に知らせる」です。理由の入力画面を開きます。"""
    if not await app.guard(interaction, None, "menu.report"):
        return
    number = await anon_post_number(app, interaction, message)
    if number is not None:
        await interaction.response.send_modal(ReportModal(app, number))


async def manage(app: "App", interaction: discord.Interaction, message: discord.Message) -> None:
    """「匿名投稿の管理」です。管理者にだけ、削除と投稿の停止を出します。"""
    if not await app.guard(interaction, "admin", "menu.manage"):
        return
    number = await anon_post_number(app, interaction, message)
    if number is None:
        return
    await interaction.response.send_message(f"No.{number:04} に行う操作を選んでください。投稿者は表示しません。",
                                            ephemeral=True, view=AdminPostView(app, interaction.user.id, number))


class AdminPostView(OwnerOnlyView):
    """管理者が、1件の投稿に行う操作を選ぶ画面です。"""

    def __init__(self, app: "App", user_id: int, number: int):
        """操作する管理者の ID と、投稿番号を受け取ります。"""
        super().__init__(app, user_id, timeout=300)
        self.number = number

    @ui.button(label="投稿を削除", style=discord.ButtonStyle.danger)
    async def delete(self, interaction: discord.Interaction, button: ui.Button):
        """理由を入力して削除する画面を開きます。"""
        if await self.app.guard(interaction, "admin", "menu.admin_delete"):
            await interaction.response.send_modal(AdminDeleteModal(self.app, self.number))

    @ui.button(label="この投稿者の投稿を止める", style=discord.ButtonStyle.secondary)
    async def stop_author(self, interaction: discord.Interaction, button: ui.Button):
        """期間と理由を入力する画面を開きます。"""
        if await self.app.guard(interaction, "admin", "menu.admin_stop"):
            await interaction.response.send_modal(StopModal(self.app, self.number))


class AdminDeleteModal(_Modal, title="匿名投稿を削除"):
    """管理者が投稿を削除するときの、理由の入力画面です。送信すると削除します。"""

    def __init__(self, app: "App", number: int):
        """投稿番号を受け取ります。"""
        super().__init__(app)
        self.number = number
        self.add_item(ui.TextDisplay(f"No.{number:04} を削除します。元に戻せません。"))
        self.reason = ui.TextInput(required=True, max_length=REASON_MAX)
        self.add_item(ui.Label(text="理由", description="記録に残ります", component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        """権限を確かめ直してから削除します。"""
        if not await self.app.guard(interaction, "admin", "menu.admin_delete"):
            return
        await interaction.response.defer(ephemeral=True)
        res = await self.app.post.delete_by_admin(interaction.user.id, self.number, self.reason.value)
        await interaction.followup.send(res.message, ephemeral=True)


class StopModal(_Modal, title="投稿を止める"):
    """投稿の停止の、期間と理由の入力画面です。"""

    def __init__(self, app: "App", number: int):
        """投稿番号を受け取ります。"""
        super().__init__(app)
        self.number = number
        self.period = ui.Select(options=[discord.SelectOption(label=label, value=str(hours))
                                         for hours, label in PERIODS.items()])
        self.add_item(ui.Label(text="期間", component=self.period))
        self.reason = ui.TextInput(required=True, max_length=REASON_MAX)
        self.add_item(ui.Label(text="理由", description="止められた本人に表示します", component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        """停止します(権限は停止の処理が確かめます)。"""
        res = await self.app.restrictions.stop(interaction.user.id, str(self.number),
                                               int(self.period.values[0]), self.reason.value)
        await interaction.response.send_message(res.message, ephemeral=True)
