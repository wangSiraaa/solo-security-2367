# -*- coding: utf-8 -*-
"""接待席交接测试：设备回执、领桌记录、同传班段释放与同桌不断档交接。"""

import os
import tempfile
import unittest
from datetime import timedelta

from festival_catalog import seal
from festival_catalog.catalog import (PUBLIC_SCHEMA, build_branch_payload,
                                      build_public_package)
from festival_catalog.client import Store
from festival_catalog.devices import Font
from festival_catalog.demo_data import (ALL_ENTRIES, CATALOG_ID, KEY_ID,
                                        OPAQUE_ID, REVEAL_V1, REVEAL_V2,
                                        UNVEIL_AT, legacy_arabic,
                                        legacy_russian)
from festival_catalog.handover import (MAT_BRANCH_V2, MAT_NONE, MAT_TRUST_V1,
                                       Interpreter, ReceptionDesk,
                                       SegmentReceipt, SegmentSpec, Shift,
                                       TeamBooking, issue_receipt)
from rehearsal import AFTER, BEFORE, UNVEIL, build_tokens

AR_FONT = Font("ar-legacy-font", {"arabic", "latin"})
RU_FONT = Font("ru-legacy-font", {"cyrillic", "latin"})


def make_store(legacy, *, key=None, token=None, schema=1, receive=BEFORE,
               activate=None):
    store = Store(os.path.join(tempfile.mkdtemp(), "terminal"))
    store.install_public(build_public_package(ALL_ENTRIES, catalog_id=CATALOG_ID))
    store.attach_legacy(legacy)
    if key is not None:
        store.handover_key(KEY_ID, key)
    if token is not None:
        store.install_branch(token, supported_schema=schema, now=receive)
        store.activate_at_unveil(now=activate or AFTER)
    return store


def ar_segments():
    # 阿语桌：一条公开段 + 一条受限揭幕段。
    return [SegmentSpec("gala.welcome", "ar-AE", 2),
            SegmentSpec(OPAQUE_ID, "ar-AE", 2, restricted=True)]


def ru_segments(front=True):
    # 俄语桌：前半段/后半段都含受限揭幕段，靠不同设备各覆盖一半。
    key = "gala.lanterns" if front else "gala.welcome"
    return [SegmentSpec(key, "ru-RU", 2),
            SegmentSpec(OPAQUE_ID, "ru-RU", 2, restricted=True)]


class ReceiptTests(unittest.TestCase):
    def test_package_only_or_placeholder_is_not_accepted(self):
        # 只装了包、没有任何批准材料的旧机：受限段只能出占位语，不算已接。
        store = make_store(legacy_arabic())
        receipt = issue_receipt("phone-bare", store, AR_FONT, ar_segments(),
                                now=AFTER, unveil_at=UNVEIL, supported_schema=1)
        self.assertEqual(receipt.approval_material, MAT_NONE)
        self.assertFalse(receipt.is_trusted())
        self.assertFalse(receipt.covers(OPAQUE_ID))
        restricted = next(c for c in receipt.segments if c.spec.restricted)
        self.assertEqual(restricted.provenance, "placeholder")
        self.assertFalse(restricted.accepted)
        # 公开段仍可播（公开包），但整桌的受限服务并未接住。
        self.assertTrue(receipt.covers("gala.welcome"))

    def test_approved_old_device_receipt_declares_segments_material_and_renewal(self):
        _, _, token_v1, key = build_tokens()
        store = make_store(legacy_arabic(), key=key, token=token_v1, schema=1)
        receipt = issue_receipt("phone-ar", store, AR_FONT, ar_segments(),
                                now=AFTER, unveil_at=UNVEIL, supported_schema=1)
        # 批准材料：信任台批准的 v1 兼容分支；受限段真实播出（branch）。
        self.assertEqual(receipt.approval_material, MAT_TRUST_V1)
        self.assertTrue(receipt.is_trusted())
        self.assertTrue(receipt.covers(OPAQUE_ID))
        self.assertEqual(
            next(c for c in receipt.segments if c.spec.restricted).provenance,
            "branch")
        # 重新确认窗口：默认 90 分钟，窗口内有效、逾期失效。
        self.assertTrue(receipt.is_current(AFTER))
        self.assertFalse(receipt.is_current(AFTER + timedelta(minutes=91)))

    def test_receipt_before_unveil_never_covers_restricted_segment(self):
        _, _, token_v1, key = build_tokens()
        store = make_store(legacy_arabic(), key=key, token=token_v1, schema=1)
        receipt = issue_receipt("phone-ar", store, AR_FONT, ar_segments(),
                                now=BEFORE, unveil_at=UNVEIL, supported_schema=1)
        # 揭幕前即便分支已就位，受限段仍只有占位语，回执不得声明可播。
        self.assertFalse(receipt.covers(OPAQUE_ID))
        self.assertEqual(receipt.approval_material, MAT_NONE)

    def test_full_terminal_receipt_uses_v2_material(self):
        _, token_v2, _, key = build_tokens()
        store = make_store(legacy_arabic(), key=key, token=token_v2,
                           schema=PUBLIC_SCHEMA)
        font = Font("ar-full-font", {"arabic", "latin", "star"})
        receipt = issue_receipt("phone-full", store, font, ar_segments(),
                                now=AFTER, unveil_at=UNVEIL,
                                supported_schema=PUBLIC_SCHEMA)
        self.assertEqual(receipt.approval_material, MAT_BRANCH_V2)
        self.assertTrue(receipt.covers(OPAQUE_ID))


