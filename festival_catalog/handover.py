# -*- coding: utf-8 -*-
"""到场交接：设备能力回执与接待席排班交接。

对应两条业务规则：
  * 馆方售出的是“整段能接受引导”的服务；志愿者（同传）只会一个语种，
    班段可随当前可播段分配，也可先留在可当场改派的保留池里；
  * 部分旧机由信任台批准、在开馆交接。设备必须出具一张**真实可用的
    导览段回执**：逐段经本机 Resolver 实播核验，声明能播清哪些段、
    使用哪类批准材料、多久需重新确认。只装了包、或只能显示安全占位语的，
    都不算“已接”。

接待席只凭两类依据交接：
  1. 回执在有效期内、批准材料受信任，且该段 provenance 为真实播出
     （branch/public/fallback/legacy）——由设备直接接段；
  2. 受限揭幕段没有合格回执时，必须有同语种同传班段在场，由人力接段，
     并落下领桌记录。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .client import Resolver, ResolveResult
from .devices import Font

# 不算“已接”的来源：桩的安全占位语、以及所有目录都失效后的通用安全行。
UNACCEPTED_PROVENANCE = {"placeholder", "safe"}

# 批准材料类型（回执声明设备凭什么播受限段）。
MAT_NONE = "none"                 # 无任何批准材料（未获准终端）
MAT_TRUST_V1 = "trusted-v1"       # 信任台批准的旧机兼容分支（schema v1）
MAT_BRANCH_V2 = "branch-v2"       # 现行受限分支（schema v2）

# 默认重新确认窗口：回执自签发起 90 分钟内有效，逾期接待席不再采信。
DEFAULT_RENEWAL = timedelta(minutes=90)


@dataclass
class SegmentSpec:
    """一条预约导览段：解析键、语种、数量，以及是否为受限揭幕段。"""
    key: str
    locale: str
    n: int = 1
    restricted: bool = False
    gender: str | None = None
    honorific: str | None = None


@dataclass
class SegmentCoverage:
    """单段实播核验结果。"""
    spec: SegmentSpec
    covered: bool
    provenance: str
    text: str
    trace: list[str] = field(default_factory=list)

    @property
    def accepted(self) -> bool:
        """真实播出才算接住；占位/安全行不算。"""
        return self.covered and self.provenance not in UNACCEPTED_PROVENANCE


@dataclass
class SegmentReceipt:
    """设备侧导览段回执（真实可用，而非“已装包”声明）。"""
    device_id: str
    issued_at: datetime
    renewal_after: datetime
    approval_material: str
    key_id: str | None
    supported_schema: int
    segments: list[SegmentCoverage]

    def covers(self, key: str) -> bool:
        return any(cv.spec.key == key and cv.accepted for cv in self.segments)

    def accepted_segments(self) -> list[SegmentCoverage]:
        return [cv for cv in self.segments if cv.accepted]

    def is_current(self, now: datetime) -> bool:
        """重新确认窗口内才有效；逾期接待席必须要求设备重新出回执。"""
        return now <= self.renewal_after

    def is_trusted(self) -> bool:
        return self.approval_material in (MAT_TRUST_V1, MAT_BRANCH_V2)


def _approval_material(store, *, unveil_at: datetime, now: datetime) -> tuple[str, str | None]:
    """根据本机就位/激活的受限分支判断批准材料类型。"""
    active = store.active_branches()
    if not active:
        return MAT_NONE, None
    payload = active[0]
    key_id = next(iter(store.state.get("keys", {})), None)
    if now < unveil_at:
        # 已就位但未到揭幕时刻：受限段尚不能播，按无可用批准材料处理。
        return MAT_NONE, key_id
    if payload.get("schema_version", 2) <= 1:
        return MAT_TRUST_V1, key_id
    return MAT_BRANCH_V2, key_id


def issue_receipt(device_id: str, store, font: Font, specs: list[SegmentSpec],
                  *, now: datetime, unveil_at: datetime,
                  supported_schema: int,
                  renewal_window: timedelta = DEFAULT_RENEWAL) -> SegmentReceipt:
    """让设备逐段实播并出具回执。

    每一段都真正调用本机 Resolver：能播清且来源是真实条目才记为 covered；
    只装了包（无分支）或只能出安全占位语的受限段，covered 为 False。
    """
    resolver = Resolver(store, font, store.state.get("legacy"))
    coverage: list[SegmentCoverage] = []
    for spec in specs:
        result: ResolveResult = resolver.resolve(
            spec.key, spec.locale, spec.n,
            gender=spec.gender, honorific=spec.honorific, now=now)
        # 受限段在揭幕时刻前一律只有占位语，不能算已接。
        effective = spec.restricted and now < unveil_at
        covered = (not effective) and result.provenance not in UNACCEPTED_PROVENANCE
        coverage.append(SegmentCoverage(
            spec=spec, covered=covered, provenance=result.provenance,
            text=result.text, trace=list(result.trace)))
    material, key_id = _approval_material(store, unveil_at=unveil_at, now=now)
    return SegmentReceipt(
        device_id=device_id, issued_at=now,
        renewal_after=now + renewal_window,
        approval_material=material, key_id=key_id,
        supported_schema=supported_schema,
        segments=coverage)


# ---------------------------------------------------------------- 接待席
@dataclass
class Interpreter:
    """同传志愿者：只会一个语种。"""
    staff_id: str
    language: str
    qualified: bool = True


@dataclass
class Shift:
    """同传班段：可分配到具体桌，或留在保留池待当场改派。"""
    shift_id: str
    interpreter: Interpreter
    assigned_team: str | None = None
    pooled: bool = False

    @property
    def free(self) -> bool:
        return self.assigned_team is None


@dataclass
class TeamBooking:
    """一桌预约：语种、出席状态与其导览段。"""
    team_id: str
    language: str
    segments: list[SegmentSpec]
    arrived: bool = False


@dataclass
class LedgerEntry:
    """领桌记录：某段由谁接、依据什么、空出了哪个同传班段。"""
    team_id: str
    key: str
    handled_by: str            # device:<id> 或 interpreter:<id>
    basis: str                  # receipt / interpreter / unattended
    freed_shift: str | None = None


class ReceptionDesk:
    """接待席：按队伍出席、设备回执与志愿者班段真正交接导览。"""

    def __init__(self, *, now: datetime):
        self.now = now
        self.teams: dict[str, TeamBooking] = {}
        self.interpreters: dict[str, Interpreter] = {}
        self.shifts: dict[str, Shift] = {}
        self.receipts: dict[str, SegmentReceipt] = {}
        self.device_teams: dict[str, str] = {}   # 设备 -> 它服务的桌
        self.ledger: list[LedgerEntry] = []

    # ---- 登记 ----------------------------------------------------------
    def register_team(self, team: TeamBooking) -> None:
        self.teams[team.team_id] = team

    def mark_arrival(self, team_id: str) -> None:
        self.teams[team_id].arrived = True

    def add_interpreter(self, interpreter: Interpreter) -> Interpreter:
        self.interpreters[interpreter.staff_id] = interpreter
        return interpreter

    def add_shift(self, shift: Shift, *, pool: bool = False) -> Shift:
        shift.pooled = pool
        self.shifts[shift.shift_id] = shift
        return shift

    def register_device(self, device_id: str, team_id: str) -> None:
        """把一台到场设备登记到它所服务的桌；回执只对该桌生效。"""
        self.device_teams[device_id] = team_id

    def accept_receipt(self, receipt: SegmentReceipt, team_id: str | None = None) -> bool:
        """接待席读回执：只在窗口内、材料受信任时才采信，并绑定到具体桌。"""
        if not (receipt.is_current(self.now) and receipt.is_trusted()):
            return False
        self.receipts[receipt.device_id] = receipt
        if team_id is not None:
            self.device_teams[receipt.device_id] = team_id
        return True

    def disqualify_interpreter(self, staff_id: str) -> list[str]:
        """撤掉值班同传资格：释放其占用的班段并退回保留池，返回受影响桌号。"""
        interpreter = self.interpreters.get(staff_id)
        affected: list[str] = []
        if interpreter is None or not interpreter.qualified:
            return affected
        interpreter.qualified = False
        for shift in self.shifts.values():
            if shift.interpreter.staff_id == staff_id and shift.assigned_team is not None:
                affected.append(shift.assigned_team)
                shift.assigned_team = None
                shift.pooled = True
        return affected

    def _pool_shift(self, language: str) -> Shift | None:
        return next((s for s in self.shifts.values()
                     if s.free and s.pooled and s.interpreter.language == language
                     and s.interpreter.qualified), None)

    def _free_shift(self, language: str) -> Shift | None:
        return next((s for s in self.shifts.values()
                     if s.free and s.interpreter.language == language
                     and s.interpreter.qualified), None)

    def _receipt_covering(self, team: TeamBooking, key: str) -> SegmentReceipt | None:
        # 只采信登记在本桌的设备回执：不同桌的前半/后半设备各管各的段。
        for device_id, bound_team in self.device_teams.items():
            if bound_team != team.team_id:
                continue
            receipt = self.receipts.get(device_id)
            if receipt is not None and receipt.is_current(self.now) and receipt.covers(key):
                return receipt
        return None

    # ---- 交接 ----------------------------------------------------------
    def handover_team(self, team_id: str) -> list[LedgerEntry]:
        """对一桌已出席队伍逐段交接，落下领桌记录。"""
        team = self.teams[team_id]
        if not team.arrived:
            return []
        entries: list[LedgerEntry] = []
        for spec in team.segments:
            entry = self._handover_segment(team, spec)
            if entry is not None:
                entries.append(entry)
                self.ledger.append(entry)
        return entries

    def _handover_segment(self, team: TeamBooking, spec: SegmentSpec) -> LedgerEntry | None:
        # 1) 合格设备回执能播清的段：设备直接接。受限段被设备接住时，
        #    该桌原占的同传班段才空出（公开段本就不占同传，不触发释放）。
        receipt = self._receipt_covering(team, spec.key)
        if receipt is not None:
            freed = self._release_team_shift(team.team_id) if spec.restricted else None
            return LedgerEntry(
                team_id=team.team_id, key=spec.key,
                handled_by=f"device:{receipt.device_id}",
                basis=f"receipt:{receipt.approval_material}",
                freed_shift=freed)
        # 2) 设备接不住的受限段：必须有同语种合格同传在场。
        if spec.restricted:
            shift = self._occupied_shift(team.team_id) or self._free_shift(team.language)
            if shift is not None:
                shift.assigned_team = team.team_id
                shift.pooled = False
                return LedgerEntry(
                    team_id=team.team_id, key=spec.key,
                    handled_by=f"interpreter:{shift.interpreter.staff_id}",
                    basis="interpreter")
            return LedgerEntry(
                team_id=team.team_id, key=spec.key,
                handled_by="unattended", basis="unattended")
        # 公开段设备即便无回执也能由公开包播出，记为设备公开接段。
        return LedgerEntry(
            team_id=team.team_id, key=spec.key,
            handled_by="device:public-package", basis="public")

    def _occupied_shift(self, team_id: str) -> Shift | None:
        return next((s for s in self.shifts.values()
                     if s.assigned_team == team_id and s.interpreter.qualified), None)

    def _release_team_shift(self, team_id: str) -> str | None:
        shift = self._occupied_shift(team_id)
        if shift is None:
            return None
        shift.assigned_team = None
        shift.pooled = True          # 空出的同传时段退回保留池，可改派他桌
        return shift.shift_id

    def reserve_pool_shift(self, language: str) -> Shift | None:
        """留住一个可当场改派的同传班段（不预绑桌），等设备回条齐备再换人。"""
        shift = self._pool_shift(language) or self._free_shift(language)
        if shift is not None:
            shift.pooled = True
            shift.assigned_team = None
        return shift

    def reassign_pooled(self, team_id: str, language: str) -> Shift | None:
        """设备回条齐备后，把保留池班段正式派给指定桌（若该桌已由设备接段则不必）。"""
        team = self.teams[team_id]
        if all(self._receipt_covering(team, s.key) is not None
               for s in team.segments if s.restricted):
            return None
        shift = self._pool_shift(language)
        if shift is not None:
            shift.assigned_team = team_id
            shift.pooled = False
        return shift

    def actual_service(self, team_id: str) -> dict[str, str]:
        """汇总某桌每段当前实际由谁服务（同段多次交接取最新一条记录）。"""
        result = {}
        for entry in self.ledger:
            if entry.team_id == team_id:
                result[entry.key] = entry.handled_by
        return result

    def freed_shift_slots(self) -> list[str]:
        """当前空出来、留在保留池可改派的同传时段。"""
        return [s.shift_id for s in self.shifts.values() if s.free and s.pooled]
