# Early ML Readiness Assessment (`P04a`, `P06a`, `P07b`, `P08a`)

> **READ-ONLY ASSESSMENT — NO DATASETS ACQUIRED, NO MODELS INSTALLED, NO MESSAGES SENT.**
> Date: `2027-01-01` (Week 3 Friday — **`23` calendar days before the `2027-01-24` end-of-W6 `NegGrad+` hard deadline**).
> Published base: `ebf4673197acddeffc289f7bd9cd32b5b2193ac8` (`ml/early-ml/HANDOVER.md`: `0/7` items started/handed over; `ml/early-ml/.venv` and `pyproject.toml` do not exist yet).

[ML 1 · Nehal](README.md) · [Early ML handover](../../ml/early-ml/HANDOVER.md) · [Month-01 draft](month-01-checkpoint-draft.md)

---

## 1. Repository Inventory Verified Directly (`2027-01-01`)

- `ml/early-ml/`: contains **only** `HANDOVER.md` and `7` blank `handover.yaml.example` forms (`split`, `embeddings`, `twin`, `neggrad`, `output-check`, `scrub`, `rep-probe`). Zero Python code, tests, configs, or `pyproject.toml`.
- `ml/models/` (ML 2, `@mridul-afk`): contains **only** `4` short planned READMEs (`data`, `tier1`, `tier2-lora`, `checks`, `465–527 B` each). Zero owner-tagging rule, zero dataset card, zero split generator, zero trainable-head architecture, zero seed list.
- `ml/unlearning/` (ML 3, `@Navistha`): contains **only** `5` short planned READMEs (`methods`, `worker`, `mediator`, `ladder-study`, `gate`, `466–499 B` each). Zero method interface signature, zero `NegGrad+` hyperparameters (`alpha`/ascent weight, LR, epochs, stopping rule), zero Tier-1 input fixture.
- `contracts/`: `07-unlearn-request.schema.json` and `07a-unlearn-result.schema.json` exist as drafts (control-plane message shapes — **not** Python function signatures for ML training or unlearning methods).
- `docs/ml2/README.md` & `docs/ml3/README.md`: short role overviews; no interface specs.

## 2. Dependency and Implementation Readiness Table

| Item (week, receiver) | Required upstream inputs | Available now | Missing / blocking | Can proceed independently? | Current status |
| --- | --- | --- | --- | --- | --- |
| **`P04a` — Seeded Yelp split** (`W2`, → ML 2 `ml/models/data/`) | Authorized academic Yelp dataset & version/license; ML 2 owner-tagging scheme; deterministic split strategy (train/test/retain/forget fractions, user-level grouping) | `split/handover.yaml.example`; invariants documented (`retain ∩ forget = ∅`, `retain ∪ forget = train`, `test ∩ train = ∅`); `ml/early-ml` ownership agreed (per-folder env decision) | Owner-tagging rule (`B06`, ML 2); lawful dataset access, version & license (`B09`, ML 2 / team); `ml/early-ml/pyproject.toml` (not yet created) | **Partial only:** synthetic-fixture split validator & unit tests can be designed against a proposed format, but **real split generation cannot run** without dataset + tagging rule | **Blocked** (overdue from W2) |
| **`P06a` — Frozen embedding cache** (`W3`, → ML 2 `shared/ml1/` + `registry/ml1/`) | ML 2-approved encoder model/revision/preprocessing (candidate `gtr-t5-base` per `P08b`, **not** formally confirmed for `P06a`), final `P04a` split IDs, `ml/early-ml` CPU PyTorch env | `embeddings/handover.yaml.example`; `registry/ml1/artifact.yaml.example`; Mac M4 CPU (last published reading `13.35 GiB` free in `ML1-040`, fluctuates) | `P04a` split (`B06`/`B09`); ML 2 model/revision/max-len/pooling/normalization sign-off (`B06`); `ml/early-ml` `pyproject.toml` + `torch` install (~`0.5–1 GiB` disk check needed) | **No for real cache** (blocked on `P04a` + model sign-off). Schema/metadata manifest draft only | **Blocked** |
| **`P07b` — Retain-only twin pipeline** (`W5`, → ML 2 `ml/models/tier1/`) | ML 2-approved trainable head architecture, optimizer/loss, hyperparameters, evaluation metric, `≥5` agreed seeds, `P04a` split + `P06a` embedding cache | `twin/handover.yaml.example`; `ml/models/tier1/README.md` (`≥5` seeds noted) | Trainable head interface & training recipe (`B06`, ML 2); `P04a` & `P06a` artifacts; ML 2 shard-assignment agreement with ML 3 | **No for Tier-1 training.** Only tiny synthetic-tensor skeleton if an interface proposal is drafted first | **Blocked** |
| **`P08a` — `NegGrad+` unlearning** (**`W6` hard deadline `2027-01-24`**, → ML 3 `ml/unlearning/methods/`) | ML 3 common method interface (signature, inputs/outputs, model-copy immutability contract), loss/ascent weight `alpha` sweep convention, retain/forget dataloaders, Tier-1 checkpoint (`P07b`) for pilot, `ml/early-ml` CPU PyTorch env | `neggrad/handover.yaml.example`; `ml/unlearning/methods/README.md` mentions `retain-set fine-tuning`, `NegGrad+ or SCRUB`, `SISA`, `full retraining` through a common interface; `23` days remaining | **ML 3 common method interface (`B06`, not defined in repo)**; reference `NegGrad+` paper/equation spec & `alpha` range; ML 2 Tier-1 checkpoint/head (`P07b`) for actual Tier-1 pilot; `ml/early-ml` env setup | **Limited independent prep:** reading the primary `NegGrad+` paper and implementing an **isolated pure-PyTorch synthetic-tensor algorithm prototype** with sign/endpoint/finite/immutability tests **is technically possible once authorized**, **NOT** final ML 3 integration or Tier-1 pilot | **Not started — AT RISK** |

