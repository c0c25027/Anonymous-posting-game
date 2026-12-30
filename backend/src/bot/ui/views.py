"""投稿ボタン・同意画面・入力画面・サポートのボタンです。業務処理はすべて App のサービスに任せます。"""
from __future__ import annotations

import logging
import secrets
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Awaitable, Callable

import discord
from discord import ui

from ..services.guild_assets import STICKER_MAX
from ..services.drafts import PendingPost
from ..services.media_service import PreparedMedia, media_error_text
from ..services.post_service import PostResult, parse_number
from ..services.recent_posts import LIMIT
from .manage import ManageChoiceView
from .settings import open_settings
from ..services.rules_service import FULL_MAX, SHORT_MAX

if TYPE_CHECKING:
    from ..app import App
    from ..services.gate import GateResult

log = logging.getLogger(__name__)
ERROR_TEXT = "❌ エラーが発生し、投稿できませんでした。"
POST_MAX_CHARS = 140
# 管理者の名前指定投稿の本文の上限。モーダルの TextInput の最大が 4000（discord.py 2.7.1 のソース）で、
# Embed の説明（4096）にも収まる。これを超える内容は、分けて投稿する。
ADMIN_POST_MAX_CHARS = 4000
CONSENT_TIMEOUT = 3600  # 同意画面のボタンが使える時間(秒)です。規約を読む時間を見込んでいます
Proceed = Callable[[discord.Interaction], Awaitable[None]]


def app_of(interaction: discord.Interaction) -> "App":
    """インタラクションから App を取得する。"""
    return interaction.client.app  # type: ignore[attr-defined]


async def _safe_followup(interaction: discord.Interaction, text: str) -> None:
    """エラー時の通知。さらに失敗しても例外を出さない。"""
    try:
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
    except Exception:
        log.exception("failed to send error message")


class BaseModal(ui.Modal):
    """入力画面の土台です。想定外のエラーでは、詳細をログだけに残し、本人には決まった文を返します。"""

    def __init__(self, app: "App"):
        """App を受け取ります。"""
        super().__init__()
        self.app = app

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        """未処理の例外を記録します(本文や ID は出しません)。"""
        log.error("modal error: %s", type(error).__name__, exc_info=error)
        await _safe_followup(interaction, ERROR_TEXT)


# ---------------------------------------------------------------------------
# 投稿の前の確認(停止・連投・同意)
# ---------------------------------------------------------------------------

async def pass_gate(app: "App", interaction: discord.Interaction, proceed: Proceed) -> None:
    """投稿してよければ proceed を呼び、同意が要るときは同意画面を出します。

    Args:
        app: App です。
        interaction: まだ応答していないインタラクションです。
        proceed: 投稿へ進む処理です。同意の後にも、同じ処理を呼びます。
    """
    result = await app.gate.check(interaction.user.id)
    if result.ok:
        await proceed(interaction)
    elif result.kind == "consent":
        await show_consent(app, interaction, result, proceed)
    else:
        await interaction.response.send_message(result.message, ephemeral=True)


async def show_consent(app: "App", interaction: discord.Interaction, result: "GateResult", proceed: Proceed,
                       update: bool = False) -> None:
    """同意画面(または設定変更の確認画面)を、本人にだけ見せます。

    はじめての人には、利用規約などの URL を DM で送り、公開の条件と「利用規約を読みました」のボタンを出します。
    公開ページへのリンクのボタンは、この画面にも出します。DM を送れないときは、サーバーのルールも出します。

    Args:
        app: App です。
        interaction: まだ応答していないインタラクションです。
        result: 判定の結果です(kind が 'consent' のもの)。
        proceed: 同意の後に続ける処理です。
        update: True なら、新しく出さずに、今の画面を書き換えます(見ている間に設定が変わったとき)。
    """
    assert result.consent is not None
    first = result.consent.kind == "first"
    if not update:
        await interaction.response.defer(ephemeral=True, thinking=True)  # DM の送信を待つ間の、時間切れを防ぎます
    if not first:
        guided = True
    elif update:
        guided = app.consent.guided(interaction.user.id)
    else:
        guided = await app.consent.send_guide(interaction.user)
    view = ConsentView(app, interaction, result.consent.rev, not first, proceed)
    embeds = await app.consent.embeds(interaction.user.id, result.consent, guided)
    if update:
        await interaction.response.edit_message(embeds=embeds, view=view)
    else:
        await interaction.followup.send(embeds=embeds, view=view, ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())


