"""Tests for the RunLens multi-seed experiment auditor."""
import csv
import importlib.util
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "skills" / "run-lens" / "scripts" / "run_lens.py"
spec = importlib.util.spec_from_file_location("run_lens", SCRIPT)
rl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rl)


def write_csv(root, rows, name="runs.csv"):
    fields = ["method", "dataset", "metric", "seed", "episode", "value", "status"]
    path = root / name
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for row in rows:
            writer.writerow({field: row.get(field, "") for field in fields})
    return path


def row(method, seed, value, dataset="", metric="acc", episode="1", status="ok"):
    return {
        "method": method, "dataset": dataset, "metric": metric,
        "seed": seed, "episode": episode, "value": value, "status": status,
    }


def audit_rows(rows, claims=None, min_seeds=3):
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        csv_path = write_csv(root, rows)
        claims_path = None
        if claims is not None:
            claims_path = root / "claims.json"
            claims_path.write_text(json.dumps(claims), encoding="utf-8")
        return rl.audit_repo([csv_path], claims_path, min_seeds)


def issues(report, severity=None, code=None):
    return [
        item for item in report["issues"]
        if (severity is None or item["severity"] == severity)
        and (code is None or item["code"] == code)
    ]


def codes(report, severity=None):
    return [item["code"] for item in issues(report, severity)]


