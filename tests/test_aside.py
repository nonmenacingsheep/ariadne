import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ariadne2.core import aside

ROOT = Path(__file__).resolve().parent.parent


class Aside(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        env = mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": str(self.tmp)})
        env.start()
        self.addCleanup(env.stop)

    def test_a_running_process_is_taken_and_the_request_is_used_up(self):
        aside.request_path().write_text(f"{os.getpid()}\n")
        self.assertEqual(aside.take(), os.getpid())
        self.assertFalse(aside.request_path().exists())
        self.assertIsNone(aside.take())

    def test_no_request_a_dead_process_or_rubbish_is_nothing(self):
        self.assertIsNone(aside.take())
        for text in ("", "abc", "1", "-5", "99999999"):
            aside.request_path().write_text(text)
            self.assertIsNone(aside.take(), text)
            self.assertFalse(aside.request_path().exists())

    def test_handing_over_writes_the_flag_the_launcher_waits_on(self):
        aside.hand_over(4242)
        self.assertEqual((self.tmp / "ariadne2-game").read_text(), "4242")

    def test_the_launcher_refuses_a_bad_pid_and_does_nothing_when_she_is_not_running(self):
        env = {**os.environ, "XDG_RUNTIME_DIR": str(self.tmp)}
        run = lambda *a: subprocess.run([str(ROOT / "bin" / "ariadne2"), "--aside", *a], env=env,
                                        capture_output=True, text=True, timeout=20)
        self.assertEqual(run().returncode, 2)
        self.assertEqual(run("abc").returncode, 2)
        self.assertEqual(run("99999999").returncode, 2)
        self.assertFalse((self.tmp / "ariadne2-aside").exists())


if __name__ == "__main__":
    unittest.main()