class PrivateView(ui.View):
    """本人にだけ見せる画面の土台です。見せた相手以外の操作を受け付けず、「やめる」で閉じます。"""

    def __init__(self, app: "App", origin: discord.Interaction, proceed: Proceed):
        """画面を作ります。

        Args:
            app: App です。
            origin: この画面を出したインタラクションです(相手の確認と、後で画面を片付けるために使います)。
            proceed: 同意の後に続ける処理です。
        """
        super().__init__(timeout=CONSENT_TIMEOUT)
        self.app, self.origin, self.proceed = app, origin, proceed
        self.user_id = origin.user.id
        self.remove_item(self.cancel)  # 進むボタンの右に置くため、画面ごとのボタンの後に付け直します
        self.add_item(self.cancel)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """見せた相手以外の操作を受け付けません。"""
        return interaction.user.id == self.user_id

    @ui.button(label="やめる", style=discord.ButtonStyle.secondary, row=1)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        """何も記録せずに閉じます。"""
        await interaction.response.edit_message(content="投稿をやめました。同意は記録していません。", embeds=[], view=None)
        self.stop()

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any) -> None:
        """未処理の例外を記録し、本人には決まった文を返します。"""
        log.error("consent view error: %s", type(error).__name__, exc_info=error)
        await _safe_followup(interaction, ERROR_TEXT)


class ConsentView(PrivateView):
    """同意(または変更の確認)のボタンと「やめる」、公開ページへのリンクのボタンを出します。"""

    def __init__(self, app: "App", origin: discord.Interaction, rev: int, changed: bool, proceed: Proceed):
        """同意画面のボタンを作ります。

        Args:
            app: App です。
            origin: この画面を出したインタラクションです(相手の確認と、後で画面を片付けるために使います)。
            rev: 見せている設定の版です。
            changed: 設定変更の確認なら True です(ボタンの文を変えます)。
            proceed: 同意の後に続ける処理です。
        """
        super().__init__(app, origin, proceed)
        self.rev = rev
        self.agree.label = "確認して投稿へ進む" if changed else "利用規約を読みました"
        cfg = app.config
        for label, url in (("利用規約", cfg.terms_url), ("プライバシーポリシー", cfg.privacy_url),
                           ("くわしい使い方", cfg.manual_url)):
            if url:
                self.add_item(ui.Button(label=label, url=url, row=2))

    @ui.button(label="利用規約を読みました", style=discord.ButtonStyle.primary, row=1)
    async def agree(self, interaction: discord.Interaction, button: ui.Button):
        """同意を記録して、投稿へ進みます。見ている間に設定が変わっていたら、新しい内容を見せ直します。"""
        if not await self.app.consent.agree(self.user_id, self.rev):
            result = await self.app.gate.check(self.user_id)
            if result.kind == "consent":
                await show_consent(self.app, interaction, result, self.proceed, update=True)
                return
        await pass_gate(self.app, interaction, self.proceed)
        self.stop()
        try:  # 使い終えた画面を片付けます(できなくても、投稿には影響しません)
            await self.origin.edit_original_response(content="✅ 確認しました。", embeds=[], view=None)
        except discord.HTTPException:
            log.info("consent screen could not be cleared")


