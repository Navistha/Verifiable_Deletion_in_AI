"""Tests for generator.py. Pure computation: no files, network, Docker or app.

Run from the repository root:  python3.11 -m unittest discover -s ml/apps-audit/canaries -v
"""
from __future__ import annotations

import hashlib
import unittest
import uuid
from unittest import mock

import generator


class DeterminismTest(unittest.TestCase):
    def test_same_seed_gives_identical_canaries(self):
        self.assertEqual(generator.generate(7, 3, 2, 2), generator.generate(7, 3, 2, 2))

    def test_different_seeds_share_nothing(self):
        first = {getattr(c, f) for c in generator.generate(7, 5, 5, 5) for f in generator.ID_FIELDS}
        second = {getattr(c, f) for c in generator.generate(8, 5, 5, 5) for f in generator.ID_FIELDS}
        self.assertEqual(first & second, set())

    def test_asking_for_more_keeps_the_earlier_canaries(self):
        small = generator.generate(7, 1, 1, 1)
        large = generator.generate(7, 4, 3, 2)
        for canary in small:
            self.assertIn(canary, large)

    def test_documented_recipe(self):
        """Recompute one canary by hand from the recipe in the README, without the module's helpers."""
        canary = generator.generate(42)[0]
        name = "ml1-canary-v0/seed=42/target/0/"
        namespace = uuid.uuid5(uuid.NAMESPACE_DNS, "canaries.ml1.invalid")
        marker = "ml1canary" + hashlib.sha256((name + "marker").encode()).hexdigest()[:32]
        self.assertEqual(canary.canary_id, str(uuid.uuid5(namespace, name + "canary")))
        self.assertEqual(canary.synthetic_user_id, str(uuid.uuid5(namespace, name + "user")))
        self.assertEqual(canary.synthetic_document_id, str(uuid.uuid5(namespace, name + "document")))
        self.assertEqual(canary.marker, marker)
        self.assertEqual(canary.marker_sha256, hashlib.sha256(marker.encode()).hexdigest())

    def test_pinned_values_for_seed_42(self):
        """Pinned so an accidental change to the recipe shows up; a deliberate change needs a new GENERATOR.

        Only the marker's SHA-256 is pinned: markers themselves are never committed.
        """
        canary = generator.generate(42)[0]
        self.assertEqual(canary.marker_sha256, PINNED_MARKER_SHA256)
        self.assertEqual(canary.canary_id, PINNED_CANARY_ID)


class ShapeTest(unittest.TestCase):
    def test_kinds_order_indexes_and_plant_flags(self):
        canaries = generator.generate(1, targets=2, retained=3, negative_controls=1)
        self.assertEqual(
            [(c.kind, c.index, c.plant) for c in canaries],
            [("target", 0, True), ("target", 1, True),
             ("retained", 0, True), ("retained", 1, True), ("retained", 2, True),
             ("negative_control", 0, False)],
        )

    def test_identifiers_are_name_based_uuids_and_markers_match_the_pattern(self):
        for canary in generator.generate(3, 3, 3, 3):
            for value in (canary.canary_id, canary.synthetic_user_id, canary.synthetic_document_id):
                parsed = uuid.UUID(value)
                self.assertEqual((str(parsed), parsed.version), (value, 5))
            self.assertIsNotNone(generator.MARKER_RE.fullmatch(canary.marker))
            self.assertEqual(canary.marker_sha256, hashlib.sha256(canary.marker.encode()).hexdigest())

    def test_every_identifier_and_marker_is_unique(self):
        canaries = generator.generate(5, 1000, 1000, 1000)
        values = [getattr(c, f) for c in canaries for f in generator.ID_FIELDS]
        self.assertEqual(len(values), len(set(values)))
        self.assertEqual(len(canaries), 3000)


class CollisionTest(unittest.TestCase):
    def test_forced_marker_collision_is_rejected_without_echoing_the_marker(self):
        with mock.patch.object(generator, "derive_marker", return_value="ml1canary" + "0" * 32):
            with self.assertRaises(generator.CanaryCollisionError) as raised:
                generator.generate(9, 2, 1, 1)
        message = str(raised.exception)
        self.assertIn("marker of target #1 repeats the marker of target #0", message)
        self.assertNotIn("0" * 32, message)

    def test_forced_collision_between_different_fields_is_rejected(self):
        fixed = "00000000-0000-5000-8000-000000000000"
        with mock.patch.object(generator, "derive_id", return_value=fixed):
            with self.assertRaises(generator.CanaryCollisionError):
                generator.generate(9)

    def test_check_unique_accepts_distinct_canaries(self):
        generator.check_unique(generator.generate(9, 3, 3, 3))


class InputTest(unittest.TestCase):
    def test_bad_seeds_are_rejected(self):
        for seed in (-1, generator.MAX_SEED + 1, True, 1.0, "42", None):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                generator.generate(seed)

    def test_edge_seeds_are_accepted(self):
        for seed in (0, generator.MAX_SEED):
            with self.subTest(seed=seed):
                self.assertEqual(len(generator.generate(seed)), 3)

    def test_bad_counts_are_rejected(self):
        for counts in ((0, 1, 1), (1, 0, 1), (1, 1, 0), (1001, 1, 1), (True, 1, 1), (1.5, 1, 1)):
            with self.subTest(counts=counts), self.assertRaises(ValueError):
                generator.generate(1, *counts)


PINNED_MARKER_SHA256 = "a2da7689ac703bbb100e0119e78c506848674eb62c169caf4decd5a07c330d9c"
PINNED_CANARY_ID = "60ae7dcd-609c-5f2d-89d8-e75c30c0eec6"

if __name__ == "__main__":
    unittest.main()