class RunLensTests(unittest.TestCase):
    def test_load_csv_json_jsonl(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            rows = [row("m", 1, 0.5), row("m", 2, 0.6), row("m", 3, 0.7)]
            csv_path = write_csv(root, rows)
            json_path = root / "runs.json"
            json_path.write_text(json.dumps({"runs": rows}), encoding="utf-8")
            list_path = root / "list.json"
            list_path.write_text(json.dumps(rows), encoding="utf-8")
            jsonl_path = root / "runs.jsonl"
            jsonl_path.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")

            for path in (csv_path, json_path, list_path, jsonl_path):
                records, issues_found = rl.load_runs([path])
                self.assertEqual(len(records), 3)
                self.assertEqual(issues_found, [])
                self.assertEqual(records[0]["method"], "m")
                self.assertEqual(records[0]["seed"], "1")
                self.assertAlmostEqual(float(records[0]["value_raw"]), 0.5)

    def test_seed_level_aggregation_and_unequal_episodes(self):
        rows = [
            row("m", 1, 0.2, episode="1"),
            row("m", 1, 0.4, episode="2"),
            row("m", 2, 0.5, episode="1"),
        ]
        report = audit_rows(rows)
        group = report["groups"][0]
        self.assertEqual(group["n_seeds"], 2)
        self.assertEqual(group["n_rows"], 3)
        self.assertEqual((group["episodes_min"], group["episodes_max"]), (1, 2))
        self.assertAlmostEqual(group["mean"], 0.4)
        self.assertAlmostEqual(group["sd"], 0.1414213562373095)
        self.assertIn("UNEQUAL_EPISODES", codes(report, "WARN"))

    def test_mean_sd_ci(self):
        stats = rl.summarize([0.2, 0.4, 0.6])
        self.assertAlmostEqual(stats["mean"], 0.4)
        self.assertAlmostEqual(stats["sd"], 0.2)
        self.assertAlmostEqual(stats["se"], 0.2 / math.sqrt(3))
        t = rl.t_critical(2)
        self.assertAlmostEqual(stats["ci_low"], 0.4 - t * 0.2 / math.sqrt(3))
        self.assertAlmostEqual(stats["ci_high"], 0.4 + t * 0.2 / math.sqrt(3))

    def test_t_critical_conservative(self):
        self.assertEqual(rl.t_critical(1), 12.706)
        self.assertEqual(rl.t_critical(3), 3.182)
        self.assertEqual(rl.t_critical(35), 2.042)
        self.assertEqual(rl.t_critical(120), 1.980)
        self.assertEqual(rl.t_critical(500), 1.960)
        self.assertIsNone(rl.t_critical(0))

    def test_paired_pass_conflict_weak(self):
        rows = []
        for seed, base, cand in [(1, 0.70, 0.76), (2, 0.71, 0.77), (3, 0.72, 0.78), (4, 0.73, 0.79), (5, 0.74, 0.80)]:
            rows += [row("baseline", seed, base, dataset="easy"), row("method_b", seed, cand, dataset="easy")]
        for seed, base, cand in [(1, 0.50, 0.51), (2, 0.51, 0.50), (3, 0.49, 0.50), (4, 0.50, 0.51), (5, 0.50, 0.50)]:
            rows += [row("baseline", seed, base, dataset="noisy"), row("method_b", seed, cand, dataset="noisy")]
        claims = {
            "metrics": {"acc": {"higher_is_better": True}},
            "comparisons": [
                {"dataset": "easy", "metric": "acc", "baseline": "baseline", "candidate": "method_b", "claimed_gain": 0.06},
                {"dataset": "easy", "metric": "acc", "baseline": "baseline", "candidate": "method_b", "claimed_gain": 0.20},
                {"dataset": "noisy", "metric": "acc", "baseline": "baseline", "candidate": "method_b"},
            ],
        }
        report = audit_rows(rows, claims)
        statuses = [c["status"] for c in report["comparisons"]]
        self.assertEqual(statuses, ["PASS", "CONFLICT", "WEAK"])
        self.assertTrue(report["comparisons"][0]["paired"])
        self.assertIn("CLAIM_CONFLICT", codes(report, "WARN"))
        self.assertIn("CLAIM_WEAK", codes(report, "INFO"))

    def test_unpaired_welch_comparison(self):
        rows = []
        for seed, value in [(1, 0.60), (2, 0.61), (3, 0.62), (4, 0.63), (5, 0.64)]:
            rows.append(row("baseline", seed, value, dataset="hard"))
        for seed, value in [(1, 0.70), (2, 0.71), (3, 0.72), (4, 0.73)]:
            rows.append(row("method_b", seed, value, dataset="hard"))
        claims = {
            "metrics": {"acc": {"higher_is_better": True}},
            "comparisons": [{"dataset": "hard", "metric": "acc", "baseline": "baseline",
                             "candidate": "method_b", "claimed_gain": 0.10}],
        }
        report = audit_rows(rows, claims)
        comparison = report["comparisons"][0]
        self.assertFalse(comparison["paired"])
        self.assertEqual((comparison["n_baseline"], comparison["n_candidate"]), (5, 4))
        self.assertIsNone(comparison["n_paired"])
        self.assertAlmostEqual(comparison["diff"], 0.095)
        self.assertIsNotNone(comparison["ci_low"])
        self.assertIn("SEED_SET_MISMATCH", codes(report, "WARN"))
        self.assertEqual(comparison["status"], "PASS")

    def test_missing_method_and_min_seeds(self):
        rows = [row("baseline", seed, value) for seed, value in [(1, 0.5), (2, 0.6)]]
        claims = {
            "metrics": {"acc": {"higher_is_better": True}},
            "comparisons": [{"metric": "acc", "baseline": "baseline", "candidate": "missing"}],
        }
        report = audit_rows(rows, claims, min_seeds=3)
        comparison = report["comparisons"][0]
        self.assertEqual(comparison["status"], "INSUFFICIENT")
        self.assertIn("COMPARISON_MISSING", codes(report, "WARN"))
        self.assertIn("FEW_SEEDS", codes(report, "WARN"))

        rows = [row("baseline", seed, value) for seed, value in [(1, 0.5), (2, 0.6), (3, 0.7)]]
        claims = {
            "metrics": {"acc": {"higher_is_better": True}},
            "comparisons": [{"metric": "acc", "baseline": "baseline", "candidate": "baseline",
                             "claimed_gain": 0.0, "min_seeds": 4}],
        }
        report = audit_rows(rows, claims, min_seeds=3)
        self.assertEqual(report["comparisons"][0]["status"], "INSUFFICIENT")
        self.assertIn("CLAIM_INSUFFICIENT", codes(report, "WARN"))

    def test_duplicates_conflict_and_identical(self):
        rows = [
            row("m", 1, 0.5, episode="1"), row("m", 1, 0.6, episode="1"),
            row("m", 2, 0.7, episode="1"), row("m", 2, 0.7, episode="1"),
        ]
        report = audit_rows(rows, min_seeds=2)
        self.assertIn("DUPLICATE_CONFLICT", codes(report, "ERROR"))
        self.assertIn("DUPLICATE_ROW", codes(report, "WARN"))

        rows = [row("m", 1, 0.5), row("m", 1, 0.6)]
        report = audit_rows(rows, min_seeds=2)
        self.assertIn("DUPLICATE_CONFLICT", codes(report, "ERROR"))

    def test_failed_row_invalid_value_and_missing_field(self):
        rows = [
            row("m", 1, 0.5), row("m", 2, "abc"), row("m", 3, 0.7, status="failed"),
            {"method": "", "seed": 4, "metric": "acc", "value": 0.8},
        ]
        report = audit_rows(rows, min_seeds=1)
        self.assertIn("FAILED_RUN", codes(report, "ERROR"))
        self.assertIn("INVALID_VALUE", codes(report, "ERROR"))
        self.assertIn("MISSING_FIELD", codes(report, "ERROR"))
        self.assertEqual(report["summary"]["valid_rows"], 1)

    def test_zero_variance_and_outlier(self):
        rows = [row("flat", seed, 0.5) for seed in range(1, 6)]
        report = audit_rows(rows)
        self.assertIn("ZERO_VARIANCE", codes(report, "WARN"))

        rows = [row("m", seed, 0.1) for seed in range(1, 10)] + [row("m", 10, 0.9)]
        report = audit_rows(rows)
        self.assertIn("OUTLIER_SEED", codes(report, "WARN"))
        outlier = issues(report, "WARN", "OUTLIER_SEED")[0]
        self.assertEqual(outlier["seed"], "10")

    def test_near_duplicate_method(self):
        rows = [row("Baseline", 1, 0.5), row("baseline ", 2, 0.6), row("baseline", 3, 0.7)]
        report = audit_rows(rows)
        self.assertIn("NEAR_DUPLICATE_METHOD", codes(report, "WARN"))

    def test_html_escaping(self):
        method = "<script>alert(1)</script>"
        rows = [row(method, seed, 0.5 + seed / 10) for seed in (1, 2, 3)]
        report = audit_rows(rows)
        html = rl.render_html(report)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html)
        self.assertNotIn(method, html)

    def test_table_formats(self):
        rows = [row("m_1", seed, 0.5 + seed / 10, dataset="set_a", metric="acc") for seed in (1, 2, 3)]
        report = audit_rows(rows)
        markdown = rl.render_table(report["groups"], "markdown", 3)
        self.assertIn("| Dataset | Metric | Method | n seeds | Mean | SD | 95% CI |", markdown)
        self.assertIn("set_a", markdown)
        latex = rl.render_table(report["groups"], "latex", 3)
        self.assertIn(r"\begin{tabular}", latex)
        self.assertIn(r"m\_1", latex)
        csv_text = rl.render_table(report["groups"], "csv", 3)
        parsed = list(csv.reader(csv_text.splitlines()))
        self.assertEqual(parsed[0][0], "Dataset")
        self.assertEqual(parsed[1][2], "m_1")

    def test_direction_default_info_and_schema(self):
        rows = [row("m", seed, 0.5 + seed / 10) for seed in (1, 2, 3)]
        claims = {"comparisons": [{"metric": "acc", "baseline": "m", "candidate": "m"}]}
        report = audit_rows(rows, claims)
        self.assertIn("DIRECTION_DEFAULT", codes(report, "INFO"))

        bad_claims = {"comparisons": [{"metric": "acc", "baseline": "m", "candidate": "m",
                                       "claimed_gain": "0.1"}]}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = root / "claims.json"
            path.write_text(json.dumps(bad_claims), encoding="utf-8")
            with self.assertRaises(ValueError):
                rl.load_claims(path)

    def test_cli_exit_codes_and_outputs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            clean = write_csv(root, [row("m", seed, 0.5 + seed / 10) for seed in (1, 2, 3)], "clean.csv")
            out = root / "out"
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "audit", str(clean), "--out", str(out)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            report = json.loads((out / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["summary"]["warnings"], 0)
            self.assertEqual(report["summary"]["groups"], 1)
            self.assertIn("RUN LENS", (out / "report.html").read_text(encoding="utf-8"))

            weak_rows = [row("m", seed, 0.5 + seed / 10) for seed in (1, 2, 3)]
            claims_path = root / "claims.json"
            claims_path.write_text(json.dumps({
                "metrics": {"acc": {"higher_is_better": True}},
                "comparisons": [{"metric": "acc", "baseline": "m", "candidate": "m", "claimed_gain": 5.0}],
            }), encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "audit", str(clean), "--claims", str(claims_path),
                 "--out", str(root / "out2")],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)

            failed = write_csv(root, [row("m", 1, 0.5), row("m", 2, 0.6, status="failed")], "bad.csv")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "audit", str(failed), "--out", str(root / "out3")],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 2, proc.stdout + proc.stderr)

    def test_invalid_inputs_and_table_cli(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            bad = root / "runs.txt"
            bad.write_text("hello", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "audit", str(bad)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("Input error", proc.stderr)

            missing_column = root / "runs.csv"
            missing_column.write_text("method,seed\nm,1\n", encoding="utf-8")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "inspect", str(missing_column)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 2)
            self.assertIn("missing required column", proc.stderr)

            good = write_csv(root, [row("m", seed, 0.5 + seed / 10) for seed in (1, 2, 3)], "good.csv")
            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "table", str(good), "--format", "markdown"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertIn("| Dataset |", proc.stdout)

            proc = subprocess.run(
                [sys.executable, str(SCRIPT), "inspect", str(good)],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
            )
            self.assertEqual(proc.returncode, 0)
            self.assertIn("Groups: 1", proc.stdout)


if __name__ == "__main__":
    unittest.main()
