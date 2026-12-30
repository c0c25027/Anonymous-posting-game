"""📢 ボタンの先の、削除と通報の画面です。投稿は一覧から選び、一覧にないものだけ番号を入力します。"""
from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING, Any

import discord
from discord import ui

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
ERROR_TEXT = "❌ エラーが発生しました。しばらく経ってから再試行してください。"
OTHER = "other"      # 一覧にない投稿(番号を入力する)
TELL_LABEL = "匿名Botの管理者に知らせる"
NOT_DISCORD = "⚠️ Discord への通報ではありません。このサーバーの Bot 管理者に届きます。"
PICK_LIMIT = 24      # 選択肢は25個までです。「その他」の1個を引いた数です


class _Modal(ui.Modal):
    """入力画面の土台です。想定外のエラーは、詳細をログだけに残します。"""

    def __init__(self, app: "App"):
        """App を受け取ります。"""
        super().__init__()
        self.app = app

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        """未処理の例外を記録し、本人には決まった文を返します。"""
        log.error("manage modal error: %s", type(error).__name__, exc_info=error)
        if interaction.response.is_done():
            await interaction.followup.send(ERROR_TEXT, ephemeral=True)
        else:
            await interaction.response.send_message(ERROR_TEXT, ephemeral=True)


class ManageChoiceView(ui.View):
    """「自分の投稿を削除」と「匿名Botの管理者に知らせる」を選ぶ画面です。"""

    def __init__(self, app: "App"):
        """App を受け取ります。"""
        super().__init__(timeout=300)
        self.app = app

    @ui.button(label="自分の投稿を削除", style=discord.ButtonStyle.secondary, emoji="🗑️")
    async def delete(self, interaction: discord.Interaction, button: ui.Button):
        """削除する投稿を選ぶ画面を出します(自分の投稿だけが並びます)。"""
        rows = await self.app.repos.posts.own_active(interaction.user.id, PICK_LIMIT)
        texts = {p.post_id: p.text for p in self.app.recent.items()}
        options = [_option(int(r["post_id"]), texts.get(int(r["post_id"])), float(r["timestamp"])) for r in rows]
        await interaction.response.send_message("削除する投稿を選んでください。", ephemeral=True,
                                                view=DeletePickView(self.app, options))

    @ui.button(label=TELL_LABEL, style=discord.ButtonStyle.danger, emoji="🚨")
    async def report(self, interaction: discord.Interaction, button: ui.Button):
        """通報する投稿を選ぶ画面を出します(直近の、自分以外の投稿が並びます)。"""
        own = set(await self.app.repos.posts.ids_by_author(interaction.user.id))
        options = [_option(p.post_id, p.text, p.posted_at) for p in self.app.recent.items() if p.post_id not in own]
        await interaction.response.send_message("管理者に知らせる投稿を選んでください。", ephemeral=True,
                                                view=ReportPickView(self.app, options[:PICK_LIMIT]))


def _option(post_id: int, text: str | None, posted_at: float) -> discord.SelectOption:
    """投稿1件の選択肢を作ります。

    Args:
        post_id: 投稿番号です。
        text: 一覧に出せる本文です(持っていなければ None)。
        posted_at: 投稿した時刻です。
    """
    when = datetime.datetime.fromtimestamp(posted_at, datetime.timezone(datetime.timedelta(hours=9)))
    label = f"No.{post_id:04} {text}" if text else f"No.{post_id:04}"
    return discord.SelectOption(label=label[:80], description=f"{when:%m/%d %H:%M} に投稿", value=str(post_id))


class _PickView(ui.View):
    """投稿を1件選ぶ画面の土台です。"""

    def __init__(self, app: "App", options: list[discord.SelectOption]):
        """選択欄を作ります。末尾に「その他」を加えます。

        Args:
            app: App です。
            options: 投稿の選択肢です。
        """
        super().__init__(timeout=300)
        self.app = app
        options = options + [discord.SelectOption(label="その他（番号を入力）", value=OTHER)]
        self.select = ui.Select(options=options, placeholder="投稿を選ぶ")
        self.select.callback = self.picked
        self.add_item(self.select)

    async def picked(self, interaction: discord.Interaction) -> None:
        """選ばれたときの処理です(画面ごとに決めます)。"""
        raise NotImplementedError


