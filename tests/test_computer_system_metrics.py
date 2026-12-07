"""computer.system_metrics: bounded CPU/memory/disk telemetry, no PowerShell."""

from __future__ import annotations

import ctypes
import os
import unittest
from ctypes import wintypes
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from ordax_dev_agent.computer_control_actions import (
    ComputerControlActions,
    _MEMORYSTATUSEX,
)


class ComputerSystemMetricsTests(unittest.TestCase):
    def setUp(self):
        self.actions = ComputerControlActions()

    def test_unsupported_fields_are_rejected_before_sampling(self):
        with patch.object(ComputerControlActions, "_system_metrics") as metrics:
            result = self.actions.computer_system_metrics({"window_seconds": 1})
        self.assertFalse(result.ok)
        metrics.assert_not_called()

    def test_cpu_percent_is_the_busy_share_of_elapsed_ticks(self):
        parse = ComputerControlActions._cpu_percent_from_samples
        self.assertEqual(50.0, parse((100, 1000), (150, 1100)))
        self.assertEqual(0.0, parse((100, 1000), (200, 1100)))
        self.assertEqual(100.0, parse((100, 1000), (100, 1100)))
        self.assertIsNone(parse((100, 1000), (100, 1000)))
        self.assertIsNone(parse((200, 1000), (100, 1100)))

    def test_windows_memory_reads_physical_ram(self):
        kernel32 = MagicMock()

        def status(pointer):
            memory = ctypes.cast(pointer, ctypes.POINTER(_MEMORYSTATUSEX)).contents
            memory.ullTotalPhys = 16_000_000_000
            memory.ullAvailPhys = 4_000_000_000
            return 1

        kernel32.GlobalMemoryStatusEx.side_effect = status
        result = ComputerControlActions._windows_memory_bytes(kernel32)
        self.assertEqual(
            {"total_bytes": 16_000_000_000, "available_bytes": 4_000_000_000}, result,
        )
        kernel32.GlobalMemoryStatusEx.assert_called_once()

    def test_windows_memory_failure_is_an_error(self):
        kernel32 = MagicMock()
        kernel32.GlobalMemoryStatusEx.return_value = 0
        with self.assertRaises(OSError):
            ComputerControlActions._windows_memory_bytes(kernel32)

    def test_windows_cpu_sample_reads_system_times(self):
        kernel32 = MagicMock()

        def times(idle, kernel, user):
            for pointer, ticks in ((idle, 10), (kernel, 60), (user, 40)):
                stamp = ctypes.cast(pointer, ctypes.POINTER(wintypes.FILETIME)).contents
                stamp.dwLowDateTime = ticks
                stamp.dwHighDateTime = 0
            return 1

        kernel32.GetSystemTimes.side_effect = times
        self.assertEqual((10, 100), ComputerControlActions._windows_cpu_sample(kernel32))
        kernel32.GetSystemTimes.assert_called_once()

    def test_windows_cpu_sample_failure_is_an_error(self):
        kernel32 = MagicMock()
        kernel32.GetSystemTimes.return_value = 0
        with self.assertRaises(OSError):
            ComputerControlActions._windows_cpu_sample(kernel32)

    def test_windows_volumes_keep_fixed_drives_only(self):
        kernel32 = MagicMock()
        kernel32.GetLogicalDrives.return_value = 0b1011  # A, B, D
        kernel32.GetDriveTypeW.side_effect = lambda root: {"A:\\": 3, "B:\\": 2, "D:\\": 3}[root]
        self.assertEqual(["A:\\", "D:\\"], ComputerControlActions._windows_volumes(kernel32))

    def test_meminfo_parser_prefers_available_over_free(self):
        text = "MemTotal:       16384000 kB\nMemFree:         1024000 kB\nMemAvailable:    4096000 kB\n"
        self.assertEqual(
            {"total_bytes": 16384000 * 1024, "available_bytes": 4096000 * 1024},
            ComputerControlActions._parse_meminfo(text),
        )
        with self.assertRaises(OSError):
            ComputerControlActions._parse_meminfo("MemFree:  1024 kB\n")

    def test_proc_stat_parser_counts_iowait_as_idle(self):
        text = "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 100 0 50 800 50 0 0 0 0 0\n"
        self.assertEqual((850, 1000), ComputerControlActions._parse_proc_stat_cpu(text))
        with self.assertRaises(OSError):
            ComputerControlActions._parse_proc_stat_cpu("cpu0 1 2 3 4\n")

    def test_proc_mounts_parser_keeps_real_filesystems(self):
        text = (
            "/dev/sda1 / ext4 rw 0 0\n"
            "proc /proc proc rw 0 0\n"
            "/dev/sdb1 /data xfs rw 0 0\n"
            "tmpfs /dev/shm tmpfs rw 0 0\n"
        )
        self.assertEqual(["/", "/data"], ComputerControlActions._parse_proc_mounts(text))

    def test_disk_item_reports_used_and_percent(self):
        usage = SimpleNamespace(total=1000, used=250, free=750)
        with patch(
            "ordax_dev_agent.computer_control_actions.shutil.disk_usage",
            return_value=usage,
        ):
            item = ComputerControlActions._disk_item("C:\\")
        self.assertEqual(
            {
                "volume": "C:\\",
                "total_bytes": 1000,
                "free_bytes": 750,
                "used_bytes": 250,
                "used_percent": 25.0,
            },
            item,
        )

    def test_metrics_action_reports_collector_failure(self):
        with patch.object(
            ComputerControlActions, "_system_metrics", side_effect=OSError("no memory"),
        ):
            result = self.actions.computer_system_metrics({})
        self.assertFalse(result.ok)
        self.assertIn("system metrics unavailable", result.summary)

    @unittest.skipIf(os.name != "nt", "Windows collectors are not available on POSIX")
    def test_metrics_action_uses_windows_collectors(self):
        disk = {
            "volume": "C:\\",
            "total_bytes": 2000,
            "free_bytes": 1500,
            "used_bytes": 500,
            "used_percent": 25.0,
        }
        with (
            patch.object(
                ComputerControlActions, "_windows_memory_bytes",
                return_value={"total_bytes": 8000, "available_bytes": 2000},
            ),
            patch.object(
                ComputerControlActions, "_windows_cpu_sample",
                side_effect=[(100, 1000), (150, 1100)],
            ),
            patch.object(
                ComputerControlActions, "_windows_volumes", return_value=["C:\\"],
            ),
            patch.object(ComputerControlActions, "_disk_item", return_value=disk),
            patch("ordax_dev_agent.computer_control_actions.time.sleep") as sleep,
        ):
            result = self.actions.computer_system_metrics({})
        self.assertTrue(result.ok, result.summary)
        self.assertEqual(50.0, result.data["cpu_percent"])
        self.assertEqual(0.2, result.data["cpu_percent_window_seconds"])
        self.assertEqual(8000, result.data["memory_total_bytes"])
        self.assertEqual(2000, result.data["memory_available_bytes"])
        self.assertEqual(6000, result.data["memory_used_bytes"])
        self.assertEqual(75.0, result.data["memory_used_percent"])
        self.assertEqual([disk], result.data["disks"])
        sleep.assert_called_once_with(0.2)

    @unittest.skipIf(os.name != "nt", "Windows collectors are not available on POSIX")
    def test_metrics_action_fails_when_cpu_does_not_advance(self):
        with (
            patch.object(
                ComputerControlActions, "_windows_memory_bytes",
                return_value={"total_bytes": 8000, "available_bytes": 2000},
            ),
            patch.object(
                ComputerControlActions, "_windows_cpu_sample",
                return_value=(100, 1000),
            ),
            patch.object(
                ComputerControlActions, "_windows_volumes", return_value=["C:\\"],
            ),
            patch("ordax_dev_agent.computer_control_actions.time.sleep"),
        ):
            with self.assertRaises(OSError):
                ComputerControlActions._system_metrics()

    def test_posix_orchestrator_reads_proc_files(self):
        meminfo = "MemTotal: 8000000 kB\nMemAvailable: 2000000 kB\n"
        stat_first = "cpu  100 0 50 800 50 0 0 0 0 0\n"
        stat_second = "cpu  150 0 50 850 50 0 0 0 0 0\n"
        mounts = "/dev/sda1 / ext4 rw 0 0\n"
        reads = {"/proc/meminfo": [meminfo], "/proc/stat": [stat_first, stat_second], "/proc/mounts": [mounts]}

        def fake_open(path, *args, **kwargs):
            handle = MagicMock()
            handle.__enter__.return_value = handle
            handle.read.return_value = reads[str(path)].pop(0)
            return handle

        disk = {
            "volume": "/",
            "total_bytes": 2000,
            "free_bytes": 1500,
            "used_bytes": 500,
            "used_percent": 25.0,
        }
        with (
            patch("ordax_dev_agent.computer_control_actions.os.name", "posix"),
            patch("builtins.open", side_effect=fake_open),
            patch("ordax_dev_agent.computer_control_actions.time.sleep") as sleep,
            patch.object(ComputerControlActions, "_disk_item", return_value=disk),
        ):
            data = ComputerControlActions._system_metrics()
        self.assertEqual(50.0, data["cpu_percent"])
        self.assertEqual(8000000 * 1024, data["memory_total_bytes"])
        self.assertEqual(6000000 * 1024, data["memory_used_bytes"])
        self.assertEqual(75.0, data["memory_used_percent"])
        self.assertEqual([disk], data["disks"])
        sleep.assert_called_once_with(0.2)

    @unittest.skipIf(os.name != "nt", "Live Windows metrics need a Windows host")
    def test_live_windows_metrics_are_bounded_and_sane(self):
        result = self.actions.computer_system_metrics({})
        self.assertTrue(result.ok, result.summary)
        data = result.data
        self.assertEqual(
            {
                "cpu_percent", "cpu_percent_window_seconds", "cpu_count",
                "memory_total_bytes", "memory_available_bytes", "memory_used_bytes",
                "memory_used_percent", "disks", "sampled_at_unix",
            },
            set(data),
        )
        self.assertGreater(data["memory_total_bytes"], 0)
        self.assertLessEqual(data["memory_available_bytes"], data["memory_total_bytes"])
        self.assertEqual(
            data["memory_used_bytes"],
            data["memory_total_bytes"] - data["memory_available_bytes"],
        )
        self.assertGreaterEqual(data["cpu_percent"], 0.0)
        self.assertLessEqual(data["cpu_percent"], 100.0)
        self.assertTrue(data["disks"])
        for disk in data["disks"]:
            self.assertEqual(
                disk["total_bytes"], disk["free_bytes"] + disk["used_bytes"],
            )


if __name__ == "__main__":
    unittest.main()
