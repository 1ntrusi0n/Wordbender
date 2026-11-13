"""Independent rule semantics and read-only search regression checks."""

import hashlib
from pathlib import Path
import tempfile
import threading
import tracemalloc
import unittest
from unittest.mock import patch

from wordlist_filter import (
    FilterError,
    FilterRule,
    UTF8_BOM,
    filter_matching,
    search_wordlist,
    validate_rule,
)


class RuleValidationTests(unittest.TestCase):
    def test_invalid_active_rules_are_rejected(self):
        rules = (
            FilterRule(mode="unknown"),
            FilterRule(mode="prefix", prefix=""),
            FilterRule(mode="prefix", prefix="line\nbreak"),
            FilterRule(mode="length", length=-1),
            FilterRule(mode="length", length=1_000_001),
            FilterRule(mode="length", length=True),
            FilterRule(mode="length", length=2.5),
            FilterRule(mode="hash", hash_types=()),
            FilterRule(mode="hash", hash_types=("unknown",)),
            FilterRule(mode="hash", hash_types="hex32"),
        )
        for rule in rules:
            with self.subTest(rule=rule):
                with self.assertRaises(ValueError):
                    validate_rule(rule)

    def test_length_boundaries_and_hash_format_selection_are_valid(self):
        for rule in (
            FilterRule(mode="length", length=0),
            FilterRule(mode="length", length=1_000_000),
            FilterRule(mode="hash", hash_types=("hex32",)),
            FilterRule(mode="hash", hash_types=("hex40", "hex64", "hex128", "bcrypt")),
        ):
            with self.subTest(rule=rule):
                validate_rule(rule)


class HashAndSearchTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.path = self.directory / "words.txt"

    def search(self, rule, *, cancel=None, progress=None):
        return search_wordlist(
            self.path, rule, cancel if cancel is not None else threading.Event(),
            progress if progress is not None else lambda update: None,
        )

    def filter(self, rule, *, cancel=None, progress=None):
        return filter_matching(
            self.path, rule, cancel if cancel is not None else threading.Event(),
            progress if progress is not None else lambda update: None,
        )

    def assert_only_source_remains(self):
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def assert_search_and_filter(self, contents, rule, expected, matched):
        self.path.write_bytes(contents)
        before = self.path.stat()
        found = self.search(rule)
        after = self.path.stat()
        self.assertEqual(self.path.read_bytes(), contents)
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        self.assertEqual(found.matched_lines, matched)
        self.assertEqual(found.processed_bytes, len(contents))
        self.assertEqual(found.total_bytes, len(contents))
        self.assertFalse(found.cancelled)
        self.assert_only_source_remains()
        removed = self.filter(rule)
        self.assertEqual(removed.removed_lines, found.matched_lines)
        self.assertEqual(removed.kept_lines, found.kept_lines)
        self.assertEqual(self.path.read_bytes(), expected)
        self.assert_only_source_remains()
        return found

    def test_known_hex_digests_and_uppercase_forms_match_complete_lines(self):
        digests = [algorithm(b"password").hexdigest().encode("ascii") for algorithm in (
            hashlib.md5, hashlib.sha1, hashlib.sha256, hashlib.sha512,
        )]
        candidates = [variant for digest in digests for variant in (digest, digest.upper())]
        ordinary = [b"G" * len(digest) for digest in digests]
        contents = b"\n".join(candidates + ordinary) + b"\n"
        found = self.assert_search_and_filter(
            contents, FilterRule(mode="hash"), b"\n".join(ordinary) + b"\n", len(candidates),
        )
        self.assertEqual([sample.line_number for sample in found.samples], list(range(1, 9)))

    def test_whitespace_username_wrappers_and_wrong_lengths_are_retained(self):
        digest = hashlib.md5(b"password").hexdigest().encode("ascii")
        kept = (
            b" " + digest, digest + b" ", b"\t" + digest,
            b"user:" + digest, digest[:-1], digest + b"0", b"g" * 32,
        )
        contents = digest + b"\r\n" + b"\r\n".join(kept)
        self.assert_search_and_filter(contents, FilterRule(mode="hash"), b"\r\n".join(kept), 1)

    def test_ordinary_hex_text_is_a_candidate_without_proving_it_is_a_hash(self):
        ordinary_hex = b"deadbeef" * 4
        contents = ordinary_hex + b"\nordinary-password\n"
        self.assert_search_and_filter(contents, FilterRule(mode="hash", hash_types=("hex32",)), b"ordinary-password\n", 1)

    def test_hash_type_selection_does_not_remove_other_hash_lengths(self):
        short = b"a" * 32
        long = b"b" * 64
        contents = short + b"\n" + long + b"\n"
        self.assert_search_and_filter(contents, FilterRule(mode="hash", hash_types=("hex64",)), short + b"\n", 1)

    def test_bcrypt_requires_supported_version_cost_and_exact_payload(self):
        payload = b"./ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"[:53]
        self.assertEqual(len(payload), 53)
        valid = [version + cost + b"$" + payload for version in (b"$2a$", b"$2b$", b"$2x$", b"$2y$") for cost in (b"04", b"08", b"31")]
        invalid = [
            b"$2a$03$" + payload, b"$2a$32$" + payload,
            b"$2a$8$" + payload, b"$2z$08$" + payload,
            b"$2b$08$" + payload[:-1], b"$2b$08$" + payload + b"a",
            b"$2y$08$" + payload[:-1] + b"!", b"user:" + valid[0],
            b" " + valid[0], valid[0] + b" ",
        ]
        contents = b"\n".join(valid + invalid) + b"\n"
        self.assert_search_and_filter(contents, FilterRule(mode="hash", hash_types=("bcrypt",)), b"\n".join(invalid) + b"\n", len(valid))

    def test_utf8_length_counts_code_points_and_invalid_bytes_individually(self):
        rows = [
            "é界".encode("utf-8"), "😀x".encode("utf-8"), b"\xff\x80",
            b"\xf0\x9f", b"\xc0\xaf", b"ab", "e\u0301".encode("utf-8"),
            "😀".encode("utf-8"), b"abc", "é界z".encode("utf-8"),
        ]
        contents = UTF8_BOM + b"\r\n".join(rows)
        expected = UTF8_BOM + b"\r\n".join(rows[7:])
        # One-byte I/O splits every multibyte character across read boundaries.
        with patch("wordlist_filter.CHUNK_SIZE", 1):
            found = self.assert_search_and_filter(contents, FilterRule(mode="length", length=2), expected, 7)
        self.assertEqual(found.samples[0].text, "é界")
        self.assertEqual(found.samples[2].text, "\ufffd\ufffd")

    def test_empty_lines_match_zero_length_but_lone_carriage_return_is_content(self):
        self.assert_search_and_filter(b"\n\r\na\r\n\r", FilterRule(mode="length", length=0), b"a\r\n\r", 2)
        self.assert_search_and_filter(b"a\r\na\r", FilterRule(mode="length", length=2), b"a\r\n", 1)

    def test_hash_matching_is_correct_at_every_small_chunk_boundary(self):
        digest = b"0123456789abcdef" * 2
        contents = UTF8_BOM + digest + b"\r\nkeep\n" + digest.upper()
        for size in (1, 2, 3, 7, 31, 32, 33, 64):
            with self.subTest(chunk_size=size), patch("wordlist_filter.CHUNK_SIZE", size):
                self.assert_search_and_filter(contents, FilterRule(mode="hash", hash_types=("hex32",)), UTF8_BOM + b"keep\n", 2)

    def test_search_needs_no_temp_file_free_space_or_replacement(self):
        contents = b"a" * 32 + b"\nkeep\n"
        self.path.write_bytes(contents)
        with patch("wordlist_filter.tempfile.mkstemp", side_effect=AssertionError("search must not create files")):
            with patch("wordlist_filter.shutil.disk_usage", side_effect=AssertionError("search must not require disk space")):
                with patch("wordlist_filter.os.replace", side_effect=AssertionError("search must not replace files")):
                    found = self.search(FilterRule(mode="hash"))
        self.assertEqual(found.matched_lines, 1)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_source_remains()

    def test_search_caps_samples_and_preserves_line_numbers_and_text(self):
        rows = []
        expected_numbers = []
        for number in range(35):
            rows.extend((f"keep-{number}", f"MATCH-{number}"))
            expected_numbers.append(2 * number + 2)
        contents = ("\n".join(rows) + "\n").encode("utf-8")
        self.path.write_bytes(contents)
        found = self.search(FilterRule(mode="prefix", prefix="MATCH"))
        self.assertEqual(found.matched_lines, 35)
        self.assertEqual(found.kept_lines, 35)
        self.assertEqual(len(found.samples), 20)
        self.assertEqual([sample.line_number for sample in found.samples], expected_numbers[:20])
        self.assertEqual([sample.text for sample in found.samples], [f"MATCH-{number}" for number in range(20)])
        self.assertTrue(all(not sample.truncated for sample in found.samples))

    def test_sample_length_limit_counts_unicode_code_points(self):
        exact = "😀" * 256
        long = "😀" * 300
        self.path.write_bytes((exact + "\n" + long).encode("utf-8"))
        with patch("wordlist_filter.CHUNK_SIZE", 3):
            found = self.search(FilterRule(mode="prefix", prefix="😀"))
        self.assertEqual([sample.text for sample in found.samples], [exact, exact])
        self.assertEqual([sample.truncated for sample in found.samples], [False, True])
        self.assertEqual([sample.line_number for sample in found.samples], [1, 2])

    def test_search_of_a_huge_matching_line_keeps_memory_and_samples_bounded(self):
        block = b"x" * (64 * 1024)
        with self.path.open("wb") as stream:
            for _ in range(128):
                stream.write(block)
        original_size = self.path.stat().st_size
        tracemalloc.start()
        try:
            with patch("wordlist_filter.CHUNK_SIZE", len(block)):
                with patch("wordlist_filter.PROCESS_BLOCK_SIZE", 16 * 1024):
                    found = self.search(FilterRule(mode="prefix", prefix="x"))
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 4 * 1024 * 1024)
        self.assertEqual(found.matched_lines, 1)
        self.assertEqual(found.samples[0].text, "x" * 256)
        self.assertTrue(found.samples[0].truncated)
        self.assertEqual(self.path.stat().st_size, original_size)
        self.assert_only_source_remains()

    def test_search_progress_uses_bytes_and_finishes_with_matching_counts(self):
        contents = ("éé\nkeep\n" * 10).encode("utf-8")
        self.path.write_bytes(contents)
        updates = []
        with patch("wordlist_filter.CHUNK_SIZE", 5), patch("wordlist_filter.PROGRESS_INTERVAL", 0):
            found = self.search(FilterRule(mode="length", length=2), progress=updates.append)
        self.assertEqual(updates[0].processed_bytes, 0)
        self.assertEqual(updates[-1].processed_bytes, len(contents))
        self.assertEqual([item.processed_bytes for item in updates], sorted(item.processed_bytes for item in updates))
        self.assertTrue(all(item.total_bytes == len(contents) for item in updates))
        self.assertEqual((found.matched_lines, found.kept_lines), (10, 10))

    def test_cancelled_search_preserves_source_and_reports_partial_scan(self):
        contents = (b"a" * 32 + b"\nkeep\n") * 100
        self.path.write_bytes(contents)
        cancel = threading.Event()

        def stop(update):
            if update.processed_bytes:
                cancel.set()

        found = self.search(FilterRule(mode="hash"), cancel=cancel, progress=stop)
        self.assertTrue(found.cancelled)
        self.assertLess(found.processed_bytes, len(contents))
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_source_remains()

    def test_cancelled_hash_removal_preserves_source_and_cleans_temp(self):
        contents = (b"a" * 32 + b"\nkeep\n") * 100
        self.path.write_bytes(contents)
        cancel = threading.Event()

        def stop(update):
            if update.processed_bytes:
                cancel.set()

        result = self.filter(FilterRule(mode="hash"), cancel=cancel, progress=stop)
        self.assertTrue(result.cancelled)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_source_remains()

    def test_source_changes_during_search_or_removal_are_reported(self):
        contents = b"a" * 32 + b"\nkeep\n"
        for operation in (self.search, self.filter):
            with self.subTest(operation=operation.__name__):
                self.path.write_bytes(contents)
                changed = False

                def mutate(update):
                    nonlocal changed
                    if update.processed_bytes and not changed:
                        with self.path.open("ab") as stream:
                            stream.write(b"external edit\n")
                        changed = True

                with self.assertRaisesRegex(FilterError, "changed"):
                    operation(FilterRule(mode="hash"), progress=mutate)
                self.assertEqual(self.path.read_bytes(), contents + b"external edit\n")
                self.assert_only_source_remains()


if __name__ == "__main__":
    unittest.main()
