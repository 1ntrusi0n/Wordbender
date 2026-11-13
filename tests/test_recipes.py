"""Ordered keyword recipes, exact bounded estimates, and streamed output."""

from dataclasses import replace
from datetime import datetime
import itertools
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from generate_Words import build_substitution_pools
from wordbender_core import GenerationSettings, _lines, build_plan, save_plan


def recipe(**changes):
    return GenerationSettings(mode="substitutions", word="v", **changes)


def encoded(lines):
    return "".join(line + "\n" for line in lines).encode("utf-8")


class RecipePlanTests(unittest.TestCase):
    def test_defaults_preserve_existing_word_and_current_year_defaults(self):
        settings = recipe()
        self.assertEqual(settings.words, ())
        self.assertEqual((settings.year_start, settings.year_end), (datetime.now().year - 6, datetime.now().year))
        self.assertFalse(settings.append_numbers or settings.append_years or settings.append_symbols)
        self.assertIsNone(settings.min_length)
        self.assertIsNone(settings.max_length)
        self.assertIsNone(settings.max_results)
        plan = build_plan(settings)
        self.assertEqual((plan.total, plan.available_count, plan.capped), (1, 1, False))
        self.assertEqual(plan.stem, "substitutions_v")
        self.assertEqual(plan.segments[0].suffixes, ("",))

    def test_multiple_seeds_preserve_spaces_deduplicate_exactly_and_ignore_empty(self):
        settings = recipe(words=("v", "", "V", " v ", "v", " "))
        plan = build_plan(settings)
        self.assertEqual(plan.settings.words, ("v", "V", " v ", " "))
        self.assertEqual(tuple(_lines(plan)), ("v", "V", " v ", " "))
        self.assertEqual(plan.size_bytes, len(b"v\nV\n v \n \n"))
        self.assertEqual(plan.pools, ())
        self.assertEqual(tuple(segment.seed for segment in plan.segments), plan.settings.words)

    def test_supplied_words_override_invalid_fallback_and_single_seed_keeps_pools(self):
        plan = build_plan(replace(recipe(words=("a",)), word=None))
        self.assertEqual(plan.pools, ("a@4",))
        self.assertEqual(plan.samples, ("a", "@", "4"))
        self.assertEqual(plan.stem, "substitutions_a")

    def test_overlapping_seed_mutations_are_not_globally_deduplicated(self):
        plan = build_plan(recipe(words=("a", "@")))
        self.assertEqual(tuple(_lines(plan)), ("a", "@", "4", "@"))
        self.assertEqual(plan.total, 4)

    def test_seed_validation_limits_distinct_nonempty_keywords(self):
        invalid = (None, "a", ("", ""), (None,), ("a\nb",), ("a\tb",), ("a" * 129,), ("\ud800",), tuple(f"v{number}" for number in range(1001)))
        for words in invalid:
            with self.subTest(words=repr(words)[:80]), self.assertRaises(ValueError):
                build_plan(recipe(words=words))
        self.assertEqual(build_plan(recipe(words=("v",) * 1001)).total, 1)
        self.assertEqual(build_plan(recipe(words=tuple(f"v{number}" for number in range(1000)) + ("", "v0"))).total, 1000)
        self.assertEqual(build_plan(recipe(words=("v" * 128,))).total, 1)
        with self.assertRaisesRegex(ValueError, "word"):
            build_plan(replace(recipe(), word=""))

    def test_number_year_and_symbol_catalog_order_and_overlap(self):
        plan = build_plan(recipe(
            append_numbers=True, number_start=2024, number_end=2025,
            append_years=True, year_start=2025, year_end=2026,
            append_symbols=True, symbols="!界!",
        ))
        expected = tuple(base + symbol for base in ("", "2024", "2025", "2026") for symbol in ("", "!", "界"))
        self.assertEqual(plan.segments[0].suffixes, expected)
        self.assertEqual(tuple(_lines(plan)), tuple("v" + suffix for suffix in expected))
        self.assertEqual(plan.size_bytes, len(encoded(_lines(plan))))
        self.assertNotIn("20242025", plan.segments[0].suffixes)

    def test_catalog_deduplicates_collisions_between_symbols_and_numbers(self):
        plan = build_plan(recipe(append_numbers=True, number_start=1, number_end=2, append_symbols=True, symbols="12"))
        self.assertEqual(plan.segments[0].suffixes, ("", "1", "2", "11", "12", "21", "22"))
        self.assertEqual(plan.total, 7)

    def test_years_are_four_digits_and_numeric_range_allows_maximum(self):
        plan = build_plan(recipe(append_years=True, year_start=1, year_end=2))
        self.assertEqual(plan.samples, ("v", "v0001", "v0002"))
        plan = build_plan(recipe(append_numbers=True, number_start=2**31 - 1, number_end=2**31 - 1))
        self.assertEqual(plan.samples, ("v", "v2147483647"))
        plan = build_plan(recipe(append_years=True, year_start=9999, year_end=9999))
        self.assertEqual(plan.samples, ("v", "v9999"))

    def test_catalog_capacity_includes_blank_and_rejects_large_ranges_before_preview(self):
        plan = build_plan(recipe(append_numbers=True, number_start=0, number_end=9998))
        self.assertEqual(plan.total, 10_000)
        self.assertEqual(len(plan.segments[0].suffixes), 10_000)
        for settings in (
            recipe(append_numbers=True, number_start=0, number_end=2**31 - 1),
            recipe(append_numbers=True, number_start=0, number_end=9999),
            recipe(append_numbers=True, number_start=0, number_end=5000, append_symbols=True, symbols="!"),
            recipe(append_numbers=True, number_start=0, number_end=9998, append_years=True, year_start=1, year_end=1),
        ):
            with self.subTest(settings=settings), patch("wordbender_core._lines", side_effect=AssertionError("must not enumerate")):
                with self.assertRaises(ValueError):
                    build_plan(settings)

    def test_padding_word_and_structured_suffix_order(self):
        with patch.dict("wordbender_core.ASCII_GROUPS", {"3": "01"}):
            plan = build_plan(recipe(
                words=("a",), before_length=1, after_length=1, padding_groups=("3",),
                append_numbers=True, number_start=7, number_end=8,
                append_symbols=True, symbols="!",
            ))
        suffixes = ("", "!", "7", "7!", "8", "8!")
        expected = tuple(left + middle + right + suffix for left in "01" for middle in "a@4" for right in "01" for suffix in suffixes)
        self.assertEqual(tuple(_lines(plan)), expected)
        self.assertEqual(plan.samples, expected[:8])
        self.assertEqual(plan.size_bytes, len(encoded(expected)))

    def test_length_filters_count_final_unicode_codepoints_and_keep_suffix_order(self):
        plan = build_plan(recipe(
            words=("é", "vv"), append_numbers=True, number_start=9, number_end=10,
            append_symbols=True, symbols="界", min_length=3, max_length=3,
        ))
        expected = ("é9界", "é10", "39界", "310", "vv界", "vv9")
        self.assertEqual(tuple(_lines(plan)), expected)
        self.assertEqual(plan.total, len(expected))
        self.assertEqual(plan.available_count, len(expected))
        self.assertEqual(plan.size_bytes, len(encoded(expected)))
        self.assertFalse(plan.capped)

    def test_length_filters_include_generated_padding_and_skip_ineligible_seeds(self):
        with patch.dict("wordbender_core.ASCII_GROUPS", {"3": "0"}):
            plan = build_plan(recipe(
                words=("v", "vvvv", "vv"), before_length=1, after_length=1,
                padding_groups=("3",), min_length=4, max_length=4,
            ))
        self.assertEqual(plan.samples, ("0vv0",))
        self.assertEqual(tuple(segment.seed for segment in plan.segments), ("vv",))

    def test_no_eligible_results_are_a_valid_empty_plan(self):
        plan = build_plan(recipe(min_length=5, max_results=3), max_bytes=0)
        self.assertEqual((plan.total, plan.available_count, plan.size_bytes), (0, 0, 0))
        self.assertEqual(plan.samples, ())
        self.assertEqual(tuple(_lines(plan)), ())
        self.assertFalse(plan.capped)

    def test_global_result_cap_spans_seeds_in_input_order(self):
        plan = build_plan(recipe(words=("a", "v", "z"), max_results=4))
        self.assertEqual(tuple(_lines(plan)), ("a", "@", "4", "v"))
        self.assertEqual(plan.total, 4)
        self.assertEqual(plan.available_count, 6)
        self.assertEqual(tuple(segment.total for segment in plan.segments), (3, 1, 0))
        self.assertTrue(plan.capped)
        self.assertEqual(plan.size_bytes, 8)

    def test_caps_at_or_above_available_results_are_not_marked_capped(self):
        for cap in (3, 4, 2**63 - 1):
            with self.subTest(cap=cap):
                plan = build_plan(recipe(words=("a",), max_results=cap))
                self.assertEqual(plan.total, 3)
                self.assertEqual(plan.available_count, 3)
                self.assertFalse(plan.capped)

    def test_every_prefix_of_small_unicode_products_has_exact_bytes(self):
        settings = recipe(
            words=("é", "a"), before_length=1, after_length=1, padding_groups=("3",),
            append_numbers=True, number_start=9, number_end=10,
            append_symbols=True, symbols="界",
        )
        with patch.dict("wordbender_core.ASCII_GROUPS", {"3": "0Ω"}):
            full_plan = build_plan(settings)
            expected = tuple(_lines(full_plan))
            for count in range(1, len(expected) + 2):
                with self.subTest(count=count):
                    plan = build_plan(replace(settings, max_results=count))
                    self.assertEqual(tuple(_lines(plan)), expected[:count])
                    self.assertEqual(plan.size_bytes, len(encoded(expected[:count])))
                    self.assertEqual(plan.total, min(count, len(expected)))
                    self.assertEqual(plan.available_count, len(expected))
                    self.assertEqual(plan.capped, count < len(expected))
                    self.assertEqual(sum(segment.size_bytes for segment in plan.segments), plan.size_bytes)

    def test_accent_variants_with_variable_utf8_widths_and_capped_suffixes(self):
        settings = recipe(words=("éa",), include_case=True, include_accents=True, append_symbols=True, symbols="!界", max_results=17)
        pools = build_substitution_pools("éa", True, True)
        expected = tuple("".join(values) for values in itertools.islice(itertools.product(*pools, ("", "!", "界")), 17))
        plan = build_plan(settings)
        self.assertEqual(tuple(_lines(plan)), expected)
        self.assertEqual(plan.size_bytes, len(encoded(expected)))

    def test_huge_product_is_allowed_with_small_cap_and_exact_output_limit(self):
        settings = recipe(before_length=128, after_length=128, max_results=3)
        plan = build_plan(settings, max_bytes=774)
        self.assertEqual(plan.total, 3)
        self.assertEqual(plan.available_count, 94**256)
        self.assertEqual(plan.size_bytes, 774)
        self.assertEqual(len(plan.samples), 3)
        self.assertTrue(plan.capped)
        with patch("wordbender_core._lines", side_effect=AssertionError("must not enumerate")):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                build_plan(settings, max_bytes=773)

    def test_exact_size_limit_applies_to_capped_output_not_full_universe(self):
        settings = recipe(words=("éa", "z"), append_symbols=True, symbols="界", max_results=7)
        plan = build_plan(settings)
        self.assertEqual(build_plan(settings, max_bytes=plan.size_bytes).size_bytes, plan.size_bytes)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            build_plan(settings, max_bytes=plan.size_bytes - 1)

    def test_range_switch_and_limit_validation(self):
        changes = (
            {"append_numbers": 1}, {"append_years": "yes"}, {"append_symbols": None},
            {"append_numbers": True, "number_start": -1},
            {"append_numbers": True, "number_end": 2**31},
            {"append_numbers": True, "number_start": True},
            {"append_numbers": True, "number_start": 3, "number_end": 2},
            {"append_years": True, "year_start": 0},
            {"append_years": True, "year_end": 10_000},
            {"append_years": True, "year_start": 2025, "year_end": 2024},
            {"append_symbols": True, "symbols": "\n"},
            {"append_symbols": True, "symbols": "!" * 129},
            {"append_symbols": True, "symbols": None},
            {"min_length": 5, "max_length": 4},
        )
        for fields in changes:
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                build_plan(recipe(**fields))
        for field in ("min_length", "max_length", "max_results"):
            for value in (0, -1, True, False, 1.5, "1", 2**63):
                with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                    build_plan(recipe(**{field: value}))

    def test_inactive_recipe_fields_are_ignored(self):
        plan = build_plan(recipe(number_start="invalid", number_end=None, year_start=False, year_end=-3, symbols="\n"))
        self.assertEqual(plan.samples, ("v",))
        plan = build_plan(GenerationSettings(
            groups=("3",), length=1, words=None, append_numbers="invalid",
            append_years=None, append_symbols=1,
        ))
        self.assertEqual(plan.total, 10)
        self.assertEqual(plan.available_count, 10)
        self.assertFalse(plan.capped)

    def test_empty_symbols_are_noop_and_literal_spaces_are_preserved(self):
        self.assertEqual(build_plan(recipe(append_symbols=True, symbols="")).samples, ("v",))
        self.assertEqual(build_plan(recipe(append_symbols=True, symbols=" ")).samples, ("v", "v "))


