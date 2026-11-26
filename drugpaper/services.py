"""进程级依赖装配：数据库与 Blob 存储。CLI、API 共用。"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from drugpaper.collaboration.service import CollaborationService
    from drugpaper.skills.bootstrap import SkillServices

from drugpaper.config.settings import Settings, get_settings
from drugpaper.persistence.db import Database
from drugpaper.storage.localfs import LocalFsBlobStore


@dataclass
class Services:
    settings: Settings
    db: Database
    store: LocalFsBlobStore
    _skills: SkillServices | None = field(default=None, repr=False)
    _collaboration: CollaborationService | None = field(default=None, repr=False)
    _skills_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def store_for(self, user_id: str) -> LocalFsBlobStore:
        if self.store.user_id == user_id:
            return self.store
        return LocalFsBlobStore(self.settings.blob_root, user_id=user_id)

    async def skills(self) -> SkillServices:
        async with self._skills_lock:
            if self._skills is None:
                from drugpaper.skills.bootstrap import bootstrap

                self._skills = await bootstrap(self)
        return self._skills

    def collaboration(self) -> CollaborationService:
        if self._collaboration is None:
            from drugpaper.collaboration.service import CollaborationService

            self._collaboration = CollaborationService(self.db)
        return self._collaboration

    @classmethod
    def from_settings(cls, settings: Settings | None = None, *, user_id: str = "default") -> Services:
        s = settings or get_settings()
        return cls(
            settings=s,
            db=Database(s.database_url),
            store=LocalFsBlobStore(s.blob_root, user_id=user_id),
        )

    async def aclose(self) -> None:
        if self._skills is not None:
            await self._skills.models.aclose()
        await self.db.dispose()
