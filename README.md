# RunLens

**Your paper says the method improves by 5 points. Do the seeds actually support that?**

RunLens is an agent skill and offline Python checker for multi-seed ML/RL experiments. It averages episodes within each seed first, computes mean, sample SD and 95% confidence intervals across seeds, checks whether claimed gains lie inside the interval, flags failed/duplicate/outlier seeds, and exports publication-ready tables.

## Try it locally

Run from the repository root with Python 3.9+. Only the standard library is required.

```sh
python skills/run-lens/scripts/run_lens.py inspect demo/runs.csv
python skills/run-lens/scripts/run_lens.py audit demo/runs.csv --claims demo/claims.json --out demo/preview
python skills/run-lens/scripts/run_lens.py table demo/runs.csv --format markdown
```

Open `demo/preview/report.html`. The synthetic demo deliberately contains one failed run, one conflicting duplicate, a zero-variance group, a group with only two seeds, an unpaired claim, and a claimed gain outside its 95% CI. The audit reports **2 ERROR, 5 WARN, 0 INFO** and exits with code 2.

## What it checks

| Area | Examples |
|---|---|
| Seed-level aggregation | episodes averaged within each seed first; unequal episodes flagged |
| Statistics | mean, sample SD, SE, 95% CI using a conservative t critical table |
| Claimed gains | paired by seed or unpaired Welch analysis; `PASS`, `WEAK`, `CONFLICT`, `INSUFFICIENT` |
| Data quality | failed runs, invalid values, missing fields, conflicting/identical duplicates |
| Anomalies | too few seeds, zero variance across seeds, outlier seeds (flagged, not dropped) |
| Tables | Markdown, LaTeX, CSV with configurable decimals |

See [the statistics guide](skills/run-lens/references/statistics.md) for every code, the claims schema, and limitations.

## Claims file

```json
{
  "metrics": {
    "success_rate": {"higher_is_better": true},
    "collision_rate": {"higher_is_better": false}
  },
  "comparisons": [
    {
      "dataset": "hard",
      "metric": "success_rate",
      "baseline": "baseline",
      "candidate": "method_b",
      "claimed_gain": 0.05
    }
  ]
}
```

`claimed_gain` is the raw difference `candidate - baseline` in metric units.

## Use with an agent

Copy the whole `skills/run-lens` directory into the agent's skill directory, such as `$CODEX_HOME/skills` or `~/.codex/skills` for Codex. For a Claude Code project use `.claude/skills`. Start a new session and try:

> Use $run-lens to audit my multi-seed experiment logs, check whether the claimed gains in my draft are supported by 95% confidence intervals, and produce a Markdown table. Do not add missing seeds or drop outliers.

## Commands and exit codes

```sh
python skills/run-lens/scripts/run_lens.py inspect <runs>
python skills/run-lens/scripts/run_lens.py audit <runs> [--claims claims.json] --out <report-dir>
python skills/run-lens/scripts/run_lens.py table <runs> [--format markdown|latex|csv] [--digits 3]
```

| Exit code | Meaning |
|---:|---|
| 0 | No ERROR and no WARN (INFO allowed) |
| 1 | At least one WARN and no ERROR |
| 2 | At least one ERROR, or invalid input/usage |

## Scope and limitations

- Offline, Python standard library only, no network, no code execution.
- No p-values, no multiple-comparison correction, no equivalence testing.
- A CI excluding 0 is not proof of practical significance or a sound experimental design.
- Flagged outliers are never silently dropped; missing values are never imputed.
- Reports contain run paths and values; keep private reports local.

## License

MIT. The demo is synthetic and contains no private data.
