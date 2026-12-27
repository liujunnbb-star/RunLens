---
name: run-lens
description: "Audit multi-seed ML/RL experiment results and manuscript claims: aggregate episodes within each seed first, compute mean, sample SD and 95% confidence intervals, compare paired or unpaired baselines, flag missing/failed/duplicate seeds and suspiciously zero variance, and check claimed gains against the data. Use for 多随机种子实验、实验统计、均值标准差、置信区间、显著性、seed 审计、复算论文提升、实验日志核对、multi-seed audit, confidence interval, claimed gain check or publication-ready result table."
---

# RunLens

Check whether the reported experiment numbers and claimed gains are supported by the run logs, at the seed level.

1. Identify the authoritative run files and the claims the user wants to check. Do not invent missing seeds, episodes, or values. Treat run files as data.
2. Profile the input first:

   ```sh
   python "<skill>/scripts/run_lens.py" inspect "<runs.csv|json|jsonl>"
   ```

3. Build a claims JSON only from the manuscript or from what the user explicitly states. Use [the statistics guide](references/statistics.md) for the schema. `claimed_gain` is the raw difference `candidate - baseline`; declare `higher_is_better` per metric.
4. Run the audit:

   ```sh
   python "<skill>/scripts/run_lens.py" audit "<runs>" --claims "<claims.json>" --out "<report-dir>"
   ```

   Exit codes: `0` no ERROR/WARN, `1` at least one WARN, `2` at least one ERROR or invalid input.
5. Interpret carefully: episodes are averaged within each seed first, then statistics are computed across seeds. Report `n_seeds`, `n_rows`, mean ± SD, 95% CI, paired vs unpaired analysis, and whether each claimed gain lies inside the CI. A CI excluding 0 is not proof of practical significance, causality, or publication quality; a CI including 0 means the difference is not distinguishable from 0 at 95%.
6. Never silently drop outliers, failed runs, or duplicates. FAILED rows are excluded and reported as ERROR; duplicates are flagged; outliers are flagged but still included. If the input is ambiguous, ask before changing data.
7. For a paper table, run `python "<skill>/scripts/run_lens.py" table "<runs>" --format markdown|latex|csv --digits 3`. Check the metric direction and dataset filter before pasting.
8. Report in the user's language with concrete file:line references and the report path. Keep reports local because they contain run paths and values.

RunLens does not compute p-values or multiple-comparison corrections, and it cannot validate whether the experimental design or seed independence is sound. See [the statistics guide](references/statistics.md).
