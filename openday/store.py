"""内存存储与参考资料装配。"""

import threading

from .models import Child, Closure, Route, Session, Teacher


class Store:
    def __init__(self, reference):
        self.sessions = {}
        self.routes = {}
        self.children = {}
        self.teachers = {}
        self.closures = {}          # session_id -> Closure
        self.bookings = {}          # booking_id -> BookingItem
        self.observations = []      # 按接收顺序保存的现场观测
        self.substitutes = []       # 临时替班授权
        self.approvals = {}         # observation_id -> 批准时刻/批准人
        self._seq = 0
        self.lock = threading.RLock()

        for raw in reference.get("sessions", []):
            session = Session(raw)
            self.sessions[session.id] = session
        for raw in reference.get("route", []):
            route = Route(raw)
            self.routes[(route.first, route.then)] = route
        for raw in reference.get("children", []):
            child = Child(raw)
            self.children[child.student] = child
        for raw in reference.get("teachers", []):
            teacher = Teacher(raw)
            self.teachers[teacher.id] = teacher
        for raw in reference.get("closures", []):
            closure = Closure(raw)
            self.closures[closure.session] = closure

    def next_id(self, prefix):
        with self.lock:
            self._seq += 1
            return f"{prefix}{self._seq}"

    def route_between(self, first_session, then_session):
        return self.routes.get((first_session, then_session))

    def is_closed(self, session_id, instant):
        closure = self.closures.get(session_id)
        return closure is not None and instant >= closure.at

    def children_by_school(self, school):
        return [c for c in self.children.values() if c.school == school]

    def teachers_for_group(self, group):
        return [t for t in self.teachers.values() if t.group == group]
