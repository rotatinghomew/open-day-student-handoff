"""现场观测（核验动作）模型。"""

from . import timeutil

CHECKIN = "checkin"
HANDOVER_OUT = "handover_out"
HANDOVER_IN = "handover_in"
GUARDIAN_RELEASE = "guardian_release"
LEAVE = "leave"

MOVES = (CHECKIN, HANDOVER_OUT, HANDOVER_IN, GUARDIAN_RELEASE, LEAVE)

# 核验未齐：归属/资格/批准仍需当值人员核清。
PENDING = "pending"
# 核验通过，可作为责任依据。
ACCEPTED = "accepted"
# 核验被拒（如无有效预约、无授权接领人）。
REJECTED = "rejected"


class Observation:
    def __init__(self, obs_id, payload, at, received_at):
        self.id = obs_id
        self.student = payload["student"]
        self.move = payload["move"]
        self.station = payload["station"]
        self.at = at
        self.received_at = received_at
        self.handover = payload.get("handover")
        self.actor = payload.get("actor")
        self.attendant = payload.get("attendant")
        self.guardian = payload.get("guardian")
        self.verdict = PENDING
        self.late = received_at > at
        self.reasons = []
        self.as_of_booking = None     # 发生时有效的预约编号
        self.resolved_by = None

    def to_dict(self):
        data = {
            "id": self.id,
            "student": self.student,
            "move": self.move,
            "station": self.station,
            "at": timeutil.iso(self.at),
            "received_at": timeutil.iso(self.received_at),
            "verdict": self.verdict,
            "late": self.late,
            "reasons": list(self.reasons),
        }
        if self.handover is not None:
            data["handover"] = self.handover
        if self.actor is not None:
            data["actor"] = self.actor
        if self.attendant is not None:
            data["attendant"] = self.attendant
        if self.guardian is not None:
            data["guardian"] = self.guardian
        if self.as_of_booking is not None:
            data["as_of_booking"] = self.as_of_booking
        if self.resolved_by is not None:
            data["resolved_by"] = self.resolved_by
        return data


class Substitute:
    """临时替班教师授权，范围不得超出学校确认的边界。"""

    def __init__(self, sub_id, payload, at):
        self.id = sub_id
        self.teacher = payload["teacher"]
        self.covering = payload["covering"]
        self.group = payload["group"]
        self.school = payload["school"]
        self.stations = list(payload.get("stations", []))
        self.escort = bool(payload.get("escort", False))
        self.limit = int(payload.get("limit", 0))
        self.from_time = timeutil.parse(payload["from"])
        self.to_time = timeutil.parse(payload["to"])
        self.created_at = at

    def covers(self, instant, station=None, escort=False):
        if not (self.from_time <= instant < self.to_time):
            return False
        if escort:
            return self.escort
        return station is None or station in self.stations

    def to_dict(self):
        return {
            "id": self.id,
            "teacher": self.teacher,
            "covering": self.covering,
            "group": self.group,
            "school": self.school,
            "stations": list(self.stations),
            "escort": self.escort,
            "limit": self.limit,
            "from": timeutil.iso(self.from_time),
            "to": timeutil.iso(self.to_time),
        }
