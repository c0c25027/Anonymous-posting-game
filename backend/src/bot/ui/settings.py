"""「⚙️ 設定」ボタンの先の画面です。表示は、押した本人だけに見えます。

サーバーの設定は管理者にだけ出し、操作のたびに権限を確かめます。
"""
from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import discord
from discord import ui

from ..services.common import Outcome
from ..services.conditions import WEEKDAYS, weekly_text
from ..services.server_settings import SLOWMODE_MAX, check_threshold, check_weekly
from ..services.user_settings import DM_CONFIRM, DM_IMMEDIATE, DM_LABELS, UserSettings
from ..services.word_filter import ALLOW, KIND_LABEL, NG, WORD_MAX
from ..utils.numbers import parse_number

if TYPE_CHECKING:
    from ..app import App

log = logging.getLogger(__name__)
ERROR_TEXT = "❌ エラーが発生しました。しばらく経ってから再試行してください。"


async def _fail(interaction: discord.Interaction, error: Exception) -> None:
    """未処理の例外を記録し、本人には決まった文を返します。"""
    log.error("settings error: %s", type(error).__name__, exc_info=error)
    if interaction.response.is_done():
        await interaction.followup.send(ERROR_TEXT, ephemeral=True)
    else:
        await interaction.response.send_message(ERROR_TEXT, ephemeral=True)


class _View(ui.View):
    """開いた本人だけが操作できる画面の土台です。"""

    def __init__(self, app: "App", user_id: int):
        """App と、開いた人の ID を受け取ります。"""
        super().__init__(timeout=600)
        self.app, self.user_id = app, user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """本人以外の操作を受け付けません。"""
        return interaction.user.id == self.user_id

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any) -> None:
        """未処理の例外を記録します。"""
        await _fail(interaction, error)


class _Modal(ui.Modal):
    """入力画面の土台です。"""

    def __init__(self, app: "App", **kwargs: Any):
        """App を受け取ります。kwargs は ui.Modal に渡します。"""
        super().__init__(**kwargs)
        self.app = app

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        """未処理の例外を記録します。"""
        await _fail(interaction, error)


async def open_settings(app: "App", interaction: discord.Interaction) -> None:
    """設定の画面を開きます。

    Args:
        app: App です。
        interaction: まだ応答していないインタラクションです。
    """
    user_id = interaction.user.id
    cond = await app.conditions.read()
    embed = discord.Embed(title="⚙️ 設定", color=discord.Color.blurple())
    embed.add_field(name="今の開示の条件", value=cond.one_line(), inline=False)
    slow = await app.server.slowmode()
    if slow:
        embed.add_field(name="低速モード", value=f"次の投稿まで {slow}秒", inline=False)
    view = await UserSettingsView.create(app, user_id)
    _add_user_fields(embed, await app.user_settings.get(user_id), await _consent_text(app, user_id, view.consented))
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


async def _consent_text(app: "App", user_id: int, consented: bool) -> str:
    """同意の状態を、本人に見せる文にします。規約が改まった後は、同意し直しが必要なことも示します。"""
    if not consented:
        return "同意していません(投稿ボタンから同意できます)"
    if (await app.consent.state(user_id)).kind == "first":
        return "同意しています(利用規約が改まったため、次の投稿の前に、もう一度同意が必要です)"
    return "同意しています"


def _add_user_fields(embed: discord.Embed, mine: UserSettings, consent: str) -> None:
    """本人の設定の欄を加えます。"""
    embed.add_field(name="匿名投稿の同意", inline=False, value=consent)
    embed.add_field(name="投稿完了のメッセージ", value="出す" if mine.posted_notice else "出さない(エラーと警告は出します)")
    embed.add_field(name="返信が来たときの DM", value="知らせる" if mine.reply_dm else "知らせない")
    embed.add_field(name="Bot への DM を匿名投稿にする", value=DM_LABELS[mine.dm_forward])


