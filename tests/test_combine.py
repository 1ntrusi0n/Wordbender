"""File-level contracts for combining wordlists without changing the inputs."""

import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from wordlist_combine import CombineError, combine_wordlists


class CombineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.first = self.directory / "first.txt"
        self.second = self.directory / "second.txt"
        self.destination = self.directory / "combined.txt"
        self.first.write_bytes(b"Banana\r\napple\nApple\napple\n")
        self.second.write_bytes(b"banana\napple\nApricot")
        self.sources = [self.first, self.second]

    def combine(self, **options):
        options.setdefault("cancel", threading.Event())
        options.setdefault("progress", lambda progress: None)
        return combine_wordlists(self.sources, self.destination, **options)

    def assert_no_temporary_files(self, extra=()):
        self.assertEqual(set(self.directory.iterdir()), set(self.sources) | set(extra))

    def test_all_option_combinations(self):
        entries = [b"Banana", b"apple", b"Apple", b"apple", b"banana", b"apple", b"Apricot"]
        originals = [path.read_bytes() for path in self.sources]
        for unique in (False, True):
            for sort in (False, True):
                with self.subTest(unique=unique, sort=sort):
                    expected = list(dict.fromkeys(entries)) if unique else entries.copy()
                    if sort:
                        expected.sort(key=lambda value: value.decode("utf-8").casefold())
                    result = self.combine(unique=unique, sort=sort, overwrite=self.destination.exists())
                    self.assertFalse(result.cancelled)
                    self.assertEqual(result.path, self.destination)
                    self.assertEqual(result.read_lines, 7)
                    self.assertEqual(result.written_lines, len(expected))
                    self.assertEqual(result.duplicates, 7 - len(expected))
                    self.assertEqual(self.destination.read_bytes(), b"".join(value + b"\n" for value in expected))
                    self.assertEqual([path.read_bytes() for path in self.sources], originals)
                    self.assert_no_temporary_files([self.destination])

    def test_unicode_casefold_ties_are_stable_and_spelling_is_preserved(self):
        self.first.write_text("straße\nSTRASSE\nStrasse\né\nÉ\n", encoding="utf-8")
        self.second.write_text("STRASSE\ne\ne\u0301\n", encoding="utf-8")
        self.combine()
        self.assertEqual(self.destination.read_text(encoding="utf-8"), "e\ne\u0301\nstraße\nSTRASSE\nStrasse\né\nÉ\n")

    def test_boms_whitespace_empty_entries_and_invalid_bytes(self):
        self.first.write_bytes(b"\xef\xbb\xbf\r\n a \r\n\xff\nlast")
        self.second.write_bytes(b"\xef\xbb\xbf\n a \n\xff\n\r\n")
        result = self.combine(sort=False)
        self.assertEqual(self.destination.read_bytes(), b"\n a \n\xff\nlast\n")
        self.assertEqual(result.read_lines, 8)
        self.assertEqual(result.written_lines, 4)

    def test_invalid_bytes_sort_deterministically_without_replacement(self):
        self.first.write_bytes(b"\xff\nZ\n\xf0\x9f\x99\x82\n")
        self.second.write_bytes(b"\xfe\na\n\xff\n")
        entries = [b"\xff", b"Z", "🙂".encode(), b"\xfe", b"a"]
        expected = sorted(entries, key=lambda value: value.decode("utf-8", "surrogateescape").casefold())
        self.combine()
        self.assertEqual(self.destination.read_bytes(), b"".join(value + b"\n" for value in expected))

    def test_empty_and_bom_only_sources_produce_empty_output(self):
        self.first.write_bytes(b"")
        self.second.write_bytes(b"\xef\xbb\xbf")
        result = self.combine()
        self.assertEqual((result.read_lines, result.written_lines), (0, 0))
        self.assertEqual(self.destination.read_bytes(), b"")

    def test_final_newline_does_not_invent_an_entry_and_bare_cr_is_content(self):
        self.first.write_bytes(b"one\n")
        self.second.write_bytes(b"two\r")
        self.combine(unique=False, sort=False)
        self.assertEqual(self.destination.read_bytes(), b"one\ntwo\r\n")

    def test_streaming_mode_does_not_open_sqlite(self):
        with patch.object(sqlite3, "connect", side_effect=AssertionError("Unneeded database")):
            self.combine(unique=False, sort=False)

    def test_two_distinct_files_are_required(self):
        for sources in ([], [self.first], [self.first, self.first]):
            with self.subTest(sources=sources):
                with self.assertRaises((CombineError, ValueError)):
                    combine_wordlists(sources, self.destination, cancel=threading.Event(), progress=lambda value: None)
        self.assert_no_temporary_files()

    def test_hardlink_source_alias_is_not_a_second_file(self):
        alias = self.directory / "alias.txt"
        os.link(self.first, alias)
        with self.assertRaises((CombineError, ValueError)):
            combine_wordlists([self.first, alias], self.destination, cancel=threading.Event(), progress=lambda value: None)
        self.assert_no_temporary_files([alias])

    def test_output_cannot_alias_an_input_even_with_overwrite(self):
        original = self.first.read_bytes()
        alias = self.directory / "alias.txt"
        os.link(self.first, alias)
        for target in (self.first, alias):
            self.destination = target
            with self.assertRaises((CombineError, ValueError)):
                self.combine(overwrite=True)
            self.assertEqual(self.first.read_bytes(), original)
        self.assert_no_temporary_files([alias])

    def test_existing_output_requires_overwrite_and_success_replaces_it(self):
        self.destination.write_bytes(b"existing\n")
        with self.assertRaises(CombineError):
            self.combine()
        self.assertEqual(self.destination.read_bytes(), b"existing\n")
        self.combine(overwrite=True)
        self.assertEqual(self.destination.read_bytes(), b"apple\nApple\nApricot\nBanana\nbanana\n")
        self.assert_no_temporary_files([self.destination])

    def test_unsupported_encodings_preserve_existing_output(self):
        for encoding in ("utf-16", "utf-32", "utf-16-be", "utf-32-be"):
            with self.subTest(encoding=encoding):
                raw = "hello\n".encode(encoding)
                if encoding == "utf-16-be":
                    raw = b"\xfe\xff" + raw
                elif encoding == "utf-32-be":
                    raw = b"\x00\x00\xfe\xff" + raw
                self.second.write_bytes(raw)
                self.destination.write_bytes(b"existing\n")
                with self.assertRaises(CombineError):
                    self.combine(overwrite=True)
                self.assertEqual(self.destination.read_bytes(), b"existing\n")
                self.assert_no_temporary_files([self.destination])

    def test_missing_source_and_invalid_destination(self):
        self.second.unlink()
        with self.assertRaises(CombineError):
            self.combine()
        self.second.write_bytes(b"restored\n")
        self.destination = self.directory
        with self.assertRaises(CombineError):
            self.combine(overwrite=True)
        self.assert_no_temporary_files()

    def test_cancel_at_each_phase_preserves_existing_output(self):
        self.first.write_bytes(b"z\na\n" * 10000)
        for phase in ("reading", "ordering", "writing"):
            with self.subTest(phase=phase):
                cancel = threading.Event()
                phases = []
                self.destination.write_bytes(b"existing\n")

                def stop(progress):
                    phases.append(progress.phase)
                    if progress.phase == phase:
                        cancel.set()

                result = self.combine(cancel=cancel, progress=stop, overwrite=True)
                self.assertIn(phase, phases)
                self.assertTrue(result.cancelled)
                self.assertIsNone(result.path)
                self.assertEqual(self.destination.read_bytes(), b"existing\n")
                self.assert_no_temporary_files([self.destination])

    def test_pre_cancelled_job_does_not_create_output(self):
        cancel = threading.Event()
        cancel.set()
        result = self.combine(cancel=cancel)
        self.assertTrue(result.cancelled)
        self.assertIsNone(result.path)
        self.assert_no_temporary_files()

    def test_source_change_before_publish_aborts(self):
        changed = False

        def change(progress):
            nonlocal changed
            if progress.phase == "writing" and not changed:
                self.first.write_bytes(b"changed externally\n")
                changed = True

        with self.assertRaises(CombineError):
            self.combine(progress=change)
        self.assertTrue(changed)
        self.assert_no_temporary_files()

    def test_destination_created_during_merge_is_not_overwritten(self):
        def change(progress):
            if progress.phase == "writing" and not self.destination.exists():
                self.destination.write_bytes(b"another writer\n")

        with self.assertRaises(CombineError):
            self.combine(progress=change)
        self.assertEqual(self.destination.read_bytes(), b"another writer\n")
        self.assert_no_temporary_files([self.destination])

    def test_destination_modified_during_merge_is_not_overwritten(self):
        self.destination.write_bytes(b"existing\n")
        changed = False

        def change(progress):
            nonlocal changed
            if progress.phase == "writing" and not changed:
                self.destination.write_bytes(b"changed externally\n")
                changed = True

        with self.assertRaises(CombineError):
            self.combine(progress=change, overwrite=True)
        self.assertEqual(self.destination.read_bytes(), b"changed externally\n")
        self.assert_no_temporary_files([self.destination])

    def test_publish_failure_removes_temporary_work(self):
        self.destination.write_bytes(b"existing\n")
        with patch("wordlist_combine.os.replace", side_effect=OSError("disk error")):
            with self.assertRaises(CombineError):
                self.combine(overwrite=True)
        self.assertEqual(self.destination.read_bytes(), b"existing\n")
        self.assert_no_temporary_files([self.destination])

    def test_long_entries_and_split_crlf_across_small_reads(self):
        self.first.write_bytes(b"1234567\r\n\n" + b"x" * 100 + b"\n")
        self.second.write_bytes(b"x" * 100 + b"\nlast\r")
        with patch("wordlist_combine.READ_SIZE", 8):
            self.combine(sort=False)
        self.assertEqual(self.destination.read_bytes(), b"1234567\n\n" + b"x" * 100 + b"\nlast\r\n")

    def test_cancellation_inside_sqlite_processing(self):
        self.first.write_bytes(b"".join(f"entry-{i}\n".encode() for i in range(2000)))
        cancel = threading.Event()
        connect = sqlite3.connect
        callbacks = []

        class InterruptingConnection(sqlite3.Connection):
            def set_progress_handler(self, callback, steps):
                def interrupt():
                    callbacks.append(1)
                    if len(callbacks) == 10:
                        cancel.set()
                    return callback()
                return super().set_progress_handler(interrupt, steps)

        def connection(*args, **kwargs):
            return connect(*args, **kwargs, factory=InterruptingConnection)

        with patch("wordlist_combine.sqlite3.connect", side_effect=connection):
            result = self.combine(cancel=cancel)
        self.assertTrue(result.cancelled)
        self.assertGreater(result.read_lines, 0)
        self.assertLess(result.read_lines, 2000)
        self.assert_no_temporary_files()

    def test_database_and_flush_failures_preserve_existing_output(self):
        self.destination.write_bytes(b"existing\n")
        for target, error in (("wordlist_combine.sqlite3.connect", sqlite3.OperationalError("disk full")),
                              ("wordlist_combine.os.fsync", OSError("disk full"))):
            with self.subTest(target=target):
                with patch(target, side_effect=error):
                    with self.assertRaisesRegex(CombineError, "disk full"):
                        self.combine(overwrite=True)
                self.assertEqual(self.destination.read_bytes(), b"existing\n")
                self.assert_no_temporary_files([self.destination])


if __name__ == "__main__":
    unittest.main()