class CombinationLimitTests(unittest.TestCase):
    def test_capped_combinations_with_unicode_masks_have_exact_bytes(self):
        settings = GenerationSettings(groups=("3",), length=3, prefix="é", suffix="界", max_results=13)
        plan = build_plan(settings)
        expected = tuple(f"é{number:03d}界" for number in range(13))
        self.assertEqual(tuple(_lines(plan)), expected)
        self.assertEqual(plan.size_bytes, len(encoded(expected)))
        self.assertEqual((plan.total, plan.available_count, plan.capped), (13, 1000, True))
        self.assertEqual(build_plan(settings, max_bytes=plan.size_bytes).size_bytes, plan.size_bytes)
        with self.assertRaisesRegex(ValueError, "exceeds"):
            build_plan(settings, max_bytes=plan.size_bytes - 1)

    def test_every_capped_unicode_combination_prefix_has_exact_bytes(self):
        with patch.dict("wordbender_core.ASCII_GROUPS", {"3": "aé界"}):
            expected = tuple("".join(values) for values in itertools.product("aé界", repeat=3))
            for cap in range(1, len(expected) + 2):
                with self.subTest(cap=cap):
                    plan = build_plan(GenerationSettings(groups=("3",), length=3, max_results=cap))
                    self.assertEqual(tuple(_lines(plan)), expected[:cap])
                    self.assertEqual(plan.size_bytes, len(encoded(expected[:cap])))
                    self.assertEqual(plan.capped, cap < len(expected))

    def test_common_length_filters_include_prefix_and_suffix_codepoints(self):
        settings = GenerationSettings(groups=("3",), length=2, prefix="é", suffix="界", min_length=4, max_length=4)
        self.assertEqual(build_plan(settings).total, 100)
        for changes in ({"min_length": 5, "max_length": None}, {"max_length": 3, "min_length": None}):
            with self.subTest(changes=changes):
                plan = build_plan(replace(settings, **changes), max_bytes=0)
                self.assertEqual((plan.total, plan.available_count, plan.size_bytes), (0, 0, 0))
                self.assertFalse(plan.capped)
                self.assertEqual(plan.samples, ())
                self.assertEqual(tuple(_lines(plan)), ())

    def test_huge_combinations_can_be_capped_without_enumerating_the_product(self):
        settings = GenerationSettings(groups=("3",), length=128, max_results=2)
        plan = build_plan(settings, max_bytes=258)
        self.assertEqual(plan.available_count, 10**128)
        self.assertEqual(plan.samples, ("0" * 128, "0" * 127 + "1"))
        self.assertEqual(plan.size_bytes, 258)
        with patch("wordbender_core._lines", side_effect=AssertionError("must not enumerate")):
            with self.assertRaisesRegex(ValueError, "exceeds"):
                build_plan(settings, max_bytes=257)

    def test_common_limits_are_validated_in_combinations_mode(self):
        for changes in ({"min_length": -1}, {"max_length": "2"}, {"max_results": False}, {"max_results": 2**63}, {"min_length": 4, "max_length": 3}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                build_plan(GenerationSettings(**changes))

    def test_capped_combinations_save_only_the_planned_prefix(self):
        plan = build_plan(GenerationSettings(groups=("3",), length=3, max_results=13))
        with tempfile.TemporaryDirectory() as directory:
            result = save_plan(plan, Path(directory), threading.Event(), lambda written, total: None)
            self.assertEqual(result.written, 13)
            self.assertEqual(result.path.read_bytes(), encoded(f"{number:03d}" for number in range(13)))
            self.assertEqual(result.path.stat().st_size, plan.size_bytes)


class RecipeSaveTests(unittest.TestCase):
    def test_saved_capped_unicode_recipe_matches_counts_sizes_and_lf(self):
        plan = build_plan(recipe(words=("é", "vv"), append_numbers=True, number_start=9, number_end=10, append_symbols=True, symbols="界", max_results=14))
        expected = encoded(_lines(plan))
        with tempfile.TemporaryDirectory() as directory:
            updates = []
            result = save_plan(plan, Path(directory), threading.Event(), lambda written, total: updates.append((written, total)))
            self.assertFalse(result.cancelled)
            self.assertEqual(result.written, plan.total)
            self.assertEqual(result.path.read_bytes(), expected)
            self.assertEqual(len(expected), plan.size_bytes)
            self.assertEqual(updates[-1], (plan.total, plan.total))
            self.assertNotIn(b"\r\n", expected)

    def test_recipe_cancellation_keeps_complete_partial_lines(self):
        plan = build_plan(recipe(words=("a", "z"), append_numbers=True, number_start=0, number_end=99))
        cancel = threading.Event()

        def stop(written, total):
            if written:
                cancel.set()

        with tempfile.TemporaryDirectory() as directory:
            result = save_plan(plan, Path(directory), cancel, stop)
            self.assertTrue(result.cancelled)
            self.assertEqual(result.written, 1)
            self.assertTrue(result.path.name.endswith(".partial.txt"))
            self.assertEqual(result.path.read_bytes(), b"a\n")

    def test_empty_recipe_can_be_saved_as_empty_file(self):
        plan = build_plan(recipe(min_length=100))
        with tempfile.TemporaryDirectory() as directory:
            result = save_plan(plan, Path(directory), threading.Event(), lambda written, total: None)
            self.assertFalse(result.cancelled)
            self.assertEqual(result.written, 0)
            self.assertEqual(result.path.read_bytes(), b"")


if __name__ == "__main__":
    unittest.main()
