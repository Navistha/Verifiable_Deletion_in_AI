# ML1 Offline Pilot Infrastructure (P05F3–F7 v4)

[ML 1 · Nehal](../../../docs/ml1/README.md) · [Apps-audit project](../README.md) · [Preservation (P05F1)](../preservation/README.md) · [Preparation (P05F2)](../preparation/README.md) · [Matched protocol](../../../docs/ml1/open-webui-matched-deletion-protocol.md) · [Native deletion study](../../../docs/ml1/open-webui-native-deletion-study.md)

Offline, Python 3.11 standard-library-only calibration, evaluation, simulated orchestration, and reporting helpers completing the non-live engineering pipeline for the Open WebUI matched deletion pilot (consolidated round-3 correction batch, `schema_version: 4`).

> **OFFLINE / SYNTHETIC ONLY — NO LIVE EXECUTION.** Zero Docker or Compose commands, zero HTTP requests, zero real volumes or `shared/ml1/` access, zero live deletion execution, and zero writes to `survival.csv` or `experiments/ml1/`. All schemas (`ml1-p05-calibration`, `ml1-p05-evaluation`, `ml1-p05-simulation`, `ml1-p05-report`, all `schema_version: 4`) are internal ML1 formats — NOT shared Contract 5 or Contract 6.

## Connected pipeline architecture (`F1 -> F2 -> F3 -> F5/F6 -> F4 -> F7`)

| Stage | Module | Format (`v4`) | Key responsibility & reused components |
| --- | --- | --- | --- |
| **F1** (published `6c9fef3`) | `../preservation/` | `ml1-fs-manifest` / `comparison` v2 | Streaming manifests, PAX/`ustar` archive validation, root metadata & immutability |
| **F2** (v2 + shared validator) | `../preparation/` | `ml1-p05f2a-preparation` v2 | Identity, strict Compose allowlist, sequential storage gates, `ObservationProvenance`, shared `prep_qualify.validate_preparation_report`, `PreparationStateMachine` (`resource_status`), `build_real_f2_prep_report` |
| **F3** Calibration | `calibration.py` | `ml1-p05-calibration` v4 | `MonotonicRecorder`, fail-closed `CalibrationSample.completed: bool = False`, required `completed`/`interrupted` flags in `assess_timing_comparability`, `provenance_ref` required for `"measured"` samples, `validate_calibration_report` |
| **F4** Evaluation | `evaluation.py` | `ml1-p05-evaluation` v4 | Fail-closed `delete_outcome: str \| None = "unknown"` default (`not_submitted`/`unknown` never grant attribution or CI eligibility), shared **`validate_evaluation_record(record)`**, single-target role cardinality, cross-bundle `canary_map` + optional `expected_registry`, distinct `run_id`/`observation_id`, direct `T0` check, downgrade-only origin, strict nested type guards, `H1`–`H5` |
| **F5/F6** Simulation | `orchestration.py` | `ml1-p05-simulation` v4 | Reuses `pq.validate_preparation_report` + `cal.validate_calibration_report`, fail-closed `SimulatedBranchAdapter` defaults (`source_unchanged_at_end=False`, `delete_response=SimulatedDeleteResponse("unknown", 0.0)`), `validate_control_gate`, all 8 interrupt stages, forced synthetic origin, `resource_lifecycle` |
| **F7** Reporting | `reporting.py` | `ml1-p05-report` v4 | Reuses **`evaluation.validate_evaluation_record(item)`** (rejects stale/contradictory reports into `rejected_inputs`, never into counts or CI denominators; distinguishes legitimate negatives from invalid records), `app_version` homogeneity, `run_id`/`observation_id`/`d1 branch_instance_id` reuse detection, content-vs-observation `d1` check, shared-seed CI suppression, asymptotic Wilson score 95% CI (`ml1Wilson1927Score`, 36-run design unchanged) |

## Preparation & calibration handoff contracts (`orchestration.py`)

- **Preparation handoff:** Reuses `preparation.prep_qualify.validate_preparation_report(prep_report, expected_pair_id=pair_id)`. Validates top-level `format`, `schema_version`, `section`, `status == STATUS_READY`, `exit_code == 0` (strict int), `execution_authorized is False`, `commands_executed == []`, `application_equivalence_established is False`, empty `findings`/`reasons`, all `12` verdict booleans, `identity`, all `4` `provenance.stages`, **both** `control` & `treatment` branch reports, `compose` + nested single-branch Compose reports, and `storage` + `measured_values`/`policy_estimates` numeric coherence. Any missing, failed, malformed, or contradictory nested field stops with `final_state="invalidated_pair"` and `delete_call_count == 0`.
- **Calibration handoff (`timing_mode`):**
  - `"qualified_workflow"` (default): requires a valid F3 `calibration_report` passing `cal.validate_calibration_report(..., w_obs_s=w_obs_s, t_settle_min_s=t_settle_min_s, delta_max_s=delta_max_s, allow_synthetic_candidates=True)`. Synthetic candidates stay permanently flagged `calibration_is_real: False`, `timing_source: "synthetic_calibration_candidates"`, `evidence_origin: "synthetic"`.
  - `"explicit_synthetic_demo"`: permits omitting `calibration_report` for synthetic demos while setting `qualified_integrated_workflow: False`, `calibration_validated: False`, `calibration_is_real: False`, and `timing_source: "explicit_synthetic_demo_parameters"`.

