# RunLens · 多随机种子实验审计

论文写“提升了 5 个点”，多随机种子的实验日志真的支持这个说法吗？

RunLens 是一个智能体 Skill 加离线 Python 检查器，用于审计多随机种子的 ML/RL 实验。它先按 seed 求 episode 均值，再跨 seed 计算均值、样本标准差和 95% 置信区间；检查论文中的提升声明是否落在区间内；标记失败/重复/异常种子；还能导出论文表格。

## 一分钟体验

在项目根目录用 Python 3.9 或更高版本执行，无需第三方依赖。

```sh
python skills/run-lens/scripts/run_lens.py inspect demo/runs.csv
python skills/run-lens/scripts/run_lens.py audit demo/runs.csv --claims demo/claims.json --out demo/preview
python skills/run-lens/scripts/run_lens.py table demo/runs.csv --format markdown
```

打开 `demo/preview/report.html`。合成示例故意包含：一次失败运行、一条冲突重复行、一组零方差、一组只有两个种子、一个未配对比较，以及一个落在 95% 置信区间之外的提升声明。检查结果为 **2 个 ERROR、5 个 WARN、0 个 INFO**，退出码为 2。

## 检查内容

| 方面 | 示例 |
|---|---|
| 按 seed 聚合 | 先对每个 seed 内的 episode 求均值；episode 数不一致会提示 |
| 统计量 | 均值、样本标准差、标准误、基于保守 t 临界值表的 95% 置信区间 |
| 提升声明 | 按 seed 配对或 Welch 非配对分析；状态为 PASS / WEAK / CONFLICT / INSUFFICIENT |
| 数据质量 | 失败运行、非法值、缺失字段、冲突重复/完全重复行 |
| 异常检查 | 种子太少、跨 seed 零方差、异常种子（只标记不删除） |
| 表格导出 | Markdown、LaTeX、CSV，可调小数位 |

完整规则代码、claims 文件格式和限制见 [统计说明](skills/run-lens/references/statistics.md)。

## claims 文件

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

`claimed_gain` 表示原始差值 `candidate - baseline`，单位与指标一致。

## 让智能体使用

把整个 `skills/run-lens` 文件夹复制到智能体的 skill 目录，例如 Codex 的 `$CODEX_HOME/skills` 或 `~/.codex/skills`，也可以放到 Claude Code 项目的 `.claude/skills` 下。新开会话后试试：

> 用 $run-lens 审计我的多随机种子实验日志，检查论文里的提升声明是否有 95% 置信区间支持，并生成 Markdown 表格。不要补造缺失的种子，也不要删除异常值。

## 命令与退出码

```sh
python skills/run-lens/scripts/run_lens.py inspect <运行日志>
python skills/run-lens/scripts/run_lens.py audit <运行日志> [--claims claims.json] --out <报告目录>
python skills/run-lens/scripts/run_lens.py table <运行日志> [--format markdown|latex|csv] [--digits 3]
```

| 退出码 | 含义 |
|---:|---|
| 0 | 没有 ERROR 和 WARN（允许 INFO） |
| 1 | 至少一个 WARN，没有 ERROR |
| 2 | 至少一个 ERROR，或输入/参数无效 |

## 范围与限制

- 离线、只用 Python 标准库、不联网、不执行代码。
- 不计算 p 值，不做多重比较校正，不做等效性检验。
- 置信区间不包含 0 不代表实际显著，也不代表实验设计合理。
- 异常种子只标记不删除；缺失值不会补造。
- 报告包含运行文件路径和数值，私有实验请把报告留在本地。

## 许可证

MIT。示例数据全部为合成数据，不包含任何私有信息。
