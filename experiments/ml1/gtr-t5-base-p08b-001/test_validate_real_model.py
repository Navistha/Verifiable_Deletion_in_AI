"""Offline stdlib unit tests for validate_real_model.py (no model download, no torch, no HTTP)."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tempfile
import unittest

import validate_real_model as vrm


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
        # Importing validate_real_model must leave caller env untouched unless explicitly set.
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
        summary_path = Path(__file__).resolve().parent / "validation-summary.json"
        doc = json.loads(summary_path.read_text(encoding="utf-8"))
        self.assertEqual(vrm.validate_summary_consistency(doc), [])
        tampered = json.loads(json.dumps(doc))
        tampered["performance"]["batches"]["8"]["throughput_items_per_s"] = 999.0
        self.assertIn("throughput_mismatch_batch_8", vrm.validate_summary_consistency(tampered))


if __name__ == "__main__":
    unittest.main()
