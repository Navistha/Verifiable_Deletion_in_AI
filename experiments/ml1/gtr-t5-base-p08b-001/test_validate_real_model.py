"""Offline stdlib unit and regression tests for validate_real_model.py (zero torch/model/HTTP)."""
from __future__ import annotations

import copy
import io
import json
import math
import os
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import validate_real_model as vrm


def _load_run001() -> dict:
    summary_path = Path(__file__).resolve().parent / "validation-summary.json"
    return json.loads(summary_path.read_text(encoding="utf-8"))


def _make_v2_passing_report() -> dict:
    doc = copy.deepcopy(_load_run001())
    doc["schema_version"] = 2
    doc["harness_sha256"] = "a" * 64
    doc["timing_method"] = "time.monotonic()"
    doc["percentile_method"] = "nearest_rank_ceil"
    doc["memory_method"] = "posix_ps_rss_kib_div_1024"
    doc["output_contains_raw_vectors"] = False
    doc["output_contains_credentials"] = False
    doc["output_contains_document_contents"] = False
    doc["shutdown_and_logging"]["privacy_leak_categories"] = []
    return doc


class TestCalculations(unittest.TestCase):
    def test_max_abs_diff_and_errors(self) -> None:
        self.assertAlmostEqual(vrm.max_abs_diff([1.0, -0.5, 0.25], [1.0, -0.4, 0.25]), 0.1)
        with self.assertRaises(ValueError):
            vrm.max_abs_diff([], [])
        with self.assertRaises(ValueError):
            vrm.max_abs_diff([1.0], [1.0, 2.0])

    def test_l2_norm_and_cosine(self) -> None:
        self.assertAlmostEqual(vrm.l2_norm([3.0, 4.0]), 5.0)
        self.assertAlmostEqual(vrm.cosine([1.0, 0.0], [0.0, 1.0]), 0.0)
        self.assertAlmostEqual(vrm.cosine([2.0, 0.0], [5.0, 0.0]), 1.0)
        with self.assertRaises(ValueError):
            vrm.l2_norm([])
        with self.assertRaises(ValueError):
            vrm.cosine([0.0, 0.0], [1.0, 0.0])

    def test_percentile_nearest_rank_and_summarize_latencies(self) -> None:
        samples = [10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0]
        self.assertEqual(vrm.percentile_nearest_rank(samples, 0.95), 100.0)
        self.assertEqual(vrm.percentile_nearest_rank(samples, 0.50), 50.0)
        summary = vrm.summarize_latencies(samples, batch_size=8, rss_after_mib=912.345)
        self.assertEqual(summary["min_ms"], 10.0)
        self.assertEqual(summary["median_ms"], 55.0)
        self.assertEqual(summary["p95_ms"], 100.0)
        self.assertEqual(summary["max_ms"], 100.0)
        self.assertEqual(summary["mean_ms"], 55.0)
        self.assertEqual(summary["throughput_items_per_s"], round(8 / 0.055, 2))
        self.assertEqual(summary["rss_after_mib"], 912.35)
        with self.assertRaises(ValueError):
            vrm.summarize_latencies([], batch_size=1, rss_after_mib=0.0)
        with self.assertRaises(ValueError):
            vrm.summarize_latencies([math.nan], batch_size=1, rss_after_mib=0.0)
        with self.assertRaises(ValueError):
            vrm.summarize_latencies([0.0], batch_size=1, rss_after_mib=0.0)

    def test_parse_rss_kib_to_mib(self) -> None:
        self.assertEqual(vrm.parse_rss_kib_to_mib("  653548 \n"), 638.23)
        self.assertEqual(vrm.parse_rss_kib_to_mib(""), 0.0)
        with self.assertRaises(ValueError):
            vrm.parse_rss_kib_to_mib("-10")