async def report_result(interaction: discord.Interaction, res: PostResult, success: str, text: str = "",
                        quiet: bool = False) -> None:
    """投稿の結果を本人にだけ返します。投稿できなかったときは、書いた文を返して、書き直しを防ぎます。

    Args:
        interaction: 応答済み(defer 済み)のインタラクションです。
        res: 投稿の結果です。
        success: 成功したときの文です。
        text: 本人が書いた本文です。
        quiet: True なら、成功したときは何も出しません(「考え中」の表示も消します)。
    """
    if res.ok and quiet:
        await interaction.delete_original_response()
        return
    if res.ok:
        await interaction.followup.send(success, ephemeral=True)
        return
    message = res.message or ("⚠️ 書いている間に設定が変わったか、同意の確認が必要になりました。もう一度、投稿ボタンから進んでください。"
                              if res.error == "consent" else ERROR_TEXT)
    if text:
        message += f"\n\n書いた文（あなたにだけ見えています）:\n{text}"
    await interaction.followup.send(message[:2000], ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


# ---------------------------------------------------------------------------
# 投稿ボタン
# ---------------------------------------------------------------------------

class PostButtonView(ui.View):
    """投稿チャンネルに常設するボタン。投稿の2つの custom_id は旧版と同一（既存メッセージのボタンが動き続ける）。"""

    def __init__(self, app: "App"):
        """初期化。timeout=None の永続ビュー。

        Args:
            app: 業務処理への入口。
        """
        super().__init__(timeout=None)
        self.app = app

    @classmethod
    def for_message(cls, app: "App") -> "PostButtonView":
        """新しいメッセージに付けるボタンを作ります。サーバーのルールがなければ、そのボタンを外します。"""
        view = cls(app)
        view.remove_item(view.media_button)
        if not app.rules.exists:
            view.remove_item(view.rules_button)
        return view

    @ui.button(label="匿名投稿する", style=discord.ButtonStyle.primary, emoji="📝",
               custom_id="anon_post_btn", row=0)
    async def post_button(self, interaction: discord.Interaction, button: ui.Button):
        """テキスト投稿の入力画面を開く（同意が必要なら、先に同意画面を出す）。"""
        if not await self.app.guard(interaction, None, "ui.post"):
            return

        async def proceed(i: discord.Interaction) -> None:
            await open_post_form(self.app, i)
        await pass_gate(self.app, interaction, proceed)

    @ui.button(label="メディア付き投稿する", style=discord.ButtonStyle.secondary, emoji="🖼️",
               custom_id="anon_image_post_btn", row=0)
    async def media_button(self, interaction: discord.Interaction, button: ui.Button):
        """以前のメッセージに残るボタン用です。匿名投稿と同じ入力画面を開きます(新しいメッセージには付けません)。"""
        if not await self.app.guard(interaction, None, "ui.media"):
            return

        async def proceed(i: discord.Interaction) -> None:
            await open_post_form(self.app, i)
        await pass_gate(self.app, interaction, proceed)

    @ui.button(style=discord.ButtonStyle.secondary, emoji="📢", custom_id="anon_manage_btn", row=0)
    async def manage_button(self, interaction: discord.Interaction, button: ui.Button):
        """「自分の投稿を削除」と「投稿を通報」を選ぶ画面を出す。

        ラベルは付けず、絵文字だけにする（Discord に黒いボタンは無いため、最も近い濃い灰の secondary）。
        """
        if not await self.app.guard(interaction, None, "ui.manage"):
            return
        await interaction.response.send_message("どちらを行いますか。", view=ManageChoiceView(self.app), ephemeral=True)

    @ui.button(label="ユーザーマニュアル", style=discord.ButtonStyle.secondary, emoji="📖",
               custom_id="anon_manual_btn", row=1)
    async def manual_button(self, interaction: discord.Interaction, button: ui.Button):
        """匿名性の要点・今の設定・FAQ を、本人にだけ見せる（DM は使わない）。

        まだ届いていないサポートの回答があれば、先に見せる。
        """
        if not await self.app.guard(interaction, None, "ui.manual"):
            return
        await interaction.response.defer(ephemeral=True)
        answers, tickets = await self.app.support.undelivered_for(interaction.user.id)
        pages = answers + await self.app.manual.pages()
        for i, page in enumerate(pages):
            extra = {"view": support_ask_view(self.app.config.manual_url)} if i == len(pages) - 1 else {}
            await interaction.followup.send(page, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                                            suppress_embeds=True, **extra)
        await self.app.support.mark_delivered(tickets)

    @ui.button(label="サーバーのルール", style=discord.ButtonStyle.secondary, emoji="📜",
               custom_id="anon_rules_btn", row=1)
    async def rules_button(self, interaction: discord.Interaction, button: ui.Button):
        """管理者が書いた追加ルールの全文を、本人にだけ見せる。"""
        if not await self.app.guard(interaction, None, "ui.rules"):
            return
        embed = await self.app.rules.embed()
        if embed is None:
            await interaction.response.send_message("追加のルールはありません。", ephemeral=True)
        else:
            await interaction.response.send_message(embed=embed, ephemeral=True,
                                                    allowed_mentions=discord.AllowedMentions.none())


    @ui.button(label="設定", style=discord.ButtonStyle.secondary, emoji="⚙️", custom_id="anon_settings_btn", row=1)
    async def settings_button(self, interaction: discord.Interaction, button: ui.Button):
        """設定の画面を、本人にだけ見せる。"""
        if not await self.app.guard(interaction, None, "ui.settings"):
            return
        await open_settings(self.app, interaction)


class ReplyPicker:
    """返信先の選択欄です。直近の投稿から選ぶか、「その他」を選んで後で番号を入力します。"""

    NONE = "none"    # 返信しない
    OLDER = "older"  # その他(送信の後で番号を入力する)

    def __init__(self, app: "App", current: str = ""):
        """選択欄を作ります。一覧は、画面を開いた時点のものです。

        Args:
            app: App です。
            current: はじめから選んでおく返信先の番号です(書きかけの続きで使います)。
        """
        posts = app.recent.items()
        number = parse_number(current) if current else None
        if number is not None:
            chosen = str(number) if number in {p.post_id for p in posts} else self.OLDER
        else:
            chosen = self.OLDER if current == self.OLDER else self.NONE
        options = [discord.SelectOption(label="なし（返信しない）", value=self.NONE, default=chosen == self.NONE)]
        for post in posts:
            label, description = post.parts()
            options.append(discord.SelectOption(label=label, description=description, value=str(post.post_id),
                                                default=chosen == str(post.post_id)))
        options.append(discord.SelectOption(label="その他（次の画面で番号を入力）", value=self.OLDER,
                                            default=chosen == self.OLDER))
        self.select = ui.Select(options=options, required=False, min_values=0, max_values=1)

    def add_to(self, modal: ui.Modal) -> None:
        """入力画面に、選択欄を加えます。"""
        modal.add_item(ui.Label(text="返信先（任意）", component=self.select,
                                description=f"直近1週間の投稿（新しい順に{LIMIT}件まで）"))

    def read(self) -> str:
        """選んだ返信先を返します。返信しないときは空文字、「その他」のときは OLDER です。"""
        chosen = self.select.values[0] if self.select.values else self.NONE
        return "" if chosen == self.NONE else chosen


def with_reply_note(res: PostResult, reply: str, message: str) -> str:
    """返信先が見つからなかったときは、成功の文にそのことを添えます。"""
    if res.ok and res.reply_missed:
        return f"{message}\n⚠️ 指定した返信先（{reply}）が見つからないため、返信なしで投稿しました。"
    return message


async def open_post_form(app: "App", interaction: discord.Interaction, reply_to: int | None = None) -> None:
    """入力画面を開きます。書きかけがあれば、先に続きから書くかを聞きます。

    Args:
        app: App です。
        interaction: まだ応答していないインタラクションです。
        reply_to: 右クリックから返信するときの、返信先の投稿番号です。
    """
    if app.drafts.get(interaction.user.id) is not None:
        await interaction.response.send_message("前回の続きから書きますか。", ephemeral=True,
                                                view=ResumeView(app, interaction.user.id, reply_to))
        return
    await interaction.response.send_modal(AnonModal(app, await app.condition_line(), reply_to=reply_to))


class OwnerOnlyView(ui.View):
    """見せた本人だけが操作できる画面の土台です。"""

    def __init__(self, app: "App", user_id: int, timeout: float = 600):
        """App と、操作できる人の ID を受け取ります。"""
        super().__init__(timeout=timeout)
        self.app, self.user_id = app, user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """本人以外の操作を受け付けません。"""
        return interaction.user.id == self.user_id

    async def on_error(self, interaction: discord.Interaction, error: Exception, item: Any) -> None:
        """未処理の例外を記録し、本人には決まった文を返します。"""
        log.error("view error: %s", type(error).__name__, exc_info=error)
        await _safe_followup(interaction, ERROR_TEXT)


class ResumeView(OwnerOnlyView):
    """書きかけの続きから書くか、新しく書くかを選ぶ画面です。"""

    def __init__(self, app: "App", user_id: int, reply_to: int | None = None):
        """操作できる人の ID と、決まっている返信先(あれば)を受け取ります。"""
        super().__init__(app, user_id)
        self.reply_to = reply_to

    @ui.button(label="続きから書く", style=discord.ButtonStyle.primary)
    async def resume(self, interaction: discord.Interaction, button: ui.Button):
        """書きかけの内容を入れた入力画面を開きます。"""
        draft = self.app.drafts.get(self.user_id)
        await interaction.response.send_modal(AnonModal(self.app, await self.app.condition_line(), draft=draft,
                                                        reply_to=self.reply_to))

    @ui.button(label="新しく書く", style=discord.ButtonStyle.secondary)
    async def fresh(self, interaction: discord.Interaction, button: ui.Button):
        """書きかけを捨てて、空の入力画面を開きます。"""
        self.app.drafts.drop(self.user_id)
        await interaction.response.send_modal(AnonModal(self.app, await self.app.condition_line(),
                                                        reply_to=self.reply_to))


class AnonModal(BaseModal, title="匿名メッセージ投稿"):
    """投稿の入力画面です。本文、添付(任意)、返信先の順に入力します。"""

    def __init__(self, app: "App", notice: str = "", draft: PendingPost | None = None,
                 reply_to: int | None = None):
        """入力欄を作ります。

        Args:
            app: App です。
            notice: 先頭に出す、開示の条件の短い説明です。
            draft: 続きから書くときの、書きかけの内容です。
            reply_to: 返信先が決まっているときの投稿番号です(選択欄の代わりに、先頭に表示します)。
        """
        super().__init__(app)
        cfg = app.config
        self.carried = list(draft.files) if draft else []
        if self.carried:
            notice += (f"\n📎 前回の添付 {len(self.carried)}個を引き継ぎます。"
                       "下で選び直すと、置き換えます。")
        self.reply_to = reply_to
        if reply_to is not None:
            notice += f"\n↩️ 返信先: No.{reply_to:04}"
        if notice:
            self.add_item(ui.TextDisplay(notice.strip()))
        self.content = ui.TextInput(style=discord.TextStyle.paragraph, required=True, max_length=POST_MAX_CHARS,
                                    default=(draft.text[:POST_MAX_CHARS] or None) if draft else None)
        self.add_item(ui.Label(text=f"内容 ({POST_MAX_CHARS}文字まで)", component=self.content))
        self.files = ui.FileUpload(required=False, min_values=0, max_values=min(cfg.media_max_files, 10))
        mib = 1024 * 1024
        self.add_item(ui.Label(
            text="画像・音声・動画（任意）", component=self.files,
            description=f"{cfg.media_max_files}個まで・1個{cfg.media_max_bytes // mib}MiB・"
                        f"合計{cfg.media_max_total_bytes // mib}MiBまで。ファイル名と撮影情報は消します"))
        self.reply = None
        if reply_to is None:
            self.reply = ReplyPicker(app, draft.reply if draft else "")
            self.reply.add_to(self)
        self.sticker = None
        choices = app.assets.choices()
        if choices and len(self.children) < 5:  # 入力画面に置ける部品は5個までです
            chosen = set(draft.sticker_ids) if draft else set()
            self.sticker = ui.Select(required=False, min_values=0, max_values=min(STICKER_MAX, len(choices)),
                                     options=[discord.SelectOption(label=s.name[:100], value=str(s.id),
                                                                   default=s.id in chosen) for s in choices])
            self.add_item(ui.Label(text="スタンプ（任意）", component=self.sticker,
                                   description="このサーバーのスタンプを3個まで"))

    async def on_submit(self, interaction: discord.Interaction):
        """投稿する。返信先に「その他」を選んだときは、番号を聞いてから投稿する。"""
        await interaction.response.defer(ephemeral=True, thinking=True)  # 右クリックから開いた場合も、応答できます
        files = list(self.files.values) or self.carried
        reply = str(self.reply_to) if self.reply is None else self.reply.read()
        stickers = [int(v) for v in self.sticker.values] if self.sticker else []
        post = PendingPost(self.content.value, reply, files, sticker_ids=stickers)
        await continue_post(self.app, interaction, post)


async def continue_post(app: "App", interaction: discord.Interaction, post: PendingPost) -> None:
    """返信先の番号がまだなら聞き、そろっていれば投稿します。

    Args:
        app: App です。
        interaction: 応答済み(defer 済み)のインタラクションです。
        post: 投稿の内容です。
    """
    if post.reply == ReplyPicker.OLDER:
        if post.anon_name is None:
            app.drafts.put(interaction.user.id, replace(post))  # 番号を入力せずにやめても、続きから書けるようにします
        post.reply = ""
        await interaction.followup.send("返信先の番号を入力してください。入力すると投稿します。", ephemeral=True,
                                        view=NumberAskView(app, interaction.user.id, post))
        return
    await submit_post(app, interaction, post)


class NumberAskView(OwnerOnlyView):
    """返信先の番号の入力画面を開くボタンです(入力画面の送信には、入力画面を続けて返せないためです)。"""

    def __init__(self, app: "App", user_id: int, post: PendingPost):
        """投稿の内容を受け取ります。"""
        super().__init__(app, user_id, timeout=900)
        self.post = post

    @ui.button(label="番号を入力", style=discord.ButtonStyle.primary)
    async def ask(self, interaction: discord.Interaction, button: ui.Button):
        """番号の入力画面を開きます。"""
        await interaction.response.send_modal(ReplyNumberModal(self.app, self.post))


class ReplyNumberModal(BaseModal, title="返信先の番号"):
    """返信先の番号を入力して、投稿する画面です。"""

    def __init__(self, app: "App", post: PendingPost):
        """投稿の内容を受け取ります。"""
        super().__init__(app)
        self.post = post
        self.number = ui.TextInput(required=True, max_length=10, placeholder="例: 12")
        self.add_item(ui.Label(text="返信先の投稿番号", description="No. の数字だけを入力してください",
                               component=self.number))

    async def on_submit(self, interaction: discord.Interaction):
        """番号を確かめて投稿します。数字でなければ、もう一度聞きます。"""
        await interaction.response.defer(ephemeral=True)
        if parse_number(self.number.value) is None:
            await interaction.followup.send("❌ 番号は数字で入力してください。", ephemeral=True,
                                            view=NumberAskView(self.app, interaction.user.id, self.post))
            return
        self.post.reply = self.number.value.strip()
        await submit_post(self.app, interaction, self.post)


async def submit_post(app: "App", interaction: discord.Interaction, post: PendingPost) -> None:
    """投稿して、結果を本人にだけ返します。投稿できなければ、書きかけとして残します。

    Args:
        app: App です。
        interaction: 応答済み(defer 済み)のインタラクションです。
        post: 投稿の内容です。
    """
    admin = post.anon_name is not None
    if admin and not await app.guard(interaction, "admin", "post.custom"):
        return
    res = await (post_with_media(app, interaction.user.id, post) if post.files
                 else app.post.create(interaction.user.id, post.text, post.reply,
                                      anon_name=post.anon_name, color=post.color, sticker_ids=post.sticker_ids))
    if admin:
        await app.repos.audit.log(interaction.user.id, "post.custom", f"No.{res.post_id or 0:04}",
                                  "ok" if res.ok else "error")
    if res.ok:
        app.drafts.drop(interaction.user.id)
        success = (f"✅ 名前: {post.anon_name} で No.{res.post_id:04} を投稿しました。" if admin
                   else f"✅ No.{res.post_id:04} 投稿が完了しました。")
        if res.url:
            success += f"\n{res.url}"
        quiet = (not admin and not res.reply_missed
                 and not (await app.user_settings.get(interaction.user.id)).posted_notice)
        await report_result(interaction, res, with_reply_note(res, post.reply, success), quiet=quiet)
        return
    if not admin:
        app.drafts.put(interaction.user.id, post)
    await report_result(interaction, res, "", post.text)


async def post_with_media(app: "App", user_id: int, post: PendingPost) -> PostResult:
    """添付を確かめ、付加情報を取り除いて投稿します。

    Args:
        app: App です。
        user_id: 投稿する人です。
        post: 投稿の内容です。添付に問題があるときは、書きかけから添付を外します。

    Returns:
        投稿の結果です。
    """
    errors = app.media.validate(post.files)
    if errors:
        post.files = []
        return PostResult(False, error="media", message="❌ " + "\n".join(errors))
    allowed = await app.gate.check(user_id)  # 大きなファイルを処理する前に、投稿できるかを確かめます
    if not allowed.ok:
        return PostResult(False, error=allowed.kind, message=allowed.message)
    folder = None
    try:
        media: list[PreparedMedia]
        folder, media = await app.media.prepare(post.files)
        return await app.post.create(user_id, post.text.strip(), post.reply, media=media, sticker_ids=post.sticker_ids,
                                     anon_name=post.anon_name, color=post.color)
    except Exception as e:
        log.error("media post failed: %s", type(e).__name__)
        post.files = []
        return PostResult(False, error="media", message=media_error_text(e))
    finally:
        if folder is not None:
            app.media.cleanup(folder)


# ---------------------------------------------------------------------------
# 管理者の画面
# ---------------------------------------------------------------------------

class AdminCustomModal(BaseModal, title="【管理者】名前指定投稿"):
    """管理者の名前指定投稿。送信時にも権限を再検査する。"""

    def __init__(self, app: "App", notice: str = ""):
        """入力欄を作ります(引数は AnonModal と同じです)。"""
        super().__init__(app)
        if notice:
            self.add_item(ui.TextDisplay(notice))
        self.custom_name = ui.TextInput(placeholder="名前を入力", required=True, max_length=50)
        self.content = ui.TextInput(style=discord.TextStyle.paragraph, required=True, max_length=ADMIN_POST_MAX_CHARS)
        self.add_item(ui.Label(text="表示名", component=self.custom_name))
        self.add_item(ui.Label(text=f"内容 ({ADMIN_POST_MAX_CHARS}文字まで)", component=self.content))
        self.reply = ReplyPicker(app)
        self.reply.add_to(self)

    async def on_submit(self, interaction: discord.Interaction):
        """権限を再確認し、本文の長さをサーバー側でも確かめてから、金色Embedで投稿する。

        長さの上限は、クライアント側の max_length に頼らず、ここでも確認する。上限を超える内容は、
        分けて投稿してもらう。
        """
        if not await self.app.guard(interaction, "admin", "post.custom"):
            return
        if len(self.content.value) > ADMIN_POST_MAX_CHARS:
            await interaction.response.send_message(
                f"❌ 内容は {ADMIN_POST_MAX_CHARS} 文字以内で入力してください。長い場合は、投稿を分けてください。",
                ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        post = PendingPost(self.content.value, self.reply.read(), anon_name=self.custom_name.value,
                           color=discord.Color.gold())
        await continue_post(self.app, interaction, post)


class RulesModal(BaseModal, title="サーバーのルールを書く"):
    """追加ルールの入力画面です。送ると、公開の前に見本を出します。"""

    def __init__(self, app: "App"):
        """今のルールを入れた入力欄を作ります。"""
        super().__init__(app)
        self.short = ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=SHORT_MAX,
                                  default=app.rules.short or None)
        self.full = ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=FULL_MAX,
                                 default=app.rules.full or None)
        self.add_item(ui.Label(text=f"短文（{SHORT_MAX}文字まで）", component=self.short,
                               description="投稿ボタンのすぐ下に、いつも表示します"))
        self.add_item(ui.Label(text=f"全文（{FULL_MAX}文字まで）", component=self.full,
                               description="同意画面と「サーバーのルール」ボタンで表示します。両方を空にすると消えます"))

    async def on_submit(self, interaction: discord.Interaction):
        """権限を再確認し、見本と「公開する」ボタンを出す。"""
        if not await self.app.guard(interaction, "admin", "set_rules"):
            return
        short, full = self.short.value.strip(), self.full.value.strip()
        embed = discord.Embed(title="公開する内容の確認", color=discord.Color.teal(),
                              description=(full or short or "（ルールを消します）"))
        await interaction.response.send_message(
            f"**ボタンの下に出る短文**\n{short or '（なし）'}\n\n公開すると、投稿者には次の投稿の前に変更を表示します。",
            embed=embed, view=RulesPreviewView(self.app, interaction.user.id, short, full), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())


