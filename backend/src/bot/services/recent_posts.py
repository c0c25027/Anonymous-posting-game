"""返信先の一覧に出す、直近の投稿の本文を、メモリだけに持ちます。

本文は DB・ログ・ファイルに書きません。起動したときは、投稿チャンネルの履歴から作り直します。
"""
from __future__ import annotations

import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

from ..database.repositories import PostRepository

log = logging.getLogger(__name__)

WINDOW_SECONDS = 7 * 24 * 60 * 60  # 一覧に出すのは、この期間の投稿です
LIMIT = 23            # Discord の選択肢は25個までです。「なし」と「それ以前」の2個を引いた数です
PART_MAX = 100        # 選択肢の見出しと補足は、それぞれ100文字までです
HISTORY_LIMIT = 300   # 起動時に読むメッセージの数です(投稿でないメッセージも混ざるためです)


@dataclass(frozen=True)
class RecentPost:
    """一覧の1件です。

    Attributes:
        post_id: 投稿番号です。
        text: 本文を1行に整えたものです。
        has_media: 添付があるかどうかです。
        posted_at: 投稿した時刻(UNIX 秒)です。
    """

    post_id: int
    text: str
    has_media: bool
    posted_at: float

    def parts(self) -> tuple[str, str | None]:
        """選択肢の見出しと補足を作ります。

        Returns:
            (見出し, 補足)です。見出しに入りきらない本文は補足に続けます。それでも入らなければ「…」で切ります。
        """
        full = f"No.{self.post_id:04} {'📎 ' if self.has_media else ''}{self.text}"
        label, rest = _split(full, PART_MAX)
        if not rest:
            return label, None
        second, left = _split(rest, PART_MAX)
        if left:
            second = _split(rest, PART_MAX - 1)[0] + "…"
        return label, second


def _split(text: str, limit: int) -> tuple[str, str]:
    """先頭から limit 文字分を切り分けます。

    Discord の数え方で超えないように、絵文字などは2文字として数えます(多めに数える側に寄せます)。

    Args:
        text: 切り分ける文字列です。
        limit: 先頭の部分の上限です。

    Returns:
        (先頭, 残り)です。
    """
    used = 0
    for i, ch in enumerate(text):
        used += 2 if ord(ch) > 0xFFFF else 1
        if used > limit:
            return text[:i], text[i:]
    return text, ""


def clean(text: str) -> str:
    """一覧に出せる1行の文にします。

    伏せ字(||…||)の中身は、一覧から読めないように置き換えます。閉じていない「||」の後も隠します。

    Args:
        text: 投稿の本文です。

    Returns:
        改行、メンション、カスタム絵文字の書式を整えた文です。
    """
    text = re.sub(r"\|\|.*?\|\|", "(伏せ字)", text, flags=re.S)
    text = re.sub(r"\|\|.*", "(伏せ字)", text, flags=re.S)
    text = re.sub(r"<a?(:\w+:)\d+>", r"\1", text)
    text = re.sub(r"<[@#][!&]?\d+>", "@…", text)
    return " ".join(text.split()) or "(本文なし)"


class RecentPosts:
    """直近の投稿を、新しい順に取り出せるように持ちます。"""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        """空の一覧を作ります。

        Args:
            clock: 現在の時刻を返す関数です(テストで差し替えます)。
        """
        self._clock = clock
        self._posts: dict[int, RecentPost] = {}

    def add(self, post_id: int, text: str, has_media: bool, posted_at: float | None = None) -> None:
        """投稿を1件加えます。

        Args:
            post_id: 投稿番号です。
            text: 本文です(整えてから持ちます)。
            has_media: 添付があるかどうかです。
            posted_at: 投稿した時刻です。省略すると今です。
        """
        when = self._clock() if posted_at is None else posted_at
        self._posts[post_id] = RecentPost(post_id, clean(text)[:2 * PART_MAX], has_media, when)  # 一覧に出る長さだけ持ちます
        self._trim()

    def remove(self, post_id: int) -> None:
        """削除された投稿を外します。ない番号でもかまいません。"""
        self._posts.pop(post_id, None)

    def items(self) -> list[RecentPost]:
        """一覧に出す投稿を返します。

        Returns:
            期間内の投稿を、新しい順に、最大 LIMIT 件です。
        """
        self._trim()
        return sorted(self._posts.values(), key=lambda p: p.post_id, reverse=True)

    def _trim(self) -> None:
        """期間を過ぎた投稿と、上限を超えた古い投稿を捨てます。"""
        oldest = self._clock() - WINDOW_SECONDS
        keep = sorted((i for i, p in self._posts.items() if p.posted_at >= oldest), reverse=True)[:LIMIT]
        self._posts = {i: self._posts[i] for i in keep}

    async def load(self, channel: Any, posts: PostRepository) -> int:
        """投稿チャンネルの履歴から、一覧を作り直します。

        Args:
            channel: 投稿チャンネルです。
            posts: 投稿の記録です(削除済みのものや、投稿でないメッセージを除くために使います)。

        Returns:
            一覧に入った件数です。読み取れなければ、それまでに読めた分です。
        """
        try:
            async for message in channel.history(limit=HISTORY_LIMIT):
                row = await posts.get_by_message(message.id)
                if row is None or row["state"] != 1 or row["deleted"] or not message.embeds:
                    continue
                self.add(int(row["post_id"]), message.embeds[0].description or "",
                         bool(getattr(message, "attachments", None)), float(row["timestamp"]))
        except Exception as e:  # 読めなくても、番号の入力では返信できます。本文や ID はログに出しません
            log.warning("recent posts load failed: %s", type(e).__name__)
        return len(self.items())
