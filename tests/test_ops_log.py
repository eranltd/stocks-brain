"""scripts/ops_log.py: the run log stays small and keeps the latest outcome of every routine."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import ops_log  # noqa: E402
from _common import dump_json, load_json  # noqa: E402


def entry(i, steps=None, note=""):
    e = {"run_id": str(i), "workflow": "daily", "trigger": "schedule",
         "started_at": "2026-12-01T00:00:00Z", "finished_at": "2026-12-01T00:01:00Z",
         "status": "success",
         "steps": steps if steps is not None else [{"routine": f"routine_{j}", "outcome": "success"} for j in range(24)],
         "url": f"https://github.com/o/r/actions/runs/{i}"}
    if note:
        e["note"] = note
    return e


def latest(items):
    out = {}
    for run in reversed(items):
        for step in run["steps"]:
            if step["outcome"] != "skipped":
                out.setdefault(step["routine"], run["run_id"])
    return out


class OpsLogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "scripts").mkdir()
        for name in ("ops_log.py", "_common.py"):
            shutil.copy(ROOT / "scripts" / name, self.tmp / "scripts" / name)
        shutil.copytree(ROOT / "schemas", self.tmp / "schemas")
        self.log = self.tmp / "data" / "ops" / "routine_runs.json"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, items):
        doc = {"version": "0.1.0", "updated_at": "2026-12-01", "change_note": "Test runs.", "items": items}
        dump_json(self.log, doc)
        return doc

    def run_cli(self, *args, check=True):
        env = {k: v for k, v in os.environ.items() if not k.startswith("ROUTINE_")}
        env["ROUTINE_ROUTINE_0"] = "skipped"
        return subprocess.run([sys.executable, str(self.tmp / "scripts" / "ops_log.py"), *args],
                              cwd=self.tmp, env=env, check=check, capture_output=True, text=True)

    def append(self, run_id):
        return self.run_cli("--workflow", "daily", "--trigger", "schedule", "--started", "2026-12-02T00:00:00Z",
                            "--run-id", str(run_id), "--url", f"https://github.com/o/r/actions/runs/{run_id}")

    def oversized(self):
        items = [entry(0, [{"routine": "monthly", "outcome": "failure"}])]
        items += [entry(i) for i in range(1, 400)]
        items[-1]["steps"].append({"routine": "monthly", "outcome": "skipped"})
        doc = self.write(items)
        self.assertGreater(self.log.stat().st_size, 512 * 1024)
        return doc

    def test_trim_only_cuts_an_existing_oversized_log_and_is_idempotent(self):
        doc = self.oversized()
        self.run_cli("--trim-only")
        got = load_json(self.log)
        self.assertEqual(got["items"], [doc["items"][0]] + doc["items"][-ops_log.KEEP:])
        self.assertEqual(latest(got["items"]), latest(doc["items"]))
        self.assertLessEqual(self.log.stat().st_size, ops_log.MAX_BYTES)
        self.assertEqual(got["change_note"], doc["change_note"])
        before = self.log.read_bytes()
        self.run_cli("--trim-only")
        self.assertEqual(self.log.read_bytes(), before)

    def test_append_trims_and_replaces_a_repeated_run(self):
        doc = self.oversized()
        self.append(1000)
        got = load_json(self.log)
        self.assertEqual(got["items"][0], doc["items"][0])
        self.assertEqual(got["items"][-1]["run_id"], "1000")
        self.assertEqual(len(got["items"]), ops_log.KEEP + 1)
        self.assertLessEqual(self.log.stat().st_size, ops_log.MAX_BYTES)
        self.append(1000)
        self.assertEqual(load_json(self.log)["items"], got["items"])

    def test_small_log_and_missing_log_are_left_alone(self):
        self.run_cli("--trim-only")
        self.assertFalse(self.log.exists())
        self.write([entry(1), entry(2)])
        before = self.log.read_bytes()
        self.run_cli("--trim-only")
        self.assertEqual(self.log.read_bytes(), before)
        self.append(3)
        self.assertEqual([e["run_id"] for e in load_json(self.log)["items"]], ["1", "2", "3"])

    def test_size_cap_drops_older_runs_but_keeps_latest_outcomes(self):
        items = [entry(0, [{"routine": "monthly", "outcome": "success"}])]
        for i in range(1, 120):
            items.append(entry(i, [{"routine": "routine_" + "a" * 30 + f"_{j}", "outcome": "success"} for j in range(60)]))
        doc = self.write(items)
        self.run_cli("--trim-only")
        kept = load_json(self.log)["items"]
        self.assertLessEqual(self.log.stat().st_size, ops_log.MAX_BYTES)
        self.assertLess(len(kept), ops_log.KEEP + 1)
        self.assertEqual(kept[0], doc["items"][0])
        self.assertEqual(kept[-1], doc["items"][-1])
        self.assertEqual(kept[1:], doc["items"][-(len(kept) - 1):])
        self.assertEqual(latest(kept), latest(doc["items"]))
        self.assertEqual(ops_log.trim(load_json(self.log)), kept)

    def test_invalid_log_is_not_rewritten(self):
        self.write([entry(1)])
        doc = load_json(self.log)
        del doc["items"][0]["url"]
        self.log.write_text(json.dumps(doc), encoding="utf-8")
        before = self.log.read_bytes()
        result = self.run_cli("--trim-only", check=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.log.read_bytes(), before)

    def test_every_workflow_that_restores_data_trims_before_lint(self):
        workflows = sorted((ROOT / ".github" / "workflows").glob("*.yml"))
        seen = []
        for path in workflows:
            text = path.read_text(encoding="utf-8")
            if "data_branch.sh restore" not in text:
                continue
            seen.append(path.name)
            with self.subTest(workflow=path.name):
                trim = text.index("python3 scripts/ops_log.py --trim-only")
                lint = "python3 scripts/build_site.py" if path.name == "pages.yml" else "python3 scripts/lint.py"
                self.assertLess(text.index("data_branch.sh restore"), trim)
                self.assertLess(text.index("actions/setup-python"), trim)
                self.assertLess(trim, text.index(lint))
        self.assertEqual(seen, ["brain.yml", "daily.yml", "live.yml", "pages.yml", "why.yml"])


if __name__ == "__main__":
    unittest.main()