class RulesPreviewView(ui.View):
    """追加ルールの見本に付ける「公開する」「やめる」です。"""

    def __init__(self, app: "App", user_id: int, short: str, full: str):
        """公開する内容を受け取ります。"""
        super().__init__(timeout=600)
        self.app, self.user_id, self.short, self.full = app, user_id, short, full

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """書いた本人以外の操作を受け付けません。"""
        return interaction.user.id == self.user_id

    @ui.button(label="公開する", style=discord.ButtonStyle.primary)
    async def publish(self, interaction: discord.Interaction, button: ui.Button):
        """権限を再確認して公開する。"""
        if not await self.app.guard(interaction, "admin", "set_rules"):
            return
        await interaction.response.edit_message(content="公開しています…", embed=None, view=None)
        changed = await self.app.rules.save(interaction.user.id, self.short, self.full)
        await interaction.edit_original_response(
            content="✅ サーバーのルールを更新しました。" if changed else "変更はありませんでした。")
        self.stop()

    @ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: ui.Button):
        """公開せずに閉じる。"""
        await interaction.response.edit_message(content="公開をやめました。", embed=None, view=None)
        self.stop()


class ConfirmView(ui.View):
    """取り消せない操作の確認ダイアログ（実行者本人のみ操作可、60秒で失効）。"""

    def __init__(self, user_id: int):
        super().__init__(timeout=60)
        self.user_id = user_id
        self.confirmed: bool | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """実行者以外の操作を拒否する。"""
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("このボタンはあなた専用です。", ephemeral=True)
            return False
        return True

    @ui.button(label="実行する", style=discord.ButtonStyle.danger)
    async def yes(self, interaction: discord.Interaction, button: ui.Button):
        """実行を選んだことを記録する。"""
        self.confirmed = True
        await interaction.response.defer()
        self.stop()

    @ui.button(label="やめる", style=discord.ButtonStyle.secondary)
    async def no(self, interaction: discord.Interaction, button: ui.Button):
        """中止を選んだことを記録する。"""
        self.confirmed = False
        await interaction.response.defer()
        self.stop()


