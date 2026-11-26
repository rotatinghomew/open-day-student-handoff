import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openday.loader import build_from_file
from openday.observations import ACCEPTED, PENDING

DATA = Path(__file__).resolve().parents[1] / "data" / "source_records.json"


class SourceReplayTest(unittest.TestCase):
    def test_replay_without_bookings_leaves_records_to_duty_staff(self):
        svc = build_from_file(DATA, ingest_observations=True)
        verdicts = {(o["student"], o["move"]): o for o in svc.list_observations()}
        # 没有有效预约时，服务器不能擅自归属，全部留给当值人员核清。
        for obs in verdicts.values():
            self.assertEqual(obs["verdict"], PENDING)
            self.assertIn("no_effective_booking", obs["reasons"])
        # 晚报标记仍按 reported_at 保留。
        late_in = verdicts[("S2", "handover_in")]
        self.assertTrue(late_in["late"])

    def test_late_record_adjudicated_by_booking_valid_at_occurrence(self):
        svc = build_from_file(DATA)
        # 原始资料未登记路上随行资格，补登后承诺才成立。
        svc.store.teachers["TR1"].escort = True
        booking = svc.create_booking({
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        svc.accept_grouping(booking["id"])
        svc.confirm_booking(booking["id"])
        svc.ingest_observation({
            "student": "S2", "move": "checkin", "station": "museum",
            "actor": "TR1", "at": "2026-11-27T09:00:00+08:00",
        })
        svc.ingest_observation({
            "student": "S2", "move": "handover_out", "station": "museum",
            "handover": "H2", "attendant": "TR1",
            "at": "2026-11-27T09:34:00+08:00",
        })
        late = svc.ingest_observation({
            "student": "S2", "move": "handover_in", "station": "factory",
            "handover": "H2", "actor": "TR1",
            "at": "2026-11-27T09:46:00+08:00",
            "reported_at": "2026-11-27T10:11:00+08:00",
        })
        self.assertTrue(late["late"])
        self.assertEqual(late["verdict"], ACCEPTED)
        self.assertEqual(late["as_of_booking"], booking["id"])
        state = svc.child_status("S2")
        self.assertEqual(state["location"], "station")
        self.assertEqual(state["station"], "factory")

    def test_closure_in_source_marks_b1_unusable_for_new_promises(self):
        svc = build_from_file(DATA)
        svc.store.teachers["TR1"].escort = True
        with self.assertRaises(Exception) as ctx:
            svc.create_booking({
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": ["S1", "S2"],
            }, at="2026-11-27T09:44:00+08:00")
        codes = {v.code for v in ctx.exception.violations}
        self.assertIn("session_closed", codes)


if __name__ == "__main__":
    unittest.main()
