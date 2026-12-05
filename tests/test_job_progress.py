import unittest

from job_progress import format_progress


class JobProgressTests(unittest.TestCase):
    def test_entry_rates_and_remaining_time(self):
        self.assertEqual(format_progress(1000, 4000, 2), "500 entries/s · About 6s left")
        self.assertEqual(format_progress(3, 10, 2), "1.5 entries/s · About 5s left")
        self.assertEqual(format_progress(120, 100, 2), "60 entries/s · About 0s left")
        self.assertEqual(format_progress(1, 3662, 1), "1.0 entries/s · About 1h 01m 01s left")

    def test_bytes_and_unknown_totals(self):
        self.assertEqual(format_progress(1024, 4096, 1, "bytes"), "1.0 KiB/s · About 3s left")
        self.assertEqual(format_progress(100, None, 2), "50 entries/s · Time left unknown")

    def test_startup_invalid_elapsed_and_large_counts(self):
        for done, elapsed in ((0, 5), (100, 0.01), (100, float("nan")), (100, float("inf"))):
            self.assertEqual(format_progress(done, 1000, elapsed), "Estimating speed and time left…")
        self.assertTrue(format_progress(2**63, 2**64, 2).endswith("About 2s left"))
        with self.assertRaises(ValueError):
            format_progress(1, 2, 1, "items")
