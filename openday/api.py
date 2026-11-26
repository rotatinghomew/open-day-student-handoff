"""标准库 HTTP 接口：学校、馆方、厂区共用同一套预约与交接结果。"""

import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from .loader import build_from_file
from .service import RuleError


def make_handler(service):
    class Handler(BaseHTTPRequestHandler):
        server_version = "OpenDayAPI/1.0"

        def log_message(self, fmt, *args):  # 静默，测试输出保持干净
            return

        def _send(self, status, payload):
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _body(self):
            length = int(self.headers.get("Content-Length", 0))
            if length == 0:
                return {}
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except json.JSONDecodeError as exc:
                raise RuleError("bad_json", f"请求体不是合法 JSON: {exc}")

        def do_GET(self):
            self._dispatch("GET")

        def do_POST(self):
            self._dispatch("POST")

        def _dispatch(self, method):
            path = urlparse(self.path).path.rstrip("/") or "/"
            query = urlparse(self.path).query
            try:
                status, payload = self._route(method, path, query)
            except RuleError as exc:
                status, payload = 422, {"error": exc.to_dict()}
            except KeyError as exc:
                status, payload = 400, {
                    "error": {"code": "missing_field",
                              "message": f"缺少字段 {exc.args[0]}"}
                }
            except ValueError as exc:
                status, payload = 400, {
                    "error": {"code": "bad_value", "message": str(exc)}
                }
            self._send(status, payload)

        def _route(self, method, path, query):
            svc = service
            params = _query_params(query)

            if method == "GET" and path == "/reference":
                return 200, svc.reference()
            if method == "GET" and path == "/bookings":
                return 200, {"bookings": svc.list_bookings(params.get("school"))}
            if method == "POST" and path == "/bookings":
                return 201, {"booking": svc.create_booking(self._body())}
            if method == "GET" and path.startswith("/bookings/"):
                booking_id = path.split("/")[2]
                return 200, _one_booking(svc, booking_id)
            if method == "POST" and path.endswith("/grouping"):
                booking_id = path.split("/")[2]
                return 200, svc.accept_grouping(booking_id)
            if method == "POST" and path.endswith("/confirm"):
                booking_id = path.split("/")[2]
                return 200, svc.confirm_booking(booking_id)
            if method == "POST" and path.endswith("/claim"):
                booking_id = path.split("/")[2]
                return 200, svc.claim_waitlist(booking_id)
            if method == "POST" and path.endswith("/cancel"):
                booking_id = path.split("/")[2]
                return 200, svc.cancel_booking(booking_id)
            if method == "POST" and path.endswith("/reassign"):
                booking_id = path.split("/")[2]
                return 200, svc.reassign_booking(booking_id, self._body())
            if method == "GET" and path.startswith("/schools/") \
                    and path.endswith("/itinerary"):
                school = path.split("/")[2]
                return 200, {"itinerary": svc.school_itinerary(school)}
            if method == "GET" and path.startswith("/schools/") \
                    and path.endswith("/attendance"):
                school = path.split("/")[2]
                return 200, svc.school_attendance(school)
            if method == "POST" and path == "/closures":
                body = self._body()
                return 201, svc.close_session(body["session"], body.get("at"))
            if method == "POST" and path == "/substitutes":
                return 201, svc.register_substitute(self._body())
            if method == "POST" and path == "/observations":
                payload = self._body()
                received = payload.pop("reported_at", None)
                return 201, svc.ingest_observation(
                    payload, received_at=received
                )
            if method == "GET" and path == "/observations":
                return 200, {
                    "observations": svc.list_observations(
                        params.get("station"), params.get("student")
                    )
                }
            if method == "POST" and path.startswith("/observations/") \
                    and path.endswith("/approve"):
                obs_id = path.split("/")[2]
                return 200, svc.approve_observation(obs_id, self._body())
            if method == "POST" and path.startswith("/observations/") \
                    and path.endswith("/resolve"):
                obs_id = path.split("/")[2]
                return 200, svc.resolve_pending(obs_id, self._body())
            if method == "GET" and path.startswith("/handovers/"):
                handover_id = path.split("/")[2]
                return 200, svc.handover_view(handover_id)
            if method == "GET" and path.startswith("/teachers/") \
                    and path.endswith("/assignments"):
                teacher_id = path.split("/")[2]
                return 200, svc.teacher_assignments(teacher_id)
            if method == "GET" and path.startswith("/stations/") \
                    and path.endswith("/decision"):
                parts = path.split("/")
                station = parts[2]
                student = params.get("student")
                return 200, svc.station_decision(station, student)
            if method == "GET" and path.startswith("/students/") \
                    and path.endswith("/release-route"):
                student_id = path.split("/")[2]
                return 200, svc.student_release_route(student_id)
            if method == "GET" and path.startswith("/students/") \
                    and path.endswith("/status"):
                student_id = path.split("/")[2]
                return 200, svc.child_status(student_id)
            return 404, {"error": {"code": "not_found",
                                   "message": f"无此接口: {method} {path}"}}

    return Handler


def _one_booking(svc, booking_id):
    for item in svc.list_bookings():
        if item["id"] == booking_id:
            return item
    raise RuleError("unknown_booking", f"预约 {booking_id} 不存在")


def _query_params(query):
    params = {}
    for pair in filter(None, query.split("&")):
        if "=" in pair:
            key, value = pair.split("=", 1)
            params[key] = value
    return params


def serve(path, host="127.0.0.1", port=8000, ingest=False):
    service = build_from_file(path, ingest_observations=ingest)
    httpd = ThreadingHTTPServer((host, port), make_handler(service))
    return httpd
