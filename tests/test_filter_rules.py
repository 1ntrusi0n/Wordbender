"""Rule boundaries, Unicode lengths, and bounded read-only previews."""

from pathlib import Path
import tempfile
import threading
import tracemalloc
import unittest
from unittest.mock import patch

from wordlist_filter import (
    FilterError, FilterRule, UTF8_BOM, filter_matching, search_wordlist, validate_rule,
)


class RuleValidationTests(unittest.TestCase):
    def test_only_active_fields_are_validated(self):
        for rule in (
            FilterRule(prefix="literal", length=True, hash_types=None),
            FilterRule(mode="length", prefix=None, length=0, hash_types=None),
            FilterRule(mode="length", length=1_000_000),
            FilterRule(mode="hash", prefix=None, length=None, hash_types=("hex32", "hex32")),
        ):
            with self.subTest(rule=rule):
                self.assertIsNone(validate_rule(rule))

    def test_invalid_rules_are_rejected(self):
        invalid = [None, FilterRule(mode="unknown"), FilterRule(prefix="")]
        invalid += [FilterRule(mode="length", length=value) for value in (-1, 1_000_001, True, False, 1.5, "32", None)]
        invalid += [FilterRule(mode="hash", hash_types=value) for value in ((), ("md5",), "hex32", None)]
        for rule in invalid:
            with self.subTest(rule=rule):
                with self.assertRaises(ValueError):
                    validate_rule(rule)


class RuleScanningTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.directory = Path(self.temporary_directory.name)
        self.path = self.directory / "words.txt"

    def search(self, contents, rule, *, chunk_size=7, progress=None, cancel=None):
        self.path.write_bytes(contents)
        with patch("wordlist_filter.CHUNK_SIZE", chunk_size):
            return search_wordlist(
                self.path, rule, cancel if cancel is not None else threading.Event(),
                progress if progress is not None else lambda value: None,
            )

    def test_empty_line_rule_distinguishes_crlf_and_lone_cr_at_eof(self):
        contents = b"\n\r\n\r\r\nnot empty\n\r"
        rule = FilterRule(mode="length", length=0)
        result = self.search(contents, rule, chunk_size=1)
        self.assertEqual((result.matched_lines, result.kept_lines), (2, 3))
        self.assertEqual([(sample.line_number, sample.text) for sample in result.samples], [(1, ""), (2, "")])
        filtered = filter_matching(self.path, rule, threading.Event(), lambda value: None)
        self.assertEqual((filtered.removed_lines, filtered.kept_lines), (2, 3))
        self.assertEqual(self.path.read_bytes(), b"\r\r\nnot empty\n\r")

    def test_unicode_and_invalid_byte_lengths_across_small_chunks(self):
        lines = ["é界😀".encode(), b"abc", b"\xff\xfea", b"ab", "😀😀😀😀".encode(), b"a\r", b"ab\r"]
        contents = UTF8_BOM + b"\r\n".join(lines[:-1]) + b"\r\n" + lines[-1]
        rule = FilterRule(mode="length", length=3)
        for chunk_size in range(1, 24):
            with self.subTest(chunk_size=chunk_size):
                result = self.search(contents, rule, chunk_size=chunk_size)
                self.assertEqual(result.matched_lines, 4)
                self.assertEqual([item.line_number for item in result.samples], [1, 2, 3, 7])
                self.assertEqual([item.text for item in result.samples], ["é界😀", "abc", "��a", "ab\r"])
                self.assertEqual(self.path.read_bytes(), contents)
                filtered = filter_matching(self.path, rule, threading.Event(), lambda value: None)
                self.assertEqual(filtered.removed_lines, 4)
                self.assertEqual(self.path.read_bytes(), UTF8_BOM + b"ab\r\n" + "😀😀😀😀".encode() + b"\r\na\r\r\n")

    def test_bcrypt_versions_cost_bounds_and_exact_lengths(self):
        good = [f"$2{version}${cost}$".encode() + b"A" * 53 for version, cost in (("a", "04"), ("b", "09"), ("x", "10"), ("y", "31"))]
        bad = [
            b"$2b$03$" + b"A" * 53, b"$2b$32$" + b"A" * 53,
            b"$2z$10$" + b"A" * 53, b"$2b$10$" + b"A" * 52,
            b"$2b$10$" + b"A" * 54, b"$2b$10$" + b"A" * 52 + b"_",
        ]
        contents = b"\r\n".join(good + bad)
        result = self.search(contents, FilterRule(mode="hash", hash_types=("bcrypt",)), chunk_size=3)
        self.assertEqual((result.matched_lines, result.kept_lines), (4, 6))
        self.assertEqual([sample.text.encode() for sample in result.samples], good)

    def test_hash_rules_are_whole_line_and_keep_nonhex_same_length_words(self):
        hex32 = b"0123456789abcdefABCDEF0123456789"
        contents = b"\n".join((hex32, b"g" * 32, b" " + hex32, hex32 + b"x", hex32 * 2, hex32 + b"\r"))
        result = self.search(contents, FilterRule(mode="hash", hash_types=("hex32", "hex32")))
        self.assertEqual((result.matched_lines, result.kept_lines), (1, 5))
        self.assertEqual([item.line_number for item in result.samples], [1])

    def test_search_never_creates_temp_or_checks_free_space(self):
        self.path.write_bytes(b"a" * 32 + b"\nother\n")
        before = self.path.stat()
        with patch("wordlist_filter.tempfile.mkstemp", side_effect=AssertionError("must not create temp")):
            with patch("wordlist_filter.shutil.disk_usage", side_effect=AssertionError("must not check free space")):
                with patch("wordlist_filter.os.replace", side_effect=AssertionError("must not replace")):
                    result = search_wordlist(self.path, FilterRule(mode="hash"), threading.Event(), lambda value: None)
        after = self.path.stat()
        self.assertEqual(result.matched_lines, 1)
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_sample_counts_and_line_numbers_after_long_streamed_lines(self):
        content = UTF8_BOM + b"keep\n" + b"huge nonmatch " + b"x" * 10000 + b"\n"
        expected_numbers = []
        for index in range(25):
            content += ("é" + "😀" * (255 if index else 256)).encode() + b"\r\n"
            expected_numbers.append(index + 3)
        result = self.search(content, FilterRule(prefix="é"), chunk_size=13)
        self.assertEqual((result.matched_lines, result.kept_lines), (25, 2))
        self.assertEqual(len(result.samples), 20)
        self.assertEqual([sample.line_number for sample in result.samples], expected_numbers[:20])
        self.assertTrue(result.samples[0].truncated)
        self.assertFalse(result.samples[1].truncated)
        self.assertTrue(all(len(sample.text) == 256 for sample in result.samples))
        self.assertTrue(all(sample.text.startswith("é") for sample in result.samples))

    def test_prefix_samples_across_prefix_and_crlf_boundaries(self):
        prefix = "é" * 40 + "$"
        raw = prefix.encode()
        contents = raw + b"first\r\nkeep\n" + raw + b"last\r"
        result = self.search(contents, FilterRule(prefix=prefix), chunk_size=1)
        self.assertEqual([sample.line_number for sample in result.samples], [1, 3])
        self.assertEqual([sample.text for sample in result.samples], [prefix + "first", prefix + "last\r"])
        self.assertTrue(all(not sample.truncated for sample in result.samples))

    def test_search_detects_changes_in_final_progress_callback(self):
        contents = b"match\nkeep\n"

        def modify(value):
            if value.processed_bytes == value.total_bytes:
                with self.path.open("ab") as output:
                    output.write(b"external change\n")

        with self.assertRaisesRegex(FilterError, "changed"):
            self.search(contents, FilterRule(prefix="match"), progress=modify)
        self.assertEqual(self.path.read_bytes(), contents + b"external change\n")
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_cancelled_search_reports_completed_matches_without_writes(self):
        contents = b"x\n" * 1000
        cancel = threading.Event()

        def stop(value):
            if value.processed_bytes:
                cancel.set()

        result = self.search(contents, FilterRule(mode="length", length=1), cancel=cancel, progress=stop)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.processed_bytes, 4)
        self.assertEqual(result.matched_lines, 2)
        self.assertEqual([sample.line_number for sample in result.samples], [1, 2])
        self.assertEqual(self.path.read_bytes(), contents)
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_long_nonmatching_line_does_not_grow_candidate_memory(self):
        block = b"x" * (64 * 1024)
        for rule in (FilterRule(mode="length", length=3), FilterRule(mode="hash")):
            with self.subTest(mode=rule.mode):
                with self.path.open("wb") as output:
                    for _ in range(128):
                        output.write(block)
                    output.write(b"\n")
                    output.write(b"abc\n" if rule.mode == "length" else b"a" * 32 + b"\n")
                tracemalloc.start()
                try:
                    with patch("wordlist_filter.CHUNK_SIZE", len(block)):
                        result = search_wordlist(self.path, rule, threading.Event(), lambda value: None)
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                self.assertLess(peak, 2 * 1024 * 1024)
                self.assertEqual((result.matched_lines, result.kept_lines), (1, 1))
                self.assertEqual(result.samples[0].line_number, 2)

    def test_dense_short_line_search_checks_cancellation_in_smaller_batches(self):
        contents = b"\n" * (300 * 1024)
        cancel = threading.Event()

        def stop(value):
            if value.processed_bytes > 4:
                cancel.set()

        with patch("wordlist_filter.PROGRESS_INTERVAL", 0):
            result = self.search(
                contents, FilterRule(mode="length", length=0),
                chunk_size=len(contents), cancel=cancel, progress=stop,
            )
        self.assertTrue(result.cancelled)
        self.assertLessEqual(result.processed_bytes, 4 + 64 * 1024)
        self.assertEqual(result.matched_lines, result.processed_bytes)
        self.assertEqual(self.path.read_bytes(), contents)


if __name__ == "__main__":
    unittest.main()