## Evidence origin non-promotion contract

- `evidence_origin` values: `"synthetic" | "measured" | "mixed" | "unknown"`.
- Omitted or unrecognized origin ALWAYS resolves to `"unknown"` — never `"measured"`.
- `forced_evidence_origin` in `evaluation.evaluate_matched_pair` allows conservative downgrades (`"synthetic"`, `"unknown"`) **only**. Passing `"measured"` (or any other value) records `unsupported_origin_override_promotion` and coerces `origin = "unknown"`, `statistically_eligible = False`, `not_experimental_results = True`.
- Unverified `"measured"` declarations without explicit `measured_provenance` (`source_kind`, `evidence_ref`, `capture_utc`, 64-hex `manifest_sha256`) downgrade to `"unknown"` in `evaluation.py`, and `"measured"` samples without `provenance_ref` are rejected in `calibration.py`.
- `reporting.aggregate_evaluations` reconciles top-level `evidence_origin`, `synthetic_only`, `not_experimental_results`, `measured_provenance_verified`, and `statistical_unit.evidence_origin`; any contradiction downgrades to `"unknown"` / `"mixed"` and blocks inferential pooling.

## Unit of analysis, independence & shared-seed rules (`reporting.py`)

| Scenario | Distinction / policy | Reporting outcome |
| --- | --- | --- |
| **Independent experimental replicates** | Distinct `pair_id`, `evidence_bundle_id`, `run_ids.{t0,c1,d1}`, `observation_ids`, `branch_instance_ids.d1`, `baseline_seed_id`, and `(replicate_id, app_id, app_version, deletion_path_id, condition_id)` | Accepted; eligible for Wilson score 95% CI when homogeneous & `n >= min_n` |
| **Renamed `pair_id` / reused bundle, `run_id`, `observation_id`, or `d1 branch_instance_id`** | Duplicate observation of one resource (pseudoreplication) | Rejected into `rejected_inputs` (never enters denominator) |
| **Identical `d1` `snapshot_id` WITHOUT distinct `branch_instance_ids.d1`** | Content hash repeats without proof of distinct treatment branches | Descriptive counts kept; CI suppressed (`independence_unverified_reused_d1_snapshot`) |
| **Identical `d1` `snapshot_id` WITH distinct `run_ids`, `observation_ids`, and `branch_instance_ids.d1`** | Content equality alone is NOT treated as duplication — independently observed branches may coincidentally share identical bytes | Accepted as distinct observations |
| **Shared `baseline_seed_id`** | Dependent on a shared baseline/seed; neither automatically discarded nor treated as i.i.d. | Descriptive summaries retained; naive i.i.d. Wilson CI suppressed (`shared_baseline_seed_dependence_ci_suppressed`) |
| **Different `app_id`, `app_version`, `deletion_path_id`, or `condition_id`** | Heterogeneous experimental conditions | Pooling refused (`heterogeneous_conditions_not_poolable`, incl. `mixed_app_versions`) |

**36-run design note (`3 apps × 4 paths × 3 repeats`, unchanged):** `DEFAULT_MIN_INDEPENDENT_UNITS_FOR_CI = 5` is a project-specific engineering safeguard against single-pilot or small-repeat over-precision — NOT a universal statistical validity theorem. Each homogeneous cell in the approved 36-run matrix has `n=3 < 5`, so `reporting.py` deliberately suppresses cell-level CIs and refuses cross-cell pooling. Cell-level intervals require `>= 5` independent units per homogeneous cell or an explicitly pre-registered hierarchical/clustered analysis outside this helper. Interval terminology: **asymptotic Wilson score 95% CI** (`ml1Wilson1927Score`, DOI `10.1080/01621459.1927.10502953`, bibliographic metadata verified only — full article text not read; `is_exact_binomial: False`).

## Evaluation verdict separation & `H1`–`H5` truth table

