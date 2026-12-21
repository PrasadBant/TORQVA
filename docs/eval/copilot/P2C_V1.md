# Copilot benchmark `p2c_v1` (Phase 2 corrections, 21 Dec 2026)

A new, independent set written before the retrieval-scope fix was implemented. It does not replace or rescore `gold_dev.json` or `gold_heldout.json` (frozen; `heldout-v2` is not re-scored as new evidence).

| File | What it is |
|---|---|
| `gold_p2c_v1.json` | 39 items in the schema of `gold_dev.json`, plus a `subset` field (`dev` 20, `heldout` 19). Out-of-scope questions (operating cost, running expense, tariff, return on investment, payback, warranty, staffing, weather, price, budget, a physical-rig claim that does not exist), two cost questions where consumption is documented or measured but no tariff exists (the answer must name the missing information: `must` is graded on abstentions), research questions that should retrieve the Phase 2 reports, and operational questions that should prefer primary engineering documents. |
| `gold_p2c_v1.sha256` | SHA256 of the file, written before the first run, with `items_sha256`. One revision is recorded in it: dev item `p24` had its `truth_re` updated after `REPORT.md` was reworded by a concurrent change. No held-out item changed. |
| `results/p2c_v1_dev_before_fix_nomodel.json` | Dev subset on the code before the fix. |
| `results/p2c_v1_dev_after_fix_nomodel.json` | Dev subset after the fix. The dev subset was looked at and used while fixing. |
| `results/p2c_v1_heldout_after_fix_nomodel.json` | Held-out subset, scored once, after the last change to the Copilot. |

Run: `python scripts/development/copilot_eval.py --set p2c_v1 --subset dev|heldout --out <file>` (no model). The grader now also requires the `must` patterns of an unanswerable item to appear in its abstention (existing unanswerable items have no `must`, so their grading is unchanged).

An item is valid only when `truth_re` matches `truth`; an item whose document is later reworded is reported under `invalid_gold_items` and is not scored.
