"""右クリック(長押し)のメニューを登録します。処理は ui/context_menus.py にあります。"""
from __future__ import annotations

from typing import TYPE_CHECKING, Awaitable, Callable

import discord
from discord import app_commands
from discord.ext import commands

from ..ui import context_menus

if TYPE_CHECKING:
    from ..app import App

Handler = Callable[["App", discord.Interaction, discord.Message], Awaitable[None]]
MENUS: tuple[tuple[str, Handler], ...] = (
    ("匿名で返信", context_menus.reply),
    ("自分の匿名投稿を削除", context_menus.delete),
    ("匿名Botの管理者に知らせる", context_menus.tell),
    ("匿名投稿の管理", context_menus.manage),
)


class MenuCog(commands.Cog):
    """メッセージのメニューを、コマンドの一覧に加えます。"""

    def __init__(self, bot: commands.Bot) -> None:
        """Bot を受け取り、メニューを登録します。

        Args:
            bot: app を持つ Bot です。
        """
        self.bot = bot
        for name, handler in MENUS:
            bot.tree.add_command(self._menu(name, handler))

    def _menu(self, name: str, handler: Handler) -> app_commands.ContextMenu:
        """サーバー内だけで使えるメニューを1つ作ります。"""
        async def callback(interaction: discord.Interaction, message: discord.Message) -> None:
            await handler(self.bot.app, interaction, message)
        menu = app_commands.ContextMenu(name=name, callback=callback)
        menu.guild_only = True
        return menu

    async def cog_unload(self) -> None:
        """登録したメニューを外します。"""
        for name, _ in MENUS:
            self.bot.tree.remove_command(name, type=discord.AppCommandType.message)