| Condition | `evidence_valid` | `control_valid` | `treatment_accepted` | `pair_valid_for_attribution` | `statistically_eligible` | Outcome |
| --- | :---: | :---: | :---: | :---: | :---: | --- |
| Clean complete pair (`accepted`, `timing_matched=True`, distinct IDs, valid `T0` & `C1`) | `True` | `True` | `True` | `True` | `True` | `valid_comparable`; `H1`–`H5` evaluated (`H4` requires `H1 == "supported"`) |
| Legitimate incomplete `D1` (`coverage_complete_in_scope=False`, `basis="unavailable"`, `exit_code=4`, `snapshot_id` omitted) | `True` | `True` | `True` | `True` | `False` | `partially_inconclusive`; store-scoped contrasts preserved |
| Cross-bundle canary mismatch, extra target role, duplicate `run_id`, malformed nested dict/list/bool, or `forced_evidence_origin="measured"` | `False` | varies | varies | `False` | `False` | `invalidated_pair`; no positive attribution |
| Non-populated `T0`, broken/partial `C1`, row drop, or omitted `t0_qualified`/`source_immutability_ok`/`clones_verified` | varies | `False` | varies | `False` | `False` | `invalid_control`; `orchestration.py` stops with `delete_call_count == 0` |
| `delete_outcome="rejected"` (`401`/`404`) | `True` | `True` | `False` | `False` | `False` | `non_attributable_treatment_rejected` (descriptive contrast kept) |
| `delete_outcome` in `("uncertain", "partial_ambiguous", "unknown")` or omitted / `None` | `True` | `True` | `False` | `False` | `False` | `inconclusive_delete_outcome` (`inconclusive_treatment_uncertain` / `inconclusive_treatment_unknown`; descriptive contrast kept) |
| `delete_outcome="not_submitted"` | `True` | `True` | `False` | `False` | `False` | `delete_not_submitted_no_treatment` (`non_attributable_no_treatment`; descriptive contrast kept) |
| Stale/contradictory evaluation record passed to `reporting.py` | fails `validate_evaluation_record` | — | — | — | — | Rejected into `rejected_inputs` (`contradictory_evaluation_record`); excluded from counts & CI denominators |
| Any negative-control hit (`other_artifacts`, liar summary, or `cache_audit.status="contaminated"`) | `False` | varies | varies | `False` | `False` | `contaminated` |

`confirmed_over_deletion` on `H5` requires structured `over_deletion_evidence` (`replicated_control_clean=True`, `source_handler_linked=True`, `export_defect_ruled_out=True`, non-empty `evidence_ref`).

## Native scanner fields vs supplemental Step-F / synthetic fields

- **Native (`ml1-scan-evidence` v2, published `36c2fb6`):** `summary.{format,schema_version,run_id,exit_code,snapshot_id,snapshot_identity_basis,snapshot_kind,snapshot_changed_during_scan,coverage_complete_in_scope,store_policies,negative_control_status,negative_control_clean,negative_control_hits}`, `observations.{format,schema_version,run_id,observations[]}`, `details.{format,schema_version,run_id}`.
- **Supplemental (Step-F audit or synthetic):** `details.hot_journal_present`, `details.webui_db_row_counts`, `details.uploads_files`, `details.ownership_mappings_ok`, `details.chroma_components`, `cache_audit`, `bundle.{evidence_origin,synthetic_only,not_experimental_results,observation_id,branch_instance_id}`, `statistical_unit_meta`.

## Run tests & mutation audit (offline, stdlib only)

```sh
python3.11 -W error -m unittest discover -s ml/apps-audit/pilot -v
```

- **Local results:** `11/11` tests in `test_pilot.py` (`25` preparation; **`458` total** across all `8` ML1 suites) passing with `-W error` on Python `3.11.15` and `3.13.7` (macOS arm64).
- **Mutation audit (`20` v4 scratch-copy mutations run with `python3.11 -B` across `calibration.py`, `evaluation.py`, `orchestration.py`, and `reporting.py`):** **`16/20` killed** (`V4_M01`–`V4_M08` all killed), `0` setup errors. Four survivors (`V4_M09`, `V4_M10`, `V4_M11`, `V4_M14`) are genuinely cross-checked defense-in-depth guards inside `validate_evaluation_record()` where companion checks (`overall_status` recomputation, `invalidation_reasons` parity, and `statistically_eligible` recomputation) still reject the same tampered records. Earlier v3 checks retained `27/28` (`V3_M02` equivalent) and F2A core `18/19` (`M07` equivalent).

## Limitations & unverified runtime assumptions