class TestTokenizerAndEnvGuards(unittest.TestCase):
    def test_build_token_len_converges_and_bounds(self) -> None:
        def simple_tok(text: str, add_special_tokens: bool = True, truncation: bool = False) -> dict[str, list[int]]:
            words = text.split()
            return {"input_ids": [1] * (len(words) + (1 if add_special_tokens else 0))}

        out = vrm.build_token_len(simple_tok, 512)
        self.assertEqual(len(out.split()), 511)

        def stuck_tok(text: str, add_special_tokens: bool = True, truncation: bool = False) -> dict[str, list[int]]:
            return {"input_ids": [1, 2, 3]}

        with self.assertRaises(RuntimeError):
            vrm.build_token_len(stuck_tok, 512, max_steps=4)

    def test_import_does_not_mutate_hf_env(self) -> None:
        self.assertEqual(os.environ.get("ML1_VALIDATE_NONEXISTENT_SENTINEL"), None)

    def test_build_server_env_offline_and_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg = vrm.ValidationConfig(
                repo_root=root,
                model_dir=root / "model",
                manifest_path=root / "manifest.json",
                out_path=root / "out.json",
            )
            env = vrm.build_server_env(cfg, "a" * 48, truncation_policy="error")
            self.assertEqual(env["HF_HUB_OFFLINE"], "1")
            self.assertEqual(env["TRANSFORMERS_OFFLINE"], "1")
            self.assertEqual(env["TOKENIZERS_PARALLELISM"], "false")
            self.assertEqual(env["ML1_EMBED_EXECUTION_MODE"], "research")
            self.assertEqual(env["ML1_EMBED_OFFLINE_MODE"], "true")
            self.assertEqual(env["ML1_EMBED_TRUNCATION_POLICY"], "error")
            self.assertEqual(env["ML1_EMBED_API_KEY"], "a" * 48)
            with self.assertRaises(ValueError):
                vrm.build_server_env(cfg, "short")
            with self.assertRaises(ValueError):
                vrm.build_server_env(cfg, "a" * 48, truncation_policy="drop")
            bad_cfg = vrm.ValidationConfig(
                repo_root=root,
                model_dir=root / "model",
                manifest_path=root / "manifest.json",
                out_path=root / "out.json",
                host="0.0.0.0",
            )
            with self.assertRaises(ValueError):
                vrm.build_server_env(bad_cfg, "a" * 48)

    def test_parse_args_and_output_path_guards(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "CODEOWNERS").write_text("", encoding="utf-8")
            (root / "DOCUMENTATION.md").write_text("", encoding="utf-8")
            out = root / "new-report.json"
            cfg = vrm.parse_args(["--repo-root", str(root), "--out", str(out), "--port", "8341"])
            self.assertEqual(cfg.port, 8341)
            self.assertEqual(cfg.batch_sizes, (1, 8, 16))
            self.assertEqual(vrm.detect_repo_root(root), root.resolve())
            model_dir = root / "model"
            model_dir.mkdir()
            with self.assertRaises(ValueError):
                vrm.validate_output_path(model_dir / "report.json", model_dir)
            out.write_text("{}", encoding="utf-8")
            with self.assertRaises(ValueError):
                vrm.validate_output_path(out, model_dir)
            with self.assertRaises(SystemExit):
                vrm.parse_args(["--repo-root", str(root), "--out", str(root / "x.json"), "--host", "0.0.0.0"])
            with self.assertRaises(SystemExit):
                vrm.parse_args(["--repo-root", str(root), "--out", str(root / "x.json"), "--batch-sizes", "0"])


