import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openday.bookings import CANCELLED, CONFIRMED, OPEN
from openday.loader import build_service
from openday.observations import ACCEPTED, PENDING, REJECTED
from openday.service import RuleError

from fixtures import MutableClock, T, annex_viable_reference, base_reference


def confirm(svc, school, students, route=("A1", "B1")):
    booking = svc.create_booking({
        "school": school, "first_session": route[0],
        "then_session": route[1], "students": students,
    })
    svc.accept_grouping(booking["id"])
    result = svc.confirm_booking(booking["id"])
    return result["booking"]


class ClosureAndReassignTest(unittest.TestCase):
    def setUp(self):
        self.svc = build_service(base_reference(),
                                 clock=MutableClock(T["t0850"]))
        self.g1 = confirm(self.svc, "shore", ["S1", "S2"])
        self.g2 = confirm(self.svc, "shore", ["S3", "S4"])

    def test_closure_before_entry_opens_reassign_but_keeps_plan(self):
        result = self.svc.close_session("B1", T["t0943"])
        notes = {item["booking"]: item["note"] for item in result["affected"]}
        for booking_id in (self.g1["id"], self.g2["id"]):
            self.assertIn("可改派", notes[booking_id])
            booking = next(b for b in self.svc.list_bookings()
                           if b["id"] == booking_id)
            self.assertEqual(booking["status"], OPEN)
            # 预约本身仍保留原路线，只是进入待改派状态。
            self.assertEqual(booking["route"], "A1->B1")

    def test_reassign_unentered_route_to_alternative_session(self):
        self.svc.close_session("B1", T["t0943"])
        # 为让 g2 能去 annex，换成具备 annex 师资/许可的资料并重建服务。
        svc = build_service(annex_viable_reference(),
                            clock=MutableClock(T["t0850"]))
        g2 = confirm(svc, "shore", ["S3", "S4"])
        svc.close_session("B1", T["t0943"])
        out = svc.reassign_booking(g2["id"], {
            "first_session": "A1", "then_session": "B2",
        })
        self.assertEqual(out["cancelled"], g2["id"])
        self.assertEqual(out["booking"]["status"], CONFIRMED)
        old = next(b for b in svc.list_bookings() if b["id"] == g2["id"])
        self.assertEqual(old["status"], CANCELLED)
        # 学生只有一条可用放行路线。
        route = svc.student_release_route("S3")
        self.assertEqual(route["route"], "A1->B2")

    def test_entered_students_cannot_be_rewritten_by_new_booking(self):
        self.svc.ingest_observation({
            "student": "S1", "move": "checkin", "station": "museum",
            "actor": "TR1", "at": T["t0900"],
        })
        self.svc.close_session("B1", T["t0943"])
        opened = next(b for b in self.svc.list_bookings()
                      if b["id"] == self.g1["id"])
        self.assertEqual(opened["status"], CONFIRMED)  # 已签到不改写
        with self.assertRaises(RuleError) as ctx:
            self.svc.reassign_booking(self.g1["id"], {
                "first_session": "A1", "then_session": "B2",
            })
        self.assertEqual(ctx.exception.code, "already_entered")

    def test_released_students_not_auto_rejoined(self):
        svc = build_service(annex_viable_reference(),
                            clock=MutableClock(T["t0850"]))
        g2 = confirm(svc, "shore", ["S3", "S4"], route=("A1", "B2"))
        svc.ingest_observation({
            "student": "S3", "move": "checkin", "station": "museum",
            "actor": "TR2", "at": T["t0900"],
        })
        svc.ingest_observation({
            "student": "S3", "move": "guardian_release", "station": "museum",
            "actor": "TR2", "guardian": "P3", "at": T["t0920"],
        })
        # B2 关闭后整条路线转 OPEN；已签领学生阻止改组自动重新加入。
        svc.close_session("B2", T["t0943"])
        with self.assertRaises(RuleError) as ctx:
            svc.reassign_booking(g2["id"], {
                "first_session": "A1", "then_session": "B1",
            })
        self.assertEqual(ctx.exception.code, "released_students")

    def test_school_itinerary_shows_which_legs_remain_usable(self):
        self.svc.close_session("B1", T["t0943"])
        itinerary = self.svc.school_itinerary("shore", T["t0943"])
        for item in itinerary:
            self.assertTrue(item["reassignable"])
            legs = {leg["session"]: leg for leg in item["legs"]}
            self.assertTrue(legs["A1"]["usable"])
            self.assertFalse(legs["B1"]["usable"])
            self.assertTrue(legs["B1"]["closed"])


