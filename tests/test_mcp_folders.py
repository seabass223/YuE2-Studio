"""Which folder songs requested over MCP are filed in: the client's workspace folders (MCP roots),
matched to the library's folders. Run from the repo root: .venv/Scripts/python -m unittest discover tests"""
import asyncio
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

import engine  # noqa: E402
import mcp_server  # noqa: E402


def root(uri, name=None):
    return SimpleNamespace(uri=uri, name=name)


class FakeSession:
    def __init__(self, roots=None, hang=False, fail=False):
        self.roots, self.hang, self.fail = roots or [], hang, fail

    async def list_roots(self):
        if self.fail:
            raise RuntimeError("no back-channel")
        if self.hang:
            await asyncio.sleep(60)
        return SimpleNamespace(roots=self.roots)


def ctx(session, shares=True):
    return SimpleNamespace(client_capabilities=SimpleNamespace(roots=object() if shares else None), session=session)


class WorkspaceFolders(unittest.TestCase):
    def setUp(self):
        outputs = Path(tempfile.mkdtemp(prefix="yue2-mcp-"))
        self.addCleanup(shutil.rmtree, outputs, ignore_errors=True)
        patcher = mock.patch.object(engine, "OUTPUTS", outputs)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.engine = engine.Engine()
        self.engine.library.create_folder("Christmas Defender")

    def names(self, context):
        return asyncio.run(mcp_server.workspace_names(context))

    def test_roots_give_the_project(self):
        names = self.names(ctx(FakeSession([root("file:///c%3A/repos/christmas-defender-bot"),
                                            root("file:///C:/repos/Survival%20Skills")])))
        self.assertEqual(names, ["christmas-defender-bot", "Survival Skills"])
        self.assertEqual(mcp_server.project_folder(self.engine, names), "christmas-defender-bot")  # it fits a folder
        self.assertEqual(self.engine.library.find_folder("christmas-defender-bot"), ("Christmas Defender", True))

    def test_a_project_without_a_folder_gets_one_named_after_it(self):
        self.assertEqual(mcp_server.project_folder(self.engine, ["space-shooter", "notes"]), "Space Shooter")
        self.assertIsNone(mcp_server.project_folder(self.engine, []))

    def test_no_project_when_the_client_shares_none(self):
        self.assertEqual(self.names(ctx(FakeSession([root("file:///c%3A/repos/x")]), shares=False)), [])
        self.assertEqual(self.names(ctx(FakeSession(fail=True))), [])
        home = Path.home().as_posix()
        self.assertEqual(self.names(ctx(FakeSession([root("file:///" + home), root("file:///c%3A/repos")]))), [])

    def test_a_client_that_doesnt_answer_doesnt_hold_up_the_song(self):
        with mock.patch.object(mcp_server, "ROOTS_TIMEOUT", 0.2):
            self.assertEqual(self.names(ctx(FakeSession(hang=True))), [])


if __name__ == "__main__":
    unittest.main()