# ---------------------------------------------------------------------------
# 自分のデータ
# ---------------------------------------------------------------------------

class MyDataView(ui.View):
    """/my_data の画面に付ける「同意を取り消す」「自分のデータを消す」です。"""

    def __init__(self, app: "App", user_id: int):
        """本人の ID を受け取ります。"""
        super().__init__(timeout=300)
        self.app, self.user_id = app, user_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        """本人以外の操作を受け付けません。"""
        return interaction.user.id == self.user_id

    @ui.button(label="同意を取り消す", style=discord.ButtonStyle.secondary)
    async def withdraw(self, interaction: discord.Interaction, button: ui.Button):
        """同意を取り消す。もう一度同意すれば、また投稿できる。"""
        ok = await self.app.consent.withdraw(self.user_id)
        await interaction.response.send_message(
            "✅ 同意を取り消しました。未開示の投稿は開示されません。もう一度投稿するときは、同意が必要です。" if ok
            else "有効な同意はありません。", ephemeral=True)

    @ui.button(label="自分のデータを消す", style=discord.ButtonStyle.danger)
    async def erase(self, interaction: discord.Interaction, button: ui.Button):
        """確認してから、自分の投稿をすべて削除し、残っている ID を消す。"""
        view = ConfirmView(self.user_id)
        await interaction.response.send_message(
            "⚠️ **あなたの投稿をすべて削除表示にし、Bot に残っているあなたの ID を消します。** 元に戻せません。\n"
            "投稿が多いと、数分かかることがあります。", view=view, ephemeral=True)
        await view.wait()
        if not view.confirmed:
            await interaction.edit_original_response(content="やめました。データは変えていません。", view=None)
            return
        await interaction.edit_original_response(content="消しています…", view=None)
        res = await self.app.my_data.erase(self.user_id)
        try:
            await interaction.edit_original_response(content=res.message)
        except discord.HTTPException:  # 時間がかかり、画面を書き換えられる期限(15分)を過ぎたとき
            log.info("erase finished after the screen expired")


