"""Binary preservation, bounded streaming, and safe source replacement."""

import os
from pathlib import Path
import stat
import tempfile
import threading
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from wordlist_filter import FilterError, UTF8_BOM, filter_wordlist, validate_prefix


class PrefixValidationTests(unittest.TestCase):
    def test_literal_spaces_metacharacters_and_unicode_are_preserved(self):
        for prefix in (" $2a$08$ ", ".*[x]\\", "é界", "\t", "😀" * 4096):
            with self.subTest(prefix=prefix[:20]):
                self.assertEqual(validate_prefix(prefix), prefix.encode("utf-8"))

    def test_empty_control_surrogate_and_overlong_prefixes_are_rejected(self):
        for prefix in ("", "a\rb", "a\nb", "a\0b", "\ud800", "x" * 4097, None, 12):
            with self.subTest(prefix=repr(prefix)[:30]):
                with self.assertRaises(ValueError):
                    validate_prefix(prefix)


class WordlistFilterTests(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.directory = Path(self.temporary_directory.name)
        self.path = self.directory / "words.txt"

    def run_filter(self, contents, prefix="DROP", *, cancel=None, progress=None, chunk_size=None):
        self.path.write_bytes(contents)
        kwargs = (
            self.path, prefix, cancel if cancel is not None else threading.Event(),
            progress if progress is not None else lambda value: None,
        )
        if chunk_size is None:
            return filter_wordlist(*kwargs)
        with patch("wordlist_filter.CHUNK_SIZE", chunk_size):
            return filter_wordlist(*kwargs)

    def assert_only_original_remains(self):
        self.assertEqual(list(self.directory.iterdir()), [self.path])

    def test_literal_prefix_is_case_sensitive_and_anchored(self):
        contents = b"$2a$08$one\nkeep $2a$08$inside\n$2A$08$case\n$2a$080near\n$2a$08$two\n"
        result = self.run_filter(contents, "$2a$08$")
        self.assertEqual(self.path.read_bytes(), b"keep $2a$08$inside\n$2A$08$case\n$2a$080near\n")
        self.assertEqual((result.kept_lines, result.removed_lines), (3, 2))
        self.assertFalse(result.cancelled)
        self.assertEqual(result.processed_bytes, len(contents))
        self.assertEqual(result.total_bytes, len(contents))
        self.assert_only_original_remains()

    def test_all_small_chunk_boundaries_preserve_bytes_and_line_endings(self):
        prefix = "é[.*]"
        matching = prefix.encode("utf-8")
        contents = (
            b"\nkeep\r\n" + matching + b"first\r\n"
            + b"near:" + matching + b"\n" + matching + b"\n"
            + b"\xff\x80binary\n" + matching + b"unterminated"
        )
        expected = b"\nkeep\r\nnear:" + matching + b"\n\xff\x80binary\n"
        for chunk_size in range(1, 65):
            with self.subTest(chunk_size=chunk_size):
                result = self.run_filter(contents, prefix, chunk_size=chunk_size)
                self.assertEqual(self.path.read_bytes(), expected)
                self.assertEqual((result.kept_lines, result.removed_lines), (4, 3))
                self.assertEqual(result.processed_bytes, len(contents))
                self.assert_only_original_remains()

    def test_prefix_split_across_many_chunks_and_short_final_prefix(self):
        prefix = "é" * 20 + "$"
        encoded = prefix.encode("utf-8")
        contents = encoded + b"remove\n" + encoded[:-1]
        result = self.run_filter(contents, prefix, chunk_size=1)
        self.assertEqual(self.path.read_bytes(), encoded[:-1])
        self.assertEqual((result.kept_lines, result.removed_lines), (1, 1))

    def test_unterminated_last_line_is_preserved_or_removed_exactly(self):
        cases = (
            (b"DROP\nkeep", b"keep", 1, 1),
            (b"keep\r\nDROP", b"keep\r\n", 1, 1),
            (b"DROP", b"", 0, 1),
            (b"DRO", b"DRO", 1, 0),
        )
        for contents, expected, kept, removed in cases:
            with self.subTest(contents=contents):
                result = self.run_filter(contents, chunk_size=2)
                self.assertEqual(self.path.read_bytes(), expected)
                self.assertEqual((result.kept_lines, result.removed_lines), (kept, removed))

    def test_utf8_bom_is_preserved_and_not_part_of_the_first_entry(self):
        for chunk_size in (1, 2, 3, 4, 11):
            with self.subTest(chunk_size=chunk_size):
                result = self.run_filter(UTF8_BOM + b"DROPfirst\r\nkeep\nDROPtail", chunk_size=chunk_size)
                self.assertEqual(self.path.read_bytes(), UTF8_BOM + b"keep\n")
                self.assertEqual((result.kept_lines, result.removed_lines), (1, 2))
        result = self.run_filter(UTF8_BOM + b"DROPall\n")
        self.assertEqual(self.path.read_bytes(), UTF8_BOM)
        self.assertEqual((result.kept_lines, result.removed_lines), (0, 1))

    def test_utf16_and_utf32_boms_are_rejected_without_changes(self):
        for bom in (b"\xff\xfe", b"\xfe\xff", b"\xff\xfe\0\0", b"\0\0\xfe\xff"):
            with self.subTest(bom=bom):
                contents = bom + b"D\0R\0O\0P\0\n\0"
                with self.assertRaisesRegex(FilterError, "UTF-16 and UTF-32"):
                    self.run_filter(contents)
                self.assertEqual(self.path.read_bytes(), contents)
                self.assert_only_original_remains()

    def test_no_matches_does_not_replace_original(self):
        contents = b"keep\r\nanother\nend"
        self.path.write_bytes(contents)
        original = self.path.stat()
        with patch("wordlist_filter.os.replace", side_effect=AssertionError("must not replace")):
            result = filter_wordlist(self.path, "DROP", threading.Event(), lambda value: None)
        current = self.path.stat()
        self.assertEqual((current.st_ino, current.st_mtime_ns), (original.st_ino, original.st_mtime_ns))
        self.assertEqual(self.path.read_bytes(), contents)
        self.assertEqual((result.kept_lines, result.removed_lines), (3, 0))
        self.assert_only_original_remains()

    def test_empty_bom_only_and_all_removed_files(self):
        for contents, expected, removed in ((b"", b"", 0), (UTF8_BOM, UTF8_BOM, 0), (b"DROP\nDROP\r\n", b"", 2)):
            with self.subTest(contents=contents):
                result = self.run_filter(contents, chunk_size=1)
                self.assertEqual(self.path.read_bytes(), expected)
                self.assertEqual((result.kept_lines, result.removed_lines), (0, removed))
                self.assertEqual(result.processed_bytes, len(contents))
                self.assert_only_original_remains()

    def test_byte_progress_is_monotonic_and_finishes_with_complete_counts(self):
        updates = []
        contents = b"DROPone\nkeep\r\nDROPtwo\nlast"
        with patch("wordlist_filter.PROGRESS_INTERVAL", 0):
            result = self.run_filter(contents, progress=updates.append, chunk_size=3)
        self.assertEqual(updates[0].processed_bytes, 0)
        self.assertEqual(updates[-1].processed_bytes, len(contents))
        self.assertEqual((updates[-1].kept_lines, updates[-1].removed_lines), (2, 2))
        self.assertEqual([item.processed_bytes for item in updates], sorted(item.processed_bytes for item in updates))
        self.assertTrue(all(item.total_bytes == len(contents) for item in updates))
        self.assertEqual(result.processed_bytes, len(contents))

    def test_already_cancelled_does_not_open_or_replace_the_wordlist(self):
        cancel = threading.Event()
        cancel.set()
        updates = []
        contents = b"DROPone\nkeep\n"
        with patch("wordlist_filter.os.open", side_effect=AssertionError("must not open")):
            result = self.run_filter(contents, cancel=cancel, progress=updates.append)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.processed_bytes, 0)
        self.assertEqual(updates[0].processed_bytes, 0)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_original_remains()

    def test_cancel_during_scan_preserves_source_and_removes_temp(self):
        cancel = threading.Event()
        contents = b"DROPone\nkeep\n" * 200

        def stop(value):
            if value.processed_bytes:
                cancel.set()

        result = self.run_filter(contents, cancel=cancel, progress=stop, chunk_size=8)
        self.assertTrue(result.cancelled)
        self.assertLess(result.processed_bytes, len(contents))
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_original_remains()

    def test_cancel_at_final_progress_preserves_original(self):
        contents = b"DROPone\nkeep\n"
        cancel = threading.Event()

        def stop(value):
            if value.processed_bytes == value.total_bytes and value.removed_lines:
                cancel.set()

        result = self.run_filter(contents, cancel=cancel, progress=stop, chunk_size=2)
        self.assertTrue(result.cancelled)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_original_remains()

    def test_cancel_can_interrupt_processing_within_a_large_io_chunk(self):
        contents = b"x\n" * (128 * 1024)
        cancel = threading.Event()
        processing_block = 16 * 1024

        def stop(value):
            if value.processed_bytes > 4:
                cancel.set()

        with patch("wordlist_filter.CHUNK_SIZE", len(contents)):
            with patch("wordlist_filter.PROCESS_BLOCK_SIZE", processing_block):
                with patch("wordlist_filter.PROGRESS_INTERVAL", 0):
                    result = self.run_filter(contents, "x", cancel=cancel, progress=stop)
        self.assertTrue(result.cancelled)
        self.assertEqual(result.processed_bytes, 4 + processing_block)
        self.assertEqual(result.removed_lines, result.processed_bytes // 2)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_original_remains()

    def test_low_disk_space_rejects_before_any_temp_is_created(self):
        contents = b"DROPone\nkeep\n"
        with patch("wordlist_filter.shutil.disk_usage", return_value=SimpleNamespace(free=len(contents) - 1)):
            with self.assertRaisesRegex(FilterError, "temporary space"):
                self.run_filter(contents)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_original_remains()

    def test_io_and_callback_failures_preserve_source_and_clean_temp(self):
        contents = b"DROPone\nkeep\n"
        for target in ("wordlist_filter.os.fsync", "wordlist_filter.os.replace"):
            with self.subTest(target=target):
                with patch(target, side_effect=OSError("simulated failure")):
                    with self.assertRaisesRegex(FilterError, "simulated failure") as raised:
                        self.run_filter(contents)
                self.assertIsNone(raised.exception.temp_path)
                self.assertEqual(self.path.read_bytes(), contents)
                self.assert_only_original_remains()

        def fail(value):
            if value.processed_bytes:
                raise OSError("callback failed")

        with self.assertRaisesRegex(FilterError, "callback failed"):
            self.run_filter(contents, progress=fail)
        self.assertEqual(self.path.read_bytes(), contents)
        self.assert_only_original_remains()

    def test_read_only_temp_is_cleaned_after_failed_replacement(self):
        contents = b"DROPone\nkeep\n"
        self.path.write_bytes(contents)
        self.path.chmod(stat.S_IRUSR)
        try:
            with patch("wordlist_filter.os.replace", side_effect=PermissionError("read-only source")):
                with self.assertRaisesRegex(FilterError, "read-only source"):
                    filter_wordlist(self.path, "DROP", threading.Event(), lambda value: None)
            self.assertEqual(self.path.read_bytes(), contents)
            self.assert_only_original_remains()
        finally:
            self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)

    def test_failed_cleanup_reports_retained_temp(self):
        contents = b"DROPone\nkeep\n"
        with patch("wordlist_filter.os.replace", side_effect=OSError("replace failed")):
            with patch("wordlist_filter._remove_temp", side_effect=PermissionError("cleanup failed")):
                with self.assertRaisesRegex(FilterError, "cleanup failed") as raised:
                    self.run_filter(contents)
        self.assertIsNotNone(raised.exception.temp_path)
        self.assertTrue(raised.exception.temp_path.exists())
        self.assertEqual(self.path.read_bytes(), contents)

    def test_source_modification_during_scan_is_not_replaced(self):
        contents = b"DROPone\nkeep\n"
        changed = False

        def modify(value):
            nonlocal changed
            if value.processed_bytes and not changed:
                with self.path.open("ab") as output:
                    output.write(b"external change\n")
                changed = True

        with self.assertRaisesRegex(FilterError, "changed"):
            self.run_filter(contents, progress=modify, chunk_size=2)
        self.assertEqual(self.path.read_bytes(), contents + b"external change\n")
        self.assert_only_original_remains()

    def test_source_modification_in_final_callback_is_not_replaced(self):
        contents = b"DROPone\nkeep\n"

        def modify(value):
            if value.processed_bytes == value.total_bytes:
                with self.path.open("ab") as output:
                    output.write(b"last second change\n")

        with self.assertRaisesRegex(FilterError, "changed"):
            self.run_filter(contents, progress=modify)
        self.assertEqual(self.path.read_bytes(), contents + b"last second change\n")
        self.assert_only_original_remains()

    def test_directory_and_symlink_sources_are_rejected(self):
        with self.assertRaisesRegex(FilterError, "regular"):
            filter_wordlist(self.directory, "DROP", threading.Event(), lambda value: None)
        self.path.write_bytes(b"DROPone\nkeep\n")
        link = self.directory / "link.txt"
        try:
            link.symlink_to(self.path)
        except OSError:
            return  # Windows may not grant symlink creation to this account.
        with self.assertRaisesRegex(FilterError, "symbolic"):
            filter_wordlist(link, "DROP", threading.Event(), lambda value: None)
        self.assertEqual(self.path.read_bytes(), b"DROPone\nkeep\n")

    def test_very_long_unterminated_lines_use_bounded_memory(self):
        block = b"x" * (64 * 1024)
        for prefix in (b"DROP", b"KEEP"):
            with self.subTest(prefix=prefix):
                with self.path.open("wb") as output:
                    output.write(prefix)
                    for _ in range(128):
                        output.write(block)
                size = self.path.stat().st_size
                tracemalloc.start()
                try:
                    with patch("wordlist_filter.CHUNK_SIZE", len(block)):
                        result = filter_wordlist(self.path, "DROP", threading.Event(), lambda value: None)
                    _, peak = tracemalloc.get_traced_memory()
                finally:
                    tracemalloc.stop()
                self.assertLess(peak, 4 * 1024 * 1024)
                self.assertEqual(result.processed_bytes, size)
                self.assertEqual(self.path.stat().st_size, 0 if prefix == b"DROP" else size)
                self.assertEqual((result.kept_lines, result.removed_lines), (0, 1) if prefix == b"DROP" else (1, 0))
                self.assert_only_original_remains()


if __name__ == "__main__":
    unittest.main()