class UserSettingsView(_View):
    """利用者の設定の画面です。管理者には、サーバーの設定への入口も出します。"""

    def __init__(self, app: "App", user_id: int, mine: UserSettings = UserSettings(), consented: bool = False,
                 admin: bool = False):
        """今の設定に合わせて、ボタンの文と、出す部品を決めます。

        Args:
            app: App です。
            user_id: 開いた人です。
            mine: 今の設定です。
            consented: 匿名投稿に同意しているかです(していなければ、取り消しと DM の転送を出しません)。
            admin: 管理者かどうかです。
        """
        super().__init__(app, user_id)
        self.mine, self.consented = mine, consented
        self.notice.label = "完了メッセージを出さない" if mine.posted_notice else "完了メッセージを出す"
        self.reply.label = "返信の DM を止める" if mine.reply_dm else "返信の DM を受け取る"
        for option in self.forward.options:
            option.default = option.value == mine.dm_forward
        if not consented:
            self.remove_item(self.withdraw)
            self.remove_item(self.forward)
        if not admin:
            self.remove_item(self.server)

    @classmethod
    async def create(cls, app: "App", user_id: int) -> "UserSettingsView":
        """今の状態を読んで、画面を作ります。"""
        row = await app.repos.consents.get(user_id)
        return cls(app, user_id, await app.user_settings.get(user_id),
                   row is not None and row["withdrawn_at"] is None,
                   await app.admin.has_role(user_id, "admin"))

    async def _redraw(self, interaction: discord.Interaction, note: str = "") -> None:
        """今の状態で、画面を描き直します。"""
        view = await UserSettingsView.create(self.app, self.user_id)
        embed = discord.Embed(title="⚙️ 設定", color=discord.Color.blurple())
        embed.add_field(name="今の開示の条件", value=(await self.app.conditions.read()).one_line(), inline=False)
        _add_user_fields(embed, view.mine, await _consent_text(self.app, self.user_id, view.consented))
        await interaction.response.edit_message(content=note or None, embed=embed, view=view)

    @ui.button(label="完了メッセージ", style=discord.ButtonStyle.secondary, row=0)
    async def notice(self, interaction: discord.Interaction, button: ui.Button):
        """投稿完了のメッセージの有無を切り替えます。"""
        await self.app.user_settings.set_posted_notice(self.user_id, not self.mine.posted_notice)
        await self._redraw(interaction)

    @ui.button(label="返信の DM", style=discord.ButtonStyle.secondary, row=0)
    async def reply(self, interaction: discord.Interaction, button: ui.Button):
        """返信の DM 通知を切り替えます。"""
        await self.app.user_settings.set_reply_dm(self.user_id, not self.mine.reply_dm)
        await self._redraw(interaction)

    @ui.button(label="同意を取り消す", style=discord.ButtonStyle.danger, row=0)
    async def withdraw(self, interaction: discord.Interaction, button: ui.Button):
        """取り消しの確認を出します。"""
        await interaction.response.send_message(
            "匿名投稿の同意を取り消しますか。未開示の投稿は開示されなくなり、次に投稿するときに同意し直します。",
            ephemeral=True, view=WithdrawView(self.app, self.user_id))

    @ui.select(row=1, options=[discord.SelectOption(label=f"DM: {label}", value=mode)
                               for mode, label in DM_LABELS.items()])
    async def forward(self, interaction: discord.Interaction, select: ui.Select):
        """Bot への DM の扱いを変えます。"""
        mode = select.values[0]
        await self.app.user_settings.set_dm_forward(self.user_id, mode)
        note = ""
        if mode == DM_IMMEDIATE:
            note = "⚠️ Bot に送った DM は、確認なしでそのまま公開されます。送る相手を間違えないでください。"
        elif mode == DM_CONFIRM:
            note = "Bot に DM を送ると、確認のうえ匿名で投稿できます。"
        await self._redraw(interaction, note)

    @ui.button(label="サーバーの設定", style=discord.ButtonStyle.secondary, emoji="🛠️", row=2)
    async def server(self, interaction: discord.Interaction, button: ui.Button):
        """権限を確かめて、サーバーの設定を出します。"""
        if not await self.app.guard(interaction, "admin", "settings.server"):
            return
        await interaction.response.send_message(embed=await server_embed(self.app), ephemeral=True,
                                                view=ServerSettingsView(self.app, self.user_id))


class WithdrawView(_View):
    """同意の取り消しの確認です。"""

    @ui.button(label="取り消す", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: ui.Button):
        """同意を取り消します。"""
        await self.app.consent.withdraw(self.user_id)
        await interaction.response.edit_message(
            content="✅ 同意を取り消しました。投稿とあなたの ID の削除は、/my_data でできます。", view=None)
        self.stop()


