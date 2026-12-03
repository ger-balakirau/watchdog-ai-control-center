import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from watchdog_center.host import cpu_percent, memory_usage, parse_worktrees, pressure_average
from watchdog_center.store import current_status, open_store, record_host


class HostTests(unittest.TestCase):
    def test_cpu_uses_deltas_and_keeps_io_wait_separate(self):
        before = (100, 0, 0, 100, 100, 0, 0, 0)
        after = (130, 0, 0, 150, 120, 0, 0, 0)
        cpu = cpu_percent(before, after)
        self.assertEqual(cpu["busy_percent"], 30)
        self.assertEqual(cpu["io_wait_percent"], 20)
        self.assertIsNone(cpu_percent(after, before))
        self.assertIsNone(cpu_percent(before, before))

    def test_memory_distinguishes_zero_swap_and_missing_ram(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "meminfo"
            path.write_text("MemTotal: 1024 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n")
            self.assertEqual(memory_usage(path), {"ram": None, "swap": {"total_bytes": 0, "available_bytes": 0}})
            path.write_text("some avg10=2.50 avg60=4.0 avg300=4.0 total=300\nfull avg10=1.5 total=120\n")
            self.assertEqual(pressure_average(path), 2.5)

    def test_worktree_paths_and_status_are_read_from_nul_records(self):
        raw = (b"worktree /mock/root folder\0HEAD 123\0branch refs/heads/main\0\0"
               b"worktree /mock/with\nnewline\0HEAD 456\0detached\0locked reason\0prunable cause\0\0")
        main, detached = parse_worktrees(raw)
        self.assertEqual(main["branch"], "main")
        self.assertEqual(main["path"], "/mock/root folder")
        self.assertEqual(detached["path"], "/mock/with\nnewline")
        self.assertIsNone(detached["branch"])
        self.assertTrue(detached["detached"] and detached["prunable"] and detached["locked"])

    def test_latest_host_state_survives_restart_and_marks_stale(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "host.sqlite3"
            with closing(open_store(path)) as db:
                record_host(db, "workstation", 40, {"cpu": {"busy_percent": 12.5}})
            with closing(open_store(path)) as db:
                record_host(db, "workstation", 20, {"cpu": None})
                row = current_status(db, 101, 60)["hosts"][0]
                self.assertEqual(row["cpu"]["busy_percent"], 12.5)
                self.assertEqual(row["observed_at"], 40)
                self.assertTrue(row["stale"])


if __name__ == "__main__":
    unittest.main()