class DeskHandoverTests(unittest.TestCase):
    def _desk(self):
        desk = ReceptionDesk(now=AFTER)
        desk.register_team(TeamBooking("team-ar", "ar", ar_segments()))
        desk.register_team(TeamBooking("team-ru", "ru", ru_segments()))
        desk.add_interpreter(Interpreter("sp-ar", "ar"))
        desk.add_interpreter(Interpreter("sp-ru", "ru"))
        return desk

    def test_desk_rejects_untrusted_and_expired_receipts(self):
        desk = self._desk()
        bare = make_store(legacy_arabic())
        bad = issue_receipt("phone-bare", bare, AR_FONT, ar_segments(),
                            now=AFTER, unveil_at=UNVEIL, supported_schema=1)
        self.assertFalse(desk.accept_receipt(bad, "team-ar"))     # 无批准材料
        _, _, token_v1, key = build_tokens()
        store = make_store(legacy_arabic(), key=key, token=token_v1, schema=1)
        expired = issue_receipt("phone-ar", store, AR_FONT, ar_segments(),
                                now=BEFORE, unveil_at=UNVEIL,
                                supported_schema=1)
        # 揭幕前出的回执对受限段不可用，接待席不予采信。
        self.assertFalse(desk.accept_receipt(expired, "team-ar"))

    def test_device_receipt_frees_interpreter_shift_and_logs_ledger(self):
        desk = self._desk()
        # 起初阿语桌靠同传接受限段，班段被占用。
        desk.add_shift(Shift("shift-ar", desk.interpreters["sp-ar"]))
        desk.mark_arrival("team-ar")
        desk.handover_team("team-ar")
        self.assertEqual(
            desk.actual_service("team-ar")[OPAQUE_ID], "interpreter:sp-ar")
        self.assertFalse(desk.shifts["shift-ar"].free)
        # 信任台批准的旧机交来合格回执：设备接段，同传班段空出并入保留池。
        _, _, token_v1, key = build_tokens()
        store = make_store(legacy_arabic(), key=key, token=token_v1, schema=1)
        receipt = issue_receipt("phone-ar", store, AR_FONT, ar_segments(),
                                now=AFTER, unveil_at=UNVEIL, supported_schema=1)
        self.assertTrue(desk.accept_receipt(receipt, "team-ar"))
        desk.handover_team("team-ar")
        self.assertEqual(
            desk.actual_service("team-ar")[OPAQUE_ID], "device:phone-ar")
        self.assertIn("shift-ar", desk.freed_shift_slots())
        # 再次交接也保持设备接段，不会把已入池的同传重新派回。
        desk.handover_team("team-ar")
        self.assertEqual(
            desk.actual_service("team-ar")[OPAQUE_ID], "device:phone-ar")
        # 领桌记录完整：受限段由设备接住的那一条，记录了被它空出的同传班段。
        device_entries = [e for e in desk.ledger
                          if e.key == OPAQUE_ID and e.handled_by == "device:phone-ar"]
        self.assertTrue(device_entries)
        self.assertEqual(device_entries[0].freed_shift, "shift-ar")
        # 同传接段与设备接段各有留痕。
        self.assertIn("interpreter:sp-ar",
                      [e.handled_by for e in desk.ledger if e.key == OPAQUE_ID])

    def test_missing_glyph_device_keeps_service_after_interpreter_disqualified(self):
        """任务三：合法旧机切到缺字目录、固定同一张合格回执，再撤掉值班同传。"""
        desk = self._desk()
        desk.add_shift(Shift("shift-ar", desk.interpreters["sp-ar"]))
        desk.mark_arrival("team-ar")
        desk.handover_team("team-ar")
        self.assertEqual(
            desk.actual_service("team-ar")[OPAQUE_ID], "interpreter:sp-ar")
        # 旧机接入信任台 v1 分支并出回执（v1 无新字形，缺字字体也能播清）。
        _, _, token_v1, key = build_tokens()
        store = make_store(legacy_arabic(), key=key, token=token_v1, schema=1)
        receipt = issue_receipt("phone-ar", store, AR_FONT, ar_segments(),
                                now=AFTER, unveil_at=UNVEIL, supported_schema=1)
        self.assertTrue(desk.accept_receipt(receipt, "team-ar"))
        desk.handover_team("team-ar")
        self.assertEqual(
            desk.actual_service("team-ar")[OPAQUE_ID], "device:phone-ar")
        # 撤掉值班同传资格：班段此前已因设备接段空出入池，故无桌被中断。
        affected = desk.disqualify_interpreter("sp-ar")
        self.assertEqual(affected, [])
        self.assertIn("shift-ar", desk.freed_shift_slots())
        self.assertFalse(desk.interpreters["sp-ar"].qualified)
        # 固定同一张回执、换缺 ✨ 字体（缺字目录）重新核验：受限段仍真实可播。
        missing_glyph = Font("ar-missing-glyph", {"arabic", "latin"})  # 无 star
        re_receipt = issue_receipt("phone-ar", store, missing_glyph,
                                   ar_segments(), now=AFTER,
                                   unveil_at=UNVEIL, supported_schema=1)
        self.assertTrue(re_receipt.covers(OPAQUE_ID))
        self.assertEqual(
            next(c for c in re_receipt.segments if c.spec.restricted).provenance,
            "branch")
        # 设备仍凭合格回执提供实际服务，全程不受同传资格撤销影响。
        desk.handover_team("team-ar")
        self.assertEqual(
            desk.actual_service("team-ar")[OPAQUE_ID], "device:phone-ar")

    def test_split_arrival_with_pooled_shift_keeps_table_covered(self):
        """任务四（路线二）：留一个可当场改派的同传班段，等两张设备回条齐备再换人。"""
        desk = self._desk()
        # 俄语同传只有一位；其班段先入保留池，不预绑任何桌。
        desk.add_shift(Shift("shift-ru", desk.interpreters["sp-ru"]), pool=True)
        self.assertIsNotNone(desk.reserve_pool_shift("ru"))

        # 头一桌到场：头一台旧机只装了公开包、没领到受限分支，
        # 因而只覆盖前半公开段；受限揭幕段由保留池里唯一的俄语同传顶上。
        front_store = make_store(legacy_russian())   # 无密钥、无分支
        front_specs = ru_segments(front=True)
        desk.register_team(TeamBooking("team-ru-front", "ru", front_specs))
        desk.mark_arrival("team-ru-front")
        front_receipt = issue_receipt("phone-ru-front", front_store, RU_FONT,
                                      front_specs, now=AFTER, unveil_at=UNVEIL,
                                      supported_schema=1)
        # 无批准材料：接待席不把它当作受限段回执，设备仅服务公开段。
        self.assertFalse(desk.accept_receipt(front_receipt, "team-ru-front"))
        desk.register_device("phone-ru-front", "team-ru-front")
        desk.receipts["phone-ru-front"] = front_receipt
        desk.handover_team("team-ru-front")
        service = desk.actual_service("team-ru-front")
        self.assertEqual(service[front_specs[0].key], "device:phone-ru-front")
        self.assertEqual(service[OPAQUE_ID], "interpreter:sp-ru")
        # 同传一旦被前桌占用即出池；后桌暂未到场，先不断档。
        self.assertNotIn("shift-ru", desk.freed_shift_slots())

        # 片刻后第二桌到场，并来一台识别后半段的获准新机（回条齐备）。
        _, _, token_v1, key = build_tokens()
        back_specs = ru_segments(front=False)
        desk.register_team(TeamBooking("team-ru-back", "ru", back_specs))
        desk.mark_arrival("team-ru-back")
        back_store = make_store(legacy_russian(), key=key, token=token_v1, schema=1)
        back_receipt = issue_receipt("phone-ru-back", back_store, RU_FONT,
                                     back_specs, now=AFTER, unveil_at=UNVEIL,
                                     supported_schema=1)
        self.assertTrue(desk.accept_receipt(back_receipt, "team-ru-back"))
        desk.handover_team("team-ru-back")
        back_service = desk.actual_service("team-ru-back")
        # 新机回条覆盖后半桌受限段：设备接段，无需再争用唯一同传。
        self.assertEqual(back_service[OPAQUE_ID], "device:phone-ru-back")
        self.assertEqual(back_service[back_specs[0].key], "device:phone-ru-back")
        # 两桌都有实际服务、全程不断档；同传班段仍在前桌受限段在岗。
        self.assertEqual(
            desk.actual_service("team-ru-front")[OPAQUE_ID], "interpreter:sp-ru")
        self.assertTrue(all(
            desk.actual_service(t)[OPAQUE_ID] != "unattended"
            for t in ("team-ru-front", "team-ru-back")))

    def test_route_one_reassigns_pooled_shift_then_swaps_to_device(self):
        """路线一：人力随当前可播段先分配并保留可改派班段，回条齐备后换人。"""
        desk = self._desk()
        shift = desk.add_shift(Shift("shift-ru", desk.interpreters["sp-ru"]),
                               pool=True)
        _, _, token_v1, key = build_tokens()
        specs = ru_segments(front=True)
        desk.register_team(TeamBooking("team-ru", "ru", specs))
        desk.mark_arrival("team-ru")
        # 设备尚未获准：保留池班段当场改派给该桌，先由同传顶住受限段。
        self.assertIsNotNone(desk.reserve_pool_shift("ru"))
        assigned = desk.reassign_pooled("team-ru", "ru")
        self.assertIs(assigned, shift)
        desk.handover_team("team-ru")
        self.assertEqual(desk.actual_service("team-ru")[OPAQUE_ID],
                         "interpreter:sp-ru")
        # 设备回条齐备：同一段改由设备接，班段空出回池，同桌无断档。
        store = make_store(legacy_russian(), key=key, token=token_v1, schema=1)
        receipt = issue_receipt("phone-ru", store, RU_FONT, specs, now=AFTER,
                                unveil_at=UNVEIL, supported_schema=1)
        self.assertTrue(desk.accept_receipt(receipt, "team-ru"))
        desk.handover_team("team-ru")
        self.assertEqual(desk.actual_service("team-ru")[OPAQUE_ID],
                         "device:phone-ru")
        self.assertIn("shift-ru", desk.freed_shift_slots())
        # 全程没有任何一段落到无人值守。
        self.assertNotIn("unattended",
                         set(desk.actual_service("team-ru").values()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