# ---------------------------------------------------------------------------
# サポート（質問・回答）。DM 上のボタンは、custom_id に状態を持たせ、再起動後も動く。
# ---------------------------------------------------------------------------

class SupportAskButton(ui.DynamicItem[ui.Button], template=r"support:ask:(?P<token>[0-9a-f]{16})"):
    """マニュアルの末尾に付く「質問する」ボタン。token は区別のためだけで、保存しない。"""

    def __init__(self, token: str):
        super().__init__(ui.Button(label="質問する", style=discord.ButtonStyle.primary, emoji="❓",
                                   custom_id=f"support:ask:{token}"))
        self.token = token

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        """custom_id からボタンを復元する。"""
        return cls(match["token"])

    async def callback(self, interaction: discord.Interaction):
        """質問の入力モーダルを開く。"""
        await interaction.response.send_modal(SupportAskModal(app_of(interaction)))


def support_ask_view(manual_url: str = "") -> ui.View:
    """マニュアルに付ける、「質問する」ボタンのビュー。公開ページがあれば、そのリンクも付ける。

    Args:
        manual_url: 公開ページの URL（なければ空文字）。
    """
    view = ui.View(timeout=None)
    if manual_url:
        view.add_item(ui.Button(label="くわしい使い方を開く", url=manual_url))
    view.add_item(SupportAskButton(secrets.token_hex(8)))
    return view


