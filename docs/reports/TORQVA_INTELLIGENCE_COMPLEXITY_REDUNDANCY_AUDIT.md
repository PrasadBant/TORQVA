# TORQVA — Complete Intelligence Complexity & Redundancy Audit

**Repository:** `C:\Users\vishu\Downloads\Torqva`  
**Phase Type:** Strictly Read-Only Audit & Simplification Blueprint (Zero source, API, backend, firmware, model, or recording modifications performed)  
**Inputs Verified:** Live codebase across all 9 intelligence pages and wrappers, `docs/reports/TORQVA_INTELLIGENCE_UIUX_TRANSFORMATION_REPORT.md`, 6 parallel subagent source audits, and headless Playwright 11-task workflow telemetry (`http://localhost:5173`, `1440×900`, Simulation mode).

---

## 1. Executive Summary

TORQVA's usability problem is **not missing visual polish** — it is **unpruned structural accretion across multiple generations of features**. Successive waves (legacy `C1–C5` simulation views, `attestation`/`evaluation` v1 wrappers, the 8 intelligence modules, `Edge Neural AI` with `EdgeEvidence` panels, and the recent `ConclusionBanner` + `DepthHint` + `WorkspaceSection` + `ChartGuide` + `RelatedPagesBar` layer) were **stacked on top of one another without retiring, deduplicating, or drawing strict ownership boundaries between them**.

### Measured Proof from Live Browser Audit (`1440×900`, Default `Operator` Level)

| Task / Page | Height (px) | Screens (`900px`) | Visible Buttons | Pills/Badges | KPI Tiles | Tabs | Words Visible | First Chart Below Fold? |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| `Overview` (Baseline ref) | 1,413 | 1.6 | 16 | 10 | 4 | 0 | 284 | — |
| **1. Diagnostic Workflow** (`workflow`) | **4,654** | **5.2** | **104** | 14 | 4 | 0 | **1,225** | **YES** (`3,338 px`) |
| **2. Anomaly Detection** (`diagnostics`) | **4,635** | **5.2** | **181** | 13 | 4 | 3 | **1,397** | **YES** (`1,156 px`) |
| **3. Failure Prediction** (`predictions`) | **3,874** | **4.3** | **89** | 11 | 4 | 0 | 966 | **YES** (`1,282 px`) |
| **4. Action Recommendations** (`interventions`) | **5,097** | **5.7** | **102** | **47** | **8** | 4 | **1,275** | **YES** (`3,317 px`) |
| **5. Diagnostic Investigation** (`tests`) | **5,686** | **6.3** | **87** | **27** | 4 | 4 | **1,737** | **YES** (`1,337 px`) |
| **6. Recovery Verification** (`recovery`) | **4,760** | **5.3** | **78** | **37** | 4 | 3 | **1,167** | **YES** (`1,339 px`) |
| **7. Continuous Intelligence** (`learning`) | 2,336–5,155 | 2.6–5.7 | 23–94 | 2–10 | **8** | **7** | 587–1,239 | — |
| **8. Performance Evaluation** (`evaluation`) | 2,286–3,432 | 2.5–3.8 | 21 | 4 | **10** | **12** (9+3) | 698–857 | — |
| **9. Edge Neural AI** (`edgeai`) | 1,279–3,547 | 1.4–3.9 | 16–34 | 2–4 | 0 | **6** | 381–988 | Mostly (`1,461 px` Model/Eval) |

### Six Root Causes Identified

1. **10–11 Layer Chrome Stack:** Shell banners + header bar + `PageHead` + `JourneyBar` + `DepthHint` + `ConclusionBanner` + `AlertPanel`s + 4-tile `StatGrid` + double-header `WorkspaceSection`/`Card` pairs + `ChartGuide` bars + `RelatedPagesBar` push the **first primary chart below the 900px fold on all 6 operational pages (`Pages 1–6`)**.
2. **Literal Self-Duplication Inside Pages:** `ConclusionBanner` repeats `overall.label`, `summary.what`, `summary.why`, and `summary.next`, while existing synthesis cards (`Current situation`, `Why might this be happening?`, `Did the corrective intervention work?`, `What has been learned`) and 4-tile KPI strips display the **exact same strings** right underneath.
3. **Dual-Generation Simulation Stacking ("Page Inside a Page"):**
   - Page 1 embeds `WorkflowPage` (10-step active motor-test app) inside a passive page (`coordinator.jsx:732–745`).
   - Page 2 embeds legacy C1 hypotheses & log-ratio `ScoreChart` (`simulation/diagnose.jsx:107–150`).
   - Page 3 embeds 3 nested disclosures + `PredictionsPage` (`simulation/predict.jsx:136–176`), burying Simulation action A/B/C selection 3,000px down.
   - Page 4 embeds a second disconnected approval/receipts/history system (`simulation/intervene.jsx:156–245`).
   - Pages 5 & 6 embed `SimTestsPage` (`simulation/tests.jsx:242`) and `RecoveryPage` (`simulation/assurance.jsx:209`), each rendering a **second `<PageHead>`** inside the page!
   - Pages 7 & 8 in Simulation mode open by default onto legacy tabs (`Simulation attestation` and `Simulation benchmark`), rendering **double `PageHead`s, 8–10 KPI tiles, and 3 nested sub-tabs (`12` tabs on Page 8!)**.
4. **8× Repetition of `EdgeEvidence` Across Pages 1–8:** `frontend/src/shared/EdgeEvidence.jsx` renders 6 variants (`panel`, `chip`, `trend`, `recovery`, `models`, `evaluation`) with independent 4–5s polling and ~100 words of legalistic boilerplate across Pages 1–8—even where acoustic data has no causal role (Page 3, Page 4) or duplicates Page 9 tabs (`ModelTab`, `EvaluationTab`).
5. **Broken `Beginner | Operator | Engineer` Toggle Theater:** Adds 9 separate `localStorage` keys, 9 `useState` hooks, `DepthHint` chrome, and 100+ lines of copy-pasted JSX ternary branches (e.g., `RecoveryVerificationPage.jsx:584–652, 719–824`) while mostly hiding/showing 1–3 pills or wrapping 1 table—and even auto-opens the dense 9-step `Explain for judges` technical essay in `Beginner` mode (`ScenariosTab.jsx:104`).
6. **Three Disconnected Shared State Stores + Sidebar Sequence Bug:** `AnalysisContext`, `wb` workbench state (`TorqvaApp.jsx:280`), and `JourneyBar` (`journey.jsx:14–42`) never synchronize (`resetAnalysisContext` is never called on simulation restart; Pages 5–8 are write-only). Meanwhile, `NAV_GROUPS` inceptions invert `Action Recommendations` (`interventions`) and `Diagnostic Investigation` (`tests`) relative to `JourneyBar`, and exile `Recovery Verification` to `Intelligence`.

---

## 2. Recommended Page Ownership & Navigation Consolidation

### 2.1 Strict Page Ownership Contract (Pages 1–9)

| Page (Recommended Group) | Exclusive Primary Responsibility | Explicit Exclusions (Must Move / Remove) |
|---|---|---|
| **1. Diagnostic Workflow** (`Diagnose & Recover`) | Passive incident triage hub: active condition & findings, actionable next steps, active incident CRUD workspace & chronological incident log. | Remove embedded 10-step motor runner (`ActiveTests`), `EdgeEvidence`, duplicate `Situation` prose, `IntelligenceSummary`, and duplicate `Historical diagnosis` (unify historical replay on Page 2 or Lab). |
| **2. Anomaly Detection** (`Diagnose & Recover`) | 4-layer live & recorded anomaly monitoring: multivariate/z-score trajectories, deviation heatmap, signal contributions, anomaly acknowledgement, reference vs observed table. | Remove `EdgeEvidence` `panel` (link cleanly or keep 1 compact chip), demote 12×12 correlation matrix & recurrence to `Advanced details`, remove Simulation `simExtra` (`Hypotheses` / `C1ScoreCard` belong on Page 5). |
| **3. Diagnostic Investigation** (`Diagnose & Recover`) | Root-cause synthesis: competing hypotheses ranked list, Hypothesis × Evidence Channel Matrix, observation logging, next discriminating checks, and simulation diagnostic tests. | Demote 5-col SVG `FaultKnowledgeGraph` to `Advanced details`, remove duplicate `"Why might this be happening?"` card and broken `DiagnosticTimeline` step chart, hide disabled physical Experiments tab, strip nested `<PageHead>` in `SimTestsPage`. |
| **4. Failure Prediction** (`Diagnose & Recover`) | Multi-horizon forecast trajectories + conformal intervals, threshold-crossing warnings, consolidated Scenario Explorer (What-If + Candidate Comparison), and rolling backtest. | Remove unrelated `EdgeEvidence` (`trend` sparkline), retire legacy `c2-pipeline` (`PredictionsPage`), flatten `c2-pipeline-disclosure` into top-level Scenario Explorer, move Verification tables into one disclosure. |
| **5. Action Recommendations** (`Diagnose & Recover`) | Single authoritative corrective decision workspace: ranked options + safety gating, Accept/Defer/Reject decision receipts, intervention logging & handover, and (in Sim) Approval Queue. | Remove duplicate Page 3 What-If input form (`rc4-wf-*`), misleading `evidence_heatmap` (mixed units), unsigned `rc4-tradeoff-viz` bars, `DiagnosticTimeline`, and `EdgeEvidence` (`chip`); merge `Simulation executor` tabs into the primary Decision/History tabs. |
| **6. Recovery Verification** (`Diagnose & Recover`) | Pre/post/healthy-reference 3-way trace, before/after table, fault-specific criteria, immediate/sustained/long-term horizon gates, and recovery history/exports. | Remove `"Did the corrective intervention work?"` card, normalized `Recovery evidence matrix` Heatmap, and raw JSON `<pre>` tab; demote Rolling Stability chart, `n_eff` table, custom window bar, and Page 7 contract to `Advanced details`; strip nested `<PageHead>` in legacy `RecoveryPage`. |
| **7. Continuous Intelligence** (`Models & Benchmarks`) | Learning dataset qualification, training jobs, champion-challenger reference governance, PSI drift status, and reference attestation / warm-up capture. | Fix hardcoded `"6 stationary"` text; remove `EdgeEvidence` (`models`), `Recording classes` chart, binary `viridis` `Task eligibility` heatmap, `Forecast calibration` stub, RAG knowledge admin tab, and duplicate inner `PageHead` + 4 `StatTile`s in `Attestation` / `PhysicalReferencesHonest`. |
| **8. Performance Evaluation** (`Models & Benchmarks`) | Reproducible diagnostic engine benchmarks (Accuracy/Recall/FPR vs fixed thresholds, Forecast skill, Acoustic comparison, Failure cases) & run exports. | Fix hardcoded `"6 stationary"`, wire broken `picked` run loader (`api.evaluationRunGet`), fix `ConfusionMatrix` diagonal colors; remove `EdgeEvidence` (`evaluation`), `Motor & link` & duplicate `Measured statistics`, developer `System & Copilot` soak/LLM telemetry (move to Dev/System Diagnostics), and nested legacy sub-tabs. |
| **9. Edge Neural AI** (`Models & Benchmarks` or `Acoustic Monitor`) | Sole owner of `ea-0.1.0` / `ea-sim-0.1.0`: clear ESP32-S3 vs Laptop trust banner, live normalized score + trend, Sim 14-band breakdown, hardware deployment gap, and offline replay. | Collapse 6 tabs → 2 (`Live Monitor & Trend`, `Model, Hardware & Replay`); remove `JUDGE_STEPS`, static `Training curve`, 23-row normalizer table, `ROC/PR` paper charts, `frozen_spec_sha256`, Phys `Energy by band` (lives on Live Monitor), separate RPM/timeline charts, and double `edgeModel` fetch; consider wiring `/capture/*` in Physical calibration readiness. |

### 2.2 Proposed Sidebar Taxonomy (`NAV_GROUPS` in `TorqvaApp.jsx:39–75`)

Replace the current mismatch between Sidebar (`workflow -> diagnostics -> predictions -> interventions -> tests | recovery -> learning -> evaluation -> edgeai`) and `JourneyBar` (`live -> diagnostics -> tests -> predictions -> interventions -> recovery`):

1. **Monitor:** `Overview` · `Live Monitor` · `Digital Twin`
2. **Diagnose & Recover** *(exact causal sequence matching `JourneyBar`)*:
   - `Diagnostic Workflow` (Triage Hub & Incidents)
   - `Anomaly Detection`
   - `Diagnostic Investigation` (moved above Prediction to match causal order)
   - `Failure Prediction`
   - `Action Recommendations`
   - `Recovery Verification` (moved out of Intelligence into the operational loop)
3. **Models & Benchmarks:**
   - `Continuous Intelligence` (Learning Data & Active Reference)
   - `Performance Evaluation` (Diagnostic Benchmarks)
   - `Edge Neural AI` (Acoustic Neural Monitor & Model Status)
4. **Engineering / Hardware:** `Scenario Studio` (Sim-only badge/visibility) · `Lab` · `Hardware Manager` · `Firmware Manager`

---

## 3. Cross-Page Complexity & Architecture Findings

### 3.1 Evaluation of `Beginner | Operator | Engineer` vs. Single Default Workspace + `Advanced Details`
- **Current cost:** 9 independent `useState` hooks + 9 `localStorage` keys (`torqva.dg.level` … `torqva.edgeai.level`), 8 CSS segmented-control classes, a persistent `DepthHint` banner on all 9 pages, and **hundreds of lines of copy-pasted JSX ternary branches** (`RecoveryVerificationPage.jsx:584–652, 719–824`; `DiagnosticInvestigationPage.jsx:1003–1030`).
- **Actual behavioral impact:** On Pages 1–8, switching levels toggles only **1–4 minor elements** (e.g., hiding 3 metadata `<Pill>`s, truncation of `limitations` from 4 to 1 bullet, or wrapping 1–2 secondary cards in `<Disclosure>`). On Page 6, `DepthHint`'s `Level 1 / Level 2 / Level 3` directly collides with `Verification horizon stages`'s `Level 1 · Immediate / Level 2 · Sustained / Level 3 · Long-term` (`RecoveryVerificationPage.jsx:830–832`). On Page 9, `Beginner` auto-opens the 9-step technical `JUDGE_STEPS` essay (`ScenariosTab.jsx:104`).
- **Strong Recommendation:** **Remove the 3-way `Beginner | Operator | Engineer` selector and `DepthHint` across all 9 pages.** Ship **one crisp Operator-grade default Engineering Workspace** keeping `?` `TermHelp` tooltips on genuinely technical terms and grouping specialist internals (correlation matrices, policy weights, split manifests, artifact SHA digests, `n_eff` stability tables, 5-column SVG graph) inside standard collapsed `<Disclosure summary="Advanced technical details">` blocks.