async def server_embed(app: "App") -> discord.Embed:
    """サーバーの設定の一覧を作ります。.env で決まる値は、表示だけです。"""
    cfg = app.config
    weekly = await app.repos.settings.weekly_settings()
    slow = await app.server.slowmode()
    embed = discord.Embed(title="🛠️ サーバーの設定", color=discord.Color.blurple())
    embed.add_field(name="開示に必要なリアクション数", value=str(await app.reveal.get_threshold()))
    embed.add_field(name="週次開示", value=weekly_text(weekly))
    embed.add_field(name="低速モード", value=f"{slow}秒" if slow else "オフ")
    embed.add_field(name="サーバーのルール", value="あり" if app.rules.exists else "なし")
    embed.add_field(name="NG 単語", value=f"{len(await app.words.words(NG))}件"
                                          f"（例外 {len(await app.words.words(ALLOW))}件）")
    rate = (f"{cfg.post_rate_seconds}秒に{cfg.post_rate_count}件まで" if cfg.post_rate_count > 0 else "なし")
    embed.add_field(name="Bot の設定ファイル(.env)で決まる値", inline=False, value=(
        f"絵文字: {cfg.target_emoji}\n投稿チャンネル: <#{cfg.post_channel_id}>\n"
        f"開示チャンネル: <#{cfg.reveal_channel_id}>\n投稿者の ID の保存: {cfg.retention_days}日\n連投の制限: {rate}"))
    return embed


async def _ask_to_apply(app: "App", interaction: discord.Interaction, text: str,
                        apply: Callable[[int], Awaitable[Outcome]], action: str) -> None:
    """変更の内容を見せて、「反映する」を待ちます。"""
    await interaction.response.send_message(
        text, ephemeral=True, view=ApplyView(app, interaction.user.id, apply, action))


class ApplyView(_View):
    """設定を反映する前の確認です。"""

    def __init__(self, app: "App", user_id: int, apply: Callable[[int], Awaitable[Outcome]], action: str):
        """反映の処理と、監査に使う操作名を受け取ります。"""
        super().__init__(app, user_id)
        self.apply, self.action = apply, action

    @ui.button(label="反映する", style=discord.ButtonStyle.primary)
    async def yes(self, interaction: discord.Interaction, button: ui.Button):
        """権限を確かめて反映します。"""
        if not await self.app.guard(interaction, "admin", self.action):
            return
        await interaction.response.defer(ephemeral=True)
        self.stop()
        res = await self.apply(self.user_id)
        await interaction.followup.send(res.message, ephemeral=True)

    @ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: ui.Button):
        """何も変えずに閉じます。"""
        await interaction.response.edit_message(content="変更をやめました。", view=None)
        self.stop()


class ServerSettingsView(_View):
    """サーバーの設定を変えるボタンの並びです。"""

    async def _open(self, interaction: discord.Interaction, action: str,
                    make: Callable[[], Awaitable[ui.Modal]]) -> None:
        """権限を確かめて、入力画面を開きます。"""
        if await self.app.guard(interaction, "admin", action):
            await interaction.response.send_modal(await make())

    @ui.button(label="開示の数", style=discord.ButtonStyle.secondary)
    async def threshold(self, interaction: discord.Interaction, button: ui.Button):
        """開示に必要な数の入力画面を開きます。"""
        async def make() -> ui.Modal:
            return ThresholdModal(self.app, await self.app.reveal.get_threshold())
        await self._open(interaction, "set_threshold", make)

    @ui.button(label="週次開示", style=discord.ButtonStyle.secondary)
    async def weekly(self, interaction: discord.Interaction, button: ui.Button):
        """週次開示の入力画面を開きます。"""
        async def make() -> ui.Modal:
            return WeeklyModal(self.app, await self.app.repos.settings.weekly_settings())
        await self._open(interaction, "set_weekly_reveal", make)

    @ui.button(label="低速モード", style=discord.ButtonStyle.secondary)
    async def slowmode(self, interaction: discord.Interaction, button: ui.Button):
        """低速モードの入力画面を開きます。"""
        async def make() -> ui.Modal:
            return SlowmodeModal(self.app, await self.app.server.slowmode())
        await self._open(interaction, "set_slowmode", make)

    @ui.button(label="サーバーのルール", style=discord.ButtonStyle.secondary)
    async def rules(self, interaction: discord.Interaction, button: ui.Button):
        """ルールの入力画面を開きます(/set_rules と同じ画面です)。"""
        from .views import RulesModal  # views がこのモジュールを読むため、ここで読み込みます

        async def make() -> ui.Modal:
            return RulesModal(self.app)
        await self._open(interaction, "set_rules", make)

    @ui.button(label="NG 単語", style=discord.ButtonStyle.secondary)
    async def words(self, interaction: discord.Interaction, button: ui.Button):
        """NG 単語の操作を出します。"""
        if not await self.app.guard(interaction, "admin", "words"):
            return
        await interaction.response.send_message(
            "NG 単語を含む投稿は、送る前に止めます。全角と半角、大文字と小文字、ひらがなとカタカナ、空白の違いは"
            "区別しません。画像の中の文字は調べません。\n短い語は、別の言葉の中でも一致します(例: 「バカ」は「バカンス」にも一致)。"
            "一致させたくない言葉は「例外の言い回し」に登録してください。",
            ephemeral=True, view=WordsView(self.app, self.user_id))


