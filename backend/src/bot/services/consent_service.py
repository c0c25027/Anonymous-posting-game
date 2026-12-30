"""開示への同意です。投稿の前に条件を見せ、同意した人だけが投稿できるようにします。

方針:
    - 投稿者の開示は、本人が規約と条件を見て同意していることを前提にします。
    - はじめての人には、利用規約などの URL を DM で送り、画面には公開の条件を出して、1回の操作で同意を取ります。
    - 設定が変わったら、次の投稿の前に変更点を見せます。確認すると、新しい条件への同意になります。
    - 同意した人の一覧や人数は、管理者にも見せません(投稿者の候補が分かるためです)。
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import discord

from ..config import OFFICIAL_MANUAL_URL, OFFICIAL_PRIVACY_URL, OFFICIAL_TERMS_URL, Config
from ..database.repositories import ConsentRepository, PostRepository
from .changes_service import Change, SettingsChangeService
from .conditions import Conditions, ConditionsReader
from .rules_service import RulesService

log = logging.getLogger(__name__)
GUIDE_INTERVAL = 600  # 同じ人に案内の DM を送り直すまでの秒数です(連打で DM が増えないようにします)

# 利用規約の版(日付)です。docs/terms.md の「版」と同じ日にします(テストで確かめています)。
# 規約や同意画面の意味を変えたら、両方の日付を改めます。改めると、全員に同意を取り直します。
TERMS_VERSION = 20261229


def terms_date(version: int = TERMS_VERSION) -> str:
    """利用規約の版を、「2026年12月23日」の形にします。

    Args:
        version: 年月日を並べた8桁の数です。
    """
    return f"{version // 10000}年{version // 100 % 100}月{version % 100}日"


@dataclass(frozen=True)
class ConsentState:
    """同意の状態です。

    Attributes:
        kind: 'ok'(投稿できます)/ 'first'(同意が必要です)/ 'changed'(変更の確認が必要です)。
        rev: 今の設定の版です。
        changes: 'changed' のときの変更点です。
    """

    kind: str
    rev: int
    changes: tuple[Change, ...] = ()


class ConsentService:
    """同意の判定・画面の組み立て・記録・取り消しを受け持ちます。"""

    def __init__(self, repo: ConsentRepository, posts: PostRepository, changes: SettingsChangeService,
                 conditions: ConditionsReader, rules: RulesService, config: Config) -> None:
        """依存を受け取ります。

        Args:
            repo: 同意の記録です。
            posts: 投稿リポジトリです(これまでの投稿があるかの判定に使います)。
            changes: 設定の変更の記録です。
            conditions: 今の開示の条件です。
            rules: 管理者が書いた追加ルールです。
            config: 設定です。
        """
        self.repo, self.posts, self.changes = repo, posts, changes
        self.conditions, self.rules, self.config = conditions, rules, config
        self._guided: dict[int, float] = {}  # DM を送った時刻です。メモリだけに持ち、保存しません

    async def state(self, user_id: int) -> ConsentState:
        """投稿の前に、同意や確認が必要かを判定します。

        Args:
            user_id: 投稿しようとしている人です。

        Returns:
            同意の状態です。変更が元の値に戻っていれば、確認なしで 'ok' にします。
        """
        row = await self.repo.get(user_id)
        if row is None or row["withdrawn_at"] is not None or row["terms_version"] != TERMS_VERSION:
            return ConsentState("first", await self.changes.changes.current_rev())
        rev, changes = await self.changes.summary_since(row["settings_rev"])
        return ConsentState("changed" if changes else "ok", rev, tuple(changes))

    async def send_guide(self, user: discord.abc.Messageable) -> bool:
        """利用規約などの URL を、本人の DM に送ります。サーバーのルールがあるときは、続けて添えます。

        Args:
            user: 投稿しようとしている人です。

        Returns:
            DM が届いている(今送った、または少し前に送った)なら True です。DM を受け取れない設定などで
            送れなければ False です。
        """
        now = time.monotonic()
        sent = self._guided.get(user.id)
        if sent is not None and now - sent < GUIDE_INTERVAL:
            return True
        self._guided[user.id] = now  # 送信中の連打で、2通にならないように先に記録します
        cfg = self.config
        text = ("**匿名投稿をはじめる前に、利用規約を読んでください。**\n"
                f"利用規約: <{cfg.terms_url or OFFICIAL_TERMS_URL}>\n"
                f"使い方(利用者マニュアル): <{cfg.manual_url or OFFICIAL_MANUAL_URL}>\n"
                f"プライバシーポリシー: <{cfg.privacy_url or OFFICIAL_PRIVACY_URL}>\n\n"
                "読んだら、サーバーの画面で「利用規約を読みました」を押してください。")
        none = discord.AllowedMentions.none()
        try:
            await user.send(text, allowed_mentions=none)
            rules = await self.rules.embed()
            if rules is not None:
                await user.send("このサーバーには、追加のルールがあります。", embed=rules, allowed_mentions=none)
        except discord.HTTPException as e:
            self._guided.pop(user.id, None)
            log.info("guide DM could not be sent: %s", type(e).__name__)  # 相手の ID は記録しません
            return False
        return True

    def guided(self, user_id: int) -> bool:
        """この人へ、案内の DM を送ってあるかを返します。"""
        return user_id in self._guided

    async def embeds(self, user_id: int, state: ConsentState, guided: bool = True) -> list[discord.Embed]:
        """本人にだけ見せる、同意または確認の画面を作ります。

        Args:
            user_id: 見せる相手です。
            state: state() の結果です。
            guided: はじめての人へ、案内の DM を送れたかどうかです。

        Returns:
            Bot の説明と、(あれば)管理者が書いた追加ルールです。追加ルールは、設定が変わったときと、
            DM を送れなかったときに添えます(送れたときは DM にあります)。
        """
        cond = await self.conditions.read()
        if state.kind == "changed":
            main = discord.Embed(title="⚠️ 設定が変わりました", color=discord.Color.orange(),
                                 description="投稿の前に、変わったところを確認してください。前の投稿には、投稿したときの数と抽選の条件を使います(絵文字は、今のものを数えます)。")
            for change in state.changes[:20]:
                main.add_field(name=change.label, value=f"{change.before}\n→ **{change.after}**"[:1024], inline=False)
            main.add_field(name="今の開示の条件", value=cond.one_line(), inline=False)
            show_rules = any(c.item == "rules" for c in state.changes)
        else:
            main = self._first_embed(cond, bool(await self.posts.ids_by_author(user_id)), guided)
            show_rules = not guided
        embeds = [main]
        rules = await self.rules.embed()
        if show_rules and rules is not None:
            embeds.append(rules)
        return embeds

    def _first_embed(self, cond: Conditions, has_posts: bool, guided: bool) -> discord.Embed:
        """はじめて投稿する人に見せる説明を作ります。

        Args:
            cond: 今の開示の条件です。
            has_posts: これまでに投稿があるかどうかです(同意の対象になることを書きます)。
            guided: 案内の DM を送れたかどうかです。
        """
        embed = discord.Embed(
            title="📝 投稿の前に", color=discord.Color.dark_blue(),
            description="**この掲示板は、完全な匿名ではありません。** ふだんは名前が出ませんが、"
                        "開示されるかもしれない緊張感も楽しむ場所です。\n\n"
                        + ("📩 **利用規約の URL を DM に送りました。** 下のボタンからも開けます。読んで、次の内容を確かめてください。" if guided
                           else "⚠️ **DM を送れませんでした。** 下のボタンから利用規約を開いて、次の内容を確かめてください。"))
        weekly = (f"・週次の抽選で選ばれたとき（{cond.weekly_label}）。投稿の本文も載ります\n" if cond.weekly
                  else "・週次の抽選は、今は行っていません\n")
        embed.add_field(name="投稿者が開示されるとき", inline=False, value=(
            f"・投稿に {cond.emoji} が **{cond.threshold}個**（Bot の1個を含む）付いたとき\n{weekly}"
            f"<#{cond.reveal_channel_id}> を見られる人に、あなたの Discord アカウント・投稿番号・元の投稿へのリンクが公開されます。\n"
            "**元の投稿にも、あなたのアカウントとユーザー名を書き足します。投稿チャンネルを見られる人全員に表示されます。**"))
        embed.add_field(name="記録と、管理者に分かること", inline=False, value=(
            f"・Bot は投稿者の ID を **{cond.retention_days}日** 保存します。Bot の画面には出ませんが、"
            "管理者は、データベースを開くと投稿者を確認できます\n"
            "・投稿の本文は、Bot のデータベースに保存しません\n"
            "・週次の抽選があるときは、投稿の一覧（本文を含み、投稿者は含みません）が管理者に届きます"))
        embed.add_field(name="削除", inline=False, value=(
            "・投稿を削除すると、その後は開示されません。開示の後に削除したときは、開示の表示も消します\n"
            f"・{cond.retention_days}日を過ぎた投稿は、開示も、本人による削除もできなくなります"))
        embed.add_field(name="してはいけないこと", inline=False, value=(
            "嫌がらせ、他人の個人情報を書くこと、権利を侵すこと、法律や Discord の規約に反すること。"
            "違反があると、管理者が投稿を消したり、止めたりすることがあります。"))
        if has_posts:
            embed.add_field(name="これまでの投稿", inline=False, value=(
                "同意すると、まだ開示されていないこれまでの投稿も、投稿したときの条件で開示の対象になります。"
                "対象にしたくない投稿は、先に削除してください。これまでの投稿は、開示されても元の投稿に名前を書き足しません。"))
        embed.set_footer(text=f"利用規約の版: {terms_date()}。「利用規約を読みました」を押すと、利用規約と上の内容に"
                              "同意したことになります。同意は /my_data でいつでも取り消せます。"
                              "取り消すと、未開示の投稿は開示されなくなります。")
        return embed

    async def agree(self, user_id: int, rev: int) -> bool:
        """同意を記録します。

        Args:
            user_id: 同意した人です。
            rev: 画面に見せた設定の版です。

        Returns:
            記録できたら True です。見せた後に設定が変わっていたら、記録せずに False を返します。
        """
        if rev != await self.changes.changes.current_rev():
            return False
        cond = await self.conditions.read()
        text = f"{cond.one_line()} / 週次の抽選: {cond.weekly_label} / 開示先: <#{cond.reveal_channel_id}> / " \
               f"ID の保存: {cond.retention_days}日"
        await self.repo.agree(user_id, TERMS_VERSION, rev, text)
        return True

    async def withdraw(self, user_id: int) -> bool:
        """同意を取り消します。未開示の投稿は開示の対象から外れ、もう一度同意するまで投稿できません。"""
        return await self.repo.withdraw(user_id)
