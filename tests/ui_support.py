"""Give each page test its own on-disk database."""

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from conversation_ui import open_store


class DatabasePageTest:
    def setUp(self):
        directory = TemporaryDirectory()
        self.database_path = str(Path(directory.name) / "conversations.sqlite")
        environment = patch.dict(os.environ, {"TRIAGE_DB_PATH": self.database_path})
        environment.start()
        self.addCleanup(directory.cleanup)
        self.addCleanup(environment.stop)
        self.addCleanup(self.restart_store)

    def restart_store(self):
        open_store(self.database_path).close()
        open_store.clear()