## 3. Threat Assessment: `2027-01-24` `NegGrad+` Hard Deadline (`P08a`)

**Risk level: HIGH (schedule-critical cascade).**

1. **Missing upstream interface (`B06`, ML 3):** `ml/unlearning/methods/` contains zero function signature, input/output schema, or config convention. Writing production integration code now would require guessing ML 3's interface (disallowed by ML 1 engineering rules).
2. **Upstream ML 2 cascade (`P04a → P06a → P07b → P08a`):** Running an *actual Tier-1 pilot* of `NegGrad+` requires a trained Tier-1 checkpoint (`P07b`), which requires frozen embeddings (`P06a`), which requires the seeded Yelp split (`P04a`), which has been **blocked since `2026-12-24` (overdue from W2)**.
3. **Environment & disk budget:** `ml/early-ml/.venv` (CPU PyTorch) does not exist yet; last published host disk readings were `10.28 GiB` free post-`C2` (`ML1-039`) and `13.35 GiB` free read-only (`ML1-040`, `Docker.raw` `12.68 GiB`), so PyTorch installation must be budgeted carefully alongside future Dify pulls without unapproved installs or cleanups.
4. **Calendar buffer:** Between `2027-01-01` and `2027-01-24` are **`23` calendar days** (overlapping W4 Month-1 gate `2027-01-04`–`2027-01-10` and W5 Dify/RAGFlow host check). Even if interfaces arrive during W4, `P04a + P06a + P07b + P08a` plus receiver review (`@Navistha`) cannot safely compress into 1–2 weeks if delayed past **early W4 (`2027-01-06`–`2027-01-08`)**.

## 4. Recommended Non-Intrusive Next Actions (Owner Executes — Zero Messages Sent Here)

- **For Nehal to decide / ask personally (do NOT invent answers):**
  1. **To ML 3 (`@Navistha`):** Confirm the minimal Python interface for `ml/unlearning/methods/` (input model/loaders/config/return metrics, immutability rule, `alpha`/ascent conventions, and whether a synthetic-tensor prototype counts if `P07b` lags past W5).
  2. **To ML 2 (`@mridul-afk`):** Confirm owner-tagging rule, lawful Yelp dataset version/access (`B09`), approved frozen encoder revision/preprocessing (`P06a`), and trainable-head/seed spec (`P07b`).
- **What can proceed cleanly inside ML 1 scope with zero `B06`/`B09` blocker (when authorized):**
  - **`P08b`** (Week 6 assigned deliverable, **independent** of ML 2/ML 3 and Open WebUI disclosure hold): local `gtr-t5-base` OpenAI-compatible `/v1/embeddings` wrapper (not started here).
  - **Conditional `P08a` synthetic fallback:** Only if `B06` remains open past early W4 and Nehal approves creating `ml/early-ml/pyproject.toml` (CPU PyTorch), build a clearly labeled **synthetic-tensor `NegGrad+` core** with a configurable adapter boundary so ML 3 review and interface mapping happen cleanly once specs land.
