# RunLens statistics and claims guide

## Input schema

Runs are long-format rows from CSV, JSON (a list of objects or `{"runs": [...]}`),
or JSONL. Required fields: `method`, `seed`, `metric`, `value`. Optional fields:
`dataset` (default `""`), `status` (default `"ok"`), `episode` or `run_id`, `notes`.

- `value` must be a finite number; empty/NaN/non-numeric values are ERROR.
- Rows with `status` in `failed`, `timeout`, `error`, `crash`, `crashed`, or `aborted`
  are incomplete: reported as ERROR `FAILED_RUN` and excluded from statistics.
- If a seed has multiple episodes, provide `episode` or `run_id`. Without an episode ID,
  multiple rows for the same seed are checked as duplicates (conflicting values are ERROR).
- CSV headers and JSON keys are matched case-insensitively after trimming.

## Seed-level aggregation

Episodes are averaged **within each seed first**, then mean, sample SD, standard error
and 95% CI are computed **across seeds**. This avoids letting a seed with more episodes
dominate the result. Unequal episode counts per seed are flagged with `UNEQUAL_EPISODES`
(WARN), but the seed-level mean is still used.

For seed means `x_1 ... x_n`:

- mean = sum(x_i) / n
- sample SD = sqrt(sum((x_i - mean)^2) / (n - 1))
- SE = SD / sqrt(n)
- 95% CI = mean ± t(0.975, n-1) × SE

The t critical values are stored for df 1–30, 40, 60, 120, and infinity. For a df
between table points (including Welch–Satterthwaite fractional df), the largest table df
not greater than the actual df is used, which widens the CI conservatively. For df > 120,
1.960 is used. With n = 1, SD and CI are undefined and the group receives `FEW_SEEDS`
(unless min_seeds is lower).

## Claims file

```json
{
  "metrics": {
    "success_rate": {"higher_is_better": true, "unit": "%"},
    "collision_rate": {"higher_is_better": false}
  },
  "comparisons": [
    {
      "dataset": "hard",
      "metric": "success_rate",
      "baseline": "baseline",
      "candidate": "method_b",
      "claimed_gain": 0.05,
      "min_seeds": 3
    }
  ]
}
```

- `claimed_gain` is the **raw difference** `candidate - baseline` in the metric's units,
  not a percentage unless the metric itself is a percentage. It is optional.
- `min_seeds` overrides the CLI `--min-seeds` (default 3) for that comparison.
- `higher_is_better` defaults to `true`; if a metric is not listed under `metrics`,
  the tool emits INFO `DIRECTION_DEFAULT`. For lower-is-better metrics such as collision
  rate, a negative raw difference is an improvement.

## Paired vs unpaired

- **Paired**: baseline and candidate have the same seed set. Differences are computed
  per seed (`candidate - baseline`), then mean diff, SD of differences and 95% CI are
  computed. `win_rate` is the fraction of seeds with positive raw difference.
- **Unpaired**: seed sets differ. Welch analysis is used: diff = mean_c - mean_b,
  SE = sqrt(SD_b²/n_b + SD_c²/n_c), Welch–Satterthwaite df, conservative t critical.
  Emits WARN `SEED_SET_MISMATCH`. Prefer common seeds when possible.

## Comparison status

| Status | Meaning |
|---|---|
| `PASS` | n >= min_seeds, 95% CI available, and (if claimed_gain given) claimed_gain is inside the CI; CI excludes 0 |
| `WEAK` | CI includes 0, so the difference is not distinguishable from 0 at 95% |
| `CONFLICT` | claimed_gain lies outside the 95% CI |
| `INSUFFICIENT` | missing group, n below min_seeds, or CI could not be computed |

`PASS` only means the arithmetic is consistent with the supplied logs and CI. It is not
a significance test, not a multiple-comparison correction, and not evidence of a sound
experimental design.

## Other checks and codes

| Code | Severity | Meaning |
|---|---|---|
| `DUPLICATE_CONFLICT` | ERROR | same episode/seed key with different values |
| `DUPLICATE_ROW` | WARN | identical duplicate rows |
| `FAILED_RUN` | ERROR | status indicates an incomplete/failed run; excluded |
| `INVALID_VALUE` | ERROR | empty, non-numeric, NaN or infinite value |
| `MISSING_FIELD` | ERROR | missing method, seed, or metric |
| `FEW_SEEDS` | WARN | group has fewer than min_seeds |
| `UNEQUAL_EPISODES` | WARN | episodes per seed differ within a group |
| `ZERO_VARIANCE` | WARN | SD is effectively zero across seeds |
| `OUTLIER_SEED` | WARN | n >= 5 and |z| > 2.5 (sample SD); never dropped |
| `NEAR_DUPLICATE_METHOD` | WARN | method names differ only by case/whitespace |
| `SEED_SET_MISMATCH` | WARN | compared groups use different seed sets |
| `COMPARISON_MISSING` | WARN | baseline or candidate group missing |
| `CLAIM_INSUFFICIENT` | WARN | comparison has too few seeds or no CI |
| `CLAIM_CONFLICT` | WARN | claimed gain outside 95% CI |
| `CLAIM_WEAK` | INFO | CI includes 0 |
| `DIRECTION_DEFAULT` | INFO | metric not declared under `metrics`; assumed higher-is-better |

## Limitations

- No p-values, no multiple-comparison correction, no equivalence testing.
- Outlier and zero-variance checks are heuristics; inspect the runs before acting.
- Seed independence and leakage cannot be verified from logs alone.
- Missing seeds/values are never imputed.
- Reports contain run paths and values; keep private reports local.
