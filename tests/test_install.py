"""Installing Outcomes from a checkout: the plugins and the skill go in together."""

import sys
import tempfile
import unittest
from pathlib import Path
from typing import List
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from outcomes_core.install import WORKFLOW_SKILLS, WORKFLOW_SKILLS_REPO, RunResult, install, link_skill  # noqa: E402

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
        if list(argv[:2]) == ["git", "clone"]:
            dest = Path(argv[-1])
            for skill in WORKFLOW_SKILLS:
                (dest / skill).mkdir(parents=True, exist_ok=True)
                (dest / skill / "SKILL.md").write_text(f"# {skill}\n")
        return RunResult(0, "")

    def install(self, linked: bool = False):
        with mock.patch("outcomes_core.install.is_omp_plugin_linked", return_value=linked):
            return install(REPO_ROOT, run=self.run_tool, omp_bin="omp", tern_bin="tern", home=self.home)

    def test_one_install_links_both_plugins_and_the_skill(self):
        steps = {name: (status, detail) for name, status, detail in self.install()}
        self.assertEqual([status for status, _ in steps.values()], ["done", "done", "done", "done", "done"])
        self.assertIn(["omp", "plugin", "link", str(REPO_ROOT / "omp-extension")], self.calls)
        self.assertIn(["tern", "plugin", "link", str(REPO_ROOT.resolve())], self.calls)
        self.assertIn(
            ["git", "clone", "--depth", "1", "--branch", "v2", WORKFLOW_SKILLS_REPO,
             str(self.home / ".local" / "share" / "outcomes-skills-v2")],
            self.calls,
        )
        self.assertEqual((self.home / ".local" / "bin" / "outcomes").resolve(), (REPO_ROOT / "cli" / "outcomes.py").resolve())
        self.assertEqual((self.home / ".agents" / "skills" / "outcomes").resolve(), self.skill)
        self.assertEqual(steps["skill"][1], "linked the skill into ~/.agents/skills")
        self.assertEqual(len(WORKFLOW_SKILLS), 13)
        for required in ("simulate", "distill", "teach-oh"):
            self.assertIn(required, WORKFLOW_SKILLS)
        for skill in WORKFLOW_SKILLS:
            linked = self.home / ".agents" / "skills" / skill
            self.assertTrue((linked / "SKILL.md").is_file())

    def test_claude_code_gets_the_skill_when_it_is_set_up_here(self):
        (self.home / ".claude").mkdir()
        self.install()
        self.assertEqual((self.home / ".claude" / "skills" / "outcomes").resolve(), self.skill)
        for skill in WORKFLOW_SKILLS:
            self.assertTrue((self.home / ".claude" / "skills" / skill / "SKILL.md").is_file())

    def test_upgrade_adds_simulate_without_repointing_existing_workflow_skills(self):
        old = self.home / ".local" / "share" / "outcomes-skills"
        (old / ".git").mkdir(parents=True)
        (old / "aim").mkdir()
        (old / "aim" / "SKILL.md").write_text("local aim")
        for client in (".agents", ".claude"):
            skills = self.home / client / "skills"
            skills.mkdir(parents=True)
            (skills / "aim").symlink_to(old / "aim")

        self.install()
        for client in (".agents", ".claude"):
            skills = self.home / client / "skills"
            self.assertEqual((skills / "aim").resolve(), old / "aim")
            self.assertEqual((skills / "aim" / "SKILL.md").read_text(), "local aim")
            self.assertTrue((skills / "simulate" / "SKILL.md").is_file())

    def test_running_again_changes_nothing(self):
        self.install()
        (self.home / "tern-plugins").mkdir()
        (self.home / "tern-plugins" / "outcomes.path").write_text(str(REPO_ROOT.resolve()) + "\n")
        self.calls.clear()
        steps = self.install(linked=True)
        self.assertEqual([status for _, status, _ in steps], ["skipped", "skipped", "skipped", "skipped", "skipped"])
        self.assertEqual(self.calls, [["tern", "plugin", "dir"]])

    def test_skip_tern_leaves_tern_untouched(self):
        with mock.patch("outcomes_core.install.is_omp_plugin_linked", return_value=False):
            steps = dict((name, status) for name, status, _ in install(
                REPO_ROOT, run=self.run_tool, omp_bin="omp", tern_bin="tern", home=self.home, skip_tern=True
            ))
        self.assertNotIn("tern", steps)
        self.assertFalse(any(call[0] == "tern" for call in self.calls))
        self.assertEqual(steps["omp"], "done")
        self.assertEqual(steps["cli"], "done")
        self.assertEqual(steps["skill"], "done")
        self.assertEqual(steps["workflow-skills"], "done")

    def test_installed_tern_copy_skips_relinking(self):
        installed = self.home / "tern-plugins" / "outcomes"
        (installed / "cli").mkdir(parents=True)
        (installed / "cli" / "outcomes.py").write_text("#!/usr/bin/env python3\n")
        (installed / "omp-extension" / "skills" / "outcomes").mkdir(parents=True)
        with mock.patch("outcomes_core.install.is_omp_plugin_linked", return_value=True):
            steps = dict((name, (status, detail)) for name, status, detail in install(
                installed, run=self.run_tool, omp_bin="omp", tern_bin="tern", home=self.home
            ))
        self.assertEqual(steps["tern"], ("skipped", "the Tern pane is already installed"))
        self.assertNotIn(["tern", "plugin", "link", str(installed.resolve())], self.calls)

    def test_existing_workflow_skills_are_kept_without_cloning(self):
        skills = self.home / ".agents" / "skills"
        for skill in WORKFLOW_SKILLS:
            (skills / skill).mkdir(parents=True)
            (skills / skill / "SKILL.md").write_text(f"custom {skill}\n")
        steps = dict((name, status) for name, status, _ in self.install())
        self.assertEqual(steps["workflow-skills"], "skipped")
        self.assertFalse(any(call[:2] == ["git", "clone"] for call in self.calls))
        self.assertEqual((skills / "aim" / "SKILL.md").read_text(), "custom aim\n")

    def test_dangling_workflow_skill_symlink_is_repaired_while_real_copy_is_kept(self):
        skills = self.home / ".agents" / "skills"
        skills.mkdir(parents=True)
        (skills / "aim").mkdir()
        (skills / "aim" / "SKILL.md").write_text("mine\n")
        (skills / "ship").symlink_to(self.home / "missing-ship")
        steps = dict((name, status) for name, status, _ in self.install())
        self.assertEqual(steps["workflow-skills"], "done")
        self.assertEqual((skills / "aim" / "SKILL.md").read_text(), "mine\n")
        self.assertTrue((skills / "ship" / "SKILL.md").is_file())

    def test_workflow_skills_clone_failure_is_reported(self):
        def fail_clone(argv, timeout):
            if list(argv[:2]) == ["git", "clone"]:
                return RunResult(128, "", "fatal: unable to access repo\n")
            return self.run_tool(argv, timeout)

        with mock.patch("outcomes_core.install.is_omp_plugin_linked", return_value=True):
            steps = dict((name, (status, detail)) for name, status, detail in install(
                REPO_ROOT, run=fail_clone, omp_bin="omp", tern_bin="tern", home=self.home
            ))
        self.assertEqual(steps["workflow-skills"][0], "failed")
        self.assertIn("unable to access repo", steps["workflow-skills"][1])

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
