"""書きかけの投稿を、メモリだけに一時的に持ちます。

本文と添付は DB・ログ・ファイルに書きません。Bot を止めると消えます。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

DRAFT_SECONDS = 15 * 60  # 書きかけを持つ時間です


@dataclass
class PendingPost:
    """送信前の投稿の内容です。

    Attributes:
        text: 本文です。
        reply: 返信先の番号です(なければ空文字)。
        files: Discord から届いた添付です。
        anon_name: 管理者が指定した表示名です(通常の投稿は None)。
        color: 管理者の投稿の色です(通常の投稿は None)。
        sticker_ids: 選んだスタンプの ID です。
    """

    text: str
    reply: str = ""
    files: list[Any] = field(default_factory=list)
    anon_name: str | None = None
    color: Any = None
    sticker_ids: list[int] = field(default_factory=list)


class DraftStore:
    """利用者ごとに、書きかけを1件だけ持ちます。"""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        """空の置き場を作ります。

        Args:
            clock: 経過時間を測る時計です(テストで差し替えます)。
        """
        self._clock = clock
        self._items: dict[int, tuple[float, PendingPost]] = {}

    def put(self, user_id: int, post: PendingPost) -> None:
        """書きかけを保存します。前のものは置き換えます。

        Args:
            user_id: 書いた人です。
            post: 内容です。
        """
        self.purge()
        self._items[user_id] = (self._clock(), post)

    def get(self, user_id: int) -> PendingPost | None:
        """期限内の書きかけを返します。なければ None です。"""
        self.purge()
        item = self._items.get(user_id)
        return item[1] if item else None

    def drop(self, user_id: int) -> None:
        """書きかけを捨てます。ない場合もかまいません。"""
        self._items.pop(user_id, None)

    def purge(self) -> None:
        """期限を過ぎた書きかけを、すべて捨てます。"""
        border = self._clock() - DRAFT_SECONDS
        for user_id in [u for u, (at, _) in self._items.items() if at < border]:
            del self._items[user_id]
