# ML1 Offline Preparation & Verification Helpers (P05F2 v2)

[ML 1 · Nehal](../../../docs/ml1/README.md) · [Apps-audit project](../README.md) · [Preservation utilities (P05F1)](../preservation/README.md) · [Matched deletion protocol](../../../docs/ml1/open-webui-matched-deletion-protocol.md) · [Native deletion study](../../../docs/ml1/open-webui-native-deletion-study.md)

Offline, Python 3.11 standard-library-only preparation and qualification helpers for the future Open WebUI matched restart-control (`C`) and native deletion (`D`) pilot pair.

> **OFFLINE ONLY — EXECUTION DISABLED.** These modules never invoke `docker`, `docker compose` (not even `docker compose config`), subprocesses, network calls, real application data, `shared/ml1/`, deletions, or automatic repairs. Every report permanently emits `execution_authorized: false`, `commands_executed: []`, `archive_implies_full_volume_equivalence: false`, `physical_resource_independence_verified: false`, and `application_equivalence_established: false`. Internal format `ml1-p05f2a-preparation` (`schema_version: 2`) — NOT shared Contract 5 or Contract 6.

## Modules (6 runtime + 2 test suites)

| File | Responsibility | Reused published code |
| --- | --- | --- |
| `prep_model.py` | Immutable dataclasses (`BaselineSpec`, `ArchiveRef`, `BranchSpec`, `PairIdentityPlan`, `ObservationProvenance`), `has_valid_plan_structure`, 10-way status/precedence/exit-code taxonomy, pairwise case-insensitive isolation & port (`8300–8399`) & pinned `@sha256:` image checks, `validate_observation_provenance_set`, and recursive underscore-stripping `sanitize_report_dict` | `deployments/deploycheck.py` (`sanitize_text`, `render_json`) |
| `compose_verify.py` | Pure in-memory Compose config verifier with strict allowlisting (top-level, service, mount, volume, network, port, deploy, and env keys), strict boolean validation, normalized cross-branch parity across non-branch-specific settings, private `_verify_branch_compose_internal`, and mandatory baseline secret SHA-256 parity in `evaluate_preparation` (`diagnostic_only` when omitted in standalone calls) | `prep_model.py` |
| `storage_gate.py` | Separated sequential stage-history validation (`validate_stage_history`: exact ordered prefix of Step D §7.3's 8 stages, non-sequence/future/missing/duplicate/out-of-order rejection) + pure Option A Lean budget gate (`evaluate_storage_gate`: policy floors may tighten, never weaken; zero double-counting; zero unverified reclamation credit) + optional read-only `measure_host_free_gib(path)` | `prep_model.py` |
| `prep_qualify.py` | Orchestrator combining malformed-plan guards, baseline `M0`/`M0_after` immutability (entries + root metadata incl. root `mtime`), strict cross-field validation of F1 `validate_archive` and optional `roundtrip` reports, `ObservationProvenance` checks, independent `C`/`D` clone verification against `M0`, strict Compose pair check (`require_baseline_secret_match=True`), sequential storage gate, plus **shared strict `validate_preparation_report(report, expected_pair_id=...)`** reused by `prep_state.py` and `pilot/orchestration.py` | `preservation/manifest.py` & `preservation/compare.py` (`schema_version: 2`) |
| `prep_state.py` | Strictly sequential offline `PreparationStateMachine` bound to explicit `evidence_ok: bool = False` (default fail-closed; strict boolean required on forward transitions), `advance_from_prep_report(sm, prep_report, expected_pair_id=...)` reusing `pq.validate_preparation_report`, and explicit `resource_status` distinguishing planned resources, offline-verified manifests, and unmaterialized runtime volumes/containers | `prep_model.py`, `prep_qualify.py` |
| `synth_fixtures.py` | Shared synthetic fixtures (`make_synth_plan`, `make_synth_compose_config`, `make_synth_provenance_set`, `make_synth_scan_bundle` with `evidence_origin: "synthetic"`, `not_experimental_results: True`, `observation_id`, `branch_instance_id`, `snapshot_seed_tag`) and `build_real_f2_prep_report(tmp_dir, ...)` backed by real F1 synthetic `manifest`/`archive` operations. Explicitly separates native `ml1-scan-evidence` v2 fields from supplemental synthetic/Step-F fields | `prep_model.py`, `compose_verify.py`, `prep_qualify.py`, `preservation/{manifest,archive}.py` |
| `test_preparation.py` | 21 offline synthetic tests (unchanged from F2A v2) covering all 6 round-1 review findings, all 8 Option A Lean stage boundaries, real F1 PAX/`ustar` roundtrips, provenance reuse/swaps, strict secret non-leakage on raw dicts and sanitized JSON, decision-consistency invariants, and AST static safety checks | `preservation/{archive,preserve_cli}.py` (fixtures only) |
| `test_prep_state.py` | 4 offline synthetic tests covering `evidence_ok` default-`False` / strict-bool rejection, `advance_from_prep_report` with real `build_real_f2_prep_report`, illegal transitions/clock regressions, and shared fixture parity/origin | `prep_state.py`, `synth_fixtures.py` |

## Compose configuration contract (strict allowlist)

| Scope | Approved fields | Branch-specific differences allowed | Rejected / unsupported |
| --- | --- | --- | --- |
| Top level | `name`, `services`, `volumes`, `networks` | `name` | `configs`, `secrets`, `x-*`, or any unknown key |
| Service (required) | `image`, `restart`, `volumes`, `ports`, `networks`, `environment`, plus `mem_limit` or `deploy.resources.limits.memory` | None (exact parity) | `build`, `volumes_from`, `tmpfs`, `command`, `entrypoint`, `user`, `env_file`, `cap_add`, `devices`, `pid`, `ipc`, `userns_mode`, `network_mode`, `expose`, or any unlisted field |
| Service (optional) | `healthcheck`, `stop_grace_period`, `logging`, `labels`, `container_name`, `privileged` (strict `False` only), `read_only`, `init`, `stdin_open`, `tty`, `security_opt` | `container_name` (must be distinct & not collide with baseline) | Non-boolean `privileged`/`read_only`/`init`/`stdin_open`/`tty`, conflicting `mem_limit` vs `deploy`, non-`resources.limits.memory` `deploy` keys, or cross-branch drift |
| Mount (`volumes[0]`) | `type: "volume"`, `source`, `target: "/app/backend/data"`, `read_only` (strict bool), optional `volume.nocopy` (strict bool) | Logical `source` resolves to branch `external: true` volume `name` | Bind/tmpfs mounts, `docker.sock`, extra mounts, non-external or baseline volume adoption (case-insensitive) |
| Top-level `volumes` / `networks` | Volume: `external: true`, `name`. Network: `name`, optional `external: false`, optional `driver: "bridge"` | Effective `name` | Extra volume/network definitions, `external: true` networks, extra keys |
| Port (`ports[0]`) | `host_ip: "127.0.0.1"`, `published`, `target: 8080`, `protocol: "tcp"`, optional `mode: "ingress"` | `published` (`8300–8399`, unique) | `0.0.0.0`, extra ports, wrong target/protocol/mode |
| `environment` | Exact 18 `EXPECTED_BRANCH_ENV` keys + `WEBUI_SECRET_KEY` (`>= 32` chars) | None (`WEBUI_SECRET_KEY` matched via in-memory SHA-256) | **Any** extra env key (`unexpected_sensitive_env_set` or `unexpected_env_setting`, key name only), duplicate list keys, non-string values |

## F1-to-F2A trust boundary & provenance contract

- **Archive-validation report (`archive_validation`):** required; must carry all F1 `validate_archive` fields (`status`, `valid`, `archive_sha256`, `archive_bytes > 0`, `archive_format`, `summary`, `issues`, `entries_sha256`), empty `issues` and zero error counts when `valid: true`, matching `ArchiveRef` digest/format, matching `M0.entries_sha256`, and consistent nested `archive_manifest` when present.
- **Roundtrip report (`*_roundtrip_report`):** optional (`None` stays `roundtrip_ok: null`). When supplied, all F1 `preserve_cli._cmd_roundtrip` fields, strict booleans, reason lists, `before == after` immutability digests, `M0`/branch digest matches, `root_equivalence == "verified_equal"`, `archive_content_equal == true`, `full_volume_equivalence_eligible == true`, empty `operation_ineligible_reasons`, and nested `comparison` (`ml1-preservation-comparison` v2) must all agree.
- **Observation provenance (`ObservationProvenance`):** required for all 4 slots (`baseline_m0`, `baseline_m0_after`, `control_m0`, `treatment_m0`). Two legitimately identical content hashes pass when every slot carries a distinct `evidence_id`, distinct `evidence_origin`, and exact matching `pair_id`, `observation_stage`, `branch_role`, project, volume, `source_run_id`, `archive_sha256` (`None` permitted only on `baseline_m0`), and manifest digests. **Offline provenance cannot prove independent physical Docker volumes exist** (`physical_resource_independence_verified: false` permanently until P05F2B/Step F runtime inspection).

## Status taxonomy, exit codes & verdicts

| Precedence | Status | Exit code | Meaning |
| --- | --- | --- | --- |
| 0 | `ready_for_next_preparation_stage` | `0` | All offline checks passed; still does NOT authorize execution |
| 1 | `insufficient_evidence` | `3` | Missing/incomplete manifest, provenance, archive report, baseline secret digest, Compose dict, storage reading, or archive-only/redacted manifest |
| 2 | `partial_preparation` | `3` | Only one branch (`C` or `D`) is present or eligible |
| 3 | `insufficient_storage` | `4` | Free disk below stage minimum or `5.0 GiB` hard floor |
| 4 | `unsupported_environment` | `4` | Invalid storage input/type/stage, unsupported archive format, or unsupported numeric ownership |
| 5 | `configuration_mismatch` | `1` | Compose allowlist/parity, image, mount, port, network, memory, env, boolean, or secret-parity failure |
| 6 | `baseline_mismatch` | `1` | Corrupt/contradictory F1 report, duplicate/reused evidence, archive/digest/format mismatch, `ustar` subsecond loss vs `ns`, or root drift |
| 7 | `source_immutability_failure` | `1` | `M0_after` entries or root metadata (incl. root `mtime`) differs from `M0`, or roundtrip reports `source_unchanged != true` |
| 8 | `resource_conflict` | `2` | Baseline marked writable/adopted, resource/port/container collision, or swapped provenance role/project/volume |
| 9 | `manual_intervention_required` | `5` | Malformed plan/nested spec, stage-history order/future/missing/duplicate/policy-weakening error, or contradictory ownership |

`matched_pair_eligible` is `true` **only** when `identity_ok`, `baseline_protected_read_only`, `provenance_ok`, `archive_structural_valid`, `source_immutability_ok`, `control_branch_eligible`, `treatment_branch_eligible`, `compose_pair_ok`, `storage_gate_ok`, AND `status == "ready_for_next_preparation_stage"`.

## Privacy & secret contract

- Private `_verify_branch_compose_internal` computes the `WEBUI_SECRET_KEY` SHA-256 fingerprint in memory only. Public `verify_branch_compose_config`, `verify_pair_compose_configs`, and `evaluate_preparation` **never** return `_secret_fp`, `_env_snapshot`, raw secrets, prefixes, lengths, or digests on any success, failure, or malformed-input path.
- `sanitize_report_dict` recursively strips any underscore-prefixed keys before calling `deploycheck.render_json` / `sanitize_text`.
- Standalone `verify_pair_compose_configs` defaults to `require_baseline_secret_match=False` (`diagnostic_only: true`, `compose_pair_ok: false` when baseline digest is omitted). `evaluate_preparation` enforces `require_baseline_secret_match=True`.

## Run tests & mutation audit (offline, stdlib only)

```sh
python3.11 -W error -m unittest discover -s ml/apps-audit/preparation -v
```

- **Local results:** `25/25` preparation tests (`21` F2A + `4` state/fixture; `456` total across all 8 ML1 suites) passing with `-W error` on Python `3.11.15` and `3.13.7` (macOS arm64).
- **Mutation checks:** Unchanged F2A v2 modules (`prep_model`, `compose_verify`, `storage_gate`) retained `18/19` killed (`M07` genuinely equivalent defense-in-depth conjunct guarded by `final_status == STATUS_READY`). Updated integrated v3 checks (`validate_preparation_report`, `prep_state.py`, `pilot/*.py`) are recorded in [`../pilot/README.md`](../pilot/README.md) (`27/28` killed; `V3_M02` genuinely equivalent triple-defense-in-depth survivor).

## Known limitations

- No CLI wrapper or Docker driver in F2A; `compose_verify.py` validates pre-parsed Compose dicts only (opt-in `compose_cli_json_defaults=True` added in R1 for exact Docker Compose `5.1.0` `config --format json` defaults while keeping strict default F2A v2 behavior unchanged).
- Live runtime preparation adapter **`runtime_prepare.py`** (+ `test_runtime_prepare.py`, `11` offline tests) connects F1/F2 to read-only `volume-nocopy` manifest capture, atomic GNU tar `1.35` PAX export, disposable clone population (fail-closed `deploycheck.classify_docker_error()` confirmation of `volume_missing` before `docker volume create`, explicit root metadata/SHA/project checks, timeout/`OSError` guards, post-op disk floor checks, and documented non-atomic Docker CLI `inspect -> create` TOCTOU limitation), non-`cache/` scan extraction, and streaming `cache/` SHA-256/symlink/canary auditing while hard-refusing mutations to `ml1-open-webui_data`. Hardened v2 has passed offline synthetic tests only and has not yet been executed against Docker.
- Open WebUI `v0.13.5` defaults only (no Dify/RAGFlow specs).
- Offline tests on macOS arm64 synthetic fixtures do NOT establish Linux Docker behavior, container `tar` flags/version, `/data` root ownership, physical volume independence, `W_obs`/`t_settle_min`/`delta_max` calibration, or application equivalence.