- Synthetic fixtures and fake clocks only — zero measured deletion outcomes, real calibration values, or `survival.csv` rows exist.
- Live Docker orchestration, real `DELETE /api/v1/files/{id}` adapter, `chromadb 1.5.9` API cross-check, HNSW binary decoding (`P09`), full-text read of `ml1Wilson1927Score`, independent URL verification of `ml1GNUTarPOSIX`, and Linux `3.12.16` re-check of v4 remain pending.
- **`runtime_calibrate.py`** (+ `test_runtime_calibrate.py`, `12` offline tests including both historical and fresh CSV reproduction) executes non-deletion timing calibration cycles strictly on disposable clones (hard-refusing baseline `ml1-open-webui`/`8310` and forbidding `DELETE`/`PUT`/`PATCH`), feeding measured `CalibrationSample` instances into `calibration.py`. Historical R2 (`experiments/ml1/open-webui-p05f-r1-r2-001/run.yaml`, `ML1-035`, `ML1-036`) used the pre-`channel_webhook` revision (`dcc292c2...2049`, `5/6` HC=`15 s` fallback) and remains `partially_evidenced_historical_insufficient_for_strict_freeze`. Published hardened v2 (`af5cf85`) executed across five fresh clones (`experiments/ml1/open-webui-p05f-fcal-001/run.yaml`, `ML1-037`, `4f1040c`, `5/5` `strictly_eligible_v2_measured`, zero `DELETE`).
- **`timing_policy.py`** (+ `test_timing_policy.py`, `4` tests) builds and validates derived R3 timing freeze reports (`ml1-p05-timing-policy` **v1** and **v2**) without modifying `calibration.py` or weakening `validate_calibration_report()`. Enforces exact parity on all four parameters (`W_obs_s`, `t_settle_min_s`, `delta_max_s`, `http_timeout_s`), preserves `observed_startup_healthcheck_max_s` verbatim, labels `configured_steady_state_healthcheck_s` as `configured_not_measured`, and rejects synthetic sources for frozen measured policies. **v2 (`build_derived_timing_policy_v2`)** additionally separates `numeric_consistency_tol_s` (`0.001 s`, timestamp arithmetic / early-stop / `t_settle_min_s` / `delta_max_s` skew checks) from `scheduling_tolerance_s` (bounded `<= 0.25 s` and strictly `< min(delta_max_s, t_settle_min_s)`), recording `supersedes_policy_id`, `supersedes_policy_sha256`, monotonic sleep benchmark provenance, and `retroactively_qualifies_prior_runs: false`.
- **`runtime_control.py`** (+ `test_runtime_control.py`, `6` tests) executes live non-deletion Branch `C` strictly on a fresh clone (refusing baseline, `cal1`/`cal2`, `fcal1`–`fcal5`, **and historical `ml1-open-webui-p05f-c` / `ml1-open-webui-p05f-c_data`**), enforcing the frozen derived policy (`v1` or `v2`, recording `policy_schema_version`, `policy_id`, `policy_sha256`, `numeric_consistency_tol_s`, `scheduling_tolerance_s`, and `scheduling_oversleep_exceeded` for `v2`) and zero-`DELETE`/`PUT`/`PATCH` allowlist, refusing synthetic policy/bundles, adapting on-disk registry docs via `expected_registry_from_doc()`, and invoking unmodified `evaluation.validate_control_gate()`. Executed runs:
  - Historical `experiments/ml1/open-webui-p05f-r3-control-001/run.yaml` (`ML1-038`, published `ac365aa`, `v1`, `0 DELETE`; **storage** `control_valid=true`, **matched-pair timing** ineligible — `window_exceeded=true` at `0.001 s` `SimClock` tolerance preserved verbatim; external review reproduced `timing_unmatched` against an ideal `40.0 s` synthetic treatment at both `0.001 s` and `0.1 s`; retained as descriptive storage evidence excluded from the primary matched timing comparison).
  - Prospective `v2` timing policy & replacement control: `experiments/ml1/open-webui-p05f-r3-control-002/` (see `ML1-039`).
