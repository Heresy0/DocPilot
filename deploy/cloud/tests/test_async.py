"""Refuse any unverified cross-configuration release."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import async_stack as flow
import stack
import upgrade


class UpgradeTests(unittest.TestCase):
    def test_missing_digest(self):
        args = ["a"*40] + ["sha256:" + k*64 for k in "abcde"]
        for service in stack.GO.values():
            manifest = stack.manifest(*args)
            del manifest[service]
            with self.assertRaises(stack.Failure):
                stack.validate(manifest)

    def test_selectors(self):
        order = []
        def switch(s, source, value):
            order.append((source, value))
        def owner(s, reverse=False):
            order.append(("owner", "python" if reverse else "go"))
        with patch.object(flow, "change", switch), patch.object(flow, "handoff", owner):
            flow.enable(None)
            flow.revert(None)
        self.assertEqual(order, [
            ("mode", "async"), ("owner", "go"), ("import", "shared"), ("document", "shared"),
            ("document", "legacy"), ("import", "legacy"), ("owner", "python"), ("mode", "legacy")])

    def test_busy_handback(self):
        s = Mock()
        with patch.object(flow, "sql", return_value="f"), self.assertRaises(stack.Failure):
            flow.revert(s)
        s.compose.assert_not_called()

    def test_reject_replacement(self):
        s = SimpleNamespace(release={"version": "v0.2.0"}, access="ssh")
        with self.assertRaises(stack.Failure):
            upgrade.validate(dict(revision="b"*40, config=upgrade.CONFIG, version="v0.1.0"), s)

    def test_no_sql_without_proof(self):
        s = Mock()
        s.release = {"version": "v0.2.0"}
        with patch.object(upgrade, "previous", side_effect=[None, stack.Failure("restore failed")]), \
                patch.object(upgrade.release, "image_head", return_value="contract0008"), \
                patch.object(upgrade.release, "gate"), patch.object(upgrade.release, "once") as once, \
                patch.object(upgrade, "atomic"), patch.object(upgrade, "unwind") as unwind, \
                patch.object(Path, "read_text", return_value="{}"), self.assertRaises(stack.Failure):
            upgrade.apply({}, s)
        unwind.assert_called_once_with(s)
        once.assert_not_called()
