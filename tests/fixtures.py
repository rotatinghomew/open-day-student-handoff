"""测试夹具：基于合成资料的字段口径构建可控参考数据。"""

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class MutableClock:
    """可推进的时钟，保证观测接收时刻不早于业务时刻。"""

    def __init__(self, start):
        self.current = __import__(
            "openday.timeutil", fromlist=["parse"]
        ).parse(start)

    def __call__(self):
        return self.current

    def advance_to(self, value):
        from openday.timeutil import parse
        target = parse(value)
        if target > self.current:
            self.current = target
        return self.current


def load_source():
    return json.loads((ROOT / "data" / "source_records.json").read_text("utf-8"))


def base_reference():
    """与 source_records 同构，但显式登记路上随行资格以便路线可承诺。"""
    ref = load_source()
    ref = copy.deepcopy(ref)
    ref.pop("observations", None)
    ref.pop("closures", None)
    for teacher in ref["teachers"]:
        # 站点任职与路上随行资格分开登记。
        teacher["escort"] = teacher["id"] in ("TR1", "TR2")
    return ref


def annex_viable_reference():
    """让 g2 走 A1->B2 成为可行：TR2 覆盖 A1 段，TR3 覆盖转运与 annex。"""
    ref = base_reference()
    for teacher in ref["teachers"]:
        if teacher["id"] == "TR2":
            teacher["to"] = "2026-11-27T11:00:00+08:00"
        if teacher["id"] == "TR3":
            teacher["stations"] = ["museum", "annex"]
            teacher["limit"] = 2
            teacher["from"] = "2026-11-27T09:20:00+08:00"
            teacher["escort"] = True
    # S3 原本无 annex 许可，开放授权示例：按站点的显式 authorization。
    for child in ref["children"]:
        if child["student"] == "S3":
            child["authorization"] = [
                {"station": "museum"},
                {"station": "factory"},
                {"station": "annex",
                 "from": "2026-11-27T10:00:00+08:00",
                 "to": "2026-11-27T11:00:00+08:00"},
            ]
    return ref


T = {
    "t0850": "2026-11-27T08:50:00+08:00",
    "t0900": "2026-11-27T09:00:00+08:00",
    "t0920": "2026-11-27T09:20:00+08:00",
    "t0930": "2026-11-27T09:30:00+08:00",
    "t0931": "2026-11-27T09:31:00+08:00",
    "t0934": "2026-11-27T09:34:00+08:00",
    "t0940": "2026-11-27T09:40:00+08:00",
    "t0943": "2026-11-27T09:43:00+08:00",
    "t0945": "2026-11-27T09:45:00+08:00",
    "t0946": "2026-11-27T09:46:00+08:00",
    "t1000": "2026-11-27T10:00:00+08:00",
    "t1011": "2026-11-27T10:11:00+08:00",
    "t1020": "2026-11-27T10:20:00+08:00",
}