class SupportAskModal(ui.Modal, title="運営への質問"):
    """質問の入力。質問者は管理者に伝わらない。"""

    def __init__(self, app: "App"):
        super().__init__()
        self.app = app
        self.question = ui.TextInput(style=discord.TextStyle.paragraph, required=True, max_length=1000,
                                     placeholder="質問を入力してください（1000文字まで）")
        self.add_item(ui.Label(text="質問（質問者は管理者に表示されません）", component=self.question))

    async def on_submit(self, interaction: discord.Interaction):
        """質問を受け付け、結果を本人に返す。"""
        await interaction.response.defer(ephemeral=True)
        res = await self.app.support.ask(interaction.user.id, self.question.value)
        await interaction.followup.send(res.message, ephemeral=True)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.error("modal error: %s", type(error).__name__, exc_info=error)
        await _safe_followup(interaction, ERROR_TEXT)


class SupportAnswerButton(ui.DynamicItem[ui.Button], template=r"support:answer:(?P<no>[0-9]{1,10})"):
    """管理者への DM に付く「回答する」ボタン。custom_id にチケット番号を持つ（質問者の情報は無い）。"""

    def __init__(self, ticket_no: int):
        super().__init__(ui.Button(label="回答する", style=discord.ButtonStyle.success, emoji="💬",
                                   custom_id=f"support:answer:{ticket_no}"))
        self.ticket_no = ticket_no

    @classmethod
    async def from_custom_id(cls, interaction, item, match, /):
        """custom_id からボタンを復元する。"""
        return cls(int(match["no"]))

    async def callback(self, interaction: discord.Interaction):
        """管理者で、かつ未回答なら、回答のモーダルを開く。"""
        app = app_of(interaction)
        if not await app.admin.check(interaction.user.id, "admin", "support.answer.open"):
            await interaction.response.send_message("❌ 管理者のみ操作できます。", ephemeral=True)
            return
        row = await app.repos.support.get(self.ticket_no)
        if row is None or row["status"] != "open":
            await interaction.response.send_message("⚠️ このチケットは、すでに回答済みか、閉じられています。", ephemeral=True)
            return
        await interaction.response.send_modal(SupportAnswerModal(app, self.ticket_no, row["question"]))