- **v2 timing policy integration (`calibration.py`, `evaluation.py`, `orchestration.py`, `reporting.py`):** Legacy `v1` timing records remain interpreted under exact single-`clock_tolerance_s` semantics (never silently upgraded). `v2` records distinguish (1) timestamp numerical consistency (`numeric_consistency_tol_s`), (2) ordinary OS wake scheduling overshoot (`scheduling_deviation_s`, `scheduling_tolerance_s`), (3) **action-completion deadline horizon (`action_deadline_exceeded`: `t_req_end + t_settle_min_s <= t_deadline + numeric_consistency_tol_s`, `v2.1-strict-action-deadline` — NEVER extended by `scheduling_tolerance_s`)**, (4) minimum settling (`t_settle_min_s`, checked against `numeric_consistency_tol_s`), and (5) inter-branch skew (`delta_max_s`, checked against `numeric_consistency_tol_s` — never widened). `assess_timing_comparability()` rejects mixed policy versions (`mixed_policy_version`), `policy_id`/`policy_sha256`/tolerance mismatches, early stopping, action-deadline exceedance (e.g. `25.05 s` + `15 s` settle vs `40 s` deadline even when `sched_tol=0.1 s`), excessive wake oversleep, and insufficient settling. `validate_evaluation_record()` validates `v2` matched records strictly using `numeric_consistency_tol_s`, and `reporting.aggregate_evaluations()` refuses pooling across mixed timing policy versions/IDs (`mixed_timing_policies_refused`).
- **`runtime_treatment.py`** (+ `test_runtime_treatment.py`, `12` tests across `4` test classes covering disabled-by-default refusal, forbidden baseline/cal/`C1`/`C2` targets, strict loopback/port/file-ID allowlist, wrong ownership, single-shot `200`/`401`/`404`/`400`/`500`/timeout/malformed-`200` classification, slow `DELETE` `25.05 s` timing rejection, `OOMKilled`/startup/mid-`DELETE` crash handling, `18` contradictory execution-record mutations, `reporting.py` bypass rejections, published `C2` binding + arbitrary/tampered-control rejection + reusable custom `ControlBindingSpec`, cross-process `subprocess` duplicate refusal + concurrent `fcntl.flock` contention + intent-recorded-before-`DELETE` + `reconcile_attempt()` no-retry + zero-secret ledger permissions + fail-closed state-dir/corrupt/symlink checks, and `307` redirect refusal): offline-prepared live single-`DELETE` Branch `D` adapter **DISABLED by default** (`execution_enabled=False`, requires explicit `owner_authorization_token`, matching `authorized_pair_id`, exact `"target"` `authorized_target_file_id`, and an explicit private `0700` `attempt_state_dir` outside tracked repository paths). Acquires non-blocking exclusive `fcntl.flock` locks per `pair_id` and per `volume_name`, persists fsynced `O_CREAT|O_EXCL|O_NOFOLLOW` `0600` claims pre-startup and `intent_recorded` **strictly before** sending `DELETE` via `runtime_calibrate._default_opener()` (no proxies, no `3xx` redirects), stores zero secrets/tokens/emails/passwords/file IDs, never permits retrying sent or uncertain mutations even after `reconcile_attempt()`, binds primary R3 pairing to published `C2` via `load_published_r3_c2_binding()` with independent `calibration._check_branch_timing_coherence()` validation, runs `validate_treatment_execution_record()` before attribution/reporting, never promotes synthetic bundles to `"measured"`, and never writes `survival.csv`.
- **Execution/reconciliation guards (`evaluation.py`, `reporting.py`):** optional `execution_record_valid`, `execution_record_errors`, and `reconciliation_required` parameters on `evaluate_matched_pair()` fail closed (`evidence_valid=False`, `overall_status="invalidated_pair"`, `statistically_eligible=False`, all hypotheses `"inconclusive"`) while preserving honest observed `delete_outcome`; `validate_evaluation_record()` rejects contradictory `execution_record_valid`/`reconciliation_required` flags and missing `v2` `policy_id`, and `aggregate_evaluations()` blocks both via `validate_evaluation_record()` plus defense-in-depth checks.
- **Experiment-evidence binding (`ExperimentEvidenceBinding`, `BranchEvidenceExpectation`, `load_published_r3_baseline_and_c2_refs()`, `ML1-042`):** `evaluate_and_report_treatment_pair()` **requires** an explicit, independently constructed `ExperimentEvidenceBinding` (never derived from candidate bundles), passes `expected_run_id` into `validate_treatment_execution_record()`, detects swapped `control`/`treatment` bundles, blocks `open-webui-p05f-r3-c-001`/`-scan` in any role, verifies optional on-disk attempt ledger parity when `attempt_state_dir` is supplied, and passes `evidence_binding_valid`/`evidence_binding_errors`/`evidence_binding_summary` into `evaluation.py` (+ `reused_treatment_execution_run_id_pseudoreplication` in `reporting.py`).

### Experiment-Evidence Binding Methods Table (`runtime_treatment.py`, `ML1-042`)