class HandoverFlowTest(unittest.TestCase):
    def setUp(self):
        self.svc = build_service(base_reference(),
                                 clock=MutableClock(T["t0850"]))
        self.g1 = confirm(self.svc, "shore", ["S1", "S2"])

    def checkin(self, student, actor="TR1", at=T["t0900"]):
        return self.svc.ingest_observation({
            "student": student, "move": "checkin", "station": "museum",
            "actor": actor, "at": at,
        })

    def test_checkin_requires_effective_booking_and_duty(self):
        ok = self.checkin("S1")
        self.assertEqual(ok["verdict"], ACCEPTED)
        # TR2 属于 g2，不具备 g1 的站点执勤资格。
        bad = self.svc.ingest_observation({
            "student": "S2", "move": "checkin", "station": "museum",
            "actor": "TR2", "at": T["t0920"],
        })
        self.assertEqual(bad["verdict"], REJECTED)
        self.assertIn("teacher_TR2_off_duty", bad["reasons"])

    def test_handover_pair_and_transit_responsibility(self):
        for student in ("S1", "S2"):
            self.checkin(student)
        out = self.svc.ingest_observation({
            "student": "S2", "move": "handover_out", "station": "museum",
            "handover": "H2", "attendant": "TR1", "at": T["t0934"],
        })
        self.assertEqual(out["verdict"], ACCEPTED)
        view = self.svc.handover_view("H2")
        self.assertTrue(view["pending"])
        leg = view["legs"][0]
        self.assertEqual(leg["handed_out_by"], "TR1")
        self.assertIsNone(leg["received_by"])
        self.assertEqual(leg["current_responsible"], "TR1")
        self.assertEqual(leg["to_station"], "factory")

        late_in = self.svc.ingest_observation({
            "student": "S2", "move": "handover_in", "station": "factory",
            "handover": "H2", "actor": "TR1", "at": T["t0946"],
            "reported_at": T["t1011"],
        })
        self.assertTrue(late_in["late"])
        self.assertEqual(late_in["verdict"], ACCEPTED)
        self.assertEqual(late_in["as_of_booking"], self.g1["id"])
        self.assertTrue(
            any(r.startswith("late:adjudicated_with_booking_")
                for r in late_in["reasons"])
        )
        view = self.svc.handover_view("H2")
        self.assertFalse(view["pending"])
        self.assertEqual(view["legs"][0]["received_by"], "TR1")

    def test_handover_in_without_out_is_pending_for_duty_staff(self):
        self.checkin("S1")
        orphan = self.svc.ingest_observation({
            "student": "S1", "move": "handover_in", "station": "factory",
            "handover": "HX", "actor": "TR1", "at": T["t0946"],
        })
        self.assertEqual(orphan["verdict"], REJECTED)
        self.assertIn("no_matching_handover_out", orphan["reasons"])

    def test_post_closure_checkin_is_pending_until_approved(self):
        # 关闭后未经批准进入的签到只提供地点线索，仍需核对。
        self.svc.close_session("B1", T["t0943"])
        obs = self.svc.ingest_observation({
            "student": "S2", "move": "checkin", "station": "factory",
            "actor": "TR1", "at": T["t0945"],
        })
        self.assertEqual(obs["verdict"], PENDING)
        self.assertIn("post_closure_needs_approval", obs["reasons"])
        approved = self.svc.approve_observation(obs["id"], {"by": "DUTY1"})
        self.assertEqual(approved["verdict"], ACCEPTED)

    def test_pre_closure_handover_still_valid_after_closure(self):
        self.checkin("S1")
        self.svc.ingest_observation({
            "student": "S1", "move": "handover_out", "station": "museum",
            "handover": "H1", "attendant": "TR1", "at": T["t0934"],
        })
        self.svc.close_session("B1", T["t0943"])  # 关闭发生在转运期间
        late_in = self.svc.ingest_observation({
            "student": "S1", "move": "handover_in", "station": "factory",
            "handover": "H1", "actor": "TR1", "at": T["t0946"],
            "reported_at": T["t1011"],
        })
        # handover_in 不属于“进入的签到”，关闭前已发生的交接继续有效。
        self.assertEqual(late_in["verdict"], ACCEPTED)

    def test_guardian_release_requires_authorized_pickup(self):
        self.checkin("S1")
        bad = self.svc.ingest_observation({
            "student": "S1", "move": "guardian_release", "station": "museum",
            "actor": "TR1", "guardian": "P9", "at": T["t0931"],
        })
        self.assertEqual(bad["verdict"], REJECTED)
        self.assertIn("guardian_not_authorized", bad["reasons"])
        ok = self.svc.ingest_observation({
            "student": "S1", "move": "guardian_release", "station": "museum",
            "actor": "TR1", "guardian": "P1", "at": T["t0931"],
        })
        self.assertEqual(ok["verdict"], ACCEPTED)
        state = self.svc.child_status("S1", T["t0931"])
        self.assertEqual(state["location"], "released")
        self.assertEqual(state["responsible"], "P1")

    def test_attendance_keeps_pending_student_out_of_no_show(self):
        self.checkin("S1")
        self.checkin("S2")
        self.svc.ingest_observation({
            "student": "S2", "move": "handover_out", "station": "museum",
            "handover": "H2", "attendant": "TR1", "at": T["t0934"],
        })
        attendance = {
            row["student"]: row
            for row in self.svc.school_attendance("shore", T["t0945"])["attendance"]
        }
        self.assertEqual(attendance["S1"]["status"], "present")
        self.assertEqual(attendance["S2"]["status"], "in_transit_pending")
        self.assertTrue(attendance["S2"]["pending_verification"])
        self.assertNotEqual(attendance["S2"]["status"], "no_show")
        self.assertEqual(attendance["S3"]["status"], "no_show")
        self.assertEqual(attendance["S4"]["status"], "no_show")

    def test_station_decision_uses_live_window_and_state(self):
        decision = self.svc.station_decision("museum", "S1", T["t0900"])
        self.assertEqual(decision["decision"], "admit")
        # 关闭后进入须先批准，站点只能给出待核结论而不是直接放行。
        self.svc.close_session("B1", T["t0943"])
        closed = self.svc.station_decision("factory", "S1", T["t0945"])
        self.assertEqual(closed["decision"], "pending")
        self.assertIn("session_closed", closed["reasons"])
        # 非开放窗口同样不直接放行。
        early = self.svc.station_decision("museum", "S1", T["t0850"])
        self.assertEqual(early["decision"], "pending")
        self.assertIn("outside_session_window", early["reasons"])

    def test_teacher_assignment_lists_who_and_where(self):
        self.checkin("S1")
        self.checkin("S2")
        assignments = self.svc.teacher_assignments("TR1", T["t0900"])
        students = {a["student"]: a for a in assignments["assignments"]}
        self.assertEqual(set(students), {"S1", "S2"})
        self.assertEqual(students["S1"]["role"], "station_duty")
        self.assertEqual(students["S1"]["detail"], "museum")