### 3.2 `EdgeEvidence` Polling & Repetition (`frontend/src/shared/EdgeEvidence.jsx`)
Embedded across **8 pages** in 6 variants, polling `/edge_ai/evidence` every 5s and repeating `"supporting context only; never commands motor"`:
- Pages 1, 3, 4: Zero direct analytical role (`EdgeEvidence` itself states *"adds no recommendation and triggers no action"* / *"not used in the forecast"*) → **Remove** (Pages 1/2 link cleanly to `edgeai` when needed).
- Pages 7 & 8 (`models` & `evaluation`): Directly duplicate `EdgeAiPage` tabs → **Remove** from Pages 7–8; let Page 9 own its neural model/evaluation cleanly.
- Page 2, 5, 6: Keep **only** as a compact 1-line advisory pill/row linking to `Edge Neural AI`, eliminating repeated multi-column boxes and incident sub-lists.

### 3.3 Repeated Banners, KPIs & Navigation Chrome
- **Duplicate `ConditionBadge` + `ProvBadge` + Mode Banner:** `SimulationBanner`/`PhysicalBanner` + top bar `top-mode`/`top-device` + `PageHead` `ConditionBadge` + `PageHead` `ProvBadge` + `ConclusionBanner` + in-page `AlertPanel` (`layer-C1/2/4/5`) say the same 2 facts (`SIMULATION` or `PHYSICAL DISCONNECTED` + `Investigation Required`) up to **5 times per screen**.
- **`ConclusionBanner` + Situation Card Overlap:** Pages 1, 2, 3, 4, 5, 6, 7 render `summary.what`, `summary.why`, and `summary.next` inside `ConclusionBanner` AND again 150px below inside `Current situation` / `Why might this be happening?` / `Did the corrective intervention work?` / `What has been learned`.
- **ChartGuides:** 20+ `ChartGuide` toggle bars sit beneath charts/heatmaps (`FailurePredictionPage` ×3, `ActionRecommendationsPage` ×3, `AnomalyDetectionPage` ×3, `EdgeAiPage` ×6, `RecoveryVerificationPage` ×3, `Investigation` ×2, `Learning`/`Evaluation` ×4+). Keeping chart reading help inside a single compact `?` popover in the chart card header removes visual bloat without losing guidance.
- **Navigation Explosion:** Pages expose up to **5 competing link systems simultaneously**: Sidebar, `JourneyBar`, `ConclusionBanner` CTA, 3–4 inline sibling buttons inside cards, and footer `RelatedPagesBar`. Consolidate to Sidebar + `JourneyBar` (or `Lifecycle`) + **at most 1 context-aware next-step CTA** per page.

### 3.4 Shared-State & Code-Level Defects Uncovered
1. **Disconnected Stores:** `AnalysisContext` is never cleared on simulation restart or mode switch (`TorqvaApp.jsx:281, 371`), Pages 5–8 write to it without reading it, and Simulation wrappers use `wb.selection` (`predict.jsx:121`, `intervene.jsx:113`) while `ActionRecommendationsPage` uses `ctx.recommendationId`.
2. **Double `<PageHead>` Bug (Confirmed):** `PhysicalEvaluationHonest` (`physical/honest.jsx:102`) and `PhysicalReferencesHonest` (`physical/honest.jsx:183`), plus Simulation `LearningPage` (`assurance.jsx:265`), `RecoveryPage` (`assurance.jsx:212`), and `SimTestsPage` (`tests.jsx:242`), render nested `<PageHead>` components inside parent pages.
3. **Broken Historical Run Selection on Page 8 (`PerformanceEvaluationPage.jsx:85, 108, 523`):** Clicking older runs in `Benchmark history` sets `picked`, but `run` always falls back to `state.latest` (`api.evaluationRunGet` is defined in `api.js:325` and never called).
4. **Horizon Switch Race Condition on Page 3 (`FailurePredictionPage.jsx:126–142`):** Changing horizon wipes `setState(null)` and races `load()` (`predState`) against `generateNow()` (`predGenerate`).
5. **Hardcoded Stale Calibration String (`ContinuousIntelligencePage.jsx:119–120`, `PerformanceEvaluationPage.jsx:157`):** Hardcodes `"6 stationary physical recordings"` in UI copy rather than deriving from backend counts.
6. **Edge AI Bugs:** `OverviewTab.jsx:61` hardcodes `'on the ESP32-S3'` on `edge_max_total_ms`; `EdgeAiPage.jsx:42` does not reset `version` when toggling `PHYSICAL` ↔ `SIMULATION`; `EvaluationTab.jsx:18, 66` double-fetches `edgeModel`.

---

## 4. Nine-Page Mandatory Audit (All 16 Sections per Page)

### 4.1 Page 1 — Diagnostic Workflow (`coordinator.jsx`, embeds `workflow.jsx`)