| Bound element | Source of truth (independent) | Legitimate separation allowed | Published `R1`/`C2` availability | Mismatch / missing verdict |
| --- | --- | --- | --- | --- |
| Pair & treatment execution ID | Experiment plan (`pair_id`, `treatment_execution_run_id`) | Distinct from `treatment.scan_run_id` | New at live Step `F` | `invalidated_pair` (`exec_run_id_mismatch` / `binding_exec_run_id_mismatch`) |
| Control execution ID | Published `C2` (`open-webui-p05f-r3-c-002`) or custom `ControlBindingSpec` | Distinct from `control.scan_run_id` | Published (`C2/run.yaml`) | `invalidated_pair`; `C1` always refused |
| `T0` baseline identity | `R1` `run.yaml` (`open-webui-p05f-r1-t0`, `t0_snapshot_id`, `t0_archive_sha256`, `MANIFEST.sha256`) | Scan ID differs from archive/manifest IDs | Published (`R1` & `C2` `run.yaml`) | `invalidated_pair` (`bundle_*_mismatch`) |
| Control & treatment scans / swaps | `BranchEvidenceExpectation.{role,scan_run_id,snapshot_id}` | `summary.run_id` may differ from execution ID | `c2_snapshot_id` & `C2` `MANIFEST.sha256` published; **`c2_scan_run_id` & `c2_scan/MANIFEST.sha256` private only** | `swapped_evidence_bundle` / `bundle_scan_run_id_mismatch` / `bundle_is_historical_c1` |
| Supplemental observation / instance IDs | Step-F wrapper (`observation_id`, `branch_instance_id`) | Pairwise distinct across `T0`/`C`/`D` | **Not emitted by scanner v0 (`36c2fb6`);** required when `allow_synthetic=False` | `invalidated_pair` / `binding_measured_field_missing` |
| Canary registry & target | Canonical SHA-256 (`canonical_registry_sha256()`) + `expected_target_canary_id` | Registry file private; SHA-256 checked | Target ID internal | `binding_registry_sha256_mismatch` / `exec_target_canary_id_mismatch` |
| Frozen timing policy | `timing-freeze-v2.json` (`policy_id`, `policy_sha256`) | N/A (exact parity) | Published (`a09484ed...36bf`) | `invalidated_pair` / `control_or_policy_provenance_invalid` |
| Attempt ledger parity | Optional `attempt_state_dir` read-back (`_verify_exec_against_attempt_ledger()`) | Zero secrets in ledger | Created at live Step `F` | `attempt_ledger_mismatch:*` / `exec_attempt_key_mismatch` |
| Statistical unit metadata | `expected_replicate_id`, `expected_evidence_bundle_id`, seed/app/version/path/condition | Checked against `statistical_unit_meta` | Assigned per run | `statistical_unit_mismatch:*`; duplicate exec ID blocked in `reporting.py` |

- **Synthetic disk-space assumption:** `test_runtime_treatment.py` explicitly stubs `rt.shutil.disk_usage` (`12.0 GiB` free; plus negative `4.9 GiB` refusal tests) without altering production `HARD_FLOOR_GIB = 5.0`. `test_runtime_calibrate.py` and `test_runtime_control.py` still use real `shutil.disk_usage(tmp_dir)` and expect `>= 5.0 GiB` free on `TMPDIR`.
- **v3 test totals (published `9e72d91`, offline, `-B -W error`):** `144+59+152+22+25+21+36+53 = 512 OK` on both Python `3.11.15`/`3.13.7` (local) and `3.11.18`/`3.13.18` (CI `52935173460`).

## Single-read byte-verified measured-evidence integration (`measured_evidence.py`, `M1`–`M6`, `ML1-043`)

Uncommitted hardening on `9e72d91` closing all six trust-boundary gaps identified prior to live Step `F`:

| Component / change | Gap(s) closed | Behaviour |
| --- | --- | --- |
| `measured_evidence.py` (`load_and_verify_scan_dir`, `verify_parent_manifest_inventory`, `read_verified_json_once`) | `M1`, `M2`, `M6` | External `expected_parent_manifest_sha256` and `expected_scan_manifest_sha256` pins required separately; `O_NOFOLLOW` + bounded buffer + SHA-256-before-parse + duplicate-JSON-key rejection; rejects symlinks, unsafe paths, duplicate entries, and uncovered files in scan & parent dirs (outside explicit exclusions). |
| `measured_evidence.py` (`verify_large_file_stream`, `_normalize_cache_audit`, `_validate_control_execution_record`) | `M3` | Streams multi-hundred-MB/multi-GB archives in `1 MiB` chunks; loads supplemental JSONs, cache audits, and control/treatment execution records from manifest-verified bytes; preserves `files_sha256=None`/`symlinks=None` honestly on historical summaries (`cache_per_file_map_unavailable_historical_summary`); refuses contradictory `clean` + nonzero hits (`marker_hits` or `raw_hits_by_kind`); rejects older `R1/cache-audit.json` schema (`clean_and_hash_verified`) rather than silently relaxing enums. |
| `measured_evidence.py` (`load_verified_branch_evidence`, `load_and_evaluate_measured_pair`) | `M4` | Public branch loader returns deep-immutable `MappingProxyType` + `tuple` views. Combined evaluator snapshots caller metadata via strict JSON round-trip, parses verified buffers into fresh private local objects within the atomic scope (no caller-reachable mutable bundle boundary), and returns strictly JSON-serializable output. |
| `runtime_treatment.py` (`DEFAULT_LIVE_ATTEMPT_LEDGER_DIR_REL`, `validate_attempt_state_dir(..., create=False)`) | `M5` | Defines git-ignored `shared/ml1/open-webui/p05f-r3-attempt-ledger` (NOT created), makes `attempt_state_dir` and `require_attempt_ledger=True` mandatory when `allow_synthetic=False`, and prevents read-only evaluation from creating missing directories. |
| `runtime_control.py` (`build_measured_scan_bundle`) | `M1`, `M2` | Hardened with `O_NOFOLLOW`, bounded single-read verify-before-parse, strict manifest syntax, duplicate-JSON-key rejection, uncovered/symlink refusal, and optional external `expected_scan_manifest_sha256`. |

