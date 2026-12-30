"""自分の投稿に匿名の返信が来たことを、DM で知らせます。

返信した人の情報と本文は、DM にもログにも書きません。
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

import discord

from ..database.repositories import ConsentRepository, PostRepository, author_of
from ..utils.logging_setup import log_event
from .user_settings import UserSettingsService

log = logging.getLogger(__name__)


class ReplyNotifier:
    """返信の通知を、投稿の応答を待たせずに送ります。"""

    def __init__(self, posts: PostRepository, consents: ConsentRepository, settings: UserSettingsService,
                 client: Any) -> None:
        """依存を受け取ります。

        Args:
            posts: 投稿リポジトリです(返信先の投稿者を引きます。結果は本人への送信だけに使います)。
            consents: 同意の記録です(取り消した人には送りません)。
            settings: 利用者の設定です。
            client: Discord クライアントです。
        """
        self.posts, self.consents, self.settings, self.client = posts, consents, settings, client
        self._tasks: set[asyncio.Task] = set()

    def schedule(self, post_number: int, url: str, replier_id: int) -> None:
        """通知を始めます。

        Args:
            post_number: 返信された投稿の番号です。
            url: 返信の投稿へのリンクです。
            replier_id: 返信した人です(自分への返信を知らせないためだけに使います)。
        """
        task = asyncio.create_task(self._send(post_number, url, replier_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def drain(self) -> None:
        """送りかけの通知が終わるのを待ちます(テストで使います)。"""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _send(self, post_number: int, url: str, replier_id: int) -> None:
        """条件を確かめて、DM を1通送ります。失敗は種類だけを記録します。"""
        try:
            row = await self.posts.get(post_number)
            if row is None or row["deleted"]:
                return
            author = author_of(row)
            if author is None or author == replier_id or not (await self.settings.get(author)).reply_dm:
                return
            consent = await self.consents.get(author)
            if consent is None or consent["withdrawn_at"] is not None:
                return
            user = await self.client.fetch_user(author)
            await user.send(f"💬 あなたの投稿 No.{post_number:04} に返信がありました。\n{url}\n"
                            "この通知は、投稿ボタンの下の「⚙️ 設定」で止められます。",
                            allowed_mentions=discord.AllowedMentions.none())
        except Exception as e:
            log_event(log, logging.INFO, "reply notice not sent", error=type(e).__name__)
