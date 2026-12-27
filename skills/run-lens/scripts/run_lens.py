"""RunLens | multi-seed experiment audit and claim check.

Offline, Python 3.9+ standard library only. Reads long-format run data,
aggregates episodes within each seed first, computes mean / sample SD / 95%
confidence intervals across seeds, checks claimed gains, and writes JSON/HTML
reports or publication-ready tables.
"""
import argparse
import csv
import io
import json
import math
import re
import sys
from html import escape
from pathlib import Path

REQUIRED_FIELDS = ("method", "seed", "metric", "value")
FAILED_STATUSES = {"failed", "timeout", "error", "crash", "crashed", "aborted"}
SEV_ORDER = {"ERROR": 0, "WARN": 1, "INFO": 2}
STATUS_ORDER = {"CONFLICT": 0, "INSUFFICIENT": 1, "WEAK": 2, "PASS": 3}

T_TABLE = {
    1: 12.706, 2: 4.303, 3: 3.182, 4: 2.776, 5: 2.571, 6: 2.447,
    7: 2.365, 8: 2.306, 9: 2.262, 10: 2.228, 11: 2.201, 12: 2.179,
    13: 2.160, 14: 2.145, 15: 2.131, 16: 2.120, 17: 2.110, 18: 2.101,
    19: 2.093, 20: 2.086, 21: 2.080, 22: 2.074, 23: 2.069, 24: 2.064,
    25: 2.060, 26: 2.056, 27: 2.052, 28: 2.048, 29: 2.045, 30: 2.042,
    40: 2.021, 60: 2.000, 120: 1.980,
}


def issue(severity, code, file=None, line=None, message="", hint="",
          method=None, dataset=None, metric=None, seed=None, evidence=""):
    return {
        "severity": severity, "code": code, "file": file, "line": line,
        "message": message, "hint": hint, "method": method,
        "dataset": dataset, "metric": metric, "seed": seed, "evidence": evidence,
    }


def strip_text(value):
    return "" if value is None else str(value).strip()


def norm_seed(value):
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    text = strip_text(value)
    if re.fullmatch(r"[+-]?\d+", text):
        return str(int(text))
    if re.fullmatch(r"[+-]?\d+\.0+", text):
        return str(int(float(text)))
    return text


def parse_value(value):
    if isinstance(value, bool) or value is None:
        raise ValueError("missing or non-numeric value")
    if isinstance(value, (int, float)):
        number = float(value)
    else:
        text = str(value).strip()
        if not text:
            raise ValueError("empty value")
        number = float(text)
    if not math.isfinite(number):
        raise ValueError("non-finite value")
    return number


def norm_record(row, source, line):
    lower = {}
    for key, value in row.items():
        if key is None:
            continue
        lower[str(key).strip().lower()] = value
    return {
        "method": strip_text(lower.get("method")),
        "seed": norm_seed(lower.get("seed")),
        "metric": strip_text(lower.get("metric")),
        "dataset": strip_text(lower.get("dataset")),
        "status": strip_text(lower.get("status")).lower() or "ok",
        "episode": strip_text(lower.get("episode") or lower.get("run_id")),
        "value_raw": lower.get("value"),
        "file": source,
        "line": line,
    }


