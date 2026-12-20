"""Installing Outcomes from a checkout: the plugins and the skill go in together."""

import sys
import tempfile
import unittest
from pathlib import Path
from typing import List
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcomes_core.install import install, link_skill  # noqa: E402
from outcomes_core.remote import RunResult  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent


class InstallTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        self.calls: List[List[str]] = []
        self.skill = (REPO_ROOT / "omp-extension" / "skills" / "outcomes").resolve()

    def run_tool(self, argv, timeout):
        self.calls.append(list(argv))
        if list(argv[1:]) == ["plugin", "dir"]:
            return RunResult(0, str(self.home / "tern-plugins") + "\n")
        return RunResult(0, "")

    def install(self, linked: bool = False):
        with mock.patch("outcomes_core.install.is_omp_plugin_linked", return_value=linked):
            return install(REPO_ROOT, run=self.run_tool, omp_bin="omp", tern_bin="tern", home=self.home)

    def test_one_install_links_both_plugins_and_the_skill(self):
        steps = {name: (status, detail) for name, status, detail in self.install()}
        self.assertEqual([status for status, _ in steps.values()], ["done", "done", "done"])
        self.assertIn(["omp", "plugin", "link", str(REPO_ROOT / "omp-extension")], self.calls)
        self.assertIn(["tern", "plugin", "link", str(REPO_ROOT / "tern-plugin")], self.calls)
        self.assertEqual((self.home / ".agents" / "skills" / "outcomes").resolve(), self.skill)
        self.assertEqual(steps["skill"][1], "linked the skill into ~/.agents/skills")

    def test_claude_code_gets_the_skill_when_it_is_set_up_here(self):
        (self.home / ".claude").mkdir()
        self.install()
        self.assertEqual((self.home / ".claude" / "skills" / "outcomes").resolve(), self.skill)

    def test_running_again_changes_nothing(self):
        self.install()
        (self.home / "tern-plugins").mkdir()
        (self.home / "tern-plugins" / "outcomes.path").write_text(str(REPO_ROOT / "tern-plugin") + "\n")
        self.calls.clear()
        steps = self.install(linked=True)
        self.assertEqual([status for _, status, _ in steps], ["skipped", "skipped", "skipped"])
        self.assertEqual(self.calls, [["tern", "plugin", "dir"]])

    def test_a_link_to_another_checkout_is_repointed_but_your_own_copy_is_kept(self):
        skills = self.home / ".agents" / "skills"
        skills.mkdir(parents=True)
        (skills / "outcomes").symlink_to(self.home / "gone-checkout")
        self.assertEqual(link_skill(REPO_ROOT, self.home), [(skills, "linked")])
        self.assertEqual((skills / "outcomes").resolve(), self.skill)

        (skills / "outcomes").unlink()
        (skills / "outcomes").mkdir()
        (skills / "outcomes" / "SKILL.md").write_text("mine\n")
        self.assertEqual(link_skill(REPO_ROOT, self.home), [(skills, "kept")])
        self.assertEqual((skills / "outcomes" / "SKILL.md").read_text(), "mine\n")


if __name__ == "__main__":
    unittest.main()