1. **Current page purpose:** Passive coordination hub summarizing overall condition, findings, active incidents, next steps, historical session checks, and embedded active tests (`coordinator.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + `LEVELS` (`L181–191`), `DepthHint` (`L193`), `ConclusionBanner` (`L196–206`), `Overview` 4-tile KPI strip (`L272–302`), `AssessmentResult` (`L304–317`), `Situation` card + telemetry disclosure (`L320–377`), `Lifecycle` 8-stage bar (`L380–406`), `IntelligenceSummary` (`L409–447`), `Findings` (`L451–476`), `NextSteps` (`L479–498`), `IncidentWorkspace` (`L501–588`), `Timeline` + `DiagnosticTimeline` (`L591–637`), `HistorySection` + `Historical diagnosis` (`L640–729`), `ActiveTests` embedding `WorkflowPage` (`L732–745`, `workflow.jsx:151–711`), `EdgeEvidence` (`L226/246`), `RelatedPagesBar` (`L254–264`).
3. **Identified usability problems:** `4,654 px` tall (`5.2` screens), `104` visible buttons, `1,225` words, `ActiveTests` violates passive boundary and opens a 10-step mini-app inside Page 1, `Situation` verbatim-repeats `ConclusionBanner`, `IncidentWorkspace` and `HistorySection` show two incident tables, `EdgeEvidence` adds a second incident list (`EdgeEvidence.jsx:100–108`).
4. **Unnecessary complexity:** `WorkflowPage` embedded (`560` LOC with 4 `TrendLines`, predictions, auth, recovery, and markdown file path `docs/reports/MOTOR_SAFETY_OPEN_ITEMS.md` shown to operators at `L739`); `DiagnosticTimeline` plotting events on fake `i % 3` y-axis (`L605`); `IntelligenceSummary` repeating Pages 7 & 8; `RelatedPagesBar` + `Lifecycle` + `Findings` + `NextSteps` + `IncidentWorkspace` footers creating 25+ exit links.
5. **Duplicate information:** `ov.condition.label` (3×: `ConditionBadge`, `ConclusionBanner`, KPI #1); `s.what/why/next` (2×: `ConclusionBanner` + `Situation`); readiness fraction (3×: KPI #3, `ready-bar`, `Lifecycle`, `ConclusionBanner`); incident lists (2×); historical session runner (duplicates Page 2 `an2-hist`).
6. **KEEP:** `Analyze now`, `ConclusionBanner`, `Findings` (5 concise items), `NextSteps` (actionable triggers), `IncidentWorkspace` (list + detail + evidence + notes + close/reopen + export), measurement snapshot table (inside disclosure).
7. **MOVE:** `ActiveTests` (`WorkflowPage`) → retire from Page 1 / keep active simulator testing strictly on `Diagnostic Investigation`; `IntelligenceSummary` → Pages 7 & 8 (`Continuous Intelligence` & `Performance Evaluation`); `Historical diagnosis` → unify with Page 2 historical session analysis.
8. **MERGE:** Merge `ConclusionBanner` + `Situation` into one top summary + collapsible `Live measurements` table; merge `HistorySection` search/state filters directly into `IncidentWorkspace` (Open vs All toggle); fold `Last assessment` timestamp into header beside `Analyze now`.
9. **ADVANCED:** Raw `evidence` JSON `<pre>` (`L554`), measurement freshness/source table (`L363–373`), full 8-stage `Lifecycle` map (`L380`), filtered event log (`Timeline` list).
10. **SIMPLIFY:** Replace `LEVELS` + `DepthHint` with single default view + `Advanced details`; reduce KPI tiles to inline summary pills (`Active incidents`, `Readiness`).
11. **REMOVAL CANDIDATES:** `DepthHint` (`L193`), `ActiveTests` (`L732–745`, after confirming standalone active test path on Page 5), `DiagnosticTimeline` + `ChartGuide` (`L603–615`), `EdgeEvidence` `panel` (`L226/246`), `Lifecycle` engineer text echo (`L399–403`), `RelatedPagesBar` (`L254–264`).
12. **Recommended default structure:** PageHead (`Analyze now`, last timestamp) → `ConclusionBanner` (+ inline incident/readiness pills) → 2-col `Findings` + `NextSteps` → Unified `Incident Workspace` (Open/All filter + Detail + Notes) → collapsed `Advanced Details` (Measurements, Event Log, Lifecycle & ML Summary).
13. **Recommended user workflow:** Land on Page 1 → read `ConclusionBanner` → scan `Findings`/`NextSteps` → click `Open` or `Inspect` incident directly or jump to specialist page in 1 click.
14. **Proposed controls:** Primary: `Analyze now`, Primary Next-Step CTA, Incident selector & Close/Reopen/Note submit. Secondary: Export incident JSON, Open in Anomaly/Investigation, Expand `Advanced Details`.
15. **Expected usability benefits:** Cuts vertical scroll from `5.2` screens to `~1.8` screens, drops visible buttons from `104` to `~25`, eliminates passive-vs-active contradiction.
16. **Risks:** Existing `torqva_workflow.test.jsx` and `torqva_diagnostic_workflow.test.jsx` assert `dg-level-*`, `dg-active-tests`, and embedded `WorkflowPage` behavior—tests must be updated if `ActiveTests` is relocated.

---

### 4.2 Page 2 — Anomaly Detection (`AnomalyDetectionPage.jsx`, `simulation/diagnose.jsx`, `physical/diagnostics.jsx`)

1. **Current page purpose:** Passive 4-layer rule, statistical, multisensor, and drift anomaly monitoring + historical recording anomaly scan (`AnomalyDetectionPage.jsx:1–3`).
2. **Current functionality inventory:** `PageHead` (`L423–444`), `DepthHint` (`L447`), `ConclusionBanner` (`L449–459`), `layer-C1` alert (`L461–471`), `an2-strip` 4 KPI tiles (`L484–526`), `Deviation & signal TimeSeriesChart` + `ChartGuide` (`L536–595`), `Heatmap` deviation z-score + `ChartGuide` (`L598–638`), `Signal deviation contributions` (`L640–675`), `Active anomalies & layered evidence` + Acknowledge (`L680–782`), `Reference vs observed` table (`L790–819`), `Correlation matrix Heatmap` + `ChartGuide` (`L354–389, 821`), `Persistence & recurrence` (`L391–419`), `EdgeEvidence` `panel` (`L843`), `Sensor availability & limitations` (`L845–879`), `Historical session anomaly analysis` (`L883–941`), Simulation `extraSection` (`simExtra` in `diagnose.jsx:107–148`), `RelatedPagesBar` (`L949–959`).
3. **Identified usability problems:** `4,635 px` tall, **`181` visible buttons** (heatmap cells + segmented tabs + chart guides + term buttons), first chart sits at `1,156 px` (below 900px fold in Simulation due to `JourneyBar` + `ConclusionBanner` + `WorkspaceSection` + `StatGrid`), `simExtra` injects competing log-scale `C1ScoreCard` and legacy hypotheses.
4. **Unnecessary complexity:** `WorkspaceSection` headers outside self-titled `Card`s (`L478, 530, 784, 837`); 12×12 Pearson correlation matrix (144 cells) on default screen; 3 verbose `ChartGuide` bars; `JourneyBar` + `EdgeEvidence` `panel` (`843`) + `RelatedPagesBar`.
5. **Duplicate information:** `overall.label` & `ref.state` in `ConclusionBanner`, `AlertPanel`, KPI tiles, and `Sensor availability` card; `simExtra` `C1ScoreCard` (`diagnose.jsx:123`) duplicates Page 2's score `TimeSeriesChart`; `Features furthest from baseline` duplicates `Signal deviation contributions`; `C1TimelineCard` duplicates `Timeline` & `Recurrence`.
6. **KEEP:** `Analyze now`, `ConclusionBanner`, `Multivariate score` & `Active anomalies` KPIs, `Deviation & signal TimeSeriesChart`, `Deviation Heatmap`, `Signal deviation contributions`, `Active anomalies` list/detail/Ack, `Reference vs observed` table, `Historical session anomaly analysis`.
7. **MOVE:** `simExtra` Fault hypotheses + `recommended_test` (`diagnose.jsx:114–120`) → keep exclusively on Page 5 (`Diagnostic Investigation`); full neural evidence panel → Page 9 (`Edge Neural AI`).
8. **MERGE:** Merge offline `layer-C1` CTA into `ConclusionBanner`; consolidate redundant `Detection status` and `Healthy reference` KPI tiles into `ConclusionBanner` header pills + concise 3-tile strip (`Multivariate score`, `Active anomalies`, `Operating regime & grace`).
9. **ADVANCED:** `Sensor correlation matrix` (`Heatmap`, 12×12), `Persistence & recurrence memory` table, `Sensor availability chips` + `detector_meta` pills (`Model`, `Method`, `Healthy gate`), raw `measured`/`reference_val` JSON in anomaly detail.
10. **SIMPLIFY:** Replace `ChartGuide` bars with compact `?` `TermHelp` popovers in card headers; remove `WorkspaceSection` redundant outer titles; downgrade `EdgeEvidence` to 1-line advisory pill (`variant="chip"` -> `Open Edge Neural AI`); remove `LEVELS` toggle + `DepthHint`.
11. **REMOVAL CANDIDATES:** `simExtra` (`simulation/diagnose.jsx:74–150` after verifying Page 5 hypothesis tests cover simulation needs), `JourneyBar` on `diagnostics`, `DepthHint`, `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (`Analyze now`, Export) → Compact `ConclusionBanner` → 3-Stat Bar + Primary `TimeSeriesChart` (**above the fold**) → 2-col `Deviation Heatmap` + `Signal Contributions` → `Active Anomalies` + `Reference vs Observed` → `Historical Recording Scan` (`Disclosure`) → `Advanced Statistical Details` (`Correlation`, `Recurrence`, `Sensor Chips & Metadata`).
13. **Recommended user workflow:** Land on Page 2 → immediately see score trajectory crossing threshold above the fold → inspect top contributing sensors in Heatmap/Bars → click active anomaly → Acknowledge or jump once to `Diagnostic Investigation`.
14. **Proposed controls:** Primary: `Analyze now`, Score/Signal chart tabs, Anomaly select & Acknowledge, Historical session Run. Secondary: Export JSON, `?` Chart/Term help, `Advanced Details` toggle.
15. **Expected usability benefits:** Brings primary `TimeSeriesChart` cleanly above the fold (`< 420 px` from top instead of `1,156 px`), eliminates conflicting `d²` vs log-ratio score charts in Simulation mode.
16. **Risks:** Simulation tests (`torqva.test.jsx`, `torqva_c2c4.test.jsx`) checking legacy `C1ScoreCard` / `next-test` on `diagnose.jsx` will need migration if `simExtra` is removed.

---

### 4.3 Page 3 — Failure Prediction (`FailurePredictionPage.jsx`, `simulation/predict.jsx`, `analysis.jsx`, `counterfactual.jsx`)

1. **Current page purpose:** Adaptive multi-horizon forecasting with uncertainty intervals, threshold warnings, What-If scenario exploration, verification, and rolling-origin backtesting (`FailurePredictionPage.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + `LEVELS` (`L515–536`), `DepthHint` (`L539`), `layer-C2` (`L542–552`), `ConclusionBanner` (`L559–581`), Horizon selector (`10s–15m`, `L584–607`), `pr3-strip` 4 KPI tiles (`L609–643`), `TimeSeriesChart` with signal switcher + `ChartGuide` (`L654–729`), `Predictive warnings` (`L731–782`), `risk_heatmap` + `ChartGuide` (`L787–827`), `What-If Scenario Studio` + `whatIfSeries` + `ChartGuide` (`L339–420, 830–848`), `c2-model-warning` (`predict.jsx:129`), `EdgeEvidence` (`trend`, `L859`), `Calibration readiness` (`L861–893`), `Predicted vs actual verification` + `Forecast reliability` (`L422–511`), `Historical rolling-origin backtest` (`L909–947`), Simulation `c2-pipeline-disclosure` wrapping `c2-candidates-disclosure`, `CounterfactualLab`, legacy `PredictionsPage`, and `TraceLink` (`L949–953`, `predict.jsx:136–174`), `RelatedPagesBar` (`L955–965`).
3. **Identified usability problems:** Trajectory chart starts at `1,282 px` (below fold); in Simulation mode, `c2-pipeline-disclosure` buries Action A/B/C candidate selection at the bottom of a `3,874 px` page behind double-nested `<details>`; `c2-model-warning` sits inside Section E (`L858`) instead of top summary; horizon click clears `state` to `null` causing a flicker race (`L126–142`).
4. **Unnecessary complexity:** Dead code in `predict.jsx:50–126` and unrendered `MiniResponse` signal switcher (`L89`); `ChartGuide` ×3; `EdgeEvidence` `trend` sparkline on a thermal/electrical forecast page; double `WorkspaceSection` + `Card` titles verbatim (`L830–840`, `L903–913`); 3 separate places displaying RUL/uncertainty caveats simultaneously.
5. **Duplicate information:** `overall.label` rendered 3× (`ConclusionBanner` headline, `ConclusionBanner` extra pill `L577`, KPI #1); `"RUL unsupported"` stated 5×; `PredictionsPage` (`analysis.jsx:90–158`) repeats candidate predictions + `ResponseChart` + `PredictionChecks` verification (`verificationGrid`); `What-If Scenario Studio` overlaps `CounterfactualLab` (`counterfactual.jsx`) and Page 4's `rc4-wf`.
6. **KEEP:** Horizon selector (`10s–15m`), `ConclusionBanner` (including honest RUL unsupported note), Primary signal `TimeSeriesChart` (observed + forecast + conformal band + threshold), `Predictive warnings`, `risk_heatmap`, consolidated `What-If / Candidate Explorer`, `Predicted vs actual` & `Reliability` + `Backtest` (under Verification disclosure).
7. **MOVE:** `EdgeEvidence` (`trend`) → Page 9 (`Edge Neural AI`); Simulation `c2-candidates` + `CounterfactualLab` → promote up into Page 3's Scenario Explorer tabs (out of the buried bottom `c2-pipeline-disclosure`).
8. **MERGE:** Merge `ConclusionBanner` + `pr3-strip` into compact summary + inline metrics so `TimeSeriesChart` is above the fold; merge `Predicted vs actual`, `Forecast reliability`, and `Session backtest` into one tabbed/collapsible `Verification & Backtesting` panel.
9. **ADVANCED:** `Verification & Backtesting` (live verification table, signal reliability MAE/RMSE/skill, rolling-origin backtest), `Calibration readiness & model provenance`, `CounterfactualLab` simulator rollouts.
10. **SIMPLIFY:** Fix `horizon` `useEffect` race (`keep previous state while loading`); flatten duplicate `WorkspaceSection`/`Card` headers; remove `LEVELS` + `DepthHint`; replace `ChartGuide` bars with header `?` tooltips.
11. **REMOVAL CANDIDATES:** `EdgeEvidence` `variant="trend"` (`L859`), legacy `PredictionsPage` (`analysis.jsx:90–158`) inside `c2-pipeline`, duplicate `overall.label` pill (`L577`), dead code in `predict.jsx:50–126`, `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (`Generate forecast`, Export) → Compact `ConclusionBanner` (with `c2-model-warning` caveat when Sim + RUL status + Horizon/KPI strip) → **Primary Forecast Chart** + `Predictive warnings` (**above the fold**) → `Risk & Horizon Heatmap` → `Scenario Explorer` (Tabs: `What-If Curves | Action Candidates & Simulator Counterfactuals [Sim]`) → Collapsed `Verification & Backtesting` Disclosure.
13. **Recommended user workflow:** Pick Horizon (`30s`/`60s`/`120s`) & Target signal → immediately see trajectory + crossing warnings above the fold → scan Heatmap for other signals → optionally open Scenario Explorer or open `Action Recommendations`.
14. **Proposed controls:** Primary: Horizon pills, Target signal pills, `Generate forecast`, Scenario Compare. Secondary: Export JSON, Backtest session selector, `Verification & Backtesting` Disclosure.
15. **Expected usability benefits:** Puts primary trajectory chart ~600px higher (above the fold), removes 1+ nested disclosure level in Simulation mode, fixes horizon flicker bug and stuck `MiniResponse` signal.
16. **Risks:** Existing `torqva_workbench.test.jsx` checks `c2-pipeline-disclosure`, `c2-counterfactual`, and `cand-A/B/C`; preserving those testids on the promoted Scenario Explorer tab avoids breaking workbench flow.

---

### 4.4 Page 4 — Action Recommendations (`ActionRecommendationsPage.jsx`, `simulation/intervene.jsx`, `assurance.jsx`)

1. **Current page purpose:** Corrective decision intelligence: rank options, record operator acceptance/rejection/deferral, and log interventions with Recovery handover (`ActionRecommendationsPage.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + `LEVELS` (`L419–470`), `DepthHint` (`L473`), `ConclusionBanner` (`L482–518`), `rc4-overview-grid` 4 KPI tiles (`L521–554`), `rc4-boundary-note` (`L557–567`), `Ranked options` + `Selected detail` + Accept/Defer/Reject form (`L570–750`), `comparison_matrix` `Heatmap` + `evidence_heatmap` + `ChartGuide`s (`L765–840`), `Expected outcome comparison` (`rc4-wf` What-If form + `rc4-whatif-table` + `rc4-tradeoff-viz`, `L843–959`), `EdgeEvidence` `chip` (`L969`), `DiagnosticTimeline` (`L988–999`), `Intervention workspace & handover form` (`L1008–1075`), `Decision & intervention history` + filters + CSV/JSON + receipts disclosure (`L1078–1165`), Simulation `c3-sim-executor-disclosure` (`intervene.jsx:156–245`), `RelatedPagesBar` (`L1171–1181`).
3. **Identified usability problems:** `5,097 px` (`5.7` screens), **`47` pills**, **`8` KPI tiles** in Simulation mode, first chart at `3,317 px`, passive safety wording (`"never sends commands"`) contradicts Simulation `wbRequest` command execution on the same page, Simulation splits decisions into two disconnected engines (top `/recommendations` vs bottom `/simulation/workbench`), Accept/Defer/Reject sit right beside 3 page-jump links (`View anomaly`, `View forecast`, `Investigate`), clicking a list row silently fires a POST `select` API call (`L243–248`).
4. **Unnecessary complexity:** `evidence_heatmap` mixing `quality`, `z-score`, and `coverage` on one `[0–1.5]` scale (`L808`); `rc4-tradeoff-viz` taking `Math.abs()` (`L928`) so heating/cooling look identical while hiding uncertainty bars; duplicate What-If input form (`rc4-wf-*`); `DiagnosticTimeline` step-lane line chart (`L988`); `EdgeEvidence` `chip` (`L969`); 10+ outbound links.
5. **Duplicate information:** Top option title & calibration status repeated 4× across `ConclusionBanner`, `rc4-overview-grid`, `rc4-boundary-note`, and `rc4-selected-detail`; two separate Decision Histories & two separate Receipt viewers in Simulation mode (`ActionRecommendationsPage` vs `InterventionsPage` / `ReceiptsPanel`).
6. **KEEP:** Ranked options list + Selected option explanation (supporting/missing evidence, limitations) + Accept/Defer/Reject controls + Intervention logger & Page 6 Handover + History table + CSV/JSON exports; in Sim mode: `ApprovalCard` & `Decision check`.
7. **MOVE:** What-If parameter tinkering (`rc4-wf`) → keep on Page 3 (`Failure Prediction`, keeping only a compact read-only outcome delta badge/summary on Page 4).
8. **MERGE:** Merge `ConclusionBanner` + `rc4-boundary-note` into one compact banner; unify Simulation `ApprovalCard` + `ActionRecommendationsPage` decision workspace into clear top-level tabs (`Recommended Actions | Maintenance Log & History | Sim Approvals & Receipts [Sim]`) so users aren't scrolling 3,000px to find `ApprovalCard`.
9. **ADVANCED:** `comparison_matrix` `Heatmap` + `rc4-eng-breakdown` weights table + deterministic policy formula text (`L978–982`), handover JSON contract preview, raw decision receipts.
10. **SIMPLIFY:** Remove `selectRec` silent POST side-effect or debounce explicitly; remove page-jump buttons out of `rc4-decide-box`; fix history search to match displayed fields rather than `JSON.stringify(iv)` (`L349`); drop `LEVELS` + `DepthHint`.
11. **REMOVAL CANDIDATES:** `evidence_heatmap` (`L808–824`), `rc4-tradeoff-viz` (`L922–949`), `rc4-wf` duplicate What-If form (`L855–871`), `DiagnosticTimeline` (`L988–999`), `EdgeEvidence` `chip` (`L969`), `View anomaly`/`View forecast`/`Investigate` inside `rc4-decide-box` (`L732–734`), `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (`Refresh`, Ask Copilot) → Compact `ConclusionBanner` (top option + calibration/command boundary) → 2-col `Ranked Options` + `Selected Detail & Accept/Defer/Reject` (**above the fold**) → `Log Intervention & Recovery Handover` (or Tab 2 `History & Handovers`, Tab 3 `[Sim] Approvals & Receipts`) → `Advanced Scoring Breakdown` (`comparison_matrix` + weights).
13. **Recommended user workflow:** Inspect #1 option & supporting/missing evidence → Accept/Defer/Reject with optional note → immediately below (or Tab 2), log performed action to open Recovery Verification.
14. **Proposed controls:** Primary: Option selector, Accept / Defer / Reject, Record Intervention submit, (Sim) Approve / Reject. Secondary: Refresh, Export CSV/JSON, `Advanced Scoring` disclosure.
15. **Expected usability benefits:** Eliminates `25+` redundant pills, removes 3 misleading charts (`evidence_heatmap`, unsigned bars, `DiagnosticTimeline`), ends Simulation split-brain workflow.
16. **Risks:** Simulation `wb.selection` vs `AnalysisContext.recommendationId` need one bridge or unified selector; tests checking `rc4-evheat-wrap`, `rc4-tradeoff-viz`, or `c3-sim-executor-disclosure` need coordinated updates.

---

### 4.5 Page 5 — Diagnostic Investigation (`DiagnosticInvestigationPage.jsx`, `simulation/tests.jsx`, `adaptive.jsx`)

1. **Current page purpose:** Competing fault-hypothesis ranking, multi-sensor evidence separation, observation logging, next discriminating checks, and simulation test execution (`DiagnosticInvestigationPage.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + 9 controls (incl. `methodPick` `<select>`, `Investigate Now`, `Report JSON`, `LEVELS`, `L653–689`), `DepthHint` + 3 `TermHelp` (`L692–699`), `layer-C4` (`L701–711`), `ConclusionBanner` (`L717–728`), 4 `StatTile`s (`L731–771`), `Competing hypotheses` list (`L781–838`), 5-col SVG `FaultKnowledgeGraph` + 7 filters/search/zoom/pan/export + `ChartGuide` (`L87–376, 840–847`), `Evidence Matrix Heatmap` + `ChartGuide` (`L598–649, 852–874`), `Selected hypothesis` deep dive + confirmation `<Disclosure>` (`L878–982`), `Next discriminating evidence` + `Available analytical methods` (`L984–1033`), `EdgeEvidence` `panel` (`L1043`), Guardrail `AlertPanel` (`L1045–1053`), `"Why might this be happening?"` card + 4 nav buttons (`L1055–1128`), 4 Bottom Tabs (`Revision History`, `Similar Cases`, `Operator Observations & DiagnosticTimeline`, `Experiments` + nested `SimTestsPage` with a 2nd `<PageHead>` & 3 inner tabs, `L1132–1322`), `Page 6 Handover` disclosure (`L1324–1330`), `RelatedPagesBar` (`L1332–1343`).
3. **Identified usability problems:** Worst scroll bloat in TORQVA (**`5,686 px`, `6.3` screens, `1,737` words**); first chart at `1,337 px`; 5 separate panels answer the exact same root-cause question; `Operator Observations` logger is buried in Tab 3; `FaultKnowledgeGraph` truncates titles at 22 chars and lacks keyboard navigation on SVG nodes/edges; Physical mode renders a dead Tab 4 (`Disabled Physically`); `Open Recovery Verification` appears **4 times** on the same screen (`L724, 1088, 1328, 1341`).
4. **Unnecessary complexity:** `FaultKnowledgeGraph` 5-column SVG overlapping densely while `Evidence Matrix` Heatmap answers channel support cleanly (yet Beginner hides the *Heatmap* while keeping the *SVG Graph*!); method `<select>` exposing `multisensor_dependency` in primary header; internal `"Section C/D/D2/E"` labels & raw enum pills (`STRONGLY_SUPPORTED`, `LIMITED_BY_MISSING_SENSORS`); `Page 6 Handover Preview (page6-investigation-outcome-v1)`.
5. **Duplicate information:** `ConclusionBanner` vs `"Why might this be happening?"` card (`L1055–1128`, exact repeat of `what`, `leading`, `alternatives`, `next`, Bayesian honesty) vs `StatTile`s (`L746–769`); Competing hypotheses + Matrix + Graph + Deep Dive + Summary all restating the same evidence; `SimTestsPage` duplicating `<PageHead>` (`tests.jsx:242`), `StatGrid`, and experiment runner (`L1286–1312`).
6. **KEEP:** `Competing hypotheses` ranked list, `Evidence Matrix` Heatmap, `Selected hypothesis` evidence breakdown + documented confirmation form, `Next discriminating evidence` checks, `Operator Observations` logger, `Revision History` & `Similar Historical Cases` (consolidated), Simulation experiment runner (in Sim mode).
7. **MOVE:** Promote `Operator Observations` form closer to `Next discriminating evidence` (or top action card) instead of hiding it in Tab 3; promote `Evidence Matrix` above `FaultKnowledgeGraph`.
8. **MERGE:** Merge `"Why might this be happening?"` into `ConclusionBanner` + Selected Hypothesis; merge `SimTestsPage` experiment sequence tools cleanly into the Sim Experiments tab without a nested `<PageHead>`, duplicate `StatGrid`, or 3rd-level `TestsPage` disclosure; merge `Revision History` + `Similar Cases` into one `History & Precedents` tab.
9. **ADVANCED:** `FaultKnowledgeGraph` SVG, `Available analytical methods` catalog, `methodPick` algorithm override, Engineer dependency/Bayesian prior box (`inv5-engineer-detail`), `Page 6 handover` JSON metadata, `SimTestsPage` legacy pipeline `TestsPage`.
10. **SIMPLIFY:** Replace raw enum badges (`STRONGLY_SUPPORTED` -> `"Strong support"`); hide Tab 4 (`Experiments`) completely in Physical mode; remove `LEVELS` + `DepthHint` + duplicate methods JSX; make SVG nodes/edges keyboard-focusable if kept in `Advanced Details`.
11. **REMOVAL CANDIDATES:** `"Why might this be happening?"` synthesis card (`L1055–1128`), Section C 4-tile `StatGrid` (`L731–771` -> fold `investigation_id` & missing count into `ConclusionBanner`), `DiagnosticTimeline` (`L1266–1273`), disabled Experiments tab in Physical mode (`L1280–1283`), `Page 6 Handover Preview` disclosure (`L1324–1330`), duplicate `PageHead` inside `SimTestsPage`, `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (`Investigate Now`, Ask Copilot, Export menu) → `ConclusionBanner` (case ID, leading cause, Bayesian caveat, missing checks, primary next CTA) → 2-col `Competing Hypotheses` + `Channel Evidence Matrix` (**above the fold**) → 2-col `Selected Hypothesis Evidence` + `Next Checks & Log Observation` → Collapsed `Advanced Investigation Details` (`Fault Graph`, `Method Selector & Library`, `Revision History & Similar Cases`, `Bayesian Calibration`) → `[Sim only] Simulation Diagnostic Experiments`.
13. **Recommended user workflow:** Inspect Hypothesis rank + Heatmap cell together → read Selected Hypothesis evidence & missing checks → log field observation OR run discriminating check (Sim) → open Action Recommendations / Confirmation.
14. **Proposed controls:** Primary: Hypothesis selector, `Investigate Now`, Record observation submit, (Sim) Run experiment. Secondary: Documented confirmation `<Disclosure>`, `Advanced Details` `<Disclosure>`, Export JSON.
15. **Expected usability benefits:** Cuts vertical scroll from `6.3` screens (`5,686 px`) to `~2.2` screens, surfaces the cleaner Heatmap over the cramped SVG graph, eliminates page-inside-a-page `SimTestsPage` recursion.
16. **Risks:** `torqva_investigation_page.test.jsx` (`inv5-level-engineer`, `inv5-engineer-detail`, `inv5-graph`) and `torqva_investigation.test.jsx` (`SimTestsPage` / `AdaptivePanel`) require selector updates when demoting SVG Graph / flattening `SimTestsPage`.

---

### 4.6 Page 6 — Recovery Verification (`RecoveryVerificationPage.jsx`, `physical/recovery.jsx`, `simulation/assurance.jsx`, `story.jsx`)

1. **Current page purpose:** Verify whether a recorded intervention moved telemetry toward healthy reference, satisfied fault-specific criteria, and held sustained stability (`RecoveryVerificationPage.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + 10 controls (`LEVELS`, `pickIntId` `<select>` auto-firing `verifyNow`, `Verify Recovery`, `JSON`, `CSV`, `PDF`, `AskCopilot`, `L357–419`), `DepthHint` + 3 `TermHelp` (`L422–429`), `layer-C5` (`L431–441`), `ConclusionBanner` (`L447–460`), 4 `StatTile`s (`L463–503`), `Three-Way Chart` (`TimeSeriesChart` + signal chips + `custom window Start/End t` + `ChartGuide` + `baRows` Before/After table, `L506–653`), `Fault-specific recovery criteria` (`L655–707`), `Recovery evidence matrix Heatmap` + `ChartGuide` (`L719–824`), `Verification horizon stages` (`Level 1/2/3`, `L826–844`), `EdgeEvidence` `recovery` (`L854`), Guardrail `AlertPanel` (`L856–864`), `"Did the corrective intervention work?"` card + 4 sibling links (`L866–905`), `Statistical stability TimeSeriesChart` + `ChartGuide` + `rec6-engineer-stats` table (`L908–947`), `Predicted vs actual` table (`L949–975`), 3 Bottom Tabs (`Recovery History & Timeline`, `Auditable Recovery Report Sections A–G <pre>`, `Page 7 Handover`, `L980–1111`), `Legacy Simulator Recovery Outcomes` `<Disclosure>` (`L1113–1117`, embedding `RecoveryPage` with a 2nd `<PageHead>`), `RelatedPagesBar` (`L1119–1130`).
3. **Identified usability problems:** `4,760 px` (`5.3` screens), `37` pills, first chart at `1,339 px`, **4 separate places restate recovery magnitude**, changing the intervention `<select>` silently triggers a mutating `POST verify` (`L378`), `"Level 1/2/3"` depth labels collide with `"Level 1/2/3"` time-horizon boxes (`L830–832`), 360px raw JSON `<pre>` rendered as a main tab (`L1068`), `Sound (dBFS)` row label bloated with hardware prose.
4. **Unnecessary complexity:** `Recovery evidence matrix` Heatmap normalizing `baRows` + duration into clamped `[-1, +1]` heuristics (`recovery.py:2118–2146`) that are harder to interpret than `baRows` right above it; second `TimeSeriesChart` (`Statistical stability`) for the same signal; `Auditable Recovery Report (Sections A–G)` raw JSON `<pre>` tab; 80 lines of copy-pasted JSX across `level === 'beginner'` ternaries (`L584–652, 719–824`).
5. **Duplicate information:** Verdict repeated 4× (`ConclusionBanner`, KPI #1, `Did the corrective intervention work?`, `Legacy RecoveryPage`); Criteria count repeated 3× (KPI #3, `ConclusionBanner`, Criteria card header); Report exports in header (`JSON`, `CSV`, `PDF`) AND repeated inside Tab 2 (`L1062–1063`); Signal deltas repeated across 3-way chart, `baRows` table, Heatmap, and `summary.changed`.
6. **KEEP:** Intervention selector + explicit `Verify Recovery` button, `ConclusionBanner` + `Immediate / Sustained / Long-term` horizon strip, `Before/After/Reference TimeSeriesChart` + `baRows` table (with real units), `Fault-specific recovery criteria`, `Recovery History & Timeline` tab, Export Report (`JSON/CSV/PDF`).
7. **MOVE:** Surface Simulation `IncidentStory` (Ground truth vs diagnosis vs outcome) cleanly inside `History` / `Summary` in Sim mode instead of wrapping `RecoveryPage` with a duplicate `<PageHead>`.
8. **MERGE:** Merge `"Did the corrective intervention work?"` and Section C `StatGrid` into `ConclusionBanner` + Criteria header; merge header export buttons (`JSON`/`CSV`/`PDF`) into 1 `Export` dropdown (removing Tab 2 `<pre>`).
9. **ADVANCED:** Custom exploratory window inputs (`Start t / End t`), `Statistical stability` rolling MAD chart + `rec6-engineer-stats` (`n_eff`, `lag1_r`, `slope`), `Predicted vs actual` table, `Page 7 Learning Handover` contract details, compact `EdgeEvidence` advisory.
10. **SIMPLIFY:** Remove `LEVELS` + `DepthHint` and the 80 lines of duplicated JSX (`L584–652, 719–824`); stop auto-calling `verifyNow()` on `<select>` change without explicit action (or fetch selected record passively); replace enum pills (`WAITING_FOR_POST_EVIDENCE` -> `"Waiting for post-action samples"`); clean signal row names in `baRows`.
11. **REMOVAL CANDIDATES:** `Recovery evidence matrix` Heatmap (`L719–824`), `"Did the corrective intervention work?"` card (`L866–905`), `Auditable Recovery Report <pre>` Tab (`L1054–1074`), duplicate `<PageHead>` in `Legacy Simulator` (`assurance.jsx:212`), `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (Intervention picker, `Verify Recovery`, `Export` menu, Ask Copilot) → `ConclusionBanner` (Verdict + 3-Horizon Pills + Comparability) → 2-col `Before/After/Reference TimeSeriesChart` + `Recovery Criteria` (**above the fold**) → `Before vs After Comparison Table (real units)` → Tabbed `Recovery History & Timeline` (plus Sim `IncidentStory`) & Collapsed `Advanced Statistical Details` (Stability MAD, `n_eff`, Custom Window, Predicted vs Actual, Learning Eligibility).
13. **Recommended user workflow:** Select intervention → click `Verify Recovery` (or inspect existing state) → immediately see Verdict + Horizon stages + 3-Way Chart + Criteria pass/fail above the fold → scroll once for Before/After numbers or History.
14. **Proposed controls:** Primary: Intervention picker, `Verify Recovery`, Signal tabs. Secondary: `Export` menu (`JSON/CSV/PDF`), Criterion click to inspect/Ask Copilot, Re-evaluate in History, `Advanced Details` disclosure.
15. **Expected usability benefits:** Removes `2,000+ px` of redundant heatmaps, duplicate synthesis cards, and raw `<pre>` JSON dumps; fixes `"Level 1/2/3"` cognitive collision.
16. **Risks:** `torqva_recovery_page.test.jsx` tests `rec6-heatmap`, `rec6-engineer-stats` (behind clicking `'Engineer'`), and `rec6-tabs` Report `<pre>`—test updates required.

---

### 4.7 Page 7 — Continuous Intelligence (`ContinuousIntelligencePage.jsx`, `attestation.jsx`, `assurance.jsx:259–280`, `honest.jsx:172–216`)

1. **Current page purpose:** Manage learning evidence qualification, dataset splitting, candidate baseline training, champion-challenger governance, PSI drift monitoring, and reference attestation (`ContinuousIntelligencePage.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + `LEVELS` (`L128–141`), `DepthHint` (`L146`), `ConclusionBanner` (`L147–155`), 4 `StatTile`s (`L158–163`), **7 Tabs** (`Overview`, `Evidence`, `Datasets & training`, `Models`, `Drift`, `Knowledge & history`, `Simulation attestation / Healthy reference`, `L95–103`), `WorkspaceSection` with `EdgeEvidence` `models` (`L471`) + `AlertPanel` (`L472–476`), `RelatedPagesBar` (`L479–489`), Policy footer (`L491`).
3. **Identified usability problems:** Opens on `'legacy'` tab (`Simulation attestation`) in Simulation mode (`L44`), rendering **2 `<PageHead>` titles (`Continuous Intelligence`)**, **8 KPI `StatTile`s**, and **two completely disconnected reference registries** (`/continuous/*` vs `/attestation/*`); activating `v1` in Attestation leaves outer `Active reference model` reading `None`; `Evidence` tab stretches to `5,155 px` (`5.7` screens, `94` buttons); `Train -> Compare -> Activate` runs immediately on click with hardcoded `'operator activation'` strings and no confirmation modal; `"6 stationary physical recordings"` is hardcoded in `ConclusionBanner` (`L119–120`).
4. **Unnecessary complexity:** 7 tabs (two of which—`Drift` and `Knowledge & history`—hold 1 minor card/RAG admin tool); binary `{0,1}` `Task eligibility` `Heatmap` using `viridis` with 22-char prefix truncation (`L267–285`); `Recording classes` bar chart duplicating funnel; duplicate `families` + `calibration_plan` lists; raw `split_manifest` JSON & `Policy p7-policy-v2` jargon (`Split / train / cal / val / holdout`, `Speed CV`, `INMP441`, `PSI`); hardcoded `task: 'healthy_reference'` in `continuousDataset` (`L330`).
5. **Duplicate information:** `EdgeEvidence` `models` (`ea-0.1.0`/`ea-sim-0.1.0`) duplicates `EdgeAiPage`; `Attestation` duplicates `Models` activation & rollback; `What has been learned` repeats `ConclusionBanner`; `Forecast calibration (Page 3)` stub in `Drift` duplicates `calibration_plan`; `AlertPanel` (`L472–476`) repeats `ConclusionBanner` provenance.
6. **KEEP:** `ConclusionBanner` (fixed to use live backend counts!), 4 core KPIs (`Learning readiness`, `Qualifying recordings`, `Active reference`, `Drift`), `Evidence qualification funnel`, `Recordings` qualification table (with clear Eligible/Blocked reasons) & Recovery handovers, `Build dataset -> Train -> Compare with champion -> Activate / Reject / Rollback` workflow, `Drift` & operating-context summary, `Attestation / Warm-up capture` workflow (unified, without double header).
7. **MOVE:** `EdgeEvidence` (`variant="models"`) → Page 9 (`Edge Neural AI`) exclusively; RAG `Qualified knowledge` publishing → Copilot Admin / `Advanced Details` disclosure.
8. **MERGE:** Merge `Overview` + `Drift` (compact Drift card beside Funnel) into 1 `Readiness & Drift` tab; merge `Datasets & training` + `Models` into 1 cohesive `Datasets & Models` workflow tab with confirmation prompt on `Activate` / `Rollback`; merge `Learning history` into `Datasets & Models` disclosure; unify `Attestation` inside **3–4 clean tabs** (`Overview & Drift | Qualifying Evidence | Datasets & Models | Reference Attestation`) without inner `PageHead` or inner 4 `StatTile`s.
9. **ADVANCED:** `split_manifest` JSON, `Shadow evaluations` table, `Supported model families` & `Future prerequisites`, `Artifact digest / dataset fingerprint`, Copilot RAG knowledge table.
10. **SIMPLIFY:** Fix `Holdout false-alarm rate` scale (format as `%` cleanly instead of `0.012` on `[0, 1]` scale where bars are invisible slivers); replace 2-bar `Operating context` `ChartShell` with simple compact ratio bar; rename `"Page 3 residuals"` / `"from Page 6"` to product names; add confirmation dialog (`ConfirmButton` already exists in `components.jsx`!) to `Activate`/`Roll back`; remove hardcoded `"6 stationary"` text and `LEVELS` + `DepthHint`.
11. **REMOVAL CANDIDATES:** Inner `<PageHead>` & duplicate `<StatGrid>` in `LearningPage`/`Attestation` (`assurance.jsx:265`, `attestation.jsx:120`) and `PhysicalReferencesHonest` (`honest.jsx:183`); `EdgeEvidence` `variant="models"` (`L471`); `Task eligibility` binary `viridis` `Heatmap` (`L267–286`); `Recording classes` bar chart (`L247–256`); `Drift` tab's `Forecast calibration (Page 3)` stub (`L432–435`); `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (`Refresh`, Ask Copilot) → Dynamic `ConclusionBanner` → 4-Tile KPI Strip → **3–4 Tabs**: `Overview & Drift` (default in BOTH modes: Funnel + Drift/Context + Future Prerequisites disclosure) | `Qualifying Evidence` (Recordings table + inline Why details + Recovery handovers) | `Datasets & Models` (Build/Train + Registry + Champion Comparison + Activate with confirmation + Advanced split/artifact disclosure) | `Reference Capture / Attestation` (clean inner controls without duplicate `PageHead`/tiles).
13. **Recommended user workflow:** Land on `Overview & Drift` (same in Physical & Sim) → check `Qualifying Evidence` to see why runs passed/failed → train & compare on `Datasets & Models` → confirm & activate.
14. **Proposed controls:** Primary: Tab bar (3–4 tabs), `Build dataset`, `Train candidate`, `Compare with champion`, `Activate` (with `ConfirmButton`). Secondary: Session filter, Refresh, `Advanced Details`.
15. **Expected usability benefits:** Ends the confusing dual-registry split-brain in Simulation mode, removes `PageHead` double-vision, turns `BenchmarkChart` proportions into readable percentages, fixes hardcoded copy.
16. **Risks:** `torqva_attestation.test.jsx` and `torqva_learning_page.test.jsx` explicitly assume `Simulation attestation` is the initial tab and test the `Task eligibility` Heatmap; requires clean test updates alongside tab consolidation.

---

### 4.8 Page 8 — Performance Evaluation (`PerformanceEvaluationPage.jsx`, `simulation/evaluation.jsx`, `physical/evaluation.jsx`, `honest.jsx`, `c2c4.jsx`)

1. **Current page purpose:** Reproducible scientific benchmarks comparing TORQVA diagnostic engines against conventional baselines, plus physical validation status (`PerformanceEvaluationPage.jsx:1–2`).
2. **Current functionality inventory:** `PageHead` + `LEVELS` (`L176–189`), `DepthHint` (`L194`), `ConclusionBanner` (`L195–203`), 4 `StatTile`s (`L206–211`), `p8-scope` warning (`L213–215`), **9 Outer Tabs** (`Summary`, `Module performance` [11 stacked cards], `Scientific detail`, `Motor & link`, `System & Copilot`, `Benchmark laboratory`, `Failure analysis`, `Reports`, `Simulation benchmark / Measured statistics` [with **3 nested sub-tabs** + 6 MORE `StatTile`s + `Provenance`]), `EdgeEvidence` `evaluation` (`L582`), `RelatedPagesBar` (`L585–595`).
3. **Identified usability problems:** **12 total tabs (9 outer + 3 inner), 10 simultaneous KPI tiles in Simulation, broken historical run selector (`picked` does nothing at `L108`), wrong `HW` `ProvBadge` on synthetic-only Physical view (`L184`), internal developer soak/CPU/LLM grounding telemetry mixed with motor accuracy benchmarks, 20+ `"Page 1..7"` code-layer labels, `ConfusionMatrix` colors `6` TN green-teal vs `11` TP yellow via count-based `viridis` instead of hit/error.**
4. **Unnecessary complexity:** `System & Copilot` tab (`psutil is not installed`, `python_heap_growth_kb`, `40s` `soak_smoke`, `ttft_ms`, `raw_model.grounded_no_unsupported_numbers`); `Motor & link` tab; `Scientific detail` 3-bar/2-bar charts duplicating tables immediately below them; `Frozen definitions` SHA digests on `Summary`; separate `Reports` tab just for 3 download buttons; nested `Simulation benchmark` legacy tabs (`System evaluation`, `C2C4Validation`, `Phase12Card` + `git_sha` + `config_hash`).
5. **Duplicate information:** `Motor & link` (`L441–461`) AND Tab #9 `Measured statistics` (`honest.jsx:97–133`) show the **exact same `PP.evaluation()` telemetry averages** while duplicating `Live Monitor` & `Hardware Manager`; `EdgeEvidence` `evaluation` (`test_main`) vs `Module performance` `Acoustic comparison` (`ac`) vs Page 9 `EvaluationTab`; `Failure analysis` (`failures`) vs `Scenario results` (`science`); `ConclusionBanner` (`L157`) vs `p8-scope` (`L213`).
6. **KEEP:** `ConclusionBanner` (with dynamic physical session count!), 4 KPI tiles (incl. honest `Physical accuracy: Unavailable`), `Summary` (`Research summary` + Conventional vs TORQVA comparison + `Not evaluated`), Diagnostic Engine Benchmarks (`Anomaly detection`, `Forecast accuracy`, `Acoustic comparison`, `Recommendations`, `Investigation`, `Recovery`), `Failure analysis` + `Scenario results`, `Benchmark Runner` (`Benchmark laboratory` with grouped suites + fixed `evaluationRunGet` loader), Header/Run Export (`JSON`, `CSV`, `PDF`).
7. **MOVE:** `System & Copilot` latency/soak/LLM grounding + `Learning integrity` / `Workflow integrity` CI checks → Dev/System Diagnostics (or hidden `Engineering Checks` suite filter/disclosure); `EdgeEvidence` `evaluation` → Page 9 (`Edge Neural AI`) or integrated cleanly under Acoustic benchmark; `Motor & link` / `Measured statistics` → already live on `Live Monitor` & `Hardware Manager`.
8. **MERGE:** Merge **9 outer + 3 inner tabs → 4 clean tabs**: `Summary & Failures` | `Module Benchmarks` | `Benchmark Runner` | `[Sim] Legacy Suite Archive` (flat, no nested `StatGrid`/warnings); move `Reports` export buttons into Run header; merge `Ablations` into collapsible `Scientific & Ablation Details` inside `Module Benchmarks`; put `Run` button directly in empty states & `ConclusionBanner`.
9. **ADVANCED:** Layer & Reference `Ablations`, `Frozen definition digests` & `How to reproduce` curl instructions, `Software soak & LLM grounding` developer checks (under `System Engineering Checks` disclosure).
10. **SIMPLIFY:** Fix `picked` (`L108`) via `api.evaluationRunGet`; remove hardcoded `"6 stationary"` (`L157`); remove `HW` `ProvBadge` (`L184`) when showing synthetic suites; fix `ConfusionMatrix` coloring (`diagonal = ok, off-diagonal = warn/crit`) and axis titles (`Actual` vs `Predicted`); replace `"Page 2/3/4/5/6/7"` with product names; group the 14 checkbox suites into `Diagnostic Modules` vs `Internal System Checks`; remove `LEVELS` + `DepthHint`.
11. **REMOVAL CANDIDATES:** `Motor & link` tab (`L441–461`), `PhysicalEvaluationHonest` `legacy` tab (`honest.jsx:97–133` — exact duplicate of `Motor & link` + renders nested `PageHead`), `EdgeEvidence` `variant="evaluation"` (`L582`), `Reports` standalone tab (`L549–563` -> export in header), `RelatedPagesBar`.
12. **Recommended default structure:** PageHead (`Refresh`, `Export Run` menu, Ask Copilot) → Honest `ConclusionBanner` (Synthetic scope + dynamic physical session count + `Run Benchmark` CTA if empty) → 4-Tile KPI Strip → **4 Tabs**: `Summary & Failures` (default in both modes: vs Fixed limits + What failed + Not evaluated) | `Module Benchmarks` (Detection, Forecast, Recommendations, Investigation, Recovery, Acoustic + collapsed Ablation/System checks) | `Benchmark Runner` (Grouped suites + Seed + Fixed Run History) | `[Sim optional] Legacy Regression Archive`.
13. **Recommended user workflow:** Land on `Summary & Failures` → immediately see TORQVA vs Fixed alarms & Physical `Unavailable` → click `Run Benchmark` directly if none exists → inspect specific module or failure cases → export PDF/CSV from header.
14. **Proposed controls:** Primary: Tabs (4), `Run benchmark` (grouped presets: Core Diagnostic vs Full All), Run selector dropdown (wired to `api.evaluationRunGet`), `Export (JSON/CSV/PDF)`. Secondary: Outcome filter (`ALL/TP/TN/FP/FN`), `Ablation & Reproducibility` Disclosure.
15. **Expected usability benefits:** Cuts `12` tabs down to `4`, eliminates `10`-KPI split-brain overload, fixes broken historical run inspection, hides dev soak/LLM internals from operators.
16. **Risks:** `torqva_evaluation_page.test.jsx` and `torqva_c2c4.test.jsx` explicitly assert removed/consolidated tab names (`System & Copilot`, `Motor & link`, `Reports`) and raw strings (`python_heap_growth_kb`, `142 → 316 ms`); tests must be updated cleanly if those developer tabs are demoted/moved.

---

### 4.9 Page 9 — Edge Neural AI (`EdgeAiPage.jsx`, `*Tab.jsx`, `charts.jsx`, `vocab.js`)

1. **Current page purpose:** Acoustic autoencoder unfamiliarity monitor, feature spectrum viewer, INT8 model metadata, offline evaluation benchmarks, and synthetic scenario walkthrough (`EdgeAiPage.jsx:1–4`).
2. **Current functionality inventory:** `PageHead` + `SourceBadge` + `LEVELS` (`L114–136`), `ConclusionBanner` + `DepthHint` (`L138–149`), **6 Tabs** (`OverviewTab`: `ScoreMeter` + `Readiness` + `Reading details`; `SignalTab`: Sim `Waveform` + `Spectrum FFT` + `14 band energies` + `Measurements` / Phys `Microphone summary` + `ShareBar` ×3; `AnomalyTab`: `Normalised score` chart + `Speed (RPM)` chart + `Timeline` + `Supporting evidence` + `Data quality`; `ModelTab`: `ModelPicker` + `Architecture` + `Lifecycle` + `Provenance` + `Training` + `Training curve` + 23-row `Feature schema` + `Integrity notes` + `Data readiness`; `EvaluationTab`: `ModelPicker` + split select + `Method comparison` + `ConfusionMatrix` + `ROC` + `PR` + `Recall by fault/severity` + `FP32 vs INT8` + `Nuisance` + `Resources/parity` + `Integrity notes` + SHA-256; `ScenariosTab`: `Explain for judges` 9-step walkthrough + `Scenarios` list + `Scenario score` chart + `Vibration RMS`), `RelatedPagesBar` (`L159–169`).
3. **Identified usability problems:** **6-tab academic validation & judge pitch deck** bolted onto a 2-second monitor; *"ESP32-S3 or laptop?"* and *"Should I trust it?"* are fragmented across 5 places (`Readiness` even says `"compiled into firmware"` + `"5 of 6 stages"` + `"Not physically deployed"`, causing cognitive whiplash); zero operational actions (no clickable jump from open incidents to Page 1/2); missing `/capture/start|stop` wiring despite complaining `"0 with raw audio"`; switching Physical ↔ Simulation leaves stale `version` (`L42`); `OverviewTab.jsx:61` hardcodes `'on the ESP32-S3'` on `edge_max_total_ms`; `ScenariosTab.jsx:104` opens the dense 9-step `Explain for judges` essay in `Beginner` mode!
4. **Unnecessary complexity:** **`13` charts/meters across 6 tabs** (`Waveform` sine trace, static 70-epoch `Training curve`, `ROC curves`, `Precision-Recall curves`, `ConfusionMatrix` duplicating table, separate `Speed RPM` chart, separate `Detection timeline` strip duplicating chart background bands, `Vibration RMS` chart explicitly `"not an input"` on Scenarios); 23-row z-score normalizer constants table (`ModelTab:174`); host C-vs-Python parity accumulators (`3000/3000`); `frozen_spec_sha256` hash (`EvaluationTab:191`); `Explain for judges` pitch deck (`ScenariosTab:13–43`).
5. **Duplicate information:** Model readiness repeated in `EdgeAiPage` banner, `OverviewTab` `Readiness`, `ModelTab` `Lifecycle`, `ScenariosTab` `Judges`, AND Page 7 `EdgeEvidence`; `Integrity notes` duplicated on `ModelTab` (`L179`) and `EvaluationTab` (`L189`); `PhysSignal` 7 numbers & L/M/H shares already live on `Live Monitor` (`DeviceLive.jsx:274–290`); `EvaluationTab` double-fetches `api.edgeModel(version)` (`L18` + `L66`); `/overview` polls every 2s unconditionally across static tabs (`EdgeAiPage.jsx:43`).
6. **KEEP:** Clear header `SourceBadge`, 1 unified Trust & Execution `ConclusionBanner` answering *Where it ran / Score / Trust / Next step*, `ScoreMeter` + live `Normalised anomaly score` trend (with RPM in hover tooltip!), `Supporting evidence` (`statement` + clickable `open_incidents` -> Workflow/Anomaly Detection) + `Input quality` / `Dropped windows`, `14 band energies` (in Sim mode—explains which frequency bands deviated), compact `Model & Hardware Boundary` (`ea-0.1.0` vs `ea-sim-0.1.0`, `"ESP32-S3 runtime not measured"`, firmware RAM/flash footprint), offline `Synthetic Scenario Replay` (cleanly separated from judge text).
7. **MOVE:** Deep synthetic `Method comparison` (`EvaluationTab`) & `Recall by fault/severity` → consolidate with Page 8 (`Performance Evaluation`); `Data readiness` (`api.edgeDatasets`) → consolidate with Page 7 (`Continuous Intelligence`); raw audio band shares & Phys summary → link to `Live Monitor` (`DeviceLive`).
8. **MERGE:** Merge `OverviewTab` + `AnomalyTab` + Sim `14 band energies` into **Tab 1: `Live Monitor & Trend`**; merge compact `Model` boundary + Hardware measurement gaps + optional `Synthetic Scenario Replay` into **Tab 2: `Model, Hardware & Replay`**.
9. **ADVANCED:** Artifact specs (`449 params, 736 B INT8`, `Gemm/Relu`), Sim `Spectrum FFT`, `FP32 vs INT8` correlation & `Nuisance conditions` (if not moved to Page 8).
10. **SIMPLIFY:** Replace `LEVELS` + `DepthHint` + 6 `ChartGuide` bars + 8 disclaimers with 1 concise Trust & Execution banner; sync `version` cleanly when `mode` changes (`useEffect`); fix `OverviewTab.jsx:61` `'on the ESP32-S3'` unit bug; stop `EvaluationTab` double-fetching `edgeModel`; stop 2s polling when on static Tab 2; put RPM into the score chart tooltip (`tipNotes`) rather than a 2nd SVG.
11. **REMOVAL CANDIDATES:** `JUDGE_STEPS` (`Explain for judges`, `ScenariosTab.jsx:13–43`), static `Training curve` (`ModelTab.jsx:165`), 23-row `Feature schema` normalizer table (`ModelTab.jsx:174–178`), Sim `Waveform` chart (`SignalTab.jsx:68`), redundant `Detection timeline` strip (`AnomalyTab.jsx:14–27`), `ROC`/`PR`/`ConfusionMatrix` paper figures (`EvaluationTab.jsx:167–169` -> table metrics cover this or Page 8 owns it), Phys `Energy by band` tab view (`SignalTab.jsx:154` -> `Live Monitor`), `frozen_spec_sha256` (`EvaluationTab.jsx:191`), `Vibration RMS` chart on `ScenariosTab` (`L91`), host parity accumulator micro-diffs (`3000/3000`).
12. **Recommended default structure:** PageHead (`SourceBadge` + `Related` quick link) → Unified `Trust & Execution Banner` → **2 Tabs**:
    - **Tab 1 `Live Monitor & Trend` (default):** Top row: `Current Window` (`ScoreMeter` + model + quality + host/device latency + dropped windows) + `Corroboration & Audio Summary` (clickable incident links + dBFS/crest/clipping) → Full-width `Normalised Anomaly Score Trend` (with RPM in tooltip!) → *(Sim only)* `14 Band Energies vs Healthy Reference` + collapsed `Synthesised FFT`.
    - **Tab 2 `Model, Hardware & Replay`:** `Active Model & Hardware Gap` (Model picker, Stage, Trained on synthetic, `[x] Compiled in FW / [ ] Deployed on ESP32-S3`, `"ESP32-S3 runtime not measured"`, `+18.7K RAM / +10.8K flash`, collapsed `Artifact specs`) + `Synthetic Scenario Replay` (dropdown/list + Score vs 1.0 replay chart).
13. **Recommended user workflow:** Open `Edge Neural AI` → immediately see `"Host laptop (not ESP32-S3)"`, current `ScoreMeter`, `Score Trend`, and corroborating incidents on one screen (0 tab clicks!) → click Tab 2 only when checking model version/deployment gap or replaying synthetic scenarios.
14. **Proposed controls:** Primary: `Tab 1 | Tab 2`, Model selector (`ea-0.1.0 | ea-sim-0.1.0`), Scenario replay selector, Clickable incident/Anomaly Detection link. Secondary: `Artifact specs` Disclosure, `Open Performance Evaluation` (for full synthetic benchmarks).
15. **Expected usability benefits:** Reduces **6 tabs → 2 tabs (-67%)**, **13 visualizations → 4 visualizations (-69%)**, eliminates ~15 repetitive disclaimers and academic/hackathon clutter, puts the live score + trend on Screen 1 without clicking tabs.
16. **Risks:** `torqva_edge_ai_page.test.jsx` explicitly asserts all 6 tab titles, `eai-judges` having 9 steps, `eai-features`, `eai-roc`, `eai-waveform`, `eai-resources` (`3000/3000`), and `.eai-share` count = 3; clean test alignment required upon user approval.

---

## 5. Master Chart & Visualization Audit Across Pages 1–9

Across all 9 pages, TORQVA renders **30+ charts/meters/heatmaps**. Auditing the question answered by each reveals 8 genuinely valuable primary visuals, 5 useful specialist visuals, and **11 redundant or visually misleading charts**:

| Page | Visualization | Question Answered | Verdict |
|---|---|---|---|
| P1, P4, P5 | `DiagnosticTimeline` (`charts.jsx:153`) | Chronological order of incident / decision / investigation events | **REMOVAL CANDIDATE** — plots discrete events as a stepped line chart over `i % 2` / `i % 3` arbitrary lanes (`"not a measurement"`), duplicating clean lists right beside it. |
| P1 | `Analysis readiness` segmented bar (`coordinator.jsx:292`) | Fraction of diagnostic stages available | **SIMPLIFY/REMOVE** — duplicates the 8-node `Lifecycle` strip and fraction text directly above it. |
| P2 | `TimeSeriesChart` (Score / Signal trajectory) | Is the anomaly score crossing its calibrated threshold over time? | **KEEP (Primary)** — move above fold. |
| P2 (Sim) | Legacy `C1ScoreCard` (`diagnose.jsx:123`, log ratio) | Anomaly severity ÷ threshold (log scale) | **REMOVAL CANDIDATE** — conflicts visually (`log` ratio vs linear `d²`) with Page 2's main chart. |
| P2 | `Deviation Heatmap` (`±6σ`) & `Signal contributions` bars | Which channels deviated when, and which dominate `Σz²`? | **KEEP (Primary)** — complementary snapshot vs temporal heatmap. |
| P2 | `Sensor correlation matrix` (`12×12 Heatmap`) | Pairwise linear Pearson `r` | **ADVANCED** — too dense (144 cells) for default view. |
| P3 | `TimeSeriesChart` (Forecast + Conformal Band + Limit) | Expected signal trajectory & uncertainty vs warning limit | **KEEP (Primary)** — move above fold. |
| P3 | `Predictive risk & horizon Heatmap` | Signal-by-horizon proximity (`predicted / limit`) | **KEEP (Secondary overview)** — compact multi-signal scan. |
| P3 | `What-If Scenario` `TimeSeriesChart` & `CounterfactualLab` `TrendLines` | Hypothetical trajectory differences | **MERGE -> Scenario Explorer** (consolidate under 1 explorer instead of two separate What-Ifs + Page 4 duplicate). |
| P3 | `EdgeEvidence` `Sparkline` (`variant="trend"`) | Unrelated acoustic score context | **REMOVAL CANDIDATE** (from Page 3) — explicitly unused in forecasts. |
| P3 (Sim) | Legacy `MiniResponse` (`predict.jsx:155`) & `ResponseChart` (`analysis.jsx:127`) | 3-horizon response per RPM target | **MERGE / REPLACE** — unify into Scenario Explorer with working signal switcher. |
| P4 | `comparison_matrix` `Heatmap` (`[0–1]` normalized weights) | Ranking score decomposition per option | **ADVANCED** — engineer-only weight matrix. |
| P4 | `evidence_heatmap` (`ActionRecommendationsPage.jsx:808`) | Provenance + anomaly `z` + horizon coverage in one `[0–1.5]` Viridis grid | **REMOVAL CANDIDATE** — **mathematically misleading** (mixes incompatible units on 1 color scale); duplicates per-option evidence lists. |
| P4 | `rc4-tradeoff-viz` (`ActionRecommendationsPage.jsx:922`) | Expected thermal delta per option | **REMOVAL CANDIDATE** — uses `Math.abs()` (erases cooling vs heating direction) and omits uncertainty bands from bars. |
| P5 | `FaultKnowledgeGraph` (5-col `1120×380` SVG) | End-to-end anomaly → measurement → evidence → hypothesis → check graph | **ADVANCED** — visually cramped/truncated; overlaps with cleaner Evidence Matrix + Deep Dive; lacks keyboard node focus. |
| P5 | `Hypothesis vs. Evidence Channel Matrix` (`Heatmap`) | Cross-hypothesis support/contradiction/missing by independent channel | **KEEP (Primary)** — swap priority above SVG Graph. |
| P6 | `Pre vs Post vs Reference` `TimeSeriesChart` | Did post-intervention telemetry enter healthy reference band? | **KEEP (Primary)** — core verification plot. |
| P6 | `Recovery evidence matrix` (`Heatmap`) | Normalized heuristic transformation of `baRows` table | **REMOVAL CANDIDATE** — converts real °C/A/rpm units right above it into clamped `[-1, +1]` scores. |
| P6 | `Rolling stability` `TimeSeriesChart` | Post-intervention segment medians ± MAD | **ADVANCED** — overlaps Chart #1 for same signal. |
| P7 | `Evidence qualification funnel` (`BenchmarkChart`) | Session attrition across qualification gates | **KEEP (Primary)** — clearest overview visual on Page 7. |
| P7 | `Recording classes` & `Operating context` `BenchmarkChart`s | 2–3 category counts | **SIMPLIFY/REMOVE** — replace `Operating context` 2-bar `ChartShell` with simple inline ratio bar; drop redundant `Recording classes`. |
| P7 | `Task eligibility` (`Heatmap`) | Binary `{0,1}` eligibility across sessions × 5 tasks | **REMOVAL CANDIDATE** — misuses continuous `viridis` gradient on booleans, truncates 22-char session names, capped at 14 rows, duplicates table below. |
| P7 | `Holdout false-alarm rate` (`BenchmarkChart`) | Challenger vs Champion FAR | **SIMPLIFY (Fix scale)** — currently scales `[0, 1]` via `Math.max(1, ...)` so `0.012` vs `0.050` render as invisible slivers! |
| P8 | `ConfusionMatrix` (Detector & Recovery, `viridis`) | TP/FN/FP/TN counts | **KEEP (Fix coloring)** — color diagonal hits vs off-diagonal errors instead of `viridis` max-count shading; disambiguate Actual/Predicted axis labels. |
| P8 | `Layer & Reference Ablation` `BenchmarkChart`s (`science`) | Variant recall/specificity bars | **ADVANCED / SIMPLIFY** — data tables right below give exact CI intervals cleanly. |
| P9 | `ScoreMeter` & `Normalised anomaly score` `LineChart` | Instant & historical unfamiliarity vs `1.0` + state bands + abstentions | **KEEP (Primary)** — fold RPM into hover tooltip, remove redundant separate `Speed` SVG & `Detection timeline` strip. |
| P9 | `14 band energies` (`BandChart`, Sim) | Which frequency bands shifted from healthy baseline | **KEEP (Sim signal diagnostics)** |
| P9 | Sim `Waveform` (`SignalTab`), static `Training curve` (`ModelTab`), `ROC`/`PR`/`Confusion` (`EvaluationTab`), `Vibration RMS` (`ScenariosTab`), Phys `Energy by band` (`SignalTab` -> duplicates Live Monitor) | Static paper plots / synthetic waveform / duplicate Live Monitor | **REMOVAL CANDIDATES** (or move `Evaluation` comparisons to Page 8 Benchmark suite). |

---

## 6. Live 11-Task Workflow Audit Summary

Executed live against `http://localhost:5173` (`workflow_audit.mjs`, Simulation fault scenario `imbalance` stepped 16s at `1440×900`):

1. **Check overall motor health** (`Overview` → `Diagnostic Workflow`): `Overview` (`1,413 px`, `16` buttons) is clean; clicking `Diagnostic Workflow` explodes into **`4,654 px` (`104` buttons, `1,225` words)** repeating the exact headline/situation in `ConclusionBanner` and `Current situation`.
2. **Analyze an anomaly** (`Anomaly Detection`): `4,635 px`, **`181` buttons**, `1,397` words; first chart starts at **`1,156 px` (below fold)** due to `JourneyBar` + `DepthHint` + `ConclusionBanner` + `WorkspaceSection` + 4 KPIs; legacy `C1` disclosure injects conflicting hypothesis/score tabs.
3. **Review a prediction** (`Failure Prediction`): `3,874 px`; first chart at **`1,282 px` (below fold)**; Simulation A/B/C candidate selection requires scrolling `~3,000 px` down and opening **2 nested disclosures** (`c2-pipeline-disclosure` → `c2-candidates-disclosure`).
4. **Investigate a possible cause** (`Diagnostic Investigation`): **`5,686 px` (`6.3` screens, `1,737` words)**; 5 redundant panels explain hypotheses; logging a field observation requires switching to Tab 3; active tests embed a nested `<PageHead>` in Tab 4's disclosure.
5. **Compare recommended actions** (`Action Recommendations`): `5,097 px`, **`47` pills**, **`8` KPI tiles**, first visual at `3,317 px`; clicking ranked options triggers POST writes; Simulation approval queue sits buried in bottom disclosure with separate receipts.
6. **Verify recovery** (`Recovery Verification`): `4,760 px`, **`37` pills**; pre/post/ref chart starts at `1,339 px`; normalized heatmap duplicates `baRows` right above it; Tab 2 renders a raw 360px JSON `<pre>`; `"Level 1/2/3"` appears for both depth and time horizons.
7. **Select suitable learning data** (`Continuous Intelligence`): Simulation opens on **`Simulation attestation`** (nested `PageHead`, **8 KPI tiles**); finding session qualification requires clicking Tab 2 (`Evidence`, **`5,155 px` (`5.7` screens, `94` buttons, `1,239` words)**) where binary heatmap truncates session IDs.
8. **Understand model readiness** (`Continuous Intelligence` vs `Edge Neural AI`): User must reconcile **three separate model registries** (`MDL-SIM-*` in Page 7 header, `v1` in `Simulation attestation`, `ea-0.1.0`/`ea-sim-0.1.0` in `EdgeEvidence` below tabs AND Page 9 `Model` tab).
9. **Evaluate scientific performance** (`Performance Evaluation`): Simulation opens on **`Simulation benchmark`** with **12 tabs (9 outer + 3 inner), 10 KPI tiles** from two unrelated endpoints; core `Summary` + `Benchmark laboratory` + `Reports` are split across tabs `1`, `6`, and `8`; clicking older runs in `Benchmark history` fails to load them (`picked` bug).
10. **Inspect acoustic neural evidence** (`Edge Neural AI`): Live `Score` sits on Tab 1 (`Overview`), `Score Trend` & corroboration sit on Tab 3 (`Neural anomaly`), and `EdgeEvidence` already mirrors this across Pages 1–8—requiring unnecessary tab switching on Page 9.
11. **Understand Edge AI deployment status** (`Edge Neural AI` `Model` / `Evaluation` tabs): Burdened by `"compiled into firmware"` vs `"Not physically deployed"` cognitive tension, while burying `"ESP32-S3 runtime: Not measured on hardware"` on Tab 5 (`Evaluation`, `3,547 px`) below ROC/PR curves and parity accumulator tables.

---

## 7. Consolidated Classification Matrix (Actionable Cross-Page Summary)

*(Every entry cites exact file/lines; `Priority`: **P0** = Immediate high-impact simplification, **P1** = Structural consolidation, **P2** = Secondary polish/technical debt.)*

| Page | Existing Element | Problem | Classification | Proposed Destination / Change | Reason | Functionality Impact | Priority |
|---|---|---|---|---|---|---|---|
| All 1–9 | `Beginner \| Operator \| Engineer` toggle + `DepthHint` (`IntelligenceWorkspace.jsx:385–396` & 9 page files) | Splits state across 9 `localStorage` keys, copies JSX branches, adds chrome without simplifying vocabulary, collides with Recovery "Level 1/2/3" | **REMOVAL CANDIDATE / SIMPLIFY** | Remove 3-way selector & `DepthHint`; keep one Operator default + collapsed `<Disclosure summary="Advanced technical details">` | Eliminates segmented chrome & code duplication while keeping all engineer data 1 click away | All Engineer data preserved in `Advanced Details`; removes `torqva.*.level` persona switching | **P0** |
| All 1–9 | `RelatedPagesBar` (`IntelligenceWorkspace.jsx:471–518`) & redundant card nav buttons (`3–4` per page) | Competes with Sidebar + `JourneyBar` + `ConclusionBanner` CTA | **REMOVAL CANDIDATE / SIMPLIFY** | Remove `RelatedPagesBar` and redundant inline jump buttons (`View anomaly/forecast/investigate`); keep single contextual Next-Step CTA in `ConclusionBanner` | Stops multi-link clutter while preserving `useAnalysisContext` continuity cleanly | All routes stay 1 click away in Sidebar/`JourneyBar` | **P1** |
| All 1–9 | `ChartGuide` bars (`IntelligenceWorkspace.jsx:287–347`) | 20+ multi-sentence horizontal drawers beneath charts repeat subtitles and disclaimers | **SIMPLIFY** | Convert into compact `?` `TermHelp` popover in chart header (keep `"Explain chart"` Copilot hook) | Reclaims 50–90px beneath every visualization | Guidance & Copilot trigger remain 1 click away | **P1** |
| All 1–9 | `WorkspaceSection` outer titles wrapping `Card`s | Double headers (`h3` + summary right outside `Card` with identical title/sub) | **SIMPLIFY** | Remove `WorkspaceSection` wrappers around self-titled `Card`s; attach `TermHelp` directly to `Card` header | Cuts visual noise and vertical spacing | Zero functional loss | **P1** |
| Pages 1,3,4,7,8 | `EdgeEvidence` (`EdgeEvidence.jsx`) variants `panel` (P1), `trend` (P3), `chip` (P4), `models` (P7), `evaluation` (P8) | Repeats disclaimers/incidents/models/tables on pages where acoustic neural output is unrelated or duplicates Page 9 | **REMOVAL CANDIDATE / MOVE** | Remove from P1, P3, P4, P7, P8 (Page 9 owns acoustic neural); compact to 1-line advisory pill on P2, P5, P6 | Stops unrelated sparklines & 8-page polling fan-out | Full Edge AI remains authoritative on Page 9 | **P0–P1** |
| P1–P6 | Duplicate narrative synthesis cards (`Current situation` prose, `Why might this be happening?`, `Did the corrective intervention work?`) + `ConditionBadge` + 4-tile `StatGrid`s | Verbatim repeat of `ConclusionBanner` (`what`/`why`/`next`/`overall.label`) right above & below KPI strips | **MERGE / REMOVAL CANDIDATE** | Merge verdict/label/key numbers into 1 compact `ConclusionBanner` (+ 2–3 non-redundant metrics); delete verbatim narrative cards | Cuts ~350–500px above the fold across P1–P6 | Puts primary charts/workspaces above the fold on 900px screens | **P0** |
| P1 | `ActiveTests` embedding `WorkflowPage` (`coordinator.jsx:732–745`) | Embeds a 10-step active motor-test app with predictions/auth/recovery inside a passive page | **MOVE / REMOVAL CANDIDATE** | Unmount `WorkflowPage` from Page 1; route active testing strictly via `Diagnostic Investigation` | Restores P1 passive boundary & cuts 560+ LOC from coordinator | Active simulation test workflow lives on Page 5 | **P0** |
| P1, P4, P5 | `DiagnosticTimeline` step-lane chart (`charts.jsx:153`) | Plots discrete categorical events on arbitrary `0/1/2` lanes (`"not a measurement"`) | **REMOVAL CANDIDATE** | Delete chart; keep filterable chronological event lists/tables | Stops showing visually deceptive zigzag line charts | Events & Copilot triggers stay in lists | **P0** |
| P1 & P2 | Overlapping Incident/Historical selectors (`HistorySection` `L640–729` vs `IncidentWorkspace` `L501`; P1 `Historical diagnosis` vs P2 `an2-hist`) | Two incident tables on Page 1; two session replay tools on Pages 1 & 2 | **MERGE / MOVE** | Merge P1 incident filter into `IncidentWorkspace`; unify historical anomaly replay on Page 2 | Single authoritative place for each task | Zero lost search/replay functionality | **P1** |
| P2 (Sim) | `simExtra` (`simulation/diagnose.jsx:107–150`: `Hypotheses`, `C1ScoreCard`, `C1TimelineCard`) | Steals Page 5's hypothesis ranking & injects conflicting log-ratio score chart | **REMOVAL CANDIDATE / MOVE** | Remove `simExtra` from Page 2 (keep fault hypotheses on Page 5) | Makes Page 2 mode-symmetric and removes dual score scales | Simulation hypotheses/tests already on Page 5 | **P0** |
| P2 | `Correlation matrix` (`12×12`), `Recurrence`, `Sensor availability & detector_meta` | Dense 144-cell matrix + redundant chips/limitations clutter primary detection canvas | **ADVANCED** | Move inside one collapsed `Advanced statistical & model details` `<Disclosure>` | Keeps default Page 2 focused on Score, Deviation Heatmap, Contributions, Anomalies, Reference | Preserved 1 click away | **P1** |
| P3 (Sim) | Legacy `PredictionsPage` (`analysis.jsx:90–158`) inside `c2-pipeline-disclosure` + dead state in `predict.jsx:50–126` | Duplicates candidate comparison, `ResponseChart`, and verification; hides Sim candidate A/B/C 3,000px down | **REMOVAL CANDIDATE / MOVE** | Delete embedded `PredictionsPage` & dead code; promote `Action Candidates` + `CounterfactualLab` into `Scenario Explorer` tabs | Removes nested `<details>` recursion & unifies What-If/Candidate comparison | Faster Sim candidate selection | **P0** |
| P3 | `horizon` `useEffect` reset (`FailurePredictionPage.jsx:126–142`) + `c2-model-warning` placement (`L858`) | Clicking horizon wipes UI to loading & races `load()` vs `generateNow()`; model warning buried below charts | **SIMPLIFY / MOVE** | Keep existing state visible while `generateNow` updates; show 1-line model caveat in top banner | Eliminates flicker race and puts safety boundary up front | Clean horizon switching | **P0** |
| P3 | `verificationGrid` + `Historical backtest` | Three large evaluation tables permanently expanded push height past 3,800px | **ADVANCED** | Group into one collapsed/tabbed `Verification & Backtesting` disclosure | Keeps default focus on forward risk & crossing warnings | All accuracy/MAE/skill tables preserved | **P1** |
| P4 | `evidence_heatmap` (`L808`), `rc4-tradeoff-viz` (`L922`), duplicate `rc4-wf` form (`L855`) | Mixed-unit heatmap, unsigned `Math.abs` thermal bars, subset of Page 3's What-If form | **REMOVAL CANDIDATE** | Delete `evidence_heatmap`, `rc4-tradeoff-viz`, and `rc4-wf` form; show signed ΔTemp badge/table linking to Page 3 Studio | Eliminates misleading graphics & cross-page form duplication | Page 3 owns What-If; ranked list keeps ΔTemp | **P0** |
| P4 | `rc4-decide-box` cross-page links (`L732–734`) & `selectRec` POST side-effect (`L243–248`) | Misclick hazard beside `Reject`; browsing options fires POST writes | **SIMPLIFY** | Remove nav links from decision action row; stop firing mutating POST on browse select (or commit on decision) | Safer, faster option comparison | Clean decision UX | **P0** |
| P4 (Sim) | `c3-sim-executor-disclosure` (`intervene.jsx:156–245`: 2nd decision queue, `InterventionsPage`, `ReceiptsPanel`) | Disconnected 2nd decision/history/receipts system buried at bottom of Page 4 | **MERGE / MOVE** | Surface `ApprovalCard` + `wb.selection` review as top-level Sim tab (`Approvals & Simulator Execution`); unify receipts | Ends dual decision systems & fixes `wb.selection` vs `AnalysisContext` split | Both manual log & Sim approval reachable cleanly | **P0** |
| P5 | `FaultKnowledgeGraph` 5-col SVG (`L87–376, 840`) + `Available analytical methods` | Truncates labels at 22 chars, overlaps edges, no keyboard focus on nodes/edges; duplicates cleaner `Evidence Matrix` | **ADVANCED** | Swap priority: promote `Evidence Matrix` beside Hypotheses list; move `FaultKnowledgeGraph` & `Methods` into `Advanced Details` | Drastically lowers visual clutter above fold | Graph & accessible table stay available in disclosure | **P1** |
| P5 (Sim) | Nested `SimTestsPage` (`tests.jsx:204–340`, 2nd `<PageHead>`, 3 inner tabs, nested `TestsPage`) & Phys disabled `Experiments` tab | Page-inside-a-page recursion in Sim; empty "disabled" alert tab in Physical | **MERGE / REMOVAL CANDIDATE** | Hide `Experiments` tab completely in Physical mode; flatten Sim experiment runner without nested `PageHead` or `StatGrid` | Clean mode symmetry & 0 nested headers | Full Sim diagnostic experiments preserved | **P0** |
| P5 | `Page 6 Handover Preview` (`L1324–1330`) & `methodPick` header `<select>` (`L664`) | Exposes internal schema IDs and algorithm picker in primary header | **ADVANCED** | Move `methodPick` into Investigation options / Advanced; fold handover state into `ConclusionBanner` | Cleaner top toolbar | Auto-mode works cleanly; manual algorithm still selectable | **P1** |
| P6 | `Recovery evidence matrix` Heatmap (`L719–824`), `Report <pre>` JSON tab (`L1054–1074`), `Custom window` inputs (`L523–560`) | Normalized duplicate of `baRows`; unreadable 360px JSON dump; niche window inputs in operator chart bar; auto-POST on intervention `<select>` (`L378`) | **REMOVAL CANDIDATE / ADVANCED / SIMPLIFY** | Delete Heatmap & `<pre>` tab (keep header `Export` menu); move Custom Window, Rolling Stability MAD, `n_eff` table, Predicted-vs-Actual, & Page 7 Handover to `Advanced Details`; stop auto-POST on `<select>` change | Cuts scroll in half; real units replace heuristic colors | All statistical rigor preserved in `Advanced Details` | **P0–P1** |
| P6 (Sim) | `Legacy Simulator Recovery Outcomes` (`assurance.jsx:209–256`, 2nd `<PageHead>`) | Page-inside-a-page duplication | **MERGE / SIMPLIFY** | Extract `IncidentStory` (Ground truth vs diagnosis vs outcome) cleanly into `History` tab; drop duplicate `PageHead` & duplicate criteria cards | Zero duplicate headers | Preserves simulation ground-truth comparison | **P1** |
| P7 | Default `'legacy'` Sim tab (`Simulation attestation`), nested `PageHead`s (`assurance.jsx:265`, `honest.jsx:183`), disconnected `/attestation/*` vs `/continuous/*` | 2 `PageHead`s, 8 `StatTile`s, conflicting active reference models (`None` vs `v1`) | **MERGE / SIMPLIFY** | Default to `Overview & Drift` in BOTH modes; strip nested `PageHead` & inner `StatGrid`; unify into 4 clear tabs + add `ConfirmButton` on `Activate`/`Rollback` + fix hardcoded `"6 stationary"` text (`L119`) | Single coherent mental model & safe governance clicks | Preserves attestation & continuous pipelines | **P0** |
| P7 | Binary `Task eligibility` `Heatmap` (`viridis`), `Recording classes` chart, `Drift` stub (`Forecast calibration Page 3`), RAG Knowledge admin | Misused continuous color scale on `{0,1}` + 22-char ID truncation; redundant 2-bar charts; internal RAG admin tab | **REMOVAL CANDIDATE / MERGE / ADVANCED** | Delete binary heatmap & `Recording classes` chart; merge `Drift` + inline familiarity ratio onto `Overview`; merge `Training` + `Models`; move RAG Knowledge & `split_manifest` to `Advanced` | Cuts `7` tabs → `4` (or `3` + `Attestation`); removes visual bugs | Full qualification & drift monitoring preserved | **P0–P1** |
| P8 | **12 tabs** (`Motor & link`, `System & Copilot`, `PhysicalEvaluationHonest`, `Reports`, `Scientific detail`, nested `legacy` tabs) + broken `picked` (`L108`) + wrong `HW` badge (`L184`) | Mixes dev CI soak/LLM tests (`40s` `soak_smoke`, `psutil`) & duplicate telemetry tables with scientific evaluation; broken run picker | **REMOVAL CANDIDATE / MOVE / MERGE** | Consolidate into **4 tabs** (`Summary & Failures`, `Module Benchmarks`, `Benchmark Runner`, `[Sim] Legacy Archive`); remove `Motor & link`, `PhysicalEvaluationHonest`, `System & Copilot`, & `Reports` tab; wire `api.evaluationRunGet` for `picked`; fix `ConfusionMatrix` hit/error colors & hardcoded `"6 stationary"` | Turns a 12-tab developer dump into a clear evaluation tool | Preserves all scientific benchmarks & exports | **P0** |
| P9 | **6 Tabs**, **13 Visualizations**, `JUDGE_STEPS` (`ScenariosTab:13`), 23-row `Feature schema`, static `Training curve`, `ROC/PR/Confusion`, Phys `ShareBar`, `frozen_spec_sha256`, `edgeModel` double fetch | Academic validation + judge pitch deck mixed into live acoustic monitor; fragments `"ESP32-S3 or laptop?"` across 5 spots; auto-opens technical pitch in Beginner | **MERGE / MOVE / REMOVAL CANDIDATE** | Collapse **6 tabs → 2** (`Live Monitor & Trend`, `Model, Hardware & Replay`); put `"ESP32-S3 vs Laptop + Trust"` in 1 crisp banner; fold RPM into score tooltip; delete judge deck, static curve, 23-row table, Phys duplicate `ShareBar`, & `SHA-256`; move full benchmarks to Page 8; fix `version` mode-sync & `'on the ESP32-S3'` unit bug | Cuts tabs `-67%`, charts `-69%`, puts live score + trend on Screen 1 | Keeps live monitor, Sim 14-band view, hardware boundary, & replay intact | **P0** |
| Shell | `NAV_GROUPS` (`TorqvaApp.jsx:39–75`) & 3 disconnected stores (`AnalysisContext`, `wb`, `JourneyBar`) | `tests` & `interventions` inverted vs `JourneyBar`; `recovery` isolated in `Intelligence`; stale `AnalysisContext` after sim restart | **SIMPLIFY / FIX** | Align `NAV_GROUPS` to exact causal sequence (`workflow -> diagnostics -> tests -> predictions -> interventions -> recovery`); call `resetAnalysisContext('SIMULATION')` on mode/sim reset; unify `wb.selection` | Navigation & active incident/action state agree everywhere | Zero broken cross-page continuity | **P0** |

---

## 8. Proposed Simplified Layouts (Pages 1–9, Actual Functionality Only)

*(Every layout below uses only existing backend endpoints and functional controls—zero invented features—while replacing `DepthHint` + 3-way `LEVELS` + redundant narrative cards + `EdgeEvidence` bloat with one clear default Engineering Workspace and collapsed `Advanced Details`.)*

### Page 1: Diagnostic Workflow (`workflow`)
```text
[PageHead] Diagnostic Workflow                          [Last: 12s ago] [Analyze now]
[ConclusionBanner] Condition headline | What + Why | Reliability (mode, X/Y stages) | Next [Open ->]
+-----------------------------------------+ +-----------------------------------------+
| Important Findings (5 specialist rows)  | | Recommended Next Steps (action CTAs)    |
+-----------------------------------------+ +-----------------------------------------+
[Incident Workspace (Filter: Open / All | Search)]
  [Incident List]  | [Selected Incident Detail: Summary, Evidence, Notes Form, Close/Export]
> Advanced Details (Live Measurements Table · Event Log · 8-Stage Lifecycle Status)
```

### Page 2: Anomaly Detection (`diagnostics`)
```text
[PageHead] Anomaly Detection                             [Analyze now] [Export JSON] [Ask Copilot]
[ConclusionBanner] Status headline | Summary | Mode + Sensor Coverage + Reference State | Next
[3-Stat Strip]  Multivariate Score (d²/thr)  |  Active Anomalies (N)  |  Operating Regime & Grace
[TimeSeriesChart] Score vs Threshold / Signal Trajectory (Tabs + Selector)              [? Guide]
+-----------------------------------------+ +-----------------------------------------+
| Sensor Deviation Heatmap (±6σ)          | | Ranked Signal Deviation Contributions   |
+-----------------------------------------+ +-----------------------------------------+
[Active Anomalies List + Selected Evidence + Ack]  |  [Reference vs Observed Signal Table]
[1-Line Advisory] Edge neural score: 0.49x (Host, Sim) -> [Open Edge Neural AI]
> Historical Session Anomaly Analysis (Session Picker -> Trajectory + Signature Table)
> Advanced Statistical & Model Details (12×12 Correlation Heatmap · Recurrence · Detector Meta)
```

### Page 3: Diagnostic Investigation (`tests`)
```text
[PageHead] Diagnostic Investigation                      [Investigate Now] [Export] [Ask Copilot]
[ConclusionBanner] Case ID + Leading Hypothesis | Evidence Summary | Bayesian Honesty | Missing Checks
+-----------------------------------------+ +-----------------------------------------+
| Competing Hypotheses (Ranked List)      | | Hypothesis × Channel Evidence Matrix    |
| (#1 Imbalance, score bar, +sup/-con/?)  | | (PuOr Heatmap: Current..Operator)       |
+-----------------------------------------+ +-----------------------------------------+
+-----------------------------------------+ +-----------------------------------------+
| Selected Hypothesis Detail              | | Next Checks & Log Inspection Form       |
| (Support/Contradict/Missing + Confirm)  | | (Discriminating Checks + Note Logger)   |
+-----------------------------------------+ +-----------------------------------------+
[Tabs (only 2–3)] History & Similar Cases  |  [Sim only] Simulation Diagnostic Experiments
> Advanced Investigation Details (5-Col Fault Knowledge Graph · Analytical Methods · Algo Picker)
```

### Page 4: Failure Prediction (`predictions`)
```text
[PageHead] Failure Prediction      Horizon: [10s|30s|60s|5m|15m]  [Generate] [Export] [Ask Copilot]
[ConclusionBanner] Predictive Status | Trajectory + Sim Disclaimer | RUL Unsupported & Coverage | Next
+--------------------------------------------------+ +--------------------------------+
| Primary Trajectory TimeSeriesChart               | | Predictive Warnings List       |
| [Signal Tabs] (Observed + Forecast Band + Limit) | | (Crossing ETA + Limit + Note)  |
+--------------------------------------------------+ +--------------------------------+
[Predictive Risk & Horizon Heatmap (Signals × Horizons × Warning Limit Ratio)]
[Scenario Explorer (Tabs)]  What-If Curves & Table  |  [Sim only] Action Candidates (A/B/C) & Sim Branches
> Verification & Backtesting (Predicted vs Actual · Signal MAE/Skill Table · Session Backtest)
```

### Page 5: Action Recommendations (`interventions`)
```text
[PageHead] Action Recommendations                       [Refresh] [Export CSV/JSON] [Ask Copilot]
[ConclusionBanner] #1 Priority Action | Rationale | Calibration & Passive/Sim Boundary | [Verify Recovery]
[Tabs in Sim (single page in Phys)] [Recommended Actions & Log] | [[Sim] Approvals & Execution] | [History & Receipts]
+-----------------------------------------+ +-----------------------------------------+
| Ranked Options List                     | | Selected Option Detail & Evidence       |
| (#1..N, Applicability Pill, Signed Δ°C) | | (Why #1, Support/Missing, Accept/Defer/Reject)
+-----------------------------------------+ +-----------------------------------------+
[Record Intervention & Prepare Recovery Handover Form]
> Advanced Scoring Details (Criterion Breakdown Weights Table · Comparison Matrix Heatmap)
```

### Page 6: Recovery Verification (`recovery`)
```text
[PageHead] Recovery Verification   [Intervention v] [Verify Recovery] [Export Menu v] [Ask Copilot]
[ConclusionBanner] Verdict Pill | Assessment | Stages: [Immediate | Sustained | Long-term] | Next
+--------------------------------------------------+ +--------------------------------+
| Before, After & Reference TimeSeriesChart        | | Fault-Specific Criteria List   |
| [Signal Tabs] (Pre vs Post vs Reference Band)    | | (Pass/Fail/Unavailable + Info) |
+--------------------------------------------------+ +--------------------------------+
[Before vs After Signal Comparison Table (Real Units: °C, A, rpm, g & % Reference Gap Closure)]
[Tabs] Recovery History & Timeline (+ [Sim] Incident Ground-Truth Story)
> Advanced Statistical Details (Rolling Stability MAD Chart · n_eff/Lag-1 Table · Custom Window · PvA · P7 Contract)
```

### Page 7: Continuous Intelligence (`learning`)
```text
[PageHead] Continuous Intelligence                                       [Refresh] [Ask Copilot]
[ConclusionBanner] Readiness Headline | Learning State | Provenance & Dynamic Session Count | Next
[4-Tile KPI Strip] Learning Readiness | Qualifying Recordings | Active Reference | Drift (PSI)
[Tabs (4 clean tabs — Overview default in ALL modes)]:
  1. Overview & Drift (What Learned + Qualification Funnel + Drift/Familiarity Strip + > Future Prereqs)
  2. Qualifying Evidence (Filterable Recordings Table with Eligible/Blocked + Click-Why + Recovery Handovers)
  3. Datasets & Models (Build/Train -> Champion Comparison -> Confirm-Gated Activate/Rollback + > Manifest/Shadow)
  4. Reference Attestation (Clean Attestation & Warm-Up Capture — ZERO duplicate PageHead or KPI grid)
```

### Page 8: Performance Evaluation (`evaluation`)
```text
[PageHead] Performance Evaluation              [Run selector v] [Export Run v] [Ask Copilot]
[ConclusionBanner] Headline | Synthetic Benchmark Scope | Physical Accuracy Status | [Run Benchmark]
[4-Tile KPI Strip] Latest Run | Anomaly Recall vs Fixed | Forecast Skill | Physical Accuracy (Unavailable)
[Tabs (4 clean tabs — Summary default in ALL modes)]:
  1. Summary & Failures (TORQVA vs Fixed Limits + Not Evaluated + Missed/False-Alarm Case Table)
  2. Module Benchmarks (Anomaly Matrices [hit/error colors], Forecast MAE/Skill, Acoustic, Rec, Inv, Recovery + > Ablations & Dev CI Checks)
  3. Benchmark Runner (Grouped Suites: Core Diagnostic Engines vs System Checks + Seed + Fixed Run History)
  4. [Sim optional] Legacy Regression Archive (Flat view — ZERO duplicate alert banners or inner 6-KPI grid)
```

### Page 9: Edge Neural AI (`edgeai`)
```text
[PageHead] Edge Neural AI                                    [SourceBadge: Simulated input, host model]
[Trust & Execution Banner] Where it ran (Host vs ESP32-S3) | Score & State | Trust Boundary | [Open Anomaly Detection]
[Tabs (2 clean tabs)]:
  1. Live Monitor & Trend:
     [Current Window Card: ScoreMeter + Quality + Latency (fixed unit!)] | [Corroboration & Audio Summary Card]
     [Normalised Anomaly Score Trend (Threshold 1.0, Bands, Abstention Gaps, RPM inside Tooltip)]
     [Sim only] [14 Frequency Band Energies vs Healthy Reference] + (> Synthesised FFT Spectrum)
  2. Model, Hardware & Replay:
     [Model Picker (ea-0.1.0 / ea-sim-0.1.0) & Hardware Deployment Status ("Not running on ESP32-S3", FW RAM/Flash)]
     [Synthetic Scenario Replay selector + Replay Chart]
     > Technical Artifact Specs (449 params, 736 B INT8, Gemm/ReLU, Integrity Notes)
```

---

## 9. Removal Candidates Summary (Requiring Explicit User Approval)

No code will be deleted until approved. Summarized removal candidates with highest complexity-reduction payoff:

1. **Global Chrome & Controls:** `Beginner | Operator | Engineer` 3-way selector + `DepthHint` across Pages 1–9; `RelatedPagesBar` footer nav bars across Pages 1–9; redundant `ConditionBadge` / `ProvBadge` repeats when `ConclusionBanner` is visible; verbose `ChartGuide` boxes (convert to compact `?` header popovers).
2. **Duplicate Narrative Synthesis Cards:** Page 1 `Current situation` duplicate `what`/`why`/`next`; Page 5 `"Why might this be happening?"` card (`inv5-summary-what`); Page 6 `"Did the corrective intervention work?"` card (`rec6-summary-what`).
3. **Embedded Legacy / Page-Inside-a-Page Bloat:**
   - Page 1: Embedded `ActiveTests` (`WorkflowPage` 10-step app), `IntelligenceSummary` duplicate cards, `Historical diagnosis` (if unified on Page 2).
   - Page 2: Simulation `simExtra` (`Hypotheses`, `C1ScoreCard`, `C1TimelineCard`).
   - Page 3: Legacy `PredictionsPage` inside `c2-pipeline-disclosure` + dead code in `predict.jsx:50–126`.
   - Page 4: Duplicate `rc4-wf` What-If form & `InterventionsPage` / `ReceiptsPanel` split (unify cleanly).
   - Page 5: Disabled Physical `Experiments` tab & nested `PageHead`/`StatGrid`/`TestsPage` inside `SimTestsPage`.
   - Page 6: Nested `PageHead` inside `Legacy Simulator Recovery Outcomes`, raw JSON `<pre>` `Report` tab (`Sections A–G`).
   - Pages 7 & 8: Nested `<PageHead>`s & inner `StatGrid`s inside `Simulation attestation`, `PhysicalReferencesHonest`, `PhysicalEvaluationHonest`, and `Simulation benchmark`; duplicate `Motor & link` tab on Page 8; developer `System & Copilot` tab (if relocated or gated behind a system/developer view).
4. **Cross-Page `EdgeEvidence` Repeats:** Panel/chip/trend/models/evaluation embeds on Pages 1, 3, 4, 7, 8 (and compact to 1-line link on Pages 2, 5, 6).
5. **Redundant or Misleading Visualizations:** `DiagnosticTimeline` step-lane chart (Pages 1, 4, 5), `evidence_heatmap` & unsigned `rc4-tradeoff-viz` (Page 4), `Recovery evidence matrix` Heatmap (Page 6), `Task eligibility` binary `viridis` Heatmap & `Recording classes` chart (Page 7), and Page 9's `JUDGE_STEPS` walkthrough, static `Training curve`, `Waveform`, `ROC`/`PR`/`Confusion` paper curves, 23-row z-score normalizer table, `frozen_spec_sha256`, `Vibration RMS` scenario chart, and Phys `Energy by band` duplicate.

---

## 10. Phased Implementation Strategy & Remaining Limitations

### Recommended Implementation Order (Post-Approval)
1. **Phase A (Shell, State & Chrome Cleanup — Highest UX ROI):** Fix `NAV_GROUPS` causal ordering (`workflow -> diagnostics -> tests -> predictions -> interventions -> recovery`), wire `resetAnalysisContext` on mode/simulation reset, remove `DepthHint` + 9 `LEVELS` toggles (replacing with single Operator workspace + collapsible `Advanced Details`), convert `ChartGuide` to header `?` popovers, trim `RelatedPagesBar` & redundant `EdgeEvidence` panels.
2. **Phase B (De-Stack Page 1–6 Top-of-Page & Merge Legacy Workbenches):** Merge duplicate narrative cards into compact `ConclusionBanner`s so primary charts sit above the fold on 900px screens; flatten Simulation `predict.jsx` / `intervene.jsx` / `tests.jsx` / `assurance.jsx` nested disclosures and duplicate `<PageHead>`s; delete broken/misleading charts (`DiagnosticTimeline`, `evidence_heatmap`, `rc4-tradeoff-viz`, `Recovery evidence matrix`, `simExtra` `C1ScoreCard`); fix Page 3 horizon race and Page 4 `selectRec` silent POST.
3. **Phase C (Clean Up Pages 7–9 + Align Tests):** Fix Page 7/8 hardcoded `"6 stationary"` text and Page 8 broken `picked` run loader; consolidate Page 7 (`7` → `4` tabs), Page 8 (`12` → `4` tabs), Page 9 (`6` → `2` tabs, fix `version` mode-sync, `edge_max_total_ms` unit, double `edgeModel` fetch); migrate affected assertions across Vitest test suites (`torqva_app.test.jsx`, `torqva_*_page.test.jsx`, `torqva_workbench.test.jsx`, `torqva_c2c4.test.jsx`, `torqva_attestation.test.jsx`).

### Remaining System Limitations (Independent of UI Audit)
- **Physical Calibration Gap:** Physical reference learning, Bayesian fault priors, conformal forecast coverage, and physical Edge Neural AI runtime verification remain uncalibrated until real driven physical recordings and raw acoustic bench runs exist. Simplifying the UI **must preserve these explicit provenance boundaries** (`SIMULATED` vs `MEASURED`, `HOST` vs `ESP32-S3`, RUL unsupported) clearly without burying them under 15 repetitive disclaimers.
- **Test Harness Coupling:** Approximately 12 Vitest test files assert specific legacy testids (`an2-level-engineer`, `inv5-level-engineer`, `rec6-heatmap`, `eai-judges`, `c2-pipeline-disclosure`, etc.). Removing or consolidating any marked `REMOVAL CANDIDATE` requires coordinated test updates after user approval.
