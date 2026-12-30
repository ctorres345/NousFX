#!/usr/bin/env python3
"""Tests for scripts/usage-report.py prices (NFX-354). Run: python3 -B scripts/test_usage_report.py

The prices come from harness/models.toml, so changing the record changes the report and nothing in the
script holds a second copy.
"""
import importlib.util
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def load(script_dir):
    spec = importlib.util.spec_from_file_location("usage_report_under_test", os.path.join(script_dir, "usage-report.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Prices(unittest.TestCase):
    def test_prices_match_the_models_record(self):
        mod = load(HERE)
        self.assertEqual(mod.PRICES["fable"], (8.0, 40.0, 0.20))
        self.assertEqual(set(mod.PRICES), {"fable", "opus", "sonnet", "haiku"})
        self.assertEqual(mod.family("claude-fable-5-2"), "fable")
        usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000, "cache_read_input_tokens": 1_000_000,
                 "cache_creation_input_tokens": 1_000_000}
        self.assertAlmostEqual(mod.cost("fable", usage), 8.0 + 40.0 + 0.20 + 8.0 * 1.25)

    def test_no_price_table_in_the_script(self):
        with open(os.path.join(HERE, "usage-report.py"), encoding="utf-8") as f:
            text = f.read()
        self.assertIsNone(re.search(r'"(fable|opus|sonnet|haiku)":\s*\(', text))

    def scratch_tree(self, record):
        """A copy of the scripts usage-report needs, beside a harness/models.toml holding RECORD (None: no file)."""
        tmp = tempfile.mkdtemp(prefix="usage-report-test-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        os.makedirs(os.path.join(tmp, "scripts"))
        os.makedirs(os.path.join(tmp, "harness"))
        for name in ("usage-report.py", "nousfx_release.py", "nousfx_agents.py", "nousfx_agy.py", "nousfx_deny.py",
                     "nousfx_prefix.py"):
            shutil.copy(os.path.join(HERE, name), os.path.join(tmp, "scripts", name))
        if record is not None:
            with open(os.path.join(tmp, "harness", "models.toml"), "w", encoding="utf-8") as f:
                f.write(record)
        return os.path.join(tmp, "scripts")

    def test_a_changed_record_changes_the_report(self):
        scripts = self.scratch_tree("[prices.opus]\ninput = 1.0\noutput = 2.0\ncache_read = 0.5\n")
        self.assertEqual(load(scripts).PRICES, {"opus": (1.0, 2.0, 0.5)})

    def test_missing_record_raises_instead_of_pricing_at_zero(self):
        with self.assertRaisesRegex(ValueError, "no \\[prices"):
            load(self.scratch_tree(None))

    def test_runs_isolated(self):
        # The report runs with -I (no script folder on sys.path); it must still find the record.
        r = subprocess.run([sys.executable, "-I", "-B", os.path.join(HERE, "usage-report.py"), "--days", "0"],
                           capture_output=True, text=True, env={**os.environ, "HOME": tempfile.gettempdir()})
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
