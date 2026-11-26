import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openday.bookings import CONFIRMED, DRAFT, WAITLISTED
from openday.loader import build_service
from openday.service import RuleError

from fixtures import MutableClock, T, annex_viable_reference, base_reference


class BookingRuleTest(unittest.TestCase):
    def setUp(self):
        self.clock = MutableClock(T["t0850"])
        self.svc = build_service(base_reference(), clock=self.clock)

    def create_g1(self, route=("A1", "B1"), students=("S1", "S2")):
        return self.svc.create_booking({
            "school": "shore", "first_session": route[0],
            "then_session": route[1], "students": list(students),
        })

    def test_group_must_move_together(self):
        with self.assertRaises(RuleError) as ctx:
            self.create_g1(students=("S1",))
        self.assertEqual(ctx.exception.violations[0].code, "group_split")

    def test_cross_group_booking_rejected(self):
        with self.assertRaises(RuleError) as ctx:
            self.create_g1(students=("S1", "S3"))
        self.assertEqual(ctx.exception.violations[0].code, "mixed_group")

    def test_age_limit_enforced(self):
        ref = base_reference()
        ref["children"][0]["age"] = 10  # S1 低于 B1 的 12 岁
        svc = build_service(ref)
        with self.assertRaises(RuleError) as ctx:
            svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": ["S1", "S2"],
            })
        codes = {v.code for v in ctx.exception.violations}
        self.assertIn("age_denied", codes)

    def test_station_authorization_enforced(self):
        # S3 没有 annex 许可（A1->B2 的步行时间本身够用，只应卡在许可上）。
        with self.assertRaises(RuleError) as ctx:
            self.svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B2", "students": ["S3", "S4"],
            })
        codes = {v.code for v in ctx.exception.violations}
        self.assertEqual(codes, {"station_denied"})

    def test_walking_time_must_fit(self):
        ref = base_reference()
        # A1->B1 步行 10 分钟，把 B1 上课提前到下课后 5 分钟即不足。
        ref["sessions"][1]["open"] = "2026-11-27T09:35:00+08:00"
        svc = build_service(ref)
        with self.assertRaises(RuleError) as ctx:
            svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": ["S1", "S2"],
            })
        codes = {v.code for v in ctx.exception.violations}
        self.assertIn("transfer_too_tight", codes)

    def test_escort_qualification_separate_from_station_duty(self):
        ref = base_reference()
        for teacher in ref["teachers"]:
            teacher["escort"] = False  # 无人有路上随行资格
        svc = build_service(ref)
        with self.assertRaises(RuleError) as ctx:
            svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": ["S1", "S2"],
            })
        codes = {v.code for v in ctx.exception.violations}
        self.assertIn("no_teacher_coverage", codes)

    def test_teacher_window_must_cover_care_intervals(self):
        ref = base_reference()
        # TR1 在转运结束前下班。
        ref["teachers"][0]["to"] = "2026-11-27T09:40:00+08:00"
        svc = build_service(ref)
        with self.assertRaises(RuleError) as ctx:
            svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": ["S1", "S2"],
            })
        codes = {v.code for v in ctx.exception.violations}
        self.assertIn("no_teacher_coverage", codes)

    def test_valid_route_passes_all_checks(self):
        booking = self.create_g1()
        self.assertEqual(booking["status"], DRAFT)

    def test_school_must_accept_grouping_before_confirm(self):
        booking = self.create_g1()
        with self.assertRaises(RuleError) as ctx:
            self.svc.confirm_booking(booking["id"])
        self.assertEqual(ctx.exception.code, "grouping_not_accepted")

    def test_route_confirmed_only_as_whole(self):
        booking = self.create_g1()
        self.svc.accept_grouping(booking["id"])
        result = self.svc.confirm_booking(booking["id"])
        self.assertFalse(result["waitlisted"])
        self.assertEqual(result["booking"]["status"], CONFIRMED)

    def test_duplicate_active_route_for_same_student_rejected(self):
        first = self.create_g1()
        self.svc.accept_grouping(first["id"])
        self.svc.confirm_booking(first["id"])
        with self.assertRaises(RuleError) as ctx:
            self.create_g1()
        self.assertEqual(ctx.exception.violations[0].code, "duplicate_route")

    def test_room_limit_counts_students_and_overflow_waits(self):
        ref = base_reference()
        # 两组外校：g3 先撞容量等位，g4 排在后面。
        ref["children"].extend([
            {"student": "S5", "school": "cliff", "age": 12, "group": "g3",
             "stations": ["museum", "factory", "annex"], "guardian": "P5"},
            {"student": "S6", "school": "cliff", "age": 12, "group": "g3",
             "stations": ["museum", "factory", "annex"], "guardian": "P6"},
            {"student": "S7", "school": "cliff", "age": 12, "group": "g4",
             "stations": ["museum", "factory", "annex"], "guardian": "P7"},
            {"student": "S8", "school": "cliff", "age": 12, "group": "g4",
             "stations": ["museum", "factory", "annex"], "guardian": "P8"},
        ])
        ref["teachers"].extend([
            {"id": "TR9", "group": "g3", "limit": 2,
             "stations": ["museum", "factory", "annex"], "escort": True,
             "from": "2026-11-27T08:50:00+08:00",
             "to": "2026-11-27T11:00:00+08:00"},
            {"id": "TR8", "group": "g4", "limit": 2,
             "stations": ["museum", "factory", "annex"], "escort": True,
             "from": "2026-11-27T08:50:00+08:00",
             "to": "2026-11-27T11:00:00+08:00"},
        ])
        svc = build_service(ref)
        for students in (["S1", "S2"], ["S3", "S4"]):
            b = svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": students,
            })
            svc.accept_grouping(b["id"])
            svc.confirm_booking(b["id"])
        overflow = svc.create_booking({
            "school": "cliff", "first_session": "A1",
            "then_session": "B1", "students": ["S5", "S6"],
        })
        svc.accept_grouping(overflow["id"])
        result = svc.confirm_booking(overflow["id"])
        self.assertTrue(result["waitlisted"])
        self.assertEqual(result["booking"]["status"], WAITLISTED)
        codes = {v["code"] for v in result["violations"]}
        self.assertIn("room_full", codes)

        more = svc.create_booking({
            "school": "cliff", "first_session": "A1",
            "then_session": "B1", "students": ["S7", "S8"],
        })
        svc.accept_grouping(more["id"])
        second = svc.confirm_booking(more["id"])
        self.assertTrue(second["waitlisted"])

        # 取消已确认单后空出名额，等位单按顺序自动补位，且不会挤兑其他确认单。
        cancelled = svc.cancel_booking(
            next(b["id"] for b in svc.list_bookings("shore")
                 if b["students"] == ["S1", "S2"])
        )
        # 只有 g3 补位（容量仍只够一组），g4 继续等位，新承诺不抢占既有确认。
        self.assertEqual(cancelled["promoted"], [overflow["id"]])
        promoted = next(b for b in svc.list_bookings("cliff")
                        if b["id"] == overflow["id"])
        self.assertEqual(promoted["status"], CONFIRMED)
        still_waiting = next(b for b in svc.list_bookings("cliff")
                             if b["id"] == more["id"])
        self.assertEqual(still_waiting["status"], WAITLISTED)
        self.assertTrue(
            any(b["status"] == CONFIRMED for b in svc.list_bookings("shore"))
        )


class ExplicitAuthorizationTest(unittest.TestCase):
    def test_time_bounded_authorization_allows_annex(self):
        svc = build_service(annex_viable_reference())
        booking = svc.create_booking({
            "school": "shore", "first_session": "A1",
            "then_session": "B2", "students": ["S3", "S4"],
        })
        self.assertEqual(booking["route"], "A1->B2")

    def test_authorization_outside_window_denied(self):
        ref = annex_viable_reference()
        for child in ref["children"]:
            if child["student"] == "S3":
                child["authorization"][2]["from"] = "2026-11-27T10:30:00+08:00"
        svc = build_service(ref)
        with self.assertRaises(RuleError) as ctx:
            svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B2", "students": ["S3", "S4"],
            })
        self.assertIn("station_denied",
                      {v.code for v in ctx.exception.violations})


if __name__ == "__main__":
    unittest.main()