class ThresholdModal(_Modal, title="開示に必要なリアクション数"):
    """開示に必要な数の入力画面です。"""

    def __init__(self, app: "App", current: int):
        """今の値を入れた入力欄を作ります。"""
        super().__init__(app)
        self.number = ui.TextInput(required=True, max_length=4, default=str(current))
        self.add_item(ui.Label(text="必要な数（Bot の1個を含む）", component=self.number))

    async def on_submit(self, interaction: discord.Interaction):
        """値を確かめて、反映の確認を出します。"""
        if not await self.app.guard(interaction, "admin", "set_threshold"):
            return
        count = parse_number(self.number.value)
        error = "❌ 数字で入力してください。" if count is None else check_threshold(count)
        if error or count is None:
            await interaction.response.send_message(error, ephemeral=True)
            return
        await _ask_to_apply(self.app, interaction, f"開示に必要な数を **{count}個** にします。",
                            lambda actor: self.app.server.set_threshold(actor, count), "set_threshold")


class WeeklyModal(_Modal, title="週次開示"):
    """週次開示の入力画面です。"""

    def __init__(self, app: "App", current: dict[str, int]):
        """今の値を入れた入力欄を作ります。"""
        super().__init__(app)
        on = bool(current["weekly_reveal_enabled"])
        self.enabled = ui.Select(options=[
            discord.SelectOption(label="オン", value="1", default=on),
            discord.SelectOption(label="オフ", value="0", default=not on)])
        self.count = ui.TextInput(required=True, max_length=3, default=str(current["weekly_reveal_count"]))
        self.weekday = ui.Select(options=[
            discord.SelectOption(label=f"{name}曜日", value=str(i), default=i == current["weekly_reveal_weekday"])
            for i, name in enumerate(WEEKDAYS)])
        self.time = ui.TextInput(required=True, max_length=5, placeholder="21:00",
                                 default=f"{current['weekly_reveal_hour']:02}:{current['weekly_reveal_minute']:02}")
        self.add_item(ui.Label(text="週次開示", component=self.enabled))
        self.add_item(ui.Label(text="開示する投稿の数", component=self.count))
        self.add_item(ui.Label(text="曜日", component=self.weekday))
        self.add_item(ui.Label(text="時刻（日本時間、時:分）", component=self.time))

    async def on_submit(self, interaction: discord.Interaction):
        """値を確かめて、反映の確認を出します。"""
        if not await self.app.guard(interaction, "admin", "set_weekly_reveal"):
            return
        hour_text, _, minute_text = self.time.value.strip().partition(":")
        count, hour, minute = (parse_number(v) for v in (self.count.value, hour_text, minute_text))
        if count is None or hour is None or minute is None:
            await interaction.response.send_message("❌ 数は数字で、時刻は 21:00 の形で入力してください。", ephemeral=True)
            return
        enabled = self.enabled.values[0] == "1"
        weekday = int(self.weekday.values[0])
        error = check_weekly(count, weekday, hour, minute)
        if error:
            await interaction.response.send_message(error, ephemeral=True)
            return
        text = (f"週次開示を **オン**: 毎週{WEEKDAYS[weekday]}曜日 {hour:02}:{minute:02} に {count}件"
                if enabled else "週次開示を **オフ**") + " にします。"
        await _ask_to_apply(
            self.app, interaction, text,
            lambda actor: self.app.server.set_weekly(actor, enabled, count, weekday, hour, minute),
            "set_weekly_reveal")


