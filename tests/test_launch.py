"""How the omp extension runs a launch (`omp-extension/launch.ts`)."""

import json
import shutil
import subprocess
import unittest
from pathlib import Path

LAUNCH_TS = Path(__file__).resolve().parent.parent / "omp-extension" / "launch.ts"


@unittest.skipUnless(shutil.which("bun"), "bun runs the extension's module")
class ExtensionLaunch(unittest.TestCase):
    def test_giving_up_ends_every_process_names_the_limit_and_a_repeat_is_ignored(self) -> None:
        # The launch stands for Python running git: the child that outlives its parent is the clone.
        script = f"""
            import {{ runLaunch }} from {json.dumps(str(LAUNCH_TS))};
            const first = runLaunch("step", "sh", ["-c", "sleep 30 & echo $!; wait"], 1000);
            const repeat = runLaunch("step", "sh", ["-c", "true"]);
            const result = await first;
            console.log(JSON.stringify({{ repeat, result, again: runLaunch("step", "sh", ["-c", "true"]) !== null }}));
        """
        out = subprocess.run(["bun", "-e", script], capture_output=True, text=True, check=True, timeout=25).stdout
        said = json.loads(out)
        self.assertIsNone(said["repeat"])
        self.assertTrue(said["again"])
        self.assertFalse(said["result"]["ok"])
        self.assertEqual(said["result"]["stderr"], "Getting this computer ready took more than 1 second and was stopped.")
        state = Path(f"/proc/{said['result']['stdout']}/stat")
        self.assertTrue(not state.exists() or state.read_text().rsplit(")", 1)[1].split()[0] == "Z")


if __name__ == "__main__":
    unittest.main()
