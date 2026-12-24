"""A step's context pack carries what wm3 knows about its subject."""

from __future__ import annotations

import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from outcomes_core import refs  # noqa: E402
from outcomes_core.store import OutcomeStore  # noqa: E402

CLI = ROOT / "cli" / "outcomes.py"


class EarlierDecisionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = OutcomeStore(self.root / "store")
        self.parent = self.store.create_outcome("Laptop")["outcome"]["id"]
        refs.add(self.store, self.parent, ["concept:laptop"])
        self.step = self.store.create_outcome("Sleep", parent_id=self.parent)["outcome"]["id"]

    def wm_here(self, body: str) -> str:
        tool = self.root / "wm-here"
        tool.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        return str(tool)

    def pack(self, step: str, wm_here: str) -> str:
        env = dict(os.environ, OUTCOMES_WM_HERE=wm_here)
        done = subprocess.run(
            [sys.executable, str(CLI), "--store", str(self.store.root), "pack", step],
            capture_output=True, text=True, env=env,
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout

    def test_a_sub_step_gets_its_own_and_inherited_subjects_nearest_first(self) -> None:
        refs.add(self.store, self.step, ["concept:sleep"])
        pack = self.pack(self.step, self.wm_here('echo "## asked: $*"; echo "dropped: deep sleep"'))
        self.assertIn("# Context pack: Sleep", pack)
        self.assertIn("asked: brief sleep laptop", pack)
        self.assertIn("dropped: deep sleep", pack)
        self.assertNotIn("\n## asked", pack)  # the brief sits under the section's heading

    def test_a_wm3_failure_keeps_the_pack_and_says_so(self) -> None:
        pack = self.pack(self.step, self.wm_here('echo "wm-here: Tether did not answer" >&2; exit 1'))
        self.assertIn("# Context pack: Sleep", pack)
        self.assertIn("could not be read for laptop: wm-here: Tether did not answer", pack)

    def test_without_wm3_the_pack_is_unchanged(self) -> None:
        self.assertNotIn("Earlier decisions", self.pack(self.step, ""))

    def test_a_step_with_no_subject_says_how_to_link_one(self) -> None:
        lone = self.store.create_outcome("Unlinked")["outcome"]["id"]
        pack = self.pack(lone, self.wm_here("exit 1"))
        self.assertIn(f"outcomes ref {lone} concept:KEY", pack)


if __name__ == "__main__":
    unittest.main()
