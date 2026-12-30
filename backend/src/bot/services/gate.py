"""投稿してよいかの判定です。どの入口(ボタン・コマンド・管理者の投稿)からも、必ずここを通ります。"""
from __future__ import annotations

import math
import time
from collections import deque
from dataclasses import dataclass
from typing import Awaitable, Callable

from ..config import Config
from .consent_service import ConsentService, ConsentState
from .restriction_service import RestrictionService


@dataclass(frozen=True)
class GateResult:
    """判定の結果です。

    Attributes:
        kind: 'ok' / 'restricted'(停止中)/ 'slow'(低速モード)/ 'rate'(連投)/ 'consent'(同意か確認が必要)。
        message: 本人に見せる文です('consent' のときは空です)。
        consent: 'consent' のときの、同意の状態です。
    """

    kind: str
    message: str = ""
    consent: ConsentState | None = None

    @property
    def ok(self) -> bool:
        """投稿してよいかを返します。"""
        return self.kind == "ok"


class PostGate:
    """停止・低速モード・連投・同意を、この順で調べます。連投の記録はメモリだけに置き、DB には残しません。"""

    def __init__(self, restrictions: RestrictionService, consent: ConsentService, config: Config,
                 monotonic: Callable[[], float] = time.monotonic,
                 slowmode_left: Callable[[int], Awaitable[float]] | None = None) -> None:
        """依存を受け取ります。

        Args:
            restrictions: 投稿の停止です。
            consent: 同意です。
            config: 設定です(連投の上限)。
            monotonic: 単調増加の時計です(テストで差し替えます)。
            slowmode_left: 低速モードで、次の投稿まで残っている秒数を返す関数です(なければ使いません)。
        """
        self.restrictions, self.consent, self.config, self._mono = restrictions, consent, config, monotonic
        self._recent: dict[int, deque[float]] = {}
        self._slowmode_left = slowmode_left
        self._sending: set[int] = set()  # 送信中の人です(低速モードで、同時の2件を通さないためです)

    async def check(self, user_id: int) -> GateResult:
        """投稿してよいかを調べます。記録は変えません。

        Args:
            user_id: 投稿しようとしている人です。
        """
        stopped = await self.restrictions.message_for(user_id)
        if stopped is not None:
            return GateResult("restricted", stopped)
        left = await self._slow_left(user_id)
        if left > 0:
            return self._slow_result(left)
        if self._rate_exceeded(user_id):
            return self._rate_result()
        state = await self.consent.state(user_id)
        return GateResult("ok") if state.kind == "ok" else GateResult("consent", consent=state)

    async def _slow_left(self, user_id: int) -> float:
        """低速モードの残りの秒数を返します。"""
        return 0 if self._slowmode_left is None else await self._slowmode_left(user_id)

    def _slow_result(self, left: float) -> GateResult:
        """低速モードに当たったときの結果を作ります。"""
        return GateResult("slow", f"🐢 低速モードです。あと{max(1, math.ceil(left))}秒で投稿できます。")

    def _rate_exceeded(self, user_id: int) -> bool:
        """連投の上限に達しているかを返します。期限の過ぎた記録は、このとき捨てます。"""
        limit = self.config.post_rate_count
        if limit <= 0:
            return False
        border = self._mono() - self.config.post_rate_seconds
        for uid in list(self._recent):
            times = self._recent[uid]
            while times and times[0] <= border:
                times.popleft()
            if not times:
                del self._recent[uid]
        return len(self._recent.get(user_id, ())) >= limit

    def _rate_result(self) -> GateResult:
        """連投の上限に達したときの結果を作ります。"""
        return GateResult("rate", f"⚠️ 続けて投稿できるのは、{self.config.post_rate_seconds}秒に"
                                  f"{self.config.post_rate_count}件までです。少し待ってからお試しください。")

    async def enter(self, user_id: int) -> GateResult:
        """投稿してよいかを調べ、よければ1件として数えます。同時に送られた投稿も、上限を超えません。

        Args:
            user_id: 投稿しようとしている人です。

        Returns:
            判定の結果です。'ok' のときだけ数えています。投稿に失敗したら uncount() で戻します。
        """
        result = await self.check(user_id)
        if result.ok and self._slowmode_left is not None:
            if user_id in self._sending:
                return GateResult("slow", "🐢 前の投稿を送信中です。少し待ってからお試しください。")
            self._sending.add(user_id)
        if result.ok and self.config.post_rate_count > 0:
            if self._rate_exceeded(user_id):  # check() の間に、ほかの投稿が数えられた場合です
                self.leave(user_id)
                return self._rate_result()
            self._recent.setdefault(user_id, deque()).append(self._mono())
        return result

    def uncount(self, user_id: int) -> None:
        """失敗した投稿を、数から外します。"""
        times = self._recent.get(user_id)
        if times:
            times.pop()

    def leave(self, user_id: int) -> None:
        """送信が終わったことを記録します。成功でも失敗でも呼びます。"""
        self._sending.discard(user_id)

