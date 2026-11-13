"""Optional generated characters around independently substituted words."""

import itertools
from pathlib import Path
import string
import tempfile
import threading
import unittest
from unittest.mock import patch

from generate_Words import build_substitution_pools, international_characters
from wordbender_core import GenerationSettings, build_plan, save_plan


class PaddingPlanTests(unittest.TestCase):
    def test_padding_is_off_by_default_and_preserves_existing_word_output(self):
        settings = GenerationSettings(mode="substitutions", word="aa")
        self.assertEqual((settings.before_length, settings.after_length), (0, 0))
        plan = build_plan(settings)
        self.assertEqual(plan.pools, ("a@4", "a@4"))
        self.assertEqual(plan.total, 9)
        self.assertEqual(plan.size_bytes, 27)
        self.assertEqual(plan.samples, ("aa", "a@", "a4", "@a", "@@", "@4", "4a", "4@"))
        self.assertEqual(plan.stem, "substitutions_aa")

    def test_padding_positions_order_and_counts(self):
        for before, after in ((1, 0), (0, 1), (1, 1), (2, 1)):
            with self.subTest(before=before, after=after):
                plan = build_plan(GenerationSettings(
                    mode="substitutions", word="a", before_length=before,
                    after_length=after, padding_groups=("3",),
                ))
                expected = tuple(
                    left + middle + right
                    for left in map("".join, itertools.product(string.digits, repeat=before))
                    for middle in ("a", "@", "4")
                    for right in map("".join, itertools.product(string.digits, repeat=after))
                )
                self.assertEqual(plan.total, 3 * 10 ** (before + after))
                self.assertEqual(plan.samples, expected[:8])
                self.assertEqual(plan.size_bytes, len(("\n".join(expected) + "\n").encode("utf-8")))
                self.assertEqual(plan.pools[before], "a@4")
                self.assertEqual(len(plan.pools), before + 1 + after)
                self.assertIn(f"_before{before}_after{after}_numbers", plan.stem)

    def test_padding_groups_are_independent_normalized_and_deduplicated(self):
        plan = build_plan(GenerationSettings(
            mode="substitutions", word="v", groups=(), length=0,
            before_length=1, after_length=1, padding_groups=("3", "1", "3"),
        ))
        expected = string.ascii_uppercase + string.digits
        self.assertEqual(plan.settings.padding_groups, ("1", "3"))
        self.assertEqual(plan.pools, (expected, "v", expected))
        self.assertEqual(plan.total, len(expected) ** 2)

    def test_user_example_is_included_without_enumerating_the_large_product(self):
        plan = build_plan(GenerationSettings(
            mode="substitutions", word="Dog", include_case=True,
            before_length=2, after_length=2,
        ))
        candidate = "#0d0g%X"
        self.assertEqual(len(plan.pools), len(candidate))
        self.assertTrue(all(character in pool for character, pool in zip(candidate, plan.pools)))
        self.assertGreater(plan.total, 1_000_000_000)
        self.assertEqual(plan.samples[0], "AADogAA")

    def test_padding_preserves_case_and_accent_options_in_the_word(self):
        plan = build_plan(GenerationSettings(
            mode="substitutions", word="é", include_case=True, include_accents=True,
            before_length=1, after_length=1, padding_groups=("3",),
        ))
        original_pools = build_substitution_pools("é", include_case=True, include_accents=True)
        self.assertEqual(plan.pools[1:-1], original_pools)
        self.assertEqual(plan.samples[0], "0é0")
        self.assertIn("É", plan.pools[1])
        self.assertIn("e", plan.pools[1])
        self.assertIn("3", plan.pools[1])

    def test_international_padding_has_exact_utf8_estimate(self):
        plan = build_plan(GenerationSettings(
            mode="substitutions", word="Ω", before_length=1,
            padding_groups=("5",),
        ))
        international = international_characters()
        self.assertEqual(plan.pools, (international, "Ω"))
        self.assertEqual(plan.total, len(international))
        self.assertEqual(
            plan.size_bytes,
            len(international.encode("utf-8")) + len(international) * len("Ω\n".encode("utf-8")),
        )
        self.assertIn("界", plan.pools[0])

    def test_invalid_padding_lengths_and_active_groups_are_rejected(self):
        for field in ("before_length", "after_length"):
            for invalid in (-1, 129, True, False, 1.5, "1", None):
                with self.subTest(field=field, value=invalid):
                    with self.assertRaises(ValueError):
                        build_plan(GenerationSettings(mode="substitutions", word="a", **{field: invalid}))
        for groups in ((), ("0",), ("6",), ("3", "unknown"), "3", None):
            with self.subTest(groups=groups):
                with self.assertRaises(ValueError):
                    build_plan(GenerationSettings(
                        mode="substitutions", word="a", before_length=1, padding_groups=groups,
                    ))

    def test_inactive_padding_groups_and_combination_mode_fields_are_ignored(self):
        ordinary = build_plan(GenerationSettings(mode="substitutions", word="aa"))
        for groups in ((), ("6",), None):
            with self.subTest(groups=groups):
                unpadded = build_plan(GenerationSettings(
                    mode="substitutions", word="aa", padding_groups=groups,
                ))
                self.assertEqual(unpadded.pools, ordinary.pools)
                self.assertEqual(unpadded.samples, ordinary.samples)
                self.assertEqual(unpadded.stem, ordinary.stem)
        combinations = build_plan(GenerationSettings(
            groups=("3",), length=1, before_length=-1, after_length="invalid",
            padding_groups=None,
        ))
        self.assertEqual(combinations.samples, tuple(string.digits[:8]))

    def test_both_padding_length_limits_are_inclusive(self):
        # A single-choice test alphabet keeps the boundary job small enough
        # to distinguish valid length 128 from an output-size rejection.
        with patch.dict("wordbender_core.ASCII_GROUPS", {"3": "0"}):
            plan = build_plan(GenerationSettings(
                mode="substitutions", word="v", before_length=128,
                after_length=128, padding_groups=("3",),
            ))
        self.assertEqual(plan.samples, ("0" * 128 + "v" + "0" * 128,))
        self.assertEqual(plan.total, 1)
        self.assertEqual(plan.size_bytes, 258)

    def test_huge_padding_is_rejected_before_preview_enumeration(self):
        with patch("wordbender_core._lines", side_effect=AssertionError("must not enumerate")):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                build_plan(GenerationSettings(
                    mode="substitutions", word="Dog", before_length=128,
                    after_length=128,
                ), max_bytes=4096)