def load_runs(paths):
    records = []
    issues = []
    for path in paths:
        path = Path(path)
        if not path.exists():
            raise ValueError(f"run file not found: {path}")
        source = path.name
        suffix = path.suffix.lower()
        if suffix == ".csv":
            with path.open(encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    raise ValueError(f"{source}: empty CSV or missing header")
                normalized = [str(name).strip().lower() for name in reader.fieldnames]
                if not set(REQUIRED_FIELDS).issubset(normalized):
                    missing = sorted(set(REQUIRED_FIELDS) - set(normalized))
                    raise ValueError(f"{source}: missing required column(s): {', '.join(missing)}")
                reader.fieldnames = normalized
                for line_no, row in enumerate(reader, 2):
                    if any(value is None for value in row.values()):
                        issues.append(issue(
                            "ERROR", "INVALID_ROW", source, line_no,
                            "ragged CSV row with missing columns",
                            "Make every row match the header column count.",
                        ))
                        continue
                    records.append(norm_record(row, source, line_no))
        elif suffix in (".jsonl", ".ndjson"):
            for line_no, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
                if not raw.strip():
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError as error:
                    issues.append(issue(
                        "ERROR", "INVALID_ROW", source, line_no,
                        f"invalid JSON object: {error}",
                        "Fix the line or remove it from the input.",
                    ))
                    continue
                if not isinstance(obj, dict):
                    issues.append(issue(
                        "ERROR", "INVALID_ROW", source, line_no,
                        "JSONL row must be an object",
                        "Write one JSON object per line.",
                    ))
                    continue
                records.append(norm_record(obj, source, line_no))
        elif suffix == ".json":
            try:
                data = json.loads(path.read_text(encoding="utf-8-sig"))
            except ValueError as error:
                raise ValueError(f"{source}: invalid JSON: {error}") from error
            if isinstance(data, dict) and isinstance(data.get("runs"), list):
                data = data["runs"]
            if not isinstance(data, list):
                raise ValueError(f"{source}: JSON must be a list of runs or {{'runs': [...]}}")
            for index, obj in enumerate(data, 1):
                if not isinstance(obj, dict):
                    issues.append(issue(
                        "ERROR", "INVALID_ROW", source, index,
                        "JSON run entry must be an object",
                        "Use one object per run.",
                    ))
                    continue
                records.append(norm_record(obj, source, index))
        else:
            raise ValueError(f"{source}: unsupported file type (use .csv, .json, or .jsonl)")
    if not records and not issues:
        raise ValueError("no runs found in the input files")
    return records, issues


def validate_records(records, issues, min_seeds):
    valid = []
    for record in records:
        method, seed, metric = record["method"], record["seed"], record["metric"]
        missing = [name for name, value in (
            ("method", method), ("seed", seed), ("metric", metric)
        ) if not value]
        if missing:
            issues.append(issue(
                "ERROR", "MISSING_FIELD", record["file"], record["line"],
                "missing required field(s): " + ", ".join(missing),
                "Fill in method, seed, metric, and value for every row.",
                method=method or None, dataset=record["dataset"] or None,
                metric=metric or None, seed=seed or None,
            ))
            continue
        if record["status"] in FAILED_STATUSES:
            issues.append(issue(
                "ERROR", "FAILED_RUN", record["file"], record["line"],
                f"run status is '{record['status']}'; row excluded from statistics",
                "Re-run the failed configuration or document it as missing; do not treat it as a valid seed.",
                method=method, dataset=record["dataset"] or None, metric=metric, seed=seed,
            ))
            continue
        try:
            value = parse_value(record["value_raw"])
        except (TypeError, ValueError) as error:
            issues.append(issue(
                "ERROR", "INVALID_VALUE", record["file"], record["line"],
                f"invalid numeric value: {error}",
                "Provide a finite number; remove empty, NaN, or non-numeric values.",
                method=method, dataset=record["dataset"] or None, metric=metric, seed=seed,
            ))
            continue
        valid.append({**record, "value": value})
    return valid


def sample_sd(values):
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    return math.sqrt(sum((x - mean) ** 2 for x in values) / (len(values) - 1))


def t_critical(df):
    if df is None or df < 1:
        return None
    if df > 120:
        return 1.960
    whole = int(math.floor(df))
    candidates = [key for key in T_TABLE if key <= whole]
    if not candidates:
        return None
    return T_TABLE[max(candidates)]


def is_zero_variance(sd, mean):
    return sd is not None and sd <= 1e-12 * max(1.0, abs(mean))


def summarize(values):
    n = len(values)
    mean = sum(values) / n if n else None
    sd = sample_sd(values)
    se = sd / math.sqrt(n) if sd is not None and n else None
    t = t_critical(n - 1) if n >= 2 else None
    ci_low = ci_high = None
    if mean is not None and se is not None and t is not None:
        ci_low, ci_high = mean - t * se, mean + t * se
    return {
        "n": n, "mean": mean, "sd": sd, "se": se,
        "ci_low": ci_low, "ci_high": ci_high,
    }


def seed_sort_key(seed):
    try:
        return (0, float(seed), "")
    except ValueError:
        return (1, 0.0, seed)


def build_groups(valid, issues, min_seeds):
    grouped = {}
    for record in valid:
        key = (record["method"], record["dataset"], record["metric"])
        grouped.setdefault(key, {}).setdefault(record["seed"], []).append(record)

    # Duplicate detection: episodes with IDs are compared by episode ID; rows
    # without episode IDs are compared by (method, dataset, metric, seed).
    with_episode = {}
    without_episode = {}
    for record in valid:
        base = (
            record["method"], record["dataset"], record["metric"], record["seed"],
        )
        if record["episode"]:
            with_episode.setdefault(base + (record["episode"],), []).append(record)
        else:
            without_episode.setdefault(base, []).append(record)
    for label, buckets in (("episode", with_episode), ("seed", without_episode)):
        for key, rows in buckets.items():
            if len(rows) < 2:
                continue
            values = sorted({record["value"] for record in rows})
            method, dataset, metric, seed = key[:4]
            first = rows[0]
            if len(values) > 1:
                issues.append(issue(
                    "ERROR", "DUPLICATE_CONFLICT", first["file"], first["line"],
                    f"{len(rows)} rows share the same {label} key but have conflicting values",
                    "Remove the duplicate or give each episode a unique episode/run_id.",
                    method=method, dataset=dataset or None, metric=metric, seed=seed,
                    evidence="values: " + ", ".join(f"{value:g}" for value in values[:5]),
                ))
            else:
                issues.append(issue(
                    "WARN", "DUPLICATE_ROW", first["file"], first["line"],
                    f"{len(rows)} identical rows found for the same {label} key",
                    "Remove the duplicated row if it was accidental.",
                    method=method, dataset=dataset or None, metric=metric, seed=seed,
                ))

    methods = {}
    for record in valid:
        norm = record["method"].strip().lower()
        bucket = methods.setdefault(norm, {"variants": set(), "first": record})
        bucket["variants"].add(record["method"])
    for norm, bucket in sorted(methods.items()):
        if len(bucket["variants"]) > 1:
            first = bucket["first"]
            issues.append(issue(
                "WARN", "NEAR_DUPLICATE_METHOD", first["file"], first["line"],
                "method names differ only by case/whitespace: "
                + ", ".join(sorted(bucket["variants"])),
                "Use one canonical method name so runs are not split across variants.",
                method=first["method"], dataset=first["dataset"] or None, metric=first["metric"],
            ))

    groups = []
    for (method, dataset, metric), seeds in sorted(
        grouped.items(), key=lambda item: (item[0][2], item[0][1], item[0][0])
    ):
        seed_keys = sorted(seeds, key=seed_sort_key)
        seed_means = {}
        seed_sources = {}
        episodes = []
        rows_count = 0
        for seed in seed_keys:
            rows = seeds[seed]
            rows_count += len(rows)
            episodes.append(len(rows))
            seed_means[seed] = sum(row["value"] for row in rows) / len(rows)
            seed_sources[seed] = rows[0]
        values = [seed_means[seed] for seed in seed_keys]
        stats = summarize(values)
        first = seed_sources[seed_keys[0]]
        group = {
            "method": method, "dataset": dataset, "metric": metric,
            "n_seeds": len(seed_keys), "n_rows": rows_count,
            "episodes_min": min(episodes), "episodes_max": max(episodes),
            "mean": stats["mean"], "sd": stats["sd"], "se": stats["se"],
            "ci_low": stats["ci_low"], "ci_high": stats["ci_high"],
            "min": min(values), "max": max(values),
            "seeds": seed_keys, "seed_means": seed_means,
        }
        groups.append(group)
        label = f"method={method}, dataset={dataset or '(none)'}, metric={metric}"
        if len(seed_keys) < min_seeds:
            issues.append(issue(
                "WARN", "FEW_SEEDS", first["file"], first["line"],
                f"only {len(seed_keys)} seed(s) for {label} (min_seeds={min_seeds})",
                "Add independent seeds before claiming a stable result.",
                method=method, dataset=dataset or None, metric=metric,
            ))
        if min(episodes) != max(episodes):
            issues.append(issue(
                "WARN", "UNEQUAL_EPISODES", first["file"], first["line"],
                f"unequal episodes per seed for {label}: {min(episodes)}-{max(episodes)}",
                "Use the same number of episodes per seed; the report averages within each seed first.",
                method=method, dataset=dataset or None, metric=metric,
            ))
        zero_var = is_zero_variance(stats["sd"], stats["mean"])
        if len(seed_keys) >= 2 and zero_var:
            issues.append(issue(
                "WARN", "ZERO_VARIANCE", first["file"], first["line"],
                f"all seeds have identical values for {label}",
                "Verify the seeds actually change the run; identical values across seeds are suspicious.",
                method=method, dataset=dataset or None, metric=metric,
            ))
        if len(seed_keys) >= 5 and not zero_var and stats["sd"]:
            for seed in seed_keys:
                z = (seed_means[seed] - stats["mean"]) / stats["sd"]
                if abs(z) > 2.5:
                    source = seed_sources[seed]
                    issues.append(issue(
                        "WARN", "OUTLIER_SEED", source["file"], source["line"],
                        f"seed {seed} is an outlier (z={z:.2f}) for {label}",
                        "Inspect the run before deciding; the audit flags outliers but never drops them.",
                        method=method, dataset=dataset or None, metric=metric, seed=seed,
                    ))
    return groups, grouped


def load_claims(path):
    path = Path(path)
    if not path.exists():
        raise ValueError(f"claims file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError as error:
        raise ValueError(f"{path.name}: invalid JSON: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"{path.name}: claims file must be a JSON object")
    metrics = data.get("metrics", {})
    if metrics is None:
        metrics = {}
    if not isinstance(metrics, dict):
        raise ValueError(f"{path.name}: 'metrics' must be an object")
    comparisons = data.get("comparisons")
    if not isinstance(comparisons, list) or not comparisons:
        raise ValueError(f"{path.name}: 'comparisons' must be a nonempty list")
    parsed = []
    for index, item in enumerate(comparisons, 1):
        if not isinstance(item, dict):
            raise ValueError(f"{path.name}: comparison #{index} must be an object")
        metric = strip_text(item.get("metric"))
        baseline = strip_text(item.get("baseline"))
        candidate = strip_text(item.get("candidate"))
        if not metric or not baseline or not candidate:
            raise ValueError(
                f"{path.name}: comparison #{index} needs metric, baseline, and candidate"
            )
        claimed = item.get("claimed_gain")
        if claimed is not None:
            if isinstance(claimed, bool) or not isinstance(claimed, (int, float)):
                raise ValueError(f"{path.name}: comparison #{index} claimed_gain must be a number")
            claimed = float(claimed)
            if not math.isfinite(claimed):
                raise ValueError(f"{path.name}: comparison #{index} claimed_gain must be finite")
        min_seeds = item.get("min_seeds")
        if min_seeds is not None:
            if isinstance(min_seeds, bool) or not isinstance(min_seeds, int) or min_seeds < 1:
                raise ValueError(f"{path.name}: comparison #{index} min_seeds must be a positive integer")
        metric_spec = metrics.get(metric, {})
        if not isinstance(metric_spec, dict):
            raise ValueError(f"{path.name}: metrics['{metric}'] must be an object")
        higher = metric_spec.get("higher_is_better", True)
        if not isinstance(higher, bool):
            raise ValueError(f"{path.name}: metrics['{metric}'].higher_is_better must be true/false")
        parsed.append({
            "dataset": strip_text(item.get("dataset")),
            "metric": metric, "baseline": baseline, "candidate": candidate,
            "claimed_gain": claimed, "min_seeds": min_seeds,
            "higher_is_better": higher, "index": index,
        })
    return parsed, metrics


def compare_claims(comparisons, metrics, groups, claims_file, issues, min_seeds):
    index = {(g["method"], g["dataset"], g["metric"]): g for g in groups}
    results = []
    direction_noted = set()
    for comp in comparisons:
        dataset, metric = comp["dataset"], comp["metric"]
        baseline, candidate = comp["baseline"], comp["candidate"]
        base = index.get((baseline, dataset, metric))
        cand = index.get((candidate, dataset, metric))
        required = comp["min_seeds"] if comp["min_seeds"] is not None else min_seeds
        label = f"dataset={dataset or '(none)'}, metric={metric}, {baseline} → {candidate}"
        if metric not in metrics and metric not in direction_noted:
            direction_noted.add(metric)
            issues.append(issue(
                "INFO", "DIRECTION_DEFAULT", claims_file.name, None,
                f"metric '{metric}' is not listed under metrics; assuming higher_is_better=true",
                "Declare metrics in the claims file when lower values are better.",
                dataset=dataset or None, metric=metric,
            ))
        result = {
            "dataset": dataset, "metric": metric, "baseline": baseline,
            "candidate": candidate, "higher_is_better": comp["higher_is_better"],
            "claimed_gain": comp["claimed_gain"], "min_seeds": required,
            "paired": False, "n_baseline": base["n_seeds"] if base else 0,
            "n_candidate": cand["n_seeds"] if cand else 0, "n_paired": None,
            "baseline_mean": base["mean"] if base else None,
            "candidate_mean": cand["mean"] if cand else None,
            "diff": None, "sd_diff": None, "se": None,
            "ci_low": None, "ci_high": None, "win_rate": None,
            "status": "INSUFFICIENT", "note": "",
        }
        if base is None or cand is None:
            missing = []
            if base is None:
                missing.append(f"baseline '{baseline}'")
            if cand is None:
                missing.append(f"candidate '{candidate}'")
            result["note"] = "missing group for " + " and ".join(missing)
            issues.append(issue(
                "WARN", "COMPARISON_MISSING", claims_file.name, None,
                f"{label}: missing group for " + " and ".join(missing),
                "Check dataset/metric/method names, or run the missing method first.",
                method=None, dataset=dataset or None, metric=metric,
            ))
            results.append(result)
            continue

        base_means = base["seed_means"]
        cand_means = cand["seed_means"]
        base_seeds, cand_seeds = set(base_means), set(cand_means)
        notes = []
        if base_seeds == cand_seeds:
            result["paired"] = True
            seeds = sorted(base_seeds, key=seed_sort_key)
            diffs = [cand_means[s] - base_means[s] for s in seeds]
            diff_stats = summarize(diffs)
            result.update({
                "n_paired": len(seeds), "diff": diff_stats["mean"],
                "sd_diff": diff_stats["sd"], "se": diff_stats["se"],
                "ci_low": diff_stats["ci_low"], "ci_high": diff_stats["ci_high"],
                "win_rate": sum(1 for value in diffs if value > 0) / len(diffs),
            })
            notes.append(f"paired by seed (n={len(seeds)})")
        else:
            result["paired"] = False
            base_values = [base_means[s] for s in sorted(base_means, key=seed_sort_key)]
            cand_values = [cand_means[s] for s in sorted(cand_means, key=seed_sort_key)]
            base_stats = summarize(base_values)
            cand_stats = summarize(cand_values)
            diff = cand_stats["mean"] - base_stats["mean"]
            nb, nc = base_stats["n"], cand_stats["n"]
            result["diff"] = diff
            notes.append("unpaired Welch analysis (seed sets differ)")
            issues.append(issue(
                "WARN", "SEED_SET_MISMATCH", claims_file.name, None,
                f"{label}: baseline and candidate use different seed sets",
                "Use the same seeds for paired comparisons when possible.",
                dataset=dataset or None, metric=metric,
            ))
            vb = vc = None
            if base_stats["sd"] is not None and nb >= 2:
                vb = base_stats["sd"] ** 2 / nb
            if cand_stats["sd"] is not None and nc >= 2:
                vc = cand_stats["sd"] ** 2 / nc
            if vb is not None and vc is not None:
                se = math.sqrt(vb + vc)
                result["se"] = se
                if se == 0:
                    result["ci_low"] = result["ci_high"] = diff
                else:
                    denominator = 0.0
                    if nb >= 2 and vb:
                        denominator += vb ** 2 / (nb - 1)
                    if nc >= 2 and vc:
                        denominator += vc ** 2 / (nc - 1)
                    if denominator > 0:
                        df = (vb + vc) ** 2 / denominator
                        t = t_critical(df)
                        if t is not None:
                            result["ci_low"] = diff - t * se
                            result["ci_high"] = diff + t * se
        result["note"] = "; ".join(notes)
        ci_low, ci_high = result["ci_low"], result["ci_high"]
        enough = (
            result["n_baseline"] >= required and result["n_candidate"] >= required
            and (result["n_paired"] is None or result["n_paired"] >= required)
        )
        if not enough:
            result["status"] = "INSUFFICIENT"
            result["note"] += f"; n below min_seeds={required}"
            issues.append(issue(
                "WARN", "CLAIM_INSUFFICIENT", claims_file.name, None,
                f"{label}: not enough seeds for comparison "
                f"(baseline n={result['n_baseline']}, candidate n={result['n_candidate']}, "
                f"min_seeds={required})",
                "Add independent seeds or report the comparison as preliminary.",
                dataset=dataset or None, metric=metric,
            ))
            results.append(result)
            continue
        if ci_low is None or ci_high is None:
            result["status"] = "INSUFFICIENT"
            result["note"] += "; 95% CI could not be computed"
            issues.append(issue(
                "WARN", "CLAIM_INSUFFICIENT", claims_file.name, None,
                f"{label}: 95% CI could not be computed",
                "Each group needs at least two seeds with valid values.",
                dataset=dataset or None, metric=metric,
            ))
            results.append(result)
            continue
        claimed = result["claimed_gain"]
        scale = max(1.0, abs(ci_low), abs(ci_high), abs(claimed) if claimed is not None else 0.0)
        eps = 1e-9 * scale
        includes_zero = ci_low - eps <= 0 <= ci_high + eps
        if claimed is None:
            status = "WEAK" if includes_zero else "PASS"
            note = "CI includes 0" if includes_zero else "CI excludes 0"
            if includes_zero:
                issues.append(issue(
                    "INFO", "CLAIM_WEAK", claims_file.name, None,
                    f"{label}: 95% CI [{ci_low:.6g}, {ci_high:.6g}] includes 0 "
                    f"(diff {result['diff']:.6g})",
                    "Report uncertainty; the difference is not distinguishable from 0.",
                    dataset=dataset or None, metric=metric,
                ))
        elif claimed < ci_low - eps or claimed > ci_high + eps:
            status = "CONFLICT"
            note = "claimed gain outside 95% CI"
            issues.append(issue(
                "WARN", "CLAIM_CONFLICT", claims_file.name, None,
                f"{label}: claimed gain {claimed:g} is outside 95% CI "
                f"[{ci_low:.6g}, {ci_high:.6g}] (diff {result['diff']:.6g})",
                "Check the calculation, seeds, or aggregation before writing the claim.",
                dataset=dataset or None, metric=metric,
            ))
        elif includes_zero:
            status = "WEAK"
            note = "CI includes 0"
            issues.append(issue(
                "INFO", "CLAIM_WEAK", claims_file.name, None,
                f"{label}: claimed gain {claimed:g} is inside 95% CI "
                f"[{ci_low:.6g}, {ci_high:.6g}], but the CI includes 0",
                "Report uncertainty; avoid language implying a reliable improvement.",
                dataset=dataset or None, metric=metric,
            ))
        else:
            status = "PASS"
            note = "claimed gain inside 95% CI and CI excludes 0"
        result["status"] = status
        result["note"] += "; " + note
        results.append(result)
    return results


def audit_repo(runs_paths, claims_path=None, min_seeds=3):
    records, issues = load_runs(runs_paths)
    valid = validate_records(records, issues, min_seeds)
    groups, _ = build_groups(valid, issues, min_seeds)
    comparisons = []
    if claims_path is not None:
        parsed, metrics = load_claims(claims_path)
        comparisons = compare_claims(
            parsed, metrics, groups, Path(claims_path), issues, min_seeds
        )
    issues.sort(key=lambda item: (
        SEV_ORDER[item["severity"]],
        item.get("file") or "",
        item.get("line") or 0,
        item["code"],
    ))
    counts = {sev: sum(1 for item in issues if item["severity"] == sev) for sev in SEV_ORDER}
    return {
        "summary": {
            "errors": counts["ERROR"], "warnings": counts["WARN"],
            "infos": counts["INFO"], "rows": len(records), "valid_rows": len(valid),
            "groups": len(groups), "comparisons": len(comparisons),
            "min_seeds": min_seeds,
        },
        "groups": groups,
        "comparisons": comparisons,
        "issues": issues,
    }


def fmt(value, digits=4):
    if value is None:
        return "—"
    if isinstance(value, int):
        return str(value)
    return f"{value:.{digits}g}"


def fmt_table(value, digits=3):
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def render_html(report):
    def h(value):
        return escape(str(value), quote=True)

    summary = report["summary"]
    head = """<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>RunLens · Audit</title><style>
*{box-sizing:border-box}body{margin:0 auto;padding:5vw 4vw;max-width:1200px;
font:15px/1.55 system-ui,-apple-system,"Segoe UI",sans-serif;color:#1d2b2d;background:#faf8f2}
header{font:bold 13px/1.2 ui-monospace,Consolas,monospace;letter-spacing:2.4px;color:#0d6158}
h1{font:normal clamp(30px,5vw,50px) Georgia,serif;margin:18px 0 6px;letter-spacing:-.5px}
p,small{color:#58686b}code,pre{font-family:ui-monospace,Consolas,monospace}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px;margin:22px 0}
.card{background:#fff;border:1px solid #e2ded2;border-radius:10px;padding:14px 16px}
.card b{display:block;font:700 28px/1.1 Georgia,serif;margin-bottom:4px}
.card span{font:600 11px/1.3 ui-monospace,Consolas,monospace;letter-spacing:1.2px;color:#6a787a}
.card.ERROR b{color:#b23a2a}.card.WARN b{color:#9a6a00}.card.INFO b{color:#2f5d8a}
section{margin:30px 0}h2{font:normal 24px/1.2 Georgia,serif;margin:0 0 12px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e2ded2;font-size:14px}
th,td{padding:10px 12px;border-bottom:1px solid #ece8dc;text-align:left;vertical-align:top}
th{background:#f1eee4;font:600 11px/1.3 ui-monospace,Consolas,monospace;
letter-spacing:1px;text-transform:uppercase;color:#526265}
tr:last-child td{border-bottom:none}
.badge{display:inline-block;padding:2px 7px;border-radius:999px;font:700 11px/1.4 ui-monospace,Consolas,monospace}
.badge.ERROR{background:#f7dfd9;color:#9c2f20}.badge.WARN{background:#f6ecd0;color:#7c5600}
.badge.INFO{background:#e1ebf5;color:#275278}.badge.PASS{background:#dcefe9;color:#08594d}
.badge.CONFLICT{background:#f7dfd9;color:#9c2f20}.badge.WEAK{background:#f6ecd0;color:#7c5600}
.badge.INSUFFICIENT{background:#ece8dc;color:#5c5a4a}
.buttons{margin:0 0 12px}button{cursor:pointer;border:1px solid #cfc9b9;border-radius:7px;
margin:0 6px 6px 0;background:#fff;padding:8px 13px;font:600 12px/1 ui-monospace,Consolas,monospace}
button[aria-pressed=true]{background:#17383e;color:#fff;border-color:#17383e}
pre{margin:6px 0 0;white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;color:#4c5c5f}
.loc{font:12px/1.4 ui-monospace,Consolas,monospace;color:#526265;overflow-wrap:anywhere}
.note{background:#fff;border-left:3px solid #0d6158;padding:12px 16px;margin:18px 0;color:#4c5c5f}
.num{font-variant-numeric:tabular-nums;white-space:nowrap}
@media(max-width:760px){th,td{padding:8px;font-size:13px}.table-wrap{overflow-x:auto}}
</style><header>◩ &nbsp; RUN LENS &nbsp; / &nbsp; AUDIT</header>
<h1>Are the claimed gains supported?</h1>
<p>Multi-seed audit of <b>""" + str(summary["groups"]) + """</b> group(s) from
<b>""" + str(summary["rows"]) + """</b> row(s). Seed-level aggregation: episodes are
averaged within each seed first. A 95% confidence interval is not a significance test.</p>"""

    cards = '<div class="cards">'
    cards += f'<div class="card ERROR"><b>{summary["errors"]}</b><span>ERROR</span></div>'
    cards += f'<div class="card WARN"><b>{summary["warnings"]}</b><span>WARN</span></div>'
    cards += f'<div class="card INFO"><b>{summary["infos"]}</b><span>INFO</span></div>'
    cards += f'<div class="card"><b>{summary["groups"]}</b><span>GROUPS</span></div>'
    cards += f'<div class="card"><b>{summary["comparisons"]}</b><span>COMPARISONS</span></div>'
    cards += "</div>"

    group_rows = []
    for group in report["groups"]:
        mean_sd = fmt(group["mean"])
        if group["sd"] is not None:
            mean_sd += " ± " + fmt(group["sd"])
        ci = (
            f'[{fmt(group["ci_low"])}, {fmt(group["ci_high"])}]'
            if group["ci_low"] is not None else "—"
        )
        group_rows.append(
            f'<tr><td>{h(group["method"])}</td><td>{h(group["dataset"] or "—")}</td>'
            f'<td>{h(group["metric"])}</td><td class="num">{group["n_seeds"]}</td>'
            f'<td class="num">{group["n_rows"]}</td><td class="num">{h(mean_sd)}</td>'
            f'<td class="num">{h(ci)}</td>'
            f'<td class="num">[{fmt(group["min"])}, {fmt(group["max"])}]</td></tr>'
        )
    groups_html = (
        '<section><h2>Groups</h2><div class="table-wrap"><table><thead><tr>'
        '<th>Method</th><th>Dataset</th><th>Metric</th><th>Seeds</th><th>Rows</th>'
        '<th>Mean ± SD</th><th>95% CI</th><th>Range</th></tr></thead><tbody>'
        + ("".join(group_rows) or '<tr><td colspan="8">No valid groups.</td></tr>')
        + "</tbody></table></div></section>"
    )

    if report["comparisons"]:
        comp_rows = []
        for comp in report["comparisons"]:
            ci = (
                f'[{fmt(comp["ci_low"])}, {fmt(comp["ci_high"])}]'
                if comp["ci_low"] is not None else "—"
            )
            claimed = fmt(comp["claimed_gain"]) if comp["claimed_gain"] is not None else "—"
            analysis = "paired" if comp["paired"] else "unpaired"
            if comp["paired"] and comp["n_paired"] is not None:
                analysis += f' (n={comp["n_paired"]})'
            comp_rows.append(
                f'<tr><td><span class="badge {h(comp["status"])}">{h(comp["status"])}</span></td>'
                f'<td>{h(comp["metric"])}<br><small>{h(comp["dataset"] or "—")}</small></td>'
                f'<td>{h(comp["baseline"])} → {h(comp["candidate"])}</td>'
                f'<td>{h(analysis)}</td><td class="num">{h(fmt(comp["diff"]))}</td>'
                f'<td class="num">{h(ci)}</td><td class="num">{h(claimed)}</td>'
                f'<td>{h(comp["note"])}</td></tr>'
            )
        comparisons_html = (
            '<section><h2>Claimed gains</h2><div class="table-wrap"><table><thead><tr>'
            '<th>Status</th><th>Metric / Dataset</th><th>Baseline → Candidate</th>'
            '<th>Analysis</th><th>Diff</th><th>95% CI</th><th>Claimed</th><th>Note</th>'
            '</tr></thead><tbody>' + "".join(comp_rows) + "</tbody></table></div></section>"
        )
    else:
        comparisons_html = (
            '<section><h2>Claimed gains</h2><p>No claims file supplied; '
            'comparison checks were skipped.</p></section>'
        )

    buttons = '<div class="buttons">'
    for label in ("ALL", "ERROR", "WARN", "INFO"):
        pressed = "true" if label == "ALL" else "false"
        buttons += (f'<button class="filter" data-sev="{label}" aria-pressed="{pressed}" '
                    f'onclick="filterBy(this)">{label}</button>')
    buttons += "</div>"
    issue_rows = []
    for item in report["issues"]:
        location = item.get("file") or "repository"
        if item.get("line"):
            location += f":{item['line']}"
        target = " / ".join(filter(None, [
            item.get("method"), item.get("dataset"), item.get("metric"),
            f"seed {item['seed']}" if item.get("seed") else None,
        ]))
        evidence = f'<pre>{h(item["evidence"])}</pre>' if item.get("evidence") else ""
        issue_rows.append(
            f'<tr data-sev="{h(item["severity"])}">'
            f'<td><span class="badge {h(item["severity"])}">{h(item["severity"])}</span></td>'
            f'<td><code>{h(item["code"])}</code></td><td class="loc">{h(location)}</td>'
            f'<td>{h(target)}</td><td>{h(item["message"])}{evidence}</td>'
            f'<td>{h(item["hint"])}</td></tr>'
        )
    issues_html = (
        '<section id="issues"><h2>Issues</h2>' + buttons +
        '<div class="table-wrap"><table><thead><tr><th>Severity</th><th>Code</th>'
        '<th>Location</th><th>Group</th><th>Finding</th><th>Suggested action</th>'
        '</tr></thead><tbody>'
        + ("".join(issue_rows) or '<tr><td colspan="6">No issues found.</td></tr>')
        + "</tbody></table></div></section>"
    )

    tail = """<div class="note">Only the supplied run files and claims were checked.
Missing seeds or values are never invented. Seed-level aggregation averages episodes
within each seed first; paired comparisons require identical seed sets. A 95% CI
excluding 0 is not proof of practical significance.
<br><br>仅检查提供的运行日志与声明；不会补造缺失的种子或数值。先按 seed 求 episode 均值，
再跨 seed 统计；配对比较要求两边 seed 集合一致。95% 置信区间不包含 0 不等于实际显著。</div>
<script>function filterBy(b){document.querySelectorAll("button.filter").forEach(
x=>x.setAttribute("aria-pressed", x===b));document.querySelectorAll("#issues tbody tr").forEach(
r=>{r.hidden = b.dataset.sev!=="ALL" && r.dataset.sev!==b.dataset.sev;});}</script>
</html>"""
    return head + cards + groups_html + comparisons_html + issues_html + tail


def print_summary(report):
    summary = report["summary"]
    print(
        f"  ".join([
            f"ERROR {summary['errors']}", f"WARN {summary['warnings']}",
            f"INFO {summary['infos']}", f"GROUPS {summary['groups']}",
            f"COMPARISONS {summary['comparisons']}",
        ])
    )
    for comparison in report["comparisons"]:
        print(
            f"  {comparison['status']:<12} {comparison['metric']} "
            f"{comparison['baseline']} -> {comparison['candidate']} "
            f"diff={fmt(comparison['diff'])} "
            f"CI=[{fmt(comparison['ci_low'])}, {fmt(comparison['ci_high'])}]"
        )
    for item in report["issues"]:
        if item["severity"] == "INFO":
            continue
        location = item.get("file") or "input"
        if item.get("line"):
            location += f":{item['line']}"
        print(f"  {item['severity']:<5} {item['code']} {location} — {item['message']}")


def inspect_data(runs_paths, min_seeds):
    records, issues = load_runs(runs_paths)
    valid = validate_records(records, issues, min_seeds)
    groups, _ = build_groups(valid, issues, min_seeds)
    methods = sorted({g["method"] for g in groups})
    metrics = sorted({g["metric"] for g in groups})
    datasets = sorted({g["dataset"] for g in groups if g["dataset"]})
    print(f"Rows: {len(records)}  Valid rows: {len(valid)}")
    print("Methods: " + (", ".join(methods) or "none"))
    print("Metrics: " + (", ".join(metrics) or "none"))
    print("Datasets: " + (", ".join(datasets) or "(none)"))
    print(f"Groups: {len(groups)}")
    for group in groups:
        mean_sd = fmt(group["mean"])
        if group["sd"] is not None:
            mean_sd += " ± " + fmt(group["sd"])
        print(
            f"  {group['method']} | {group['dataset'] or '(none)'} | {group['metric']} "
            f"| seeds={group['n_seeds']} rows={group['n_rows']} "
            f"episodes/seed={group['episodes_min']}-{group['episodes_max']} "
            f"| mean±sd={mean_sd}"
        )
    counts = {sev: sum(1 for item in issues if item["severity"] == sev) for sev in SEV_ORDER}
    print(f"Issues: ERROR {counts['ERROR']} WARN {counts['WARN']} INFO {counts['INFO']}")
    for item in issues:
        if item["severity"] != "INFO":
            print(f"  {item['severity']:<5} {item['code']} — {item['message']}")
    return 0


def latex_escape(text):
    mapping = {
        "\\": r"\textbackslash{}", "&": r"\&", "%": r"\%", "$": r"\$",
        "#": r"\#", "_": r"\_", "{": r"\{", "}": r"\}",
        "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    }
    return "".join(mapping.get(char, char) for char in str(text))


def markdown_escape(text):
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_table(groups, table_format, digits):
    headers = ["Dataset", "Metric", "Method", "n seeds", "Mean", "SD", "95% CI"]
    rows = []
    for group in groups:
        ci = (
            f"[{fmt_table(group['ci_low'], digits)}, {fmt_table(group['ci_high'], digits)}]"
            if group["ci_low"] is not None else "—"
        )
        rows.append([
            group["dataset"] or "—", group["metric"], group["method"],
            str(group["n_seeds"]), fmt_table(group["mean"], digits),
            fmt_table(group["sd"], digits), ci,
        ])
    if table_format == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(headers)
        writer.writerows(rows)
        return buffer.getvalue().rstrip("\n")
    if table_format == "latex":
        lines = [
            r"\begin{tabular}{lllcccc}", r"\hline",
            r"Dataset & Metric & Method & n & Mean & SD & 95\% CI \\", r"\hline",
        ]
        for row in rows:
            lines.append(" & ".join(latex_escape(cell) for cell in row) + r" \\")
        lines += [r"\hline", r"\end{tabular}"]
        return "\n".join(lines)
    lines = [
        "| " + " | ".join(headers) + " |",
        "|" + "|".join(["---"] * len(headers)) + "|",
    ]
    for row in rows:
        lines.append("| " + " | ".join(markdown_escape(cell) for cell in row) + " |")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inspect_p = sub.add_parser("inspect", help="profile run files without writing a report")
    inspect_p.add_argument("runs", nargs="+", type=Path)
    inspect_p.add_argument("--min-seeds", type=int, default=3)
    audit_p = sub.add_parser("audit", help="audit runs and optional claimed gains")
    audit_p.add_argument("runs", nargs="+", type=Path)
    audit_p.add_argument("--out", type=Path, default=Path("out"))
    audit_p.add_argument("--claims", type=Path)
    audit_p.add_argument("--min-seeds", type=int, default=3)
    table_p = sub.add_parser("table", help="print a publication-ready table")
    table_p.add_argument("runs", nargs="+", type=Path)
    table_p.add_argument("--format", choices=["markdown", "latex", "csv"], default="markdown")
    table_p.add_argument("--dataset")
    table_p.add_argument("--metric")
    table_p.add_argument("--digits", type=int, default=3)
    table_p.add_argument("--min-seeds", type=int, default=3)
    args = parser.parse_args(argv)

    try:
        if getattr(args, "min_seeds", 3) < 1:
            raise ValueError("--min-seeds must be at least 1")
        if args.command == "inspect":
            return inspect_data(args.runs, args.min_seeds)
        if args.command == "table":
            if args.digits < 0:
                raise ValueError("--digits must be non-negative")
            records, issues = load_runs(args.runs)
            valid = validate_records(records, issues, args.min_seeds)
            groups, _ = build_groups(valid, issues, args.min_seeds)
            errors = [item for item in issues if item["severity"] == "ERROR"]
            if errors:
                for item in errors:
                    print(f"ERROR {item['code']} — {item['message']}", file=sys.stderr)
                return 2
            if args.dataset is not None:
                groups = [g for g in groups if g["dataset"] == args.dataset]
            if args.metric is not None:
                groups = [g for g in groups if g["metric"] == args.metric]
            if not groups:
                print("No groups matched the filters.", file=sys.stderr)
                return 2
            print(render_table(groups, args.format, args.digits))
            return 0
        if args.command == "audit":
            args.out.mkdir(parents=True, exist_ok=True)
            report = audit_repo(args.runs, args.claims, args.min_seeds)
            (args.out / "report.json").write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            (args.out / "report.html").write_text(render_html(report), encoding="utf-8")
            print_summary(report)
            if report["summary"]["errors"]:
                return 2
            if report["summary"]["warnings"]:
                return 1
            return 0
    except (OSError, ValueError, csv.Error) as error:
        print(f"Input error: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main())
