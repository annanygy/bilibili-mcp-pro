"""Offline tests for the shared FIFO and the launcher's descriptor handoff."""
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from bilibili_mcp_pro import worker

VIDEO = "BV0000000001-p1"


class Stopped(Exception):
    pass


class DownloadQueue(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.guard = Mock()

    def ticket(self, task):
        ticket = worker.download_ticket(self.root, task, self.guard)
        self.addCleanup(ticket.close)
        return ticket

    def position(self, task):
        return worker.download_position(self.root, task)

    def test_capacity_reuse_and_no_raw_identifiers(self):
        self.assertIsNone(self.position(VIDEO))
        self.assertFalse((self.root / ".guard").exists())
        first = self.ticket(VIDEO)
        self.assertFalse(first.queued)
        with self.assertRaisesRegex(worker.Problem, "已排队"):
            self.ticket(VIDEO)
        waiting = [self.ticket("cv" + str(i)) for i in range(1, 8)]
        self.assertEqual([t.position for t in waiting], list(range(2, 9)))
        self.assertTrue(all(t.queued for t in waiting))
        with self.assertRaisesRegex(worker.Problem, "已满"):
            self.ticket("cv8")
        waiting[1].close()
        self.assertEqual(self.ticket("cv8").position, 8)
        self.assertEqual(self.position("cv3"), 3)
        slots = list((self.root / ".guard" / "queue").iterdir())
        self.assertEqual(len(slots), 8)
        self.assertNotIn(VIDEO.encode(), b"".join(p.read_bytes() for p in slots))
        first.close()
        self.assertEqual(self.position("cv1"), 1)
        self.assertIsNone(self.position(VIDEO))

    def test_pause_during_wait_and_at_handoff_releases_slot(self):
        active = self.ticket(VIDEO)
        other = self.ticket("cv1")
        self.guard.check.side_effect = [None, Stopped()]
        self.enterContext(patch.object(worker, "_QUEUE_POLL", 0))
        with self.assertRaises(Stopped), other:
            self.fail("paused waiter ran")
        self.assertIsNone(self.position("cv1"))
        self.guard.check.side_effect = [None, Stopped()]
        with self.assertRaises(Stopped), active:
            self.fail("pause on admission ignored")
        self.assertIsNone(self.position(VIDEO))
        self.guard.check.side_effect = Stopped()
        with self.assertRaises(Stopped):
            self.ticket("cv2")
        self.assertIsNone(self.position("cv2"))

    def test_symlink_or_hardlink_cannot_overwrite_another_file(self):
        outside = self.root / "existing"
        outside.write_text("intact")
        base = self.root / ".guard"
        base.symlink_to(self.root)
        with self.assertRaises(worker.Problem):
            self.ticket(VIDEO)
        base.unlink()
        base.mkdir()
        path = base / "queue"
        path.symlink_to(self.root)
        with self.assertRaises(worker.Problem):
            self.ticket(VIDEO)
        path.unlink()
        path.mkdir()
        slot = path / "0"
        for link in (slot.symlink_to, slot.hardlink_to):
            link(outside)
            with self.assertRaises(worker.Problem):
                self.ticket(VIDEO)
            self.assertEqual(outside.read_text(), "intact")
            slot.unlink()

    def test_distinct_processes_fifo_and_abrupt_exit(self):
        # Separate launchers avoid accidentally inheriting any other job's
        # descriptors. Their children inherit exactly one ticket via pass_fds.
        program = """
import os, sys, time
from pathlib import Path
from unittest.mock import Mock
from bilibili_mcp_pro import worker
worker._QUEUE_POLL = .02
root, task = Path(sys.argv[1]), sys.argv[2]
ticket = worker._DownloadTicket(root, task, Mock(), int(sys.argv[3]), int(sys.argv[4]))
with ticket:
    with (root / "order").open("a") as out:
        out.write(task + chr(10))
    until = time.monotonic() + 10
    while not (root / ("release-" + task)).exists():
        if time.monotonic() >= until:
            sys.exit(9)
        time.sleep(.01)
    if task.startswith("BV"):
        os._exit(7)
"""
        def wait_for(condition):
            deadline = time.monotonic() + 5
            while not condition():
                if time.monotonic() >= deadline:
                    self.fail("queue child did not reach expected state")
                time.sleep(.01)

        order = self.root / "order"
        order.touch()
        tasks = [VIDEO, "cv1", "cv2"]
        processes = []
        try:
            for index, task in enumerate(tasks, 1):
                ticket = self.ticket(task)
                p = subprocess.Popen([sys.executable, "-IB", "-c", program, self.root, task,
                                      str(ticket.fd), str(ticket.position)], cwd=self.root, pass_fds=(ticket.fd,))
                processes.append(p)
                ticket.close()
                self.assertEqual(self.position(task), index)
            for index, task in enumerate(tasks):
                wait_for(lambda: len(order.read_text().splitlines()) >= index + 1)
                self.assertEqual(order.read_text().splitlines(), tasks[:index + 1])
                self.assertEqual(self.position(task), 1)
                (self.root / ("release-" + task)).touch()
                self.assertEqual(processes[index].wait(timeout=5), 7 if index == 0 else 0)
                self.assertIsNone(self.position(task))
        finally:
            for task in tasks:
                (self.root / ("release-" + task)).touch()
            for p in processes:
                p.wait(timeout=12)
