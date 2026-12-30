"""利用者が自分で変える設定です。変えていなければ、初期の値を返します。"""
from __future__ import annotations

from dataclasses import dataclass

from ..database.repositories import UserSettingsRepository

DM_OFF, DM_CONFIRM, DM_IMMEDIATE = "off", "confirm", "immediate"
DM_LABELS = {DM_OFF: "転送しない", DM_CONFIRM: "確認してから投稿する", DM_IMMEDIATE: "確認せずに投稿する"}


@dataclass(frozen=True)
class UserSettings:
    """1人分の設定です。

    Attributes:
        posted_notice: 投稿の完了を知らせるかどうかです(エラーと警告は、常に知らせます)。
        reply_dm: 自分の投稿に匿名の返信が来たら、DM で知らせるかどうかです。
        dm_forward: Bot への DM を匿名投稿にするかどうかです(DM_LABELS のキー)。
    """

    posted_notice: bool = True
    reply_dm: bool = True
    dm_forward: str = DM_OFF


class UserSettingsService:
    """利用者の設定の読み書きです。"""

    def __init__(self, repo: UserSettingsRepository) -> None:
        """リポジトリを受け取ります。"""
        self.repo = repo

    async def get(self, user_id: int) -> UserSettings:
        """その人の設定を返します。"""
        row = await self.repo.get(user_id)
        if row is None:
            return UserSettings()
        return UserSettings(bool(row["posted_notice"]), bool(row["reply_dm"]), str(row["dm_forward"]))

    async def set_posted_notice(self, user_id: int, enabled: bool) -> None:
        """投稿の完了を知らせるかを変えます。"""
        await self.repo.set(user_id, "posted_notice", int(enabled))

    async def set_reply_dm(self, user_id: int, enabled: bool) -> None:
        """返信の DM 通知を変えます。"""
        await self.repo.set(user_id, "reply_dm", int(enabled))

    async def set_dm_forward(self, user_id: int, mode: str) -> None:
        """DM の転送を変えます。mode が不明なら、ValueError です。"""
        if mode not in DM_LABELS:
            raise ValueError(mode)
        await self.repo.set(user_id, "dm_forward", mode)