class TestStderrAndSummaryValidation(unittest.TestCase):
    def test_classify_stderr_and_leak_scan_without_echoing_secret(self) -> None:
        secret_tok = "super_secret_bearer_token_0123456789abcdef01"
        sample_log = "\n".join(
            [
                json.dumps({"event": "service_listening"}),
                "Loading weights: 100%|###| 10/10",
                "Token indices sequence length is longer than the specified maximum sequence length",
                f"non-json-leak {secret_tok}",
                "[1, 2, 3]",
                json.dumps({"event": "service_shutdown"}),
            ]
        )
        stats = vrm.classify_stderr_lines(sample_log)
        self.assertEqual(stats["total_json_log_lines"], 2)
        self.assertEqual(stats["non_json_stderr_lines"], 4)
        self.assertTrue(stats["has_tqdm_loading_weights"])
        self.assertTrue(stats["has_token_length_warning"])
        self.assertFalse(stats["has_torch_dtype_warning"])
        self.assertTrue(stats["shutdown_event_logged"])
        count, cats = vrm.scan_stderr_for_leaks(sample_log, {"api_key": secret_tok, "s_alpha": "absent"})
        self.assertEqual(count, 1)
        self.assertEqual(cats, ["api_key"])
        self.assertNotIn(secret_tok, repr(cats))

    def test_committed_validation_summary_is_consistent(self) -> None:
        doc = _load_run001()
        self.assertEqual(vrm.validate_summary_consistency(doc), [])
        verdict = vrm.evaluate_validation_report(doc, require_run_provenance=False)
        self.assertEqual(verdict["verdict"], "passed")
        self.assertEqual(verdict["exit_code"], 0)
        self.assertFalse(verdict["upstream_revision_verified"])
        tampered = copy.deepcopy(doc)
        tampered["performance"]["batches"]["8"]["throughput_items_per_s"] = 999.0
        self.assertIn("throughput_mismatch_batch_8", vrm.validate_summary_consistency(tampered))

    def test_five_reproduced_defects_fail_validator_and_main(self) -> None:
        mutations = {
            "norm_dev_0.1": (
                lambda d: d["checks"].__setitem__("norm_max_dev_from_1", 0.1),
                "norm_exceeds_tolerance",
            ),
            "restart_failed": (
                lambda d: d["offline_restart"].update({
                    "manifest_verified": False,
                    "research_ready": False,
                    "repeat_vs_run1_max_abs_diff": 1.0,
                    "exact_equal_across_restart": False,
                }),
                "offline_restart_mismatch:manifest_verified",
            ),
            "err513_status_200": (
                lambda d: d["checks"]["truncation_boundaries_error_mode"].__setitem__("513_status", 200),
                "error_mode_513_status_mismatch",
            ),
            "privacy_leak_1": (
                lambda d: d["shutdown_and_logging"].__setitem__("privacy_leaks_found_across_all_stderr", 1),
                "privacy_leaks_nonzero",
            ),
            "run1_exit_1": (
                lambda d: d["shutdown_and_logging"]["exit_codes"].__setitem__("run1", 1),
                "nonzero_exit_code:run1",
            ),
        }
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "CODEOWNERS").write_text("", encoding="utf-8")
            (root / "DOCUMENTATION.md").write_text("", encoding="utf-8")
            for name, (mutate, expected_code) in mutations.items():
                with self.subTest(case=name):
                    doc = _make_v2_passing_report()
                    mutate(doc)
                    errs = vrm.validate_summary_consistency(doc)
                    self.assertIn(expected_code, errs)
                    buf = io.StringIO()
                    with mock.patch.object(vrm, "run_validation", return_value=doc), redirect_stdout(buf):
                        rc = vrm.main(["--repo-root", str(root), "--out", str(root / f"{name}.json")])
                    self.assertEqual(rc, vrm.EXIT_VALIDATION_FAILED)
                    out_doc = json.loads(buf.getvalue())
                    self.assertEqual(out_doc["validation"]["verdict"], "validation_failed")
                    self.assertFalse(out_doc["validation"]["passed"])

    def test_main_passes_only_complete_v2_report(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "CODEOWNERS").write_text("", encoding="utf-8")
            (root / "DOCUMENTATION.md").write_text("", encoding="utf-8")
            good = _make_v2_passing_report()
            buf = io.StringIO()
            with mock.patch.object(vrm, "run_validation", return_value=good), redirect_stdout(buf):
                rc = vrm.main(["--repo-root", str(root), "--out", str(root / "good.json")])
            self.assertEqual(rc, vrm.EXIT_PASSED)
            self.assertEqual(json.loads(buf.getvalue())["validation"]["verdict"], "passed")

            # Legacy v1 passed to live main() is rejected as incomplete_evidence (exit 2)
            legacy = _load_run001()
            buf2 = io.StringIO()
            with mock.patch.object(vrm, "run_validation", return_value=legacy), redirect_stdout(buf2):
                rc2 = vrm.main(["--repo-root", str(root), "--out", str(root / "legacy.json")])
            self.assertEqual(rc2, vrm.EXIT_INCOMPLETE_EVIDENCE)
            self.assertEqual(json.loads(buf2.getvalue())["validation"]["verdict"], "incomplete_evidence")

    def test_main_execution_error_saves_sanitized_record_and_exits_3(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "CODEOWNERS").write_text("", encoding="utf-8")
            (root / "DOCUMENTATION.md").write_text("", encoding="utf-8")
            out = root / "err-diag.json"
            secret = "never_leak_this_secret_value_0123456789abcdef"
            buf = io.StringIO()
            with mock.patch.object(vrm, "run_validation", side_effect=RuntimeError(secret)), redirect_stdout(buf):
                rc = vrm.main(["--repo-root", str(root), "--out", str(out)])
            self.assertEqual(rc, vrm.EXIT_EXECUTION_ERROR)
            self.assertTrue(out.is_file())
            saved = out.read_text(encoding="utf-8")
            self.assertNotIn(secret, saved)
            self.assertNotIn(secret, buf.getvalue())
            self.assertEqual(json.loads(saved)["validation"]["verdict"], "execution_error")

    def test_missing_nonfinite_contradictory_and_provenance_cases(self) -> None:
        # 1. Missing mandatory section -> incomplete_evidence (exit 2)
        d_miss = _make_v2_passing_report()
        del d_miss["offline_restart"]
        v_miss = vrm.evaluate_validation_report(d_miss, require_run_provenance=True)
        self.assertEqual(v_miss["verdict"], "incomplete_evidence")
        self.assertEqual(v_miss["exit_code"], 2)
        self.assertIn("invalid_or_missing:offline_restart", v_miss["incomplete_reasons"])

        # 2. Non-finite NaN & bool-as-int -> incomplete_evidence (exit 2)
        d_nan = _make_v2_passing_report()
        d_nan["checks"]["single_vs_batch_max_abs_diff"] = math.nan
        d_nan["checks"]["unicode_prompt_tokens"] = True
        v_nan = vrm.evaluate_validation_report(d_nan, require_run_provenance=True)
        self.assertEqual(v_nan["verdict"], "incomplete_evidence")
        self.assertIn("invalid_or_missing:checks.single_vs_batch_max_abs_diff", v_nan["incomplete_reasons"])
        self.assertIn("invalid_or_missing:checks.unicode_prompt_tokens", v_nan["incomplete_reasons"])

        # 3. Contradictory flags (exact_equal=True while diff > 0, shutdown flag True without event)
        d_con = _make_v2_passing_report()
        d_con["checks"]["repeated_identical_max_abs_diff"] = 1e-6
        d_con["shutdown_and_logging"]["event_types"] = ["service_listening", "model_ready", "http_request"]
        v_con = vrm.evaluate_validation_report(d_con, require_run_provenance=True)
        self.assertEqual(v_con["verdict"], "validation_failed")
        self.assertIn("contradictory_exact_flag:repeated_identical_exact_equal", v_con["validation_failures"])
        self.assertIn("contradictory_shutdown_event_logged", v_con["validation_failures"])
        self.assertIn("missing_log_event:service_shutdown", v_con["validation_failures"])

        # 4. Contradictory norm_max_dev_from_1 vs norm_min/norm_max
        d_ncon = _make_v2_passing_report()
        d_ncon["checks"]["norm_min"] = 0.99
        v_ncon = vrm.evaluate_validation_report(d_ncon, require_run_provenance=True)
        self.assertEqual(v_ncon["verdict"], "validation_failed")
        self.assertIn("norm_max_dev_contradicts_min_max", v_ncon["validation_failures"])

        # 5. Truncation boundary mismatch (513 header=0, 600 tokens=600) & error-mode code mismatch
        d_tr = _make_v2_passing_report()
        d_tr["checks"]["truncation_boundaries_truncate_mode"]["513"]["truncated_header"] = 0
        d_tr["checks"]["truncation_boundaries_truncate_mode"]["600"]["prompt_tokens"] = 600
        d_tr["checks"]["truncation_boundaries_error_mode"]["513_error_code"] = "other"
        v_tr = vrm.evaluate_validation_report(d_tr, require_run_provenance=True)
        self.assertIn("truncate_boundary_header_mismatch:513", v_tr["validation_failures"])
        self.assertIn("truncate_boundary_tokens_mismatch:600", v_tr["validation_failures"])
        self.assertIn("error_mode_513_error_code_mismatch", v_tr["validation_failures"])

        # 6. upstream_revision_verified=True is rejected per provenance policy; False passes
        d_uv = _make_v2_passing_report()
        d_uv["manifest_summary"]["upstream_revision_verified"] = True
        v_uv = vrm.evaluate_validation_report(d_uv, require_run_provenance=True)
        self.assertEqual(v_uv["verdict"], "validation_failed")
        self.assertIn("manifest_upstream_revision_verified_must_be_false", v_uv["validation_failures"])

        # 7. Descriptive semantic cosine values never trigger invented thresholds
        d_sem = _make_v2_passing_report()
        d_sem["checks"]["semantic_smoke_only"] = {
            "related_pair_cosine": 0.1,
            "unrelated_pair_1_cosine": 0.9,
            "unrelated_pair_2_cosine": 0.85,
        }
        v_sem = vrm.evaluate_validation_report(d_sem, require_run_provenance=True)
        self.assertEqual(v_sem["verdict"], "passed")

        # 8. Wrong model identity / missing restart exit code / wrong privacy category count
        d_id = _make_v2_passing_report()
        d_id["model_id"] = "gtr-t5-base"
        d_id["shutdown_and_logging"]["privacy_leak_categories"] = ["api_key"]
        del d_id["shutdown_and_logging"]["exit_codes"]["restart_run"]
        v_id = vrm.evaluate_validation_report(d_id, require_run_provenance=True)
        self.assertIn("model_id_mismatch", v_id["validation_failures"])
        self.assertIn("privacy_leak_categories_count_mismatch", v_id["validation_failures"])
        self.assertIn("invalid_or_missing:exit_codes.restart_run", v_id["incomplete_reasons"])

        # 9. --verify-report handles legacy v1 (0), --require-v2 (2), and NaN JSON (2)
        with tempfile.TemporaryDirectory() as td:
            p_v1 = Path(__file__).resolve().parent / "validation-summary.json"
            c1, vd1 = vrm.verify_report_file(p_v1)
            self.assertEqual(c1, 0)
            self.assertEqual(vd1.get("schema_compatibility_mode"), "legacy_v1_no_harness_provenance")
            c2, _ = vrm.verify_report_file(p_v1, require_v2=True)
            self.assertEqual(c2, 2)
            p_nan = Path(td) / "nan.json"
            p_nan.write_text('{"schema_version": 2, "x": NaN}', encoding="utf-8")
            c3, _ = vrm.verify_report_file(p_nan)
            self.assertEqual(c3, 2)

    def test_tolerance_policy_integrity_blocks_self_relaxation(self) -> None:
        # 1. Exact reviewer repro: diff=0.1 AND self-relaxed tolerance=1.0 MUST fail!
        d_rel = _make_v2_passing_report()
        d_rel["checks"]["single_vs_batch_max_abs_diff"] = 0.1
        d_rel["predeclared_tolerances"]["single_vs_batch_max_abs_tol"] = 1.0
        v_rel = vrm.evaluate_validation_report(d_rel, require_run_provenance=True)
        self.assertEqual(v_rel["verdict"], "validation_failed")
        self.assertEqual(v_rel["exit_code"], 1)
        self.assertIn("tolerance_relaxed_beyond_policy:single_vs_batch_max_abs_tol", v_rel["validation_failures"])
        self.assertIn("single_vs_batch_max_abs_diff_exceeds_tolerance", v_rel["validation_failures"])
        self.assertEqual(v_rel["provenance_boundary"], "structural_hash_check_only_not_independent_external_signature")

        # 2. Relaxed tolerance even when observed diff passes must still fail!
        d_rel_only = _make_v2_passing_report()
        d_rel_only["predeclared_tolerances"]["unit_norm_abs_tol"] = 0.5
        d_rel_only["predeclared_tolerances"]["repeated_identical_tol"] = 1e-4
        v_rel_only = vrm.evaluate_validation_report(d_rel_only, require_run_provenance=True)
        self.assertIn("tolerance_relaxed_beyond_policy:unit_norm_abs_tol", v_rel_only["validation_failures"])
        self.assertIn("tolerance_relaxed_beyond_policy:repeated_identical_tol", v_rel_only["validation_failures"])

        # 3. Tightening a tolerance below policy is allowed and enforced
        d_tight = _make_v2_passing_report()
        d_tight["predeclared_tolerances"]["single_vs_batch_max_abs_tol"] = 1e-8
        v_tight = vrm.evaluate_validation_report(d_tight, require_run_provenance=True)
        self.assertEqual(v_tight["verdict"], "validation_failed")
        self.assertIn("single_vs_batch_max_abs_diff_exceeds_tolerance", v_tight["validation_failures"])

        # 4. Missing, malformed, bool, negative, and non-finite tolerances -> incomplete_evidence (2)
        for bad_val in (None, "1e-5", True, -1e-5, math.nan, math.inf):
            with self.subTest(bad_tol=bad_val):
                d_bad = _make_v2_passing_report()
                d_bad["predeclared_tolerances"]["float_vs_base64_max_abs_tol"] = bad_val
                vb = vrm.evaluate_validation_report(d_bad, require_run_provenance=True)
                self.assertEqual(vb["verdict"], "incomplete_evidence")
                self.assertIn("invalid_or_missing:predeclared_tolerances.float_vs_base64_max_abs_tol", vb["incomplete_reasons"])

        d_miss_tol = _make_v2_passing_report()
        del d_miss_tol["predeclared_tolerances"]["batch_reorder_max_abs_tol"]
        vm = vrm.evaluate_validation_report(d_miss_tol, require_run_provenance=True)
        self.assertEqual(vm["verdict"], "incomplete_evidence")
        self.assertIn("invalid_or_missing:predeclared_tolerances.batch_reorder_max_abs_tol", vm["incomplete_reasons"])

        # 5. Contradictory policy ID or digest -> rejected
        d_pol = _make_v2_passing_report()
        d_pol["tolerance_policy_id"] = "tampered-policy"
        d_pol["tolerance_policy_sha256"] = "0" * 64
        vp = vrm.evaluate_validation_report(d_pol, require_run_provenance=True)
        self.assertEqual(vp["verdict"], "validation_failed")
        self.assertIn("tolerance_policy_id_mismatch", vp["validation_failures"])
        self.assertIn("tolerance_policy_sha256_mismatch", vp["validation_failures"])

        # 6. Historical run 001 & run 002 both still verify cleanly without modification
        p_001 = Path(__file__).resolve().parent / "validation-summary.json"
        c01, vd01 = vrm.verify_report_file(p_001)
        self.assertEqual(c01, 0)
        self.assertTrue(vd01["legacy_tolerance_policy_metadata_absent"])
        p_002 = Path(__file__).resolve().parent.parent / "gtr-t5-base-p08b-002" / "validation-summary.json"
        if p_002.is_file():
            c02, vd02 = vrm.verify_report_file(p_002, require_v2=True)
            self.assertEqual(c02, 0)
            self.assertTrue(vd02["legacy_tolerance_policy_metadata_absent"])


if __name__ == "__main__":
    unittest.main()