### `M4` boundary alternatives considered

| Option | Design | Verdict & reason |
| --- | --- | --- |
| A. Pass `MappingProxyType` + `tuple` directly into `evaluation.py` | Freeze everywhere including internal evaluator input | **Rejected:** breaks existing `isinstance(..., list)`, `!= []`, and `json.dumps` contracts in reviewed `evaluation.py`/`runtime_treatment.py`. |
| B. Separate loader returning mutable dicts | Caller loads bundle dicts, then passes them to evaluator | **Rejected:** re-opens the exact post-verification in-memory dict mutation gap (`M4`). |
| C. **Deep-immutable public loader + combined atomic `load_and_evaluate_measured_pair()`** | Public `load_verified_branch_evidence()` returns `MappingProxyType`+`tuple`; combined evaluator keeps parsed dicts strictly private inside verification->evaluation scope | **Selected:** zero churn to already-reviewed `evaluation.py`/`reporting.py`, genuine immutability for callers, and strictly JSON-serializable output. |

### `FIELD_SOURCE_MAP` (verified provenance per field)

| Field group | Authoritative source |
| --- | --- |
| `scan.{summary,observations,details}` | `<scan_dir>/{summary,observations,details}.json` via external `expected_scan_manifest_sha256` |
| `supplemental.{uploads_files,ownership_mappings_ok,webui_db_row_counts,chroma_components,hot_journal_present}` | `<parent_dir>/<supplemental_details_rel>` via external `expected_parent_manifest_sha256` |
| `cache_audit` | `<parent_dir>/<cache_audit_rel>` via external `expected_parent_manifest_sha256` (`files_sha256=None` preserved honestly on historical summaries) |
| `control`/`treatment` execution & timing | `<parent_dir>/<execution_record_rel>` via external `expected_parent_manifest_sha256` (+ on-disk `0700`/`0600` ledger for treatment) |
| `timing_policy` / `registry` / `large_archive` | Verified independently against external SHA-256 pins (registry checks both file + canonical SHA-256; archive streamed in `1 MiB` chunks) |
| `wrapper_identity` | `ProspectiveWrapperIdentity` (`historical_prospective_wrapper` vs `live_capture_assigned`; zero back-dated historical IDs) |

- **Historical `R1`/`C2` compatibility note:** `R1/MANIFEST.sha256` (`18`), `t0-scan` (`3`), `C2/MANIFEST.sha256` (`23`), `c2-scan` (`3`), streamed `t0`/`c2` tar archives, and `timing-freeze-v2.json` all verify cleanly read-only. Zero preserved `R1`/`C2` JSONs contain `observation_id`/`branch_instance_id`, and `C2`'s `*-cache-audit-summary.json` files lack per-file `files_sha256`/`symlinks` maps (so Step `F` must supply verified per-file cache maps to avoid `cache_status="inconclusive"`).
- **Updated test totals (`test_measured_evidence.py`, `11` tests):** `pilot/` `64` tests; **`523` total** across all `8` ML1 suites (offline, `-B -W error`, zero Docker, zero live `DELETE`, zero real ledger created). Note: `fcntl.flock` remains single-host POSIX advisory locking; Linux Python `3.12.16` re-check pending external review.

## Cache completeness, synthetic separation & offline archive cache inventory (`v2`, `ML1-044`)

Uncommitted `v2` hardening on `9e72d91` closing both independent review findings and adding reusable single-pass streaming `cache/` inventory reconstruction (`ml/apps-audit/pilot/cache_inventory.py`, internal format **`ml1-cache-inventory` `schema_version: 1`**, pure stdlib, zero PyYAML, zero Docker, zero extraction).

### Cache-completeness classification truth table (`evaluation.py` + `measured_evidence.py`)

