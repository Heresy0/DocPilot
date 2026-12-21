import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import cleanup
import upgrade021
from stack import Failure


class CleanupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.s = Mock(state=Path(temp.name), release={"config": "a"*64})
        self.s.compose.return_value = json.dumps(dict(scanned=1, sessions=1, objects=2, bytes=100,
                                                      skipped=0, scope="b"*64))
        for call, result in [("async_stack.position","async|go|shared|shared"), ("cleanup.sql","1|100")]:
            override = patch(call, return_value=result)
            override.start()
            self.addCleanup(override.stop)

    def test_never_enable_from_preview(self):
        cleanup.run_cleanup(self.s)
        self.assertFalse((self.s.state / "cleanup-enabled").exists())
        self.assertFalse((self.s.state / "cleanup.json").exists())
        with self.assertRaises(FileNotFoundError):
            cleanup.run_cleanup(self.s, apply=True, scheduled=True)
        cleanup.run_cleanup(self.s, apply=True)
        self.assertIn("CLEANUP_EXPECTED_SCOPE="+"b"*64, self.s.compose.call_args.args)
        self.assertEqual(self.s.compose.call_args.args[-1], "--apply")

    def test_maintenance(self):
        (self.s.state / "transaction.json").touch()
        with self.assertRaises(Failure):
            cleanup.run_cleanup(self.s)
        self.s.compose.assert_not_called()

    def test_stale(self):
        cleanup.run_cleanup(self.s)
        with patch("cleanup.time.time", return_value=9999999999), self.assertRaises(Failure):
            cleanup.run_cleanup(self.s, apply=True)
        self.s.compose.assert_called_once()

    def test_failed_restore_never_installs(self):
        with patch.object(upgrade021.release, "image_head", return_value="contract0008"), \
                patch.object(upgrade021.release, "gate"), patch.object(upgrade021, "unwind") as unwind, \
                patch.object(upgrade021, "previous", side_effect=[None, Failure("bad restore")]), \
                patch.object(upgrade021.async_stack, "install_cleanup") as install, \
                patch.object(upgrade021, "atomic"), patch.object(Path, "read_text", return_value="{}"), \
                self.assertRaises(Failure):
            upgrade021.apply({}, self.s)
        install.assert_not_called()
        unwind.assert_called_once_with(self.s)

    def test_rollback_requires_maintenance(self):
        with patch.object(upgrade021, "STATE", self.s.state), self.assertRaises(Failure):
            upgrade021.unwind(self.s)
        self.s.compose.assert_not_called()
