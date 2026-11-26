import json
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from openday.api import make_handler
from openday.loader import build_service

from fixtures import MutableClock, T, base_reference


class ApiTest(unittest.TestCase):
    def setUp(self):
        # 固定在活动日开放时刻，避免真实时钟落在执勤窗口之外。
        self.clock = MutableClock(T["t0900"])
        service = build_service(base_reference(), clock=self.clock)
        handler = make_handler(service)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever,
                                       daemon=True)
        self.thread.start()
        self.service = service

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def call(self, method, path, body=None):
        data = None
        headers = {"Content-Type": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
        req = Request(f"http://127.0.0.1:{self.port}{path}", data=data,
                      headers=headers, method=method)
        try:
            with urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_full_joint_open_day_flow_over_http(self):
        # 1. 参考资料可查。
        status, ref = self.call("GET", "/reference")
        self.assertEqual(status, 200)
        self.assertEqual({s["id"] for s in ref["sessions"]},
                         {"A1", "B1", "B2"})

        # 2. 学校提交两组预约，先同意分组再整段确认。
        bookings = []
        for students in (["S1", "S2"], ["S3", "S4"]):
            status, payload = self.call("POST", "/bookings", {
                "school": "shore", "first_session": "A1",
                "then_session": "B1", "students": students,
            })
            self.assertEqual(status, 201)
            booking = payload["booking"]
            self.assertEqual(booking["status"], "draft")
            status, _ = self.call("POST",
                                  f"/bookings/{booking['id']}/grouping")
            self.assertEqual(status, 200)
            status, confirmed = self.call(
                "POST", f"/bookings/{booking['id']}/confirm")
            self.assertEqual(status, 200)
            self.assertEqual(confirmed["booking"]["status"], "confirmed")
            bookings.append(booking["id"])

        # 3. 拆分分组的请求被 422 拒绝。
        status, err = self.call("POST", "/bookings", {
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1"],
        })
        self.assertEqual(status, 422)
        self.assertEqual(err["error"]["code"], "booking_rejected")
        self.assertIn("group_split",
                      [v["code"] for v in err["error"]["violations"]])

        # 4. 站点按窗口放行；开放时刻应直接放行。
        status, decision = self.call(
            "GET", "/stations/museum/decision?student=S1")
        self.assertEqual(status, 200)
        self.assertEqual(decision["decision"], "admit")

        # 5. 厂区临时关闭 B1，未进入的路线转待改派，行程显示剩余可用段。
        status, closure = self.call("POST", "/closures",
                                    {"session": "B1", "at": T["t0943"]})
        self.assertEqual(status, 201)
        self.assertEqual(len(closure["affected"]), 2)
        status, itinerary = self.call("GET", "/schools/shore/itinerary")
        self.assertEqual(status, 200)
        for item in itinerary["itinerary"]:
            self.assertTrue(item["reassignable"])

        # 6. 学校把 g1 改派到替代场次 B2：旧单取消、新单确认，
        #    学生只保留一条可用放行路线。
        status, moved = self.call(
            "POST", f"/bookings/{bookings[0]}/reassign",
            {"first_session": "A1", "then_session": "B2"})
        self.assertEqual(status, 200)
        self.assertEqual(moved["cancelled"], bookings[0])
        self.assertEqual(moved["booking"]["route"], "A1->B2")
        self.assertEqual(moved["booking"]["status"], "confirmed")
        status, release = self.call(
            "GET", "/students/S1/release-route")
        self.assertEqual(status, 200)
        self.assertEqual(release["route"], "A1->B2")

    def test_handover_and_late_record_over_http(self):
        # 准备一条确认路线。
        _, payload = self.call("POST", "/bookings", {
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        booking_id = payload["booking"]["id"]
        self.call("POST", f"/bookings/{booking_id}/grouping")
        self.call("POST", f"/bookings/{booking_id}/confirm")

        # 馆内签到与交出。
        status, checkin = self.call("POST", "/observations", {
            "student": "S2", "move": "checkin", "station": "museum",
            "actor": "TR1", "at": T["t0900"],
        })
        self.assertEqual(status, 201)
        self.assertEqual(checkin["verdict"], "accepted")
        status, out = self.call("POST", "/observations", {
            "student": "S2", "move": "handover_out", "station": "museum",
            "handover": "H2", "attendant": "TR1", "at": T["t0934"],
        })
        self.assertEqual(out["verdict"], "accepted")

        # 交接视图：下一站未点收时可查双方与随行负责人。
        status, view = self.call("GET", "/handovers/H2")
        self.assertEqual(status, 200)
        self.assertTrue(view["pending"])
        self.assertEqual(view["legs"][0]["current_responsible"], "TR1")

        # 晚报的点收：按发生时有效的预约裁定。
        status, late_in = self.call("POST", "/observations", {
            "student": "S2", "move": "handover_in", "station": "factory",
            "handover": "H2", "actor": "TR1", "at": T["t0946"],
            "reported_at": T["t1011"],
        })
        self.assertEqual(status, 201)
        self.assertTrue(late_in["late"])
        self.assertEqual(late_in["verdict"], "accepted")
        self.assertEqual(late_in["as_of_booking"], booking_id)

    def test_unattributable_record_left_to_duty_staff(self):
        # 名册外学生的记录无法自动归属，保持 pending 等当值人员核清。
        status, obs = self.call("POST", "/observations", {
            "student": "S99", "move": "checkin", "station": "museum",
            "actor": "TR1", "at": T["t0900"],
        })
        self.assertEqual(status, 201)
        self.assertEqual(obs["verdict"], "pending")
        self.assertIn("unknown_student", obs["reasons"])

        status, resolved = self.call(
            "POST", f"/observations/{obs['id']}/resolve",
            {"verdict": "rejected", "by": "DUTY1",
             "note": "名册核对无此人"})
        self.assertEqual(status, 200)
        self.assertEqual(resolved["verdict"], "rejected")
        self.assertEqual(resolved["resolved_by"], "DUTY1")

    def test_teacher_sees_who_to_receive_and_where(self):
        _, payload = self.call("POST", "/bookings", {
            "school": "shore", "first_session": "A1",
            "then_session": "B1", "students": ["S1", "S2"],
        })
        booking_id = payload["booking"]["id"]
        self.call("POST", f"/bookings/{booking_id}/grouping")
        self.call("POST", f"/bookings/{booking_id}/confirm")
        status, assignments = self.call(
            "GET", "/teachers/TR1/assignments")
        self.assertEqual(status, 200)
        students = {a["student"] for a in assignments["assignments"]}
        self.assertEqual(students, {"S1", "S2"})

    def test_unknown_route_returns_404(self):
        status, err = self.call("GET", "/nope")
        self.assertEqual(status, 404)
        self.assertEqual(err["error"]["code"], "not_found")


if __name__ == "__main__":
    unittest.main()
