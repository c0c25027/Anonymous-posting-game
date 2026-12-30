"""Bot への DM を受け取ります。処理は ui/dm.py にあります。"""
from __future__ import annotations

import logging

import discord
from discord.ext import commands

from ..ui.dm import handle_dm
from ..ui.views import ERROR_TEXT

log = logging.getLogger(__name__)


class DmCog(commands.Cog):
    """DM のイベントだけを扱います。"""

    def __init__(self, bot: commands.Bot) -> None:
        """app を持つ Bot を受け取ります。"""
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        """人からの DM だけを処理します。サーバーの投稿は読みません。"""
        if message.guild is not None or message.author.bot:
            return
        try:
            await handle_dm(self.bot.app, message)  # type: ignore[attr-defined]
        except Exception as e:  # 本文が混ざらないように、例外の種類だけを記録します
            log.error("dm handler error: %s", type(e).__name__)
            try:
                await message.channel.send(ERROR_TEXT)
            except discord.HTTPException:
                log.info("dm error reply failed")