class SubstituteTest(unittest.TestCase):
    def setUp(self):
        self.svc = build_service(base_reference(),
                                 clock=MutableClock(T["t0850"]))
        confirm(self.svc, "shore", ["S1", "S2"])

    def test_substitute_within_school_confirmed_scope_acts(self):
        self.svc.register_substitute({
            "teacher": "TR8", "covering": "TR1", "group": "g1",
            "school": "shore", "stations": ["museum", "factory"],
            "escort": True, "limit": 2,
            "from": T["t0900"], "to": T["t1000"],
        })
        obs = self.svc.ingest_observation({
            "student": "S1", "move": "checkin", "station": "museum",
            "actor": "TR8", "at": T["t0900"],
        })
        self.assertEqual(obs["verdict"], ACCEPTED)

    def test_substitute_cannot_expand_scope(self):
        with self.assertRaises(RuleError) as ctx:
            self.svc.register_substitute({
                "teacher": "TR8", "covering": "TR2", "group": "g2",
                "school": "shore", "stations": ["annex"],  # TR2 无 annex
                "escort": False, "limit": 2,
                "from": T["t0900"], "to": T["t1000"],
            })
        self.assertEqual(ctx.exception.code, "scope_mismatch")

    def test_substitute_outside_window_has_no_duty(self):
        self.svc.register_substitute({
            "teacher": "TR8", "covering": "TR1", "group": "g1",
            "school": "shore", "stations": ["museum"],
            "escort": False, "limit": 2,
            "from": T["t1000"], "to": T["t1020"],
        })
        obs = self.svc.ingest_observation({
            "student": "S1", "move": "checkin", "station": "museum",
            "actor": "TR8", "at": T["t0900"],
        })
        self.assertEqual(obs["verdict"], REJECTED)


if __name__ == "__main__":
    unittest.main()