class SlowmodeModal(_Modal, title="低速モード"):
    """低速モードの入力画面です。"""

    def __init__(self, app: "App", current: int):
        """今の値を入れた入力欄を作ります。"""
        super().__init__(app)
        self.number = ui.TextInput(required=True, max_length=5, default=str(current))
        self.add_item(ui.Label(text=f"次の投稿まで空ける秒数（0〜{SLOWMODE_MAX}）", component=self.number,
                               description="0 でオフです。管理者にも適用します"))

    async def on_submit(self, interaction: discord.Interaction):
        """反映して、結果を返します。"""
        if not await self.app.guard(interaction, "admin", "set_slowmode"):
            return
        seconds = parse_number(self.number.value)
        if seconds is None:
            await interaction.response.send_message("❌ 数字で入力してください。", ephemeral=True)
            return
        res = await self.app.server.set_slowmode(interaction.user.id, seconds)
        await interaction.response.send_message(res.message, ephemeral=True)


class WordsView(_View):
    """NG 単語と例外の言い回しの、追加・削除・一覧です。"""

    async def _open(self, interaction: discord.Interaction, kind: str, adding: bool) -> None:
        """権限を確かめて、入力画面を開きます。"""
        if await self.app.guard(interaction, "admin", "words"):
            await interaction.response.send_modal(WordsModal(self.app, kind, adding))

    @ui.button(label="NG 単語を追加", style=discord.ButtonStyle.primary, row=0)
    async def add_ng(self, interaction: discord.Interaction, button: ui.Button):
        """NG 単語を追加する画面を開きます。"""
        await self._open(interaction, NG, True)

    @ui.button(label="NG 単語を削除", style=discord.ButtonStyle.secondary, row=0)
    async def remove_ng(self, interaction: discord.Interaction, button: ui.Button):
        """NG 単語を削除する画面を開きます。"""
        await self._open(interaction, NG, False)

    @ui.button(label="例外を追加", style=discord.ButtonStyle.primary, row=1)
    async def add_allow(self, interaction: discord.Interaction, button: ui.Button):
        """例外の言い回しを追加する画面を開きます。"""
        await self._open(interaction, ALLOW, True)

    @ui.button(label="例外を削除", style=discord.ButtonStyle.secondary, row=1)
    async def remove_allow(self, interaction: discord.Interaction, button: ui.Button):
        """例外の言い回しを削除する画面を開きます。"""
        await self._open(interaction, ALLOW, False)

    @ui.button(label="一覧", style=discord.ButtonStyle.secondary, row=2)
    async def listing(self, interaction: discord.Interaction, button: ui.Button):
        """登録した語を、本人にだけ見せます。長い場合はファイルで添えます。"""
        if not await self.app.guard(interaction, "admin", "words"):
            return
        blocks = []
        for kind in (NG, ALLOW):
            blocks.append(f"【{KIND_LABEL[kind]}】\n" + ("\n".join(await self.app.words.words(kind)) or "（なし）"))
        text = "\n\n".join(blocks)
        none = discord.AllowedMentions.none()
        if len(text) <= 1800:
            await interaction.response.send_message(f"```\n{text.replace('```', '')}\n```", ephemeral=True,
                                                    allowed_mentions=none)
        else:
            await interaction.response.send_message(
                "登録した語の一覧です。", ephemeral=True, allowed_mentions=none,
                file=discord.File(io.BytesIO(text.encode("utf-8")), filename="words.txt"))


class WordsModal(_Modal):
    """語の追加か削除の入力画面です。"""

    def __init__(self, app: "App", kind: str, adding: bool):
        """種類と、追加か削除かを受け取ります。"""
        self.kind, self.adding = kind, adding
        super().__init__(app, title=f"{KIND_LABEL[kind]}を{'追加' if adding else '削除'}")
        self.text = ui.TextInput(style=discord.TextStyle.paragraph, required=True, max_length=2000)
        self.add_item(ui.Label(text="1行に1語", description=f"1語は{WORD_MAX}文字までです", component=self.text))

    async def on_submit(self, interaction: discord.Interaction):
        """登録か削除をして、結果を返します。"""
        if not await self.app.guard(interaction, "admin", "words"):
            return
        action = self.app.words.add if self.adding else self.app.words.remove
        res = await action(interaction.user.id, self.kind, self.text.value)
        await interaction.response.send_message(res.message, ephemeral=True)
