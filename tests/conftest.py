import asyncio
import base64
import time
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from app.archive import Archive
from app.config import Settings
from app.db import database, migrate
from app.workspace import Workspace

OWNER = 123456700
PEER = 123456701
OUTSIDER = 123456702
TOKEN = "999999999:synthetic_token_only_for_tests"
CONNECTION = "test-connection-key"


class Harness:
    def __init__(
        self, settings: Settings, workspace: Workspace, engine: AsyncEngine, clock: list[int]
    ) -> None:
        self.settings = settings
        self.workspace = workspace
        self.engine = engine
        self.archive = Archive(workspace)
        self.clock = clock

    @property
    def now(self) -> int:
        return self.clock[0]

    def advance(self, seconds: int = 2) -> None:
        self.clock[0] += seconds


@pytest.fixture
async def qa(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Harness]:
    clock = [int(time.time())]
    for target in (
        "app.workspace.stamp",
        "app.archive.stamp",
        "app.ui.owner.stamp",
        "app.ui.participant.stamp",
    ):
        monkeypatch.setattr(target, lambda: clock[0])
    settings = Settings(
        bot_token=TOKEN,
        owner_id=OWNER,
        archive_key=base64.urlsafe_b64encode(bytes(range(32))).decode(),
        data_dir=tmp_path,
        max_archive_mib=1,
        max_file_mib=1,
        max_records=15,
        min_free_mib=16,
    )
    await asyncio.to_thread(migrate, settings)
    engine, sessions = database(settings)
    workspace = Workspace(settings, sessions)
    await workspace.initialize()
    try:
        yield Harness(settings, workspace, engine, clock)
    finally:
        await engine.dispose()