class PaddingSaveTests(unittest.TestCase):
    def test_saved_unicode_padding_uses_exact_lf_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = build_plan(GenerationSettings(
                mode="substitutions", word="é", before_length=1,
                after_length=1, padding_groups=("3",),
            ))
            result = save_plan(plan, Path(directory), threading.Event(), lambda written, total: None)
            expected = "".join(
                left + middle + right + "\n"
                for left in string.digits for middle in ("é", "3") for right in string.digits
            ).encode("utf-8")
            self.assertFalse(result.cancelled)
            self.assertEqual(result.written, 200)
            self.assertEqual(result.path.read_bytes(), expected)
            self.assertEqual(len(expected), plan.size_bytes)
            self.assertNotIn(b"\r\n", expected)

    def test_padded_job_cancellation_preserves_complete_partial_output(self):
        with tempfile.TemporaryDirectory() as directory:
            plan = build_plan(GenerationSettings(
                mode="substitutions", word="a", before_length=1,
                after_length=2, padding_groups=("3",),
            ))
            cancel = threading.Event()

            def cancel_after_first_line(written, total):
                if written:
                    cancel.set()

            result = save_plan(plan, Path(directory), cancel, cancel_after_first_line)
            self.assertTrue(result.cancelled)
            self.assertEqual(result.written, 1)
            self.assertTrue(result.path.name.endswith(".partial.txt"))
            self.assertEqual(result.path.read_bytes(), b"0a00\n")
            self.assertEqual(list(Path(directory).iterdir()), [result.path])


if __name__ == "__main__":
    unittest.main()
