"""NG 単語です。管理者が登録した語を含む投稿を、送る前に止めます。はじめは何も登録していません。

本文は調べるだけで、保存もログへの出力もしません。
"""
from __future__ import annotations

import unicodedata

from ..database.repositories import AuditRepository, WordRepository
from .common import Outcome

WORD_MAX = 50     # 1語の長さの上限です
LIST_MAX = 500    # 種類ごとの登録の上限です
NG, ALLOW = "ng", "allow"
KIND_LABEL = {NG: "NG 単語", ALLOW: "例外の言い回し"}
NG_MESSAGE = "⚠️ このサーバーで使えない言葉が含まれているため、投稿していません。書き直してください。"


def normalize(text: str) -> str:
    """表記の違いをそろえます。

    全角と半角、大文字と小文字、ひらがなとカタカナの違いをなくし、空白と見えない文字を取り除きます。

    Args:
        text: 対象の文字列です。

    Returns:
        比べるための文字列です。
    """
    folded = unicodedata.normalize("NFKC", text).casefold()
    chars = []
    for ch in folded:
        if ch.isspace() or unicodedata.category(ch) == "Cf":
            continue
        code = ord(ch)
        chars.append(chr(code - 0x60) if 0x30A1 <= code <= 0x30F6 else ch)  # カタカナをひらがなにします
    return "".join(chars)


class WordFilter:
    """NG 単語の登録と、投稿の判定を受け持ちます。"""

    def __init__(self, repo: WordRepository, audit: AuditRepository) -> None:
        """依存を受け取ります。

        Args:
            repo: 登録した語の保存先です。
            audit: 操作の記録です(登録した語そのものは残しません)。
        """
        self.repo, self.audit = repo, audit

    async def blocks(self, text: str) -> bool:
        """本文が NG 単語を含むかを返します。例外の言い回しの中の一致は数えません。

        Args:
            text: 投稿の本文です。
        """
        rows = await self.repo.all()
        words = [r["normalized"] for r in rows if r["kind"] == NG]
        if not words:
            return False
        target = normalize(text)
        for allow in sorted((r["normalized"] for r in rows if r["kind"] == ALLOW), key=len, reverse=True):
            target = target.replace(allow, "\n")  # 区切りを残し、前後がつながって一致しないようにします
        return any(word in target for word in words)

    async def add(self, actor_id: int, kind: str, text: str) -> Outcome:
        """語を登録します。複数の行を入れると、まとめて登録します。

        Args:
            actor_id: 操作した管理者です。
            kind: 'ng' か 'allow' です。
            text: 1行に1語で書いた文字列です。
        """
        added = skipped = 0
        count = sum(1 for r in await self.repo.all() if r["kind"] == kind)
        for line in text.splitlines():
            word = line.strip()
            key = normalize(word)
            if not key:
                continue
            if len(word) > WORD_MAX or count + added >= LIST_MAX:
                skipped += 1
            elif await self.repo.add(kind, word, key):
                added += 1
            else:
                skipped += 1
        if added:
            await self.audit.log(actor_id, f"words.add.{kind}", None, "ok", f"count={added}")
        note = f"（{skipped}件は、登録済み・{WORD_MAX}文字超・上限超のため飛ばしました）" if skipped else ""
        return Outcome(bool(added), f"✅ {KIND_LABEL[kind]}を{added}件登録しました。{note}" if added
                       else f"⚠️ 登録した語はありません。{note}")

    async def remove(self, actor_id: int, kind: str, text: str) -> Outcome:
        """語を削除します。引数は add と同じです。"""
        removed = 0
        for line in text.splitlines():
            key = normalize(line.strip())
            if key and await self.repo.remove(kind, key):
                removed += 1
        if removed:
            await self.audit.log(actor_id, f"words.remove.{kind}", None, "ok", f"count={removed}")
        return Outcome(bool(removed), f"✅ {KIND_LABEL[kind]}を{removed}件削除しました。" if removed
                       else "⚠️ 一致する語は登録されていません。")

    async def words(self, kind: str) -> list[str]:
        """登録した語を、登録した順に返します。"""
        return [r["word"] for r in await self.repo.all() if r["kind"] == kind]
