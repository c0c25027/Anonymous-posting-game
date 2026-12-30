"""管理者が変える設定です。コマンドと設定画面の両方が、ここを通ります(記録と通知を同じにするためです)。"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ..config import MIN_REACTION_THRESHOLD
from .common import Outcome
from .conditions import WEEKDAYS, weekly_text

if TYPE_CHECKING:
    from ..app import App

APPLIES_TO_NEW = "これから書かれる投稿に使います。投稿者には、次の投稿の前に変更を表示します。"
SLOWMODE_KEY = "slowmode_seconds"
SLOWMODE_MAX = 21600  # Discord の低速モードと同じ上限です(6時間)


def check_threshold(count: int) -> str:
    """開示に必要な数を確かめます。問題があれば理由を返し、なければ空文字を返します。"""
    if count < MIN_REACTION_THRESHOLD:
        return f"❌ {MIN_REACTION_THRESHOLD} 以上の値を指定してください（少人数で投稿者を暴けないようにするためです）。"
    return ""


def check_weekly(count: int, weekday: int, hour: int, minute: int) -> str:
    """週次開示の値を確かめます。問題があれば理由を返し、なければ空文字を返します。"""
    for ok, message in ((count >= 1, "❌ count は 1 以上の値を指定してください。"),
                        (0 <= weekday <= 6, "❌ weekday は 0〜6 で指定してください。"),
                        (0 <= hour <= 23, "❌ hour は 0〜23 で指定してください。"),
                        (0 <= minute <= 59, "❌ minute は 0〜59 で指定してください。")):
        if not ok:
            return message
    return ""


class ServerSettings:
    """設定の変更と、その記録を受け持ちます。権限の確認は、呼び出し側が行います。"""

    def __init__(self, app: "App") -> None:
        """App を受け取ります。"""
        self.app = app

    async def set_threshold(self, actor_id: int, count: int) -> Outcome:
        """開示に必要なリアクション数を変えます。前の投稿には影響しません。

        Args:
            actor_id: 変更した管理者です。
            count: 新しい数です(Bot 自身の1個を含みます)。
        """
        error = check_threshold(count)
        if error:
            return Outcome(False, error)
        before = await self.app.reveal.get_threshold()
        await self.app.repos.settings.set("reaction_threshold", str(count), actor_id)
        await self.app.repos.audit.log(actor_id, "set_threshold", str(count), "ok")
        await self.app.changes.record("threshold", "開示に必要なリアクション数（Bot の1個を含む）", f"{before}個",
                                      f"{count}個", actor_id)
        return Outcome(True, f"✅ 開示リアクション数を **{count}** に変更しました。{APPLIES_TO_NEW}")

    async def set_weekly(self, actor_id: int, enabled: bool, count: int, weekday: int, hour: int,
                         minute: int) -> Outcome:
        """週次開示の設定を変えます。

        Args:
            actor_id: 変更した管理者です。
            enabled: 行うかどうかです。
            count: 開示する投稿の数です。
            weekday: 曜日です(0=月)。
            hour: 時です(日本時間)。
            minute: 分です。
        """
        error = check_weekly(count, weekday, hour, minute)
        if error:
            return Outcome(False, error)
        settings = self.app.repos.settings
        before = weekly_text(await settings.weekly_settings())
        await settings.set_weekly(enabled, count, weekday, hour, minute, actor_id)
        after = weekly_text(await settings.weekly_settings())
        await self.app.changes.record("weekly", "週次の抽選による開示", before, after, actor_id)
        await self.app.repos.audit.log(actor_id, "set_weekly_reveal", None, "ok",
                                       f"enabled={enabled} count={count} {weekday} {hour}:{minute}")
        detail = (f"✅ 週次開示を **有効** に設定しました。\n　毎週 **{WEEKDAYS[weekday]}曜日 {hour:02}:{minute:02} JST** に "
                  f"**{count}件** を開示します。\n" if enabled else "✅ 週次開示を **無効** に設定しました。\n")
        return Outcome(True, detail + APPLIES_TO_NEW)

    async def slowmode(self) -> int:
        """低速モードの秒数を返します。0 は、使わないことを表します。"""
        return max(0, await self.app.repos.settings.get_int(SLOWMODE_KEY, 0))

    async def set_slowmode(self, actor_id: int, seconds: int) -> Outcome:
        """低速モードの秒数を変えます。

        Args:
            actor_id: 変更した管理者です。
            seconds: 次の投稿まで空ける秒数です(0 でオフ)。
        """
        if not 0 <= seconds <= SLOWMODE_MAX:
            return Outcome(False, f"❌ 秒数は 0〜{SLOWMODE_MAX} で指定してください。")
        await self.app.repos.settings.set(SLOWMODE_KEY, str(seconds), actor_id)
        await self.app.repos.audit.log(actor_id, "set_slowmode", str(seconds), "ok")
        return Outcome(True, f"✅ 低速モードを **{seconds}秒** にしました。" if seconds
                       else "✅ 低速モードをオフにしました。")
