"""Behavioral checks for planning and saving bounded generation jobs."""

import itertools
from pathlib import Path
import string
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from wordbender_core import GenerationError, GenerationSettings, build_plan, save_plan


class GenerationPlanTests(unittest.TestCase):
    def test_ascii_groups_keep_the_original_character_order(self):
        groups = {
            "1": string.ascii_uppercase,
            "2": string.ascii_lowercase,
            "3": string.digits,
            "4": string.punctuation,
        }
        for key, characters in groups.items():
            with self.subTest(group=key):
                plan = build_plan(GenerationSettings(groups=(key,), length=1))
                self.assertEqual(plan.characters, characters)
                self.assertEqual(plan.total, len(characters))
                self.assertEqual(plan.samples, tuple(characters[:8]))

    def test_combined_groups_use_each_character_once(self):
        plan = build_plan(GenerationSettings(groups=("4", "3", "2", "1", "3"), length=1))
        expected = string.ascii_uppercase + string.ascii_lowercase + string.digits + string.punctuation
        self.assertEqual(plan.characters, expected)
        self.assertEqual(plan.total, len(set(expected)))

    def test_international_pool_preserves_unicode_and_exact_byte_count(self):
        plan = build_plan(GenerationSettings(groups=("5",), length=1, prefix="é", suffix="界"))
        for character in ("é", "α", "界", "\u0301"):
            self.assertIn(character, plan.characters)
        for character in (" ", "\t", "\n", "\x00", "\ud800", "\ue000"):
            self.assertNotIn(character, plan.characters)
        expected_bytes = len(plan.characters.encode("utf-8")) + len(plan.characters) * len("é界\n".encode("utf-8"))
        self.assertEqual(plan.total, len(plan.characters))
        self.assertEqual(plan.size_bytes, expected_bytes)

    def test_repeated_letters_are_substituted_independently(self):
        plan = build_plan(GenerationSettings(mode="substitutions", word="aa"))
        expected = ("aa", "a@", "a4", "@a", "@@", "@4", "4a", "4@", "44")
        self.assertEqual(plan.pools, ("a@4", "a@4"))
        self.assertEqual(plan.total, len(expected))
        self.assertEqual(plan.samples, expected[:8])
        self.assertEqual(plan.size_bytes, len("\n".join(expected).encode("utf-8")) + 1)

    def test_case_variants_keep_original_first_and_skip_expansions(self):
        plan = build_plan(GenerationSettings(mode="substitutions", word="eß", include_case=True))
        self.assertEqual(plan.samples[0], "eß")
        self.assertIn("E", plan.pools[0])
        self.assertIn("3", plan.pools[0])
        self.assertEqual(plan.pools[1], "ß")
        self.assertEqual(len(plan.pools[0]), len(set(plan.pools[0])))

    def test_accent_variants_have_exact_utf8_estimates(self):
        plan = build_plan(GenerationSettings(mode="substitutions", word="é", include_accents=True))
        self.assertEqual(plan.samples[0], "é")
        self.assertIn("e", plan.pools[0])
        self.assertIn("3", plan.pools[0])
        self.assertIn("è", plan.pools[0])
        self.assertNotIn("E", plan.pools[0])
        self.assertEqual(plan.total, len(plan.pools[0]))
        self.assertEqual(plan.size_bytes, sum(len(c.encode("utf-8")) + 1 for c in plan.pools[0]))

    def test_invalid_settings_are_rejected(self):
        invalid = (
            {"mode": "unknown"},
            {"groups": ()},
            {"groups": ("6",)},
            {"length": 0},
            {"length": -1},
            {"length": 129},
            {"prefix": "line\nbreak"},
            {"suffix": "tab\t"},
            {"mode": "substitutions", "word": ""},
            {"mode": "substitutions", "word": "a\rb"},
        )
        for changes in invalid:
            with self.subTest(settings=changes):
                with self.assertRaises(ValueError):
                    build_plan(GenerationSettings(**changes))

    def test_size_limit_accepts_exact_fit_and_rejects_one_byte_less(self):
        for settings in (
            GenerationSettings(groups=("3",), length=2, prefix="é"),
            GenerationSettings(mode="substitutions", word="éa", include_case=True),
        ):
            with self.subTest(mode=settings.mode):
                plan = build_plan(settings)
                self.assertEqual(build_plan(settings, max_bytes=plan.size_bytes).size_bytes, plan.size_bytes)
                with self.assertRaises(ValueError):
                    build_plan(settings, max_bytes=plan.size_bytes - 1)

    def test_enormous_product_is_rejected_with_a_small_size_limit(self):
        with self.assertRaises(ValueError):
            build_plan(GenerationSettings(groups=("3",), length=128), max_bytes=1024)


class SavePlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.directory = Path(self.temporary_directory.name)

    def save(self, plan, cancel=None, progress=None):
        return save_plan(
            plan,
            self.directory,
            cancel if cancel is not None else threading.Event(),
            progress if progress is not None else lambda written, total: None,
        )

    def test_all_combination_masks_preserve_text_and_write_lf(self):
        for prefix, suffix in (("", ""), ("dog ", ""), ("", " cat"), ("é ", " 界")):
            with self.subTest(prefix=prefix, suffix=suffix):
                plan = build_plan(GenerationSettings(groups=("3",), length=2, prefix=prefix, suffix=suffix))
                expected = tuple(prefix + "".join(chars) + suffix for chars in itertools.product(string.digits, repeat=2))
                result = self.save(plan)
                expected_bytes = ("\n".join(expected) + "\n").encode("utf-8")
                self.assertFalse(result.cancelled)
                self.assertEqual(result.written, 100)
                self.assertEqual(result.path.read_bytes(), expected_bytes)
                self.assertEqual(result.path.stat().st_size, plan.size_bytes)
                self.assertEqual(plan.samples, expected[:8])

    def test_substitutions_save_every_independent_result(self):
        plan = build_plan(GenerationSettings(mode="substitutions", word="aa"))
        result = self.save(plan)
        self.assertEqual(result.path.read_bytes(), b"aa\na@\na4\n@a\n@@\n@4\n4a\n4@\n44\n")
        self.assertEqual(result.written, plan.total)
        self.assertEqual(result.path.stat().st_size, plan.size_bytes)

    def test_saved_unicode_substitutions_match_the_size_estimate(self):
        plan = build_plan(GenerationSettings(mode="substitutions", word="é", include_case=True, include_accents=True))
        result = self.save(plan)
        contents = result.path.read_bytes()
        self.assertEqual(len(contents), plan.size_bytes)
        self.assertEqual(contents.count(b"\n"), plan.total)
        self.assertTrue(contents.startswith("é\n".encode("utf-8")))
        self.assertNotIn(b"\r\n", contents)

    def test_existing_files_are_never_overwritten(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=1))
        existing = self.directory / (plan.stem + ".txt")
        existing.write_bytes(b"existing contents\n")
        first = self.save(plan)
        second = self.save(plan)
        self.assertEqual(existing.read_bytes(), b"existing contents\n")
        self.assertEqual(len({existing, first.path, second.path}), 3)
        self.assertEqual(first.path.read_bytes(), second.path.read_bytes())

    def test_progress_is_monotonic_and_finishes_at_total(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=3))
        updates = []
        result = self.save(plan, progress=lambda written, total: updates.append((written, total)))
        self.assertFalse(result.cancelled)
        self.assertTrue(updates)
        self.assertEqual(updates[-1], (plan.total, plan.total))
        self.assertEqual([written for written, _ in updates], sorted(written for written, _ in updates))
        self.assertTrue(all(0 <= written <= plan.total and total == plan.total for written, total in updates))

    def test_pre_cancelled_job_creates_no_file(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=1))
        cancel = threading.Event()
        cancel.set()
        result = self.save(plan, cancel=cancel)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.written, 0)
        self.assertIsNone(result.path)
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_cancellation_retains_complete_lines_in_a_partial_file(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=4))
        cancel = threading.Event()
        existing = self.directory / (plan.stem + ".partial.txt")
        existing.write_bytes(b"earlier partial output\n")

        def stop_after_progress(written, total):
            if written:
                cancel.set()

        result = self.save(plan, cancel=cancel, progress=stop_after_progress)
        self.assertTrue(result.cancelled)
        self.assertGreater(result.written, 0)
        self.assertLess(result.written, plan.total)
        self.assertTrue(result.path.name.endswith(".partial.txt"))
        self.assertNotEqual(result.path, existing)
        self.assertEqual(existing.read_bytes(), b"earlier partial output\n")
        contents = result.path.read_bytes()
        self.assertTrue(contents.endswith(b"\n"))
        self.assertEqual(len(contents.splitlines()), result.written)
        expected = (f"{number:04d}\n" for number in range(result.written))
        self.assertEqual(contents, "".join(expected).encode("ascii"))

    def test_failure_after_output_reports_the_retained_partial_file(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=2))

        def fail_after_progress(written, total):
            if written:
                raise OSError("simulated output failure")

        with self.assertRaises(GenerationError) as raised:
            self.save(plan, progress=fail_after_progress)
        retained = raised.exception.partial_path
        self.assertIsNotNone(retained)
        self.assertTrue(retained.name.endswith(".partial.txt"))
        self.assertEqual(retained.read_bytes(), b"00\n")
        self.assertIn("simulated output failure", str(raised.exception))

    def test_available_disk_space_is_rechecked_before_creating_a_file(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=1))
        with patch("wordbender_core.shutil.disk_usage", return_value=SimpleNamespace(free=plan.size_bytes - 1)):
            with self.assertRaises(GenerationError) as raised:
                self.save(plan)
        self.assertIsNone(raised.exception.partial_path)
        self.assertEqual(list(self.directory.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
