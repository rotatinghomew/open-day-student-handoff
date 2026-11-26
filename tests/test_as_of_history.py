import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openday.bookings import CANCELLED, CONFIRMED, DRAFT
from openday.loader import build_service
from openday.observations import ACCEPTED, PENDING
from openday.service import RuleError

from fixtures import MutableClock, T, base_reference


def make_service():
    clock = MutableClock(T["t0850"])
    return build_service(base_reference(), clock=clock), clock


class AsOfHistoryTest(unittest.TestCase):
    def test_booking_status_replayed_at_each_point_in_time(self):
        svc, clock = make_service()
        booking = svc.create_booking({
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        svc.accept_grouping(booking["id"])
        svc.confirm_booking(booking["id"])
        svc.close_session("B1", T["t0943"])
        moved = svc.reassign_booking(booking["id"], {
            "first_session": "A1", "then_session": "B2",
        }, at=T["t0945"])

        # 改派前的时刻，旧单仍是有效承诺；改派后旧单已取消。
        old = svc.store.bookings[booking["id"]]
        from openday.timeutil import parse
        self.assertEqual(
            svc._booking_status_at(old, parse(T["t0940"])), CONFIRMED,
        )
        self.assertEqual(
            svc._booking_status_at(old, parse(T["t0945"])), CANCELLED,
        )
        # 09:40 的观测按当时有效的旧单裁定，而不是按新单。
        obs = svc.ingest_observation({
            "student": "S1", "move": "checkin", "station": "museum",
            "actor": "TR1", "at": T["t0900"],
            "reported_at": T["t1020"],
        })
        self.assertEqual(obs["as_of_booking"], booking["id"])
        self.assertEqual(moved["booking"]["status"], CONFIRMED)

    def test_draft_never_counts_as_effective_route(self):
        svc, _ = make_service()
        booking = svc.create_booking({
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        self.assertEqual(booking["status"], DRAFT)
        with self.assertRaises(RuleError) as ctx:
            svc.student_release_route("S1", at=T["t0900"])
        self.assertEqual(ctx.exception.code, "no_route")

    def test_open_booking_still_sole_route_until_reassigned(self):
        svc, _ = make_service()
        booking = svc.create_booking({
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        svc.accept_grouping(booking["id"])
        svc.confirm_booking(booking["id"])
        svc.close_session("B1", T["t0943"])
        route = svc.student_release_route("S1")
        self.assertEqual(route["booking"], booking["id"])
        svc.reassign_booking(booking["id"], {
            "first_session": "A1", "then_session": "B2",
        }, at=T["t0945"])
        route_after = svc.student_release_route("S1", at=T["t0946"])
        self.assertEqual(route_after["route"], "A1->B2")


class PostClosureApprovalTest(unittest.TestCase):
    def test_approval_only_changes_pending_post_closure_record(self):
        svc, _ = make_service()
        booking = svc.create_booking({
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        svc.accept_grouping(booking["id"])
        svc.confirm_booking(booking["id"])
        svc.close_session("B1", T["t0943"])
        obs = svc.ingest_observation({
            "student": "S1", "move": "checkin", "station": "factory",
            "actor": "TR1", "at": T["t0945"],
        })
        self.assertEqual(obs["verdict"], PENDING)
        approved = svc.approve_observation(obs["id"], {"by": "DUTY9"})
        self.assertEqual(approved["verdict"], ACCEPTED)
        self.assertEqual(approved["resolved_by"], "DUTY9")
        # 批准后学生位置才真正落到 factory。
        state = svc.child_status("S1")
        self.assertEqual(state["location"], "station")
        self.assertEqual(state["station"], "factory")

    def test_manual_resolve_rejects_unknown_record(self):
        svc, _ = make_service()
        obs = svc.ingest_observation({
            "student": "S404", "move": "checkin", "station": "museum",
            "actor": "TR1", "at": T["t0900"],
        })
        self.assertEqual(obs["verdict"], PENDING)
        with self.assertRaises(RuleError):
            svc.resolve_pending(obs["id"], {"verdict": "maybe"})
        resolved = svc.resolve_pending(obs["id"], {
            "verdict": "rejected", "by": "DUTY2", "note": "非本校人员",
        })
        self.assertTrue(
            any(r == "manual:非本校人员" for r in resolved["reasons"])
        )


if __name__ == "__main__":
    unittest.main()