class DeletePickView(_PickView):
    """削除する投稿を選びます。"""

    async def picked(self, interaction: discord.Interaction) -> None:
        """選んだ投稿の確認を出します。「その他」なら番号の入力画面を開きます。"""
        value = self.select.values[0]
        if value == OTHER:
            await interaction.response.send_modal(DeleteModal(self.app))
        else:
            await confirm_delete(self.app, interaction, value)


class ReportPickView(_PickView):
    """通報する投稿を選びます。"""

    async def picked(self, interaction: discord.Interaction) -> None:
        """理由の入力画面を開きます。「その他」なら番号も入力します。"""
        value = self.select.values[0]
        await interaction.response.send_modal(ReportModal(self.app, None if value == OTHER else int(value)))


async def confirm_delete(app: "App", interaction: discord.Interaction, post_number: str) -> None:
    """削除できる投稿かを確かめて、確認の画面を出します。

    Args:
        app: App です。
        interaction: まだ応答していないインタラクションです。
        post_number: 投稿番号です。
    """
    number, error = await app.post.check_own(interaction.user.id, post_number)
    if error:
        await interaction.response.send_message(error, ephemeral=True)
        return
    await interaction.response.send_message(
        f"No.{number:04} を削除しますか。元に戻せません。", ephemeral=True,
        view=DeleteConfirmView(app, interaction.user.id, number))


class DeleteConfirmView(ui.View):
    """削除の確認です。"""

    def __init__(self, app: "App", user_id: int, number: int):
        """本人の ID と、投稿番号を受け取ります。"""
        super().__init__(timeout=300)
        self.app, self.user_id, self.number = app, user_id, number

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """本人以外の操作を受け付けません。"""
        return interaction.user.id == self.user_id

    @ui.button(label="削除する", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: ui.Button):
        """削除して、結果を本人にだけ返します。"""
        await interaction.response.defer(ephemeral=True)
        res = await self.app.manage.delete(self.user_id, str(self.number))
        await interaction.followup.send(res.message, ephemeral=True)
        self.stop()

    @ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: ui.Button):
        """何もせずに閉じます。"""
        await interaction.response.edit_message(content="削除をやめました。", view=None)
        self.stop()


class DeleteModal(_Modal, title="自分の投稿を削除"):
    """一覧にない投稿を削除するときの、番号の入力画面です。"""

    def __init__(self, app: "App"):
        """入力欄を作ります。"""
        super().__init__(app)
        self.number = ui.TextInput(required=True, max_length=10, placeholder="例: 12")
        self.add_item(ui.Label(text="削除したい投稿番号", description="No. の数字だけを入力してください",
                               component=self.number))

    async def on_submit(self, interaction: discord.Interaction):
        """確認の画面を出します。"""
        await confirm_delete(self.app, interaction, self.number.value)


class ReportModal(_Modal, title=TELL_LABEL):
    """通報の理由の入力画面です。一覧にない投稿では、番号も入力します。"""

    def __init__(self, app: "App", post_id: int | None = None):
        """入力欄を作ります。

        Args:
            app: App です。
            post_id: 選んだ投稿の番号です。None なら番号の欄を出します。
        """
        super().__init__(app)
        self.post_id = post_id
        self.number = ui.TextInput(required=True, max_length=10, placeholder="例: 12")
        target = "" if post_id is None else f"\n知らせる投稿: No.{post_id:04}"
        self.add_item(ui.TextDisplay(NOT_DISCORD + target))
        if post_id is None:
            self.add_item(ui.Label(text="知らせたい投稿番号", description="No. の数字だけを入力してください",
                                   component=self.number))
        self.reason = ui.TextInput(style=discord.TextStyle.paragraph, required=True, max_length=200,
                                   placeholder="理由（200文字まで）")
        self.add_item(ui.Label(text="理由", description="知らせた人は、投稿者には伝わりません", component=self.reason))

    async def on_submit(self, interaction: discord.Interaction):
        """通報を受け付け、結果を本人にだけ返します。"""
        await interaction.response.defer(ephemeral=True, thinking=True)  # 右クリックから開いた場合も、応答できます
        number: Any = self.number.value if self.post_id is None else str(self.post_id)
        res = await self.app.manage.report(interaction.user.id, number, self.reason.value)
        await interaction.followup.send(res.message, ephemeral=True)