| Cache evidence state (any of `T0`, `C1`, `D1`) | Category | `measured_evidence.py` | `evaluation.py` / `reporting.py` |
| --- | --- | --- | --- |
| Complete safe-key lowercase 64-hex `files_sha256` + `symlinks`, matching declared counts & `T0 == C1 == D1`, `marker_hits == 0` | Valid complete | Accepted (`status="clean"`) | Eligible (`valid_comparable`, `statistically_eligible=True` when rest valid) |
| `files_sha256={}`, `symlinks={}`, **explicit `files_count=0`, `symlinks_count=0`, `total_bytes=0`** | Verified empty | Accepted (`status="clean"`) | Eligible |
| Missing `files_sha256` or `symlinks` on `T0`, `C1`, or `D1` (Cases `A`, `B`, historical `C2` summaries) | Genuinely incomplete | Accepted with warning (`None` preserved) | `cache_status="inconclusive"`, `partially_inconclusive`, `statistically_eligible=False`, `H1 n=0` |
| Empty `{}` **without** explicit `0` count field | Unconfirmed empty | Accepted with warning | `cache_status="inconclusive"`, `partially_inconclusive`, `H1 n=0` |
| `files_sha256={}` with `files_count=83` / `total_bytes > 0` (Case `C`) or `files_sha256={"x":"oops"}` (Case `D`) | Malformed / contradictory | **Raises `MeasuredEvidenceError`** | `evidence_valid=False`, `invalidated_pair`, `statistically_eligible=False`, `H1 n=0` |
| Path listed as both file & symlink, `clean` + nonzero `marker_hits`/`raw_hits_by_kind`/mismatches/escaping links | Contradictory | **Raises `MeasuredEvidenceError`** | `evidence_valid=False`, `invalidated_pair` (`contaminated` if neg-control hit) |
| Tampered `cache_comparison` passed straight to `reporting.py` | Bypass attempt | N/A | Rejected by `validate_evaluation_record()` (`accepted=0`) |

### Synthetic-evidence separation (`Part 2`)

- `measured_evidence._reject_synthetic_or_non_measured_declarations()` (plus matching guards in `runtime_control.build_measured_scan_bundle()` and `evaluation._index_bundle()`) recursively inspects `summary.json`, `observations.json`, `details.json`, `supplemental`, `cache_audit`, `derived_cache_inventory`, `execution_record` (incl. nested `timing`), `timing_policy`, `registry`, and caller metadata.
- Refuses any explicit `synthetic_only`, `not_experimental_results`, `simulated_only`, `allow_synthetic`, or `allow_synthetic_policy` that is not `False`, any `evidence_origin != "measured"`, or any `source_kind` containing `"synthetic"` — while **allowing** absent legacy provenance keys and legitimate canary identity fields (`synthetic_user_id`, `synthetic_document_id`).

### Offline streaming archive cache inventory (`cache_inventory.py`)

| Property | Design |
| --- | --- |
| Single-pass streaming | `_HashingStreamReader` wraps `tarfile.open(..., mode="r|")` (`O_NOFOLLOW`, `1 MiB` bounded chunks, drains EOF trailer, verifies `st_size`/`st_mtime_ns` unchanged & `actual_archive_sha256 == expected_archive_sha256`); **zero files extracted** |
| Members & safety | Reuses `preservation/archive.py:{_normalize_member_path,_parse_pax_mtime_ns}`; rejects duplicates, symlink archive inputs, and hardlinks/special entries; flags escaping symlinks & case collisions without following symlinks |
| Optional cross-checks | Verifies `expected_counts` and optional `ml1-fs-manifest` v2 (`sha256`, `size`, `link_target`, missing/extra files/links/dirs) |
| Honest marker semantics | Optional `marker_scan_registry_path` runs cross-chunk overlap byte scan without ever leaking raw marker text; omitting it records `marker_scan_performed: false`, `marker_hits: null`, `status: "inconclusive"` |
| Historical integration | `SeparateArchiveSource` + `DerivedCacheSource` verify separate private `0700`/`0600` derived manifest (`shared/ml1/open-webui/derived-cache-inventories/`, ignored) against streamed archive SHA-256 + historical summary counts without modifying `R1`/`C2` |
| Redaction | `redact_paths=True` hashes paths & symlink targets to `sha256:<16-hex>` (refused for measured evaluation where `require_unredacted=True`) |

- **`v2` test totals (`test_cache_inventory.py` `4` + `test_measured_evidence.py` `14`):** `pilot/` `71` tests; **`530` total** across all `8` ML1 suites (offline, `-B -W error`, zero Docker, zero live `DELETE`, zero real ledger created). Existing `p05f-r3-measured-evidence-verification.svg` (`12/12` SVGs) remains accurate and unchanged.
