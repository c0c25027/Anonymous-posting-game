"""サーバーの絵文字とスタンプを、投稿で使えるようにします。

Discord から受け取ってある一覧だけを使います。問い合わせは増やしません。
"""
from __future__ import annotations

import re
from typing import Any, Iterable

STICKER_MAX = 3         # Discord が1件のメッセージに付けられるスタンプの数です
STICKER_CHOICES = 25    # 選択肢の上限です
TEXT_MAX = 4096         # 埋め込みの本文の上限です
# 書き換えない部分(コード、すでに絵文字の書式になっているもの)と、":名前:" を見分けます
_TOKEN = re.compile(r"```.*?```|`[^`]*`|<a?:\w+:\d+>|:([A-Za-z0-9_]{2,32}):", re.S)


class GuildAssets:
    """このサーバーの絵文字とスタンプです。"""

    def __init__(self, app: Any) -> None:
        """App を受け取ります(クライアントと、許可したサーバーの ID を使います)。"""
        self.app = app

    def _guild(self) -> Any | None:
        """受け取ってあるサーバーの情報を返します。なければ None です。"""
        get = getattr(self.app.client, "get_guild", None)
        guild_id = self.app.allowed_guild_id
        return get(guild_id) if get is not None and guild_id is not None else None

    def expand(self, text: str) -> str:
        """本文の ":名前:" を、サーバーの絵文字の書式に置き換えます。

        Args:
            text: 利用者が書いた本文です。

        Returns:
            置き換えた本文です。同じ名前の絵文字がない部分と、コードの中は、そのままです。
            置き換えると長くなりすぎる場合は、元の本文を返します。
        """
        guild = self._guild()
        emojis = {e.name: str(e) for e in getattr(guild, "emojis", ())
                  if getattr(e, "available", True) and not getattr(e, "roles", None)}
        if not emojis:
            return text
        result = _TOKEN.sub(lambda m: emojis.get(m.group(1), m.group(0)) if m.group(1) else m.group(0), text)
        return result if len(result) <= TEXT_MAX else text

    def choices(self) -> list[Any]:
        """選べるスタンプを、名前の順に返します(多い場合は先頭の25個です)。"""
        stickers = [s for s in getattr(self._guild(), "stickers", ()) if getattr(s, "available", True)]
        return sorted(stickers, key=lambda s: s.name)[:STICKER_CHOICES]

    def stickers(self, ids: Iterable[int]) -> list[Any]:
        """ID のうち、このサーバーで今使えるスタンプを返します。

        Args:
            ids: 選ばれたスタンプの ID です。
        """
        known = {s.id: s for s in getattr(self._guild(), "stickers", ()) if getattr(s, "available", True)}
        return [known[i] for i in ids if i in known][:STICKER_MAX]
