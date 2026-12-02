"""Exercise real subprocess deadlines and descendant cleanup without model calls."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
import psutil

from agent_process import run_process


class ProcessChecks(unittest.TestCase):
    def test_posix_timeout_signals_group_only_once(self):
        process = Mock(pid=42, stdin=None, stdout=None, stderr=None)
        process._okf_group_signalled = False
        process.poll.return_value = 0
        process.communicate.side_effect = [subprocess.TimeoutExpired(['adapter'], 1), (b'', b'')]
        with patch('agent_process.os.name', 'posix'), \
                patch('agent_process.subprocess.Popen', return_value=process), \
                patch('agent_process.signal.SIGKILL', 9, create=True), \
                patch('agent_process.os.killpg', create=True,
                      side_effect=[None, PermissionError('group already terminated')]) as kill:
            with self.assertRaises(subprocess.TimeoutExpired):
                run_process(['adapter'], deadline=time.monotonic() + 1, env={})
        kill.assert_called_once_with(42, 9)

    def test_success_captures_output(self):
        result = run_process([sys.executable, '-c', "print('completed')"],
                             deadline=time.monotonic() + 5, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), 'completed')

    def test_preflight_and_execution_share_deadline(self):
        start = time.monotonic()
        deadline = start + 1
        run_process([sys.executable, '-c', 'import time; time.sleep(0.4)'], deadline=deadline)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_process([sys.executable, '-c', 'import time; time.sleep(30)'], deadline=deadline)
        self.assertLess(time.monotonic() - start, 3)
        with self.assertRaises(subprocess.TimeoutExpired):
            run_process(['nonexistent-command-must-not-start'], deadline=deadline)

    def test_host_timeout_kills_nested_adapter_and_grandchild(self):
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / 'pid.json'
            grandchild = (
                'import os,time,json,psutil; from pathlib import Path; '
                f'Path({str(pid_file)!r}).write_text(json.dumps('
                '{"pid":os.getpid(),"created":psutil.Process().create_time()})); '
                'time.sleep(30)')
            child = ('import subprocess,sys,time; '
                     f'subprocess.Popen([sys.executable,"-c",{grandchild!r}]); time.sleep(30)')
            adapter = ('import sys,time; from agent_process import run_process; '
                       f'run_process([sys.executable,"-c",{child!r}], deadline=time.monotonic()+30)')
            env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parent))
            # Never inherit a test runner's ownership marker.
            env.pop('OKF_EVALUATION_PROCESS_GROUP', None)
            start = time.monotonic()
            with self.assertRaises(subprocess.TimeoutExpired):
                run_process([sys.executable, '-c', adapter], deadline=start + 2, env=env)
            self.assertLess(time.monotonic() - start, 5)
            identity = json.loads(pid_file.read_text())
            # Observe process identity directly, not socket connection errors:
            # port reclamation and network timeouts differ across platforms.
            # A POSIX zombie is terminated but may await reaping by its new parent.
            cleanup_deadline = time.monotonic() + 2
            while True:
                try:
                    descendant = psutil.Process(identity['pid'])
                    if (descendant.create_time() != identity['created']
                            or descendant.status() == psutil.STATUS_ZOMBIE):
                        break
                except psutil.NoSuchProcess:
                    break
                self.assertLess(time.monotonic(), cleanup_deadline,
                                'grandchild is still running after host timeout')
                time.sleep(0.01)


if __name__ == '__main__':
    unittest.main()