def support_answer_view(ticket_no: int) -> ui.View:
    """管理者への DM に付ける、「回答する」ボタンのビュー。"""
    view = ui.View(timeout=None)
    view.add_item(SupportAnswerButton(ticket_no))
    return view


class SupportAnswerModal(ui.Modal, title="サポートへの回答"):
    """回答文・公開範囲・（全体公開のときの）公開用の質問文を入力する。"""

    def __init__(self, app: "App", ticket_no: int, question: str):
        super().__init__()
        self.app, self.ticket_no = app, ticket_no
        self.answer = ui.TextInput(style=discord.TextStyle.paragraph, required=True, max_length=1500,
                                   placeholder="回答（1500文字まで）")
        self.visibility = ui.Select(options=[
            discord.SelectOption(label="非公開（質問者にだけ DM）", value="private", default=True),
            discord.SelectOption(label="全体公開（運営のメッセージとして出し、FAQ に載せる）", value="public"),
        ], min_values=1, max_values=1)
        self.public_question = ui.TextInput(style=discord.TextStyle.paragraph, required=False, max_length=1000,
                                            default=question[:1000],
                                            placeholder="全体公開のときに見せる質問（個人が分かる表現は直してください）")
        self.add_item(ui.Label(text="回答", component=self.answer))
        self.add_item(ui.Label(text="公開範囲", component=self.visibility))
        self.add_item(ui.Label(text="公開用の質問（全体公開のときだけ使います）", component=self.public_question))

    async def on_submit(self, interaction: discord.Interaction):
        """回答を登録して届け、結果を回答した管理者に返す。"""
        await interaction.response.defer()
        choice = self.visibility.values[0] if self.visibility.values else "private"
        res = await self.app.support.answer(interaction.user.id, self.ticket_no, self.answer.value, choice,
                                            self.public_question.value)
        await interaction.followup.send(res.message)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.error("modal error: %s", type(error).__name__, exc_info=error)
        await _safe_followup(interaction, ERROR_TEXT)
