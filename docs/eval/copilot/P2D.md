# Copilot benchmarks `p2d_v1` and `p2d_v2` (Phase 2 final approval, 22 Dec 2026)

They measure one defect: a question about one evaluated model (experimental, active or baseline; a phase, a version, a dataset) was answered from a report about another model. Every run is **without a language model**; the language-model path is NOT VERIFIED. The earlier sets (`gold_dev`, `gold_heldout`, `p2c_v1`) are unchanged, and their held-out parts were not run again.

| Set | Frozen | Before | After |
|---|---|---|---|
| `p2d_v1` dev, 13 items (used while fixing) | before any change | 2/13 | 13/13 |
| `p2d_v1` held-out, 18 items | before any change | 9/18 | 12/18 on its only independent run |
| `p2d_v2`, 16 items, scored once per code version | before the second correction | 5/16 | **14/16**, 3 of 3 out-of-scope declined |

**How to read it.**
- The independent result is `p2d_v2`. `p2d_v1` held-out showed that the first correction still credited other studies' "selected" methods to the experimental candidate. It was then used to fix that, so its later 16/18 is a regression check, not evidence.
- In `p2d_v2`, one answer names the right model but gives a range where the item expects one value, and one question is declined. No answer came from the wrong model.
- The same author wrote the questions and the correction, and the sets are small. Treat the figures as a check of this defect, not as general Copilot accuracy.
- Regression sets after the change: `p2c_v1` dev 16/20 (15/20 before), `gold_dev` 69/78 (69/78 before). General document questions remain weak.

Results are in `results/p2d_*`. Run: `python scripts/development/copilot_eval.py --set p2d_v2 --out <file>`. A new claim needs a new frozen set.
