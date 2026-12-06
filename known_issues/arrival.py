"""Authorized old-device handover on the published event schedule."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from festival_catalog.catalog import CatalogError
from festival_catalog.client import Resolver, Store
from festival_catalog.demo_data import KEY_ID, OPAQUE_ID, legacy_arabic
from festival_catalog.devices import Font
from rehearsal import AFTER, BEFORE, UNVEIL, build_tokens

class ApprovedArrival(unittest.TestCase):
    def assert_approved_playback(self, receive_at):
        package, _, compatible_token, key = build_tokens()
        with tempfile.TemporaryDirectory(prefix="approved-arrival-") as directory:
            store = Store(str(Path(directory) / "terminal"))
            store.install_public(package)
            store.attach_legacy(legacy_arabic())
            store.handover_key(KEY_ID, key)

            try:
                store.install_branch(compatible_token, supported_schema=1, now=receive_at)
            except CatalogError as error:
                self.fail(f"Approved compatible terminal should accept its scheduled handover: {error}")
            store.activate_at_unveil(now=AFTER)

            font = Font("ar-legacy-font", {"arabic", "latin"})
            result = Resolver(store, font).resolve(OPAQUE_ID, "ar-AE", 2, now=AFTER)
            self.assertEqual(result.provenance, "branch")

    def test_advance_handover(self):
        self.assert_approved_playback(BEFORE)

    def test_handover_at_opening(self):
        self.assert_approved_playback(UNVEIL)

    def test_late_arrival_after_opening_is_rejected(self):
        # 准点（== 揭幕）是合规交接；超过揭幕时刻才到场则必须拒绝，
        # 避免迟到终端绕过“就位→到点激活”的既定流程。
        package, _, compatible_token, key = build_tokens()
        with tempfile.TemporaryDirectory(prefix="late-arrival-") as directory:
            store = Store(str(Path(directory) / "terminal"))
            store.install_public(package)
            store.attach_legacy(legacy_arabic())
            store.handover_key(KEY_ID, key)
            with self.assertRaises(CatalogError):
                store.install_branch(compatible_token, supported_schema=1, now=AFTER)
            # 核验失败保持原状态：没有任何分支就位
            self.assertEqual(store.active_branches(), [])
            self.assertEqual(store.state["branches"], {})


if __name__ == "__main__":
    unittest.main()
