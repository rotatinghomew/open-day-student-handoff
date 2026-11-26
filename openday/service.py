"""应用服务：预约办理、当天交接、核验裁定与现场查询。"""

from . import timeutil
from .bookings import (
    BookingItem, CANCELLED, CONFIRMED, DRAFT, LIVE_STATUSES, OPEN, WAITLISTED,
)
from .observations import (
    ACCEPTED, CHECKIN, GUARDIAN_RELEASE, HANDOVER_IN, HANDOVER_OUT, LEAVE,
    PENDING, REJECTED, Observation, Substitute,
)
from .planning import (
    capacity_checks, structural_checks,
)
from .timeutil import now_utc, parse


class RuleError(Exception):
    def __init__(self, code, message, violations=None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.violations = violations or []

    def to_dict(self):
        data = {"code": self.code, "message": self.message}
        if self.violations:
            data["violations"] = [
                {"code": v.code, "message": v.message} for v in self.violations
            ]
        return data


def _violation_error(code, violations):
    return RuleError(code, "；".join(str(v) for v in violations), violations)


class OpenDayService:
    def __init__(self, store, clock=None):
        self.store = store
        self.clock = clock or now_utc

    def _at(self, at):
        """把入参归一化为带时区 datetime：字符串解析，None 取当前时钟。"""
        if at is None:
            return self.clock()
        return parse(at) if isinstance(at, str) else at

    # ---------- 参考资料 ----------

    def reference(self):
        return {
            "sessions": [s.to_dict() for s in self.store.sessions.values()],
            "routes": [r.to_dict() for r in self.store.routes.values()],
            "children": [c.to_dict() for c in self.store.children.values()],
            "teachers": [t.to_dict() for t in self.store.teachers.values()],
            "closures": [c.to_dict() for c in self.store.closures.values()],
        }

    # ---------- 预约 ----------

    def create_booking(self, payload, at=None):
        at = self._at(at)
        students = list(payload["students"])
        route_key = (payload["first_session"], payload["then_session"])
        with self.store.lock:
            violations = structural_checks(self.store, students, route_key, at)
            if violations:
                raise _violation_error("booking_rejected", violations)
            item = BookingItem(
                self.store.next_id("BK"),
                payload["school"],
                self.store.children[students[0]].group,
                f"{route_key[0]}->{route_key[1]}",
                students, route_key[0], route_key[1], at,
            )
            self.store.bookings[item.id] = item
            return item.to_dict()

    def accept_grouping(self, booking_id, at=None):
        at = self._at(at)
        with self.store.lock:
            booking = self._require_booking(booking_id)
            if booking.status != DRAFT:
                raise RuleError(
                    "not_draft",
                    f"预约 {booking_id} 状态为 {booking.status}，不能再确认分组",
                )
            booking.grouping_accepted = True
            return booking.to_dict()

    def confirm_booking(self, booking_id, at=None):
        at = self._at(at)
        with self.store.lock:
            booking = self._require_booking(booking_id)
            if not booking.grouping_accepted:
                raise RuleError(
                    "grouping_not_accepted",
                    "学校必须先同意分组，才能确认承诺",
                )
            if booking.status not in (DRAFT, WAITLISTED):
                raise RuleError(
                    "not_confirmable",
                    f"预约 {booking_id} 状态为 {booking.status}，不可确认",
                )
            violations = structural_checks(
                self.store, booking.students,
                (booking.first_session, booking.then_session), at,
            )
            violations += capacity_checks(
                self.store, booking.students,
                (booking.first_session, booking.then_session),
                ignore_id=booking.id,
            )
            if violations:
                if booking.status == DRAFT:
                    booking.set_status(WAITLISTED, at, "容量或规则暂不满足，等位")
                    return {
                        "booking": booking.to_dict(),
                        "waitlisted": True,
                        "violations": [
                            {"code": v.code, "message": v.message} for v in violations
                        ],
                    }
                raise _violation_error("confirm_blocked", violations)
            booking.set_status(CONFIRMED, at, "学校确认整段路线")
            return {"booking": booking.to_dict(), "waitlisted": False}

    def claim_waitlist(self, booking_id, at=None):
        """空出名额后由学校显式认领，服务器重新按当前规则校验。"""
        return self.confirm_booking(booking_id, at)

    def cancel_booking(self, booking_id, at=None):
        at = self._at(at)
        with self.store.lock:
            booking = self._require_booking(booking_id)
            if booking.status == CANCELLED:
                raise RuleError("already_cancelled", "预约已取消")
            booking.set_status(CANCELLED, at, "学校撤单")
            promoted = self._promote_waitlist(at)
            return {"booking": booking.to_dict(), "promoted": promoted}

    def list_bookings(self, school=None):
        with self.store.lock:
            items = self.store.bookings.values()
            if school:
                items = [b for b in items if b.school == school]
            return [b.to_dict() for b in items]

    def school_itinerary(self, school, at=None):
        """学校可见的行程：哪部分仍可用、哪段受关闭影响。"""
        at = self._at(at)
        with self.store.lock:
            result = []
            for booking in self.store.bookings.values():
                if booking.school != school:
                    continue
                legs = []
                entered = self._booking_entered(booking)
                for session_id in (booking.first_session, booking.then_session):
                    session = self.store.sessions[session_id]
                    legs.append({
                        "session": session_id,
                        "station": session.station,
                        "open": timeutil.iso(session.open),
                        "close": timeutil.iso(session.close),
                        "closed": self.store.is_closed(session_id, at),
                        "usable": (
                            booking.status in LIVE_STATUSES
                            and not self.store.is_closed(session_id, at)
                        ),
                    })
                result.append({
                    "booking": booking.id,
                    "route": booking.route,
                    "status": booking.status,
                    "entered": entered,
                    "reassignable": booking.status == OPEN and not entered,
                    "legs": legs,
                })
            return result

    # ---------- 场地关闭与改派 ----------

    def close_session(self, session_id, at=None):
        at = self._at(at)
        with self.store.lock:
            if session_id not in self.store.sessions:
                raise RuleError("unknown_session", f"场次 {session_id} 不存在")
            from .models import Closure
            self.store.closures[session_id] = Closure(
                {"session": session_id, "at": timeutil.iso(at)}
            )
            affected = []
            for booking in self.store.bookings.values():
                if booking.status not in LIVE_STATUSES:
                    continue
                if session_id not in (booking.first_session, booking.then_session):
                    continue
                if self._booking_entered(booking):
                    note = "已签到，按现场交接办理，不改写预约"
                else:
                    booking.set_status(OPEN, at, f"场次 {session_id} 关闭，待改派")
                    note = "未进入，可改派"
                affected.append({"booking": booking.id, "note": note})
            return {"session": session_id, "closed_at": timeutil.iso(at),
                    "affected": affected}

    def reassign_booking(self, booking_id, payload, at=None):
        """只改派尚未进入的 OPEN 路线；已交给家长的学生不会被自动重新加入。"""
        at = self._at(at)
        route_key = (payload["first_session"], payload["then_session"])
        with self.store.lock:
            booking = self._require_booking(booking_id)
            # 先查现场事实，再查预约状态：已到场/已签领不能被新预约改写。
            # 已交给获准接领人的学生最具体，优先于“已签到”判定。
            released = self._released_students(booking.students)
            if released:
                raise RuleError(
                    "released_students",
                    f"{sorted(released)} 已交给获准接领人，改组不会自动重新加入，"
                    "请由学校单独处理",
                )
            if self._booking_entered(booking):
                raise RuleError(
                    "already_entered",
                    "本组已有学生签到，必须实际交回或再转交，不能凭新预约改写位置",
                )
            if booking.status != OPEN:
                raise RuleError(
                    "not_reassignable",
                    f"预约 {booking_id} 状态为 {booking.status}，只有待改派单可改线",
                )
            violations = structural_checks(
                self.store, booking.students, route_key, at,
                ignore_id=booking.id,
            )
            violations += capacity_checks(
                self.store, booking.students, route_key
            )
            if violations:
                raise _violation_error("reassign_rejected", violations)
            old_route = booking.route
            booking.set_status(CANCELLED, at, f"改派为 {route_key[0]}->{route_key[1]}")
            new_item = BookingItem(
                self.store.next_id("BK"), booking.school, booking.group,
                f"{route_key[0]}->{route_key[1]}", booking.students,
                route_key[0], route_key[1], at, status=CONFIRMED,
            )
            new_item.grouping_accepted = True
            self.store.bookings[new_item.id] = new_item
            return {
                "cancelled": booking.id,
                "old_route": old_route,
                "booking": new_item.to_dict(),
            }

    # ---------- 替班 ----------

    def register_substitute(self, payload, at=None):
        at = self._at(at)
        with self.store.lock:
            base = self.store.teachers.get(payload["covering"])
            if base is None:
                raise RuleError("unknown_teacher", "被替班老师不存在")
            if payload.get("group") != base.group:
                raise RuleError("scope_mismatch", "替班范围必须落在原老师负责的组内")
            stations = list(payload.get("stations", []))
            if any(s not in base.stations for s in stations):
                raise RuleError("scope_mismatch", "替班站点超出原老师任职范围")
            if payload.get("escort", False) and not base.escort:
                raise RuleError("scope_mismatch", "原老师无路上随行资格，替班不得扩大")
            if int(payload.get("limit", 0)) > base.limit:
                raise RuleError("scope_mismatch", "替班额度不得超过原老师")
            window_start = parse(payload["from"])
            window_end = parse(payload["to"])
            if not (base.from_time <= window_start and window_end <= base.to_time):
                raise RuleError("scope_mismatch", "替班时段必须在原老师执勤区间内")
            sub = Substitute(self.store.next_id("SUB"), payload, at)
            self.store.substitutes.append(sub)
            return sub.to_dict()

    # ---------- 现场观测与裁定 ----------

    def ingest_observation(self, payload, received_at=None):
        """接收一条现场核验记录；晚报按发生时有效的资料裁定。

        reported_at 可作为第二参数，也可放在 payload 内（交换记录口径）。
        """
        payload = dict(payload)
        if received_at is None:
            received_at = payload.pop("reported_at", None)
        else:
            payload.pop("reported_at", None)
        received_at = parse(received_at) if received_at else self.clock()
        at = parse(payload["at"])
        with self.store.lock:
            if payload["move"] not in (
                CHECKIN, HANDOVER_OUT, HANDOVER_IN, GUARDIAN_RELEASE, LEAVE
            ):
                raise RuleError("unknown_move", f"未知现场动作 {payload['move']}")
            obs = Observation(
                self.store.next_id("OB"), payload, at, received_at
            )
            self.store.observations.append(obs)
            self._adjudicate(obs)
            return obs.to_dict()

    def approve_observation(self, obs_id, payload, at=None):
        """关闭后进入的记录须经批准；批准后重新裁定。"""
        at = self._at(at)
        with self.store.lock:
            obs = self._require_observation(obs_id)
            self.store.approvals[obs_id] = {
                "by": payload.get("by"), "at": timeutil.iso(at),
            }
            obs.reasons = [r for r in obs.reasons
                           if r != "post_closure_needs_approval"]
            self._adjudicate(obs)
            obs.resolved_by = payload.get("by")
            return obs.to_dict()

    def resolve_pending(self, obs_id, payload, at=None):
        """无法确定归属的记录留给当值人员核清后给出结论。"""
        at = self._at(at)
        with self.store.lock:
            obs = self._require_observation(obs_id)
            verdict = payload["verdict"]
            if verdict not in (ACCEPTED, REJECTED):
                raise RuleError("bad_verdict", "结论只能是 accepted 或 rejected")
            obs.verdict = verdict
            obs.resolved_by = payload.get("by")
            if payload.get("note"):
                obs.reasons.append(f"manual:{payload['note']}")
            return obs.to_dict()

    def list_observations(self, station=None, student=None):
        with self.store.lock:
            items = self.store.observations
            if station:
                items = [o for o in items if o.station == station]
            if student:
                items = [o for o in items if o.student == student]
            return [o.to_dict() for o in items]

    def _adjudicate(self, obs):
        """按 obs.at 时刻有效的预约与执勤范围裁定；结论写入 obs。"""
        obs.reasons = [r for r in obs.reasons if r.startswith("manual:")]
        child = self.store.children.get(obs.student)
        if child is None:
            obs.verdict = PENDING
            obs.reasons.append("unknown_student")
            return

        booking = self._effective_booking(obs.student, obs.at)
        obs.as_of_booking = booking.id if booking else None
        if booking is None:
            obs.verdict = PENDING
            obs.reasons.append("no_effective_booking")
            return

        session = self._session_for_station(booking, obs.station)
        if session is None:
            obs.verdict = PENDING
            obs.reasons.append("station_not_on_route")
            return

        state = self._student_state(obs.student, obs.at)
        if obs.late:
            obs.reasons.append(
                f"late:adjudicated_with_booking_{booking.id}_as_of_"
                f"{timeutil.iso(obs.at)}"
            )

        handler = {
            CHECKIN: self._check_checkin,
            HANDOVER_OUT: self._check_handover_out,
            HANDOVER_IN: self._check_handover_in,
            GUARDIAN_RELEASE: self._check_guardian_release,
            LEAVE: self._check_leave,
        }[obs.move]
        verdict, reasons = handler(obs, child, booking, session, state)
        obs.reasons.extend(reasons)
        obs.verdict = verdict

    def _check_checkin(self, obs, child, booking, session, state):
        reasons = []
        if state["location"] == "released":
            return REJECTED, ["already_released"] + reasons
        if state["location"] == "in_transit":
            return REJECTED, ["in_transit_use_handover_in"]
        if state["location"] == "station" and state["station"] == obs.station:
            return REJECTED, ["duplicate_checkin"]
        if not (session.open <= obs.at < session.close):
            reasons.append("outside_session_window")
        if self.store.is_closed(session.id, obs.at):
            if obs.id not in self.store.approvals:
                reasons.append("post_closure_needs_approval")
        duty_ok, duty_reason = self._has_station_duty(
            obs.actor, child.group, obs.station, obs.at
        )
        if not duty_ok:
            reasons.append(duty_reason)
        if reasons:
            return PENDING if "post_closure_needs_approval" in reasons else REJECTED, reasons
        return ACCEPTED, reasons

    def _check_handover_out(self, obs, child, booking, session, state):
        reasons = []
        if obs.attendant is None:
            reasons.append("missing_attendant")
        if state["location"] == "released":
            return REJECTED, ["already_released"] + reasons
        if state["location"] != "station" or state["station"] != obs.station:
            reasons.append("not_checked_in_at_station")
        if self._handover_exists(obs.handover, HANDOVER_OUT, obs.student,
                                 exclude_id=obs.id):
            reasons.append("duplicate_handover_out")
        escort_ok, escort_reason = self._has_escort_duty(
            obs.attendant, child.group, obs.at
        )
        if not escort_ok:
            reasons.append(escort_reason)
        return (ACCEPTED, reasons) if not reasons else (REJECTED, reasons)

    def _check_handover_in(self, obs, child, booking, session, state):
        reasons = []
        out = self._matching_handover_out(obs)
        if out is None:
            reasons.append("no_matching_handover_out")
        if state["location"] != "in_transit":
            reasons.append("not_in_transit")
        if obs.station != self.store.sessions[booking.then_session].station:
            reasons.append("wrong_receiving_station")
        duty_ok, duty_reason = self._has_station_duty(
            obs.actor, child.group, obs.station, obs.at
        )
        if not duty_ok:
            reasons.append(duty_reason)
        # 关闭前已经发生的交接继续有效；关闭审批只约束“进入的签到”。
        return (ACCEPTED, reasons) if not reasons else (REJECTED, reasons)

    def _check_guardian_release(self, obs, child, booking, session, state):
        reasons = []
        if state["location"] != "station" or state["station"] != obs.station:
            reasons.append("student_not_at_station")
        if not self._guardian_authorized(child, obs.guardian, obs.at):
            reasons.append("guardian_not_authorized")
        duty_ok, duty_reason = self._has_station_duty(
            obs.actor, child.group, obs.station, obs.at
        )
        if not duty_ok:
            reasons.append(duty_reason)
        return (ACCEPTED, reasons) if not reasons else (REJECTED, reasons)

    def _check_leave(self, obs, child, booking, session, state):
        reasons = []
        if state["location"] == "in_transit":
            reasons.append("cannot_leave_in_transit")
        if state["location"] == "released":
            return REJECTED, ["already_released"] + reasons
        duty_ok, duty_reason = self._has_station_duty(
            obs.actor, child.group, obs.station, obs.at
        )
        if not duty_ok:
            reasons.append(duty_reason)
        return (ACCEPTED, reasons) if not reasons else (REJECTED, reasons)

    # ---------- 现场查询 ----------

    def handover_view(self, handover_id):
        """前站已交出、下站未点收时，可查交接双方与仍随行负责的人。"""
        with self.store.lock:
            outs = [o for o in self.store.observations
                    if o.handover == handover_id and o.move == HANDOVER_OUT]
            ins = [o for o in self.store.observations
                   if o.handover == handover_id and o.move == HANDOVER_IN]
            if not outs:
                raise RuleError("unknown_handover", f"交接号 {handover_id} 不存在")
            students = sorted({o.student for o in outs})
            result = {"handover": handover_id, "students": students, "legs": []}
            for student in students:
                out = next((o for o in outs if o.student == student), None)
                in_obs = next((o for o in ins if o.student == student), None)
                state = self._student_state(student)
                leg = {
                    "student": student,
                    "from_station": out.station if out else None,
                    "to_station": in_obs.station if in_obs else (
                        state.get("next_station")
                    ),
                    "handed_out_by": out.attendant if out else None,
                    "received_by": in_obs.actor if in_obs else None,
                    "out_verdict": out.verdict if out else None,
                    "in_verdict": in_obs.verdict if in_obs else None,
                    "current_responsible": state.get("responsible"),
                    "state": state["location"],
                }
                result["legs"].append(leg)
            # 已交出但下一站未完成有效点收，即仍处于待核实交接。
            result["pending"] = any(
                leg["out_verdict"] == ACCEPTED
                and leg["in_verdict"] != ACCEPTED
                for leg in result["legs"]
            )
            return result

    def teacher_assignments(self, teacher_id, at=None):
        """现场人员查自己可以接哪些人、需要去哪接。"""
        at = self._at(at)
        with self.store.lock:
            teacher = self.store.teachers.get(teacher_id)
            sub = self._active_substitute(teacher_id, at)
            if teacher is None and sub is None:
                raise RuleError("unknown_teacher", f"人员 {teacher_id} 不存在")
            group = sub.group if sub is not None else teacher.group
            assignments = []
            for booking in self.store.bookings.values():
                if booking.status not in LIVE_STATUSES or booking.group != group:
                    continue
                for student in booking.students:
                    state = self._student_state(student, at)
                    role = self._role_for(teacher_id, booking, state, at)
                    if role:
                        session = self.store.sessions[booking.then_session]
                        assignments.append({
                            "student": student,
                            "role": role,
                            "current_location": state["location"],
                            "detail": state.get("station") or state.get("next_station"),
                            "receive_at": session.station,
                            "session_open": timeutil.iso(session.open),
                        })
            return {"teacher": teacher_id, "at": timeutil.iso(at),
                    "assignments": assignments}

    def station_decision(self, station, student_id, at=None):
        """站点据此放行/点收：给出当时有效的唯一路线与窗口结论。"""
        at = self._at(at)
        with self.store.lock:
            booking = self._effective_booking(student_id, at)
            if booking is None:
                return {"student": student_id, "station": station,
                        "decision": "deny", "reasons": ["no_effective_booking"]}
            session = self._session_for_station(booking, station)
            if session is None:
                return {"student": student_id, "station": station,
                        "decision": "deny", "reasons": ["station_not_on_route"],
                        "booking": booking.id}
            state = self._student_state(student_id, at)
            reasons = []
            closed = self.store.is_closed(session.id, at)
            window_open = session.open <= at < session.close
            if closed:
                reasons.append("session_closed")
            if not window_open:
                reasons.append("outside_session_window")
            if state["location"] == "released":
                decision = "deny"
                reasons.append("already_released")
            elif closed:
                decision = "pending"
                reasons.append("post_closure_needs_approval")
            elif not window_open:
                decision = "pending"
            else:
                decision = "admit"
            return {
                "student": student_id,
                "station": station,
                "decision": decision,
                "reasons": reasons,
                "booking": booking.id,
                "route": booking.route,
                "session": session.id,
                "window": [timeutil.iso(session.open), timeutil.iso(session.close)],
                "student_state": state["location"],
            }

    def student_release_route(self, student_id, at=None):
        """学生当前唯一可用的放行路线；不得同时给出两条。"""
        at = self._at(at)
        with self.store.lock:
            active = [
                b for b in self.store.bookings.values()
                if b.status in LIVE_STATUSES and student_id in b.students
                and self._booking_status_at(b, at) in (CONFIRMED, OPEN)
            ]
            if not active:
                raise RuleError("no_route", f"{student_id} 当前没有可用路线")
            if len(active) > 1:
                raise RuleError(
                    "multiple_routes",
                    f"{student_id} 同时存在多条放行路线，需当值人员核清",
                )
            booking = active[0]
            return {
                "student": student_id,
                "booking": booking.id,
                "route": booking.route,
                "sessions": [booking.first_session, booking.then_session],
            }

    def school_attendance(self, school, at=None):
        """按实际到场/交接/离开记录派生出勤；待核实学生不会被整班记作未到。"""
        at = self._at(at)
        with self.store.lock:
            rows = []
            for child in self.store.children_by_school(school):
                state = self._student_state(child.student, at)
                pending_verdict = any(
                    o.student == child.student and o.verdict == PENDING
                    for o in self.store.observations
                ) or self._has_unmatched_handover(child.student)
                if state["location"] == "released":
                    status = "released"
                elif state["location"] == "in_transit" and pending_verdict:
                    status = "in_transit_pending"
                elif state["location"] in ("station", "in_transit", "departed"):
                    status = "present"
                else:
                    status = "no_show"
                rows.append({
                    "student": child.student,
                    "group": child.group,
                    "status": status,
                    "location": state["location"],
                    "responsible": state.get("responsible"),
                    "pending_verification": pending_verdict,
                })
            return {"school": school, "at": timeutil.iso(at), "attendance": rows}

    def child_status(self, student_id, at=None):
        # 默认回放全部已接受记录，避免查询时钟早于活动时刻时清空事实。
        with self.store.lock:
            state = self._student_state(student_id, at)
            state["student"] = student_id
            state["at"] = timeutil.iso(self._at(at)) if at else None
            return state

    # ---------- 内部规则 ----------

    def _promote_waitlist(self, at):
        promoted = []
        for booking in sorted(
            (b for b in self.store.bookings.values() if b.status == WAITLISTED),
            key=lambda b: b.created_at,
        ):
            violations = structural_checks(
                self.store, booking.students,
                (booking.first_session, booking.then_session), at,
            )
            violations += capacity_checks(
                self.store, booking.students,
                (booking.first_session, booking.then_session),
                ignore_id=booking.id,
            )
            if not violations:
                booking.set_status(CONFIRMED, at, "空出名额后等位确认")
                promoted.append(booking.id)
        return promoted

    def _booking_entered(self, booking):
        accepted_presence = {CHECKIN, HANDOVER_IN}
        return any(
            o.student in booking.students and o.move in accepted_presence
            and o.verdict == ACCEPTED
            for o in self.store.observations
        )

    def _released_students(self, student_ids):
        released = set()
        for obs in self.store.observations:
            if obs.move == GUARDIAN_RELEASE and obs.verdict == ACCEPTED:
                released.add(obs.student)
        return released & set(student_ids)

    def _effective_booking(self, student_id, at):
        """发生时有效的预约：按历史版本还原 at 时刻的状态。"""
        candidates = [
            b for b in self.store.bookings.values() if student_id in b.students
        ]
        effective = [
            b for b in candidates
            if self._booking_status_at(b, at) in (CONFIRMED, OPEN)
        ]
        if not effective:
            return None
        # 数据约束保证同一学生至多一条有效路线；防御性地取最新一条。
        return sorted(effective, key=lambda b: b.created_at)[-1]

    @staticmethod
    def _booking_status_at(booking, at):
        status = None
        for entry in booking.history:
            entry_at = parse(entry["at"])
            if entry_at <= at:
                status = entry["status"]
        return status

    def _session_for_station(self, booking, station):
        for session_id in (booking.first_session, booking.then_session):
            session = self.store.sessions[session_id]
            if session.station == station:
                return session
        return None

    def _student_state(self, student_id, at=None):
        """按已接受的观测回放责任位置；pending 记录不移动位置，只挂起。"""
        if isinstance(at, str):
            at = parse(at)
        events = sorted(
            [o for o in self.store.observations
             if o.student == student_id and o.verdict == ACCEPTED
             and (at is None or o.at <= at)],
            key=lambda o: (o.at, o.id),
        )
        state = {"location": "not_arrived", "station": None,
                 "responsible": None, "next_station": None,
                 "handover": None}
        for obs in events:
            if obs.move == CHECKIN:
                state.update(location="station", station=obs.station,
                             responsible=obs.actor, handover=None)
            elif obs.move == HANDOVER_OUT:
                state.update(location="in_transit", station=None,
                             responsible=obs.attendant, handover=obs.handover)
            elif obs.move == HANDOVER_IN:
                state.update(location="station", station=obs.station,
                             responsible=obs.actor, handover=None,
                             next_station=None)
            elif obs.move == GUARDIAN_RELEASE:
                state.update(location="released", station=obs.station,
                             responsible=obs.guardian)
            elif obs.move == LEAVE:
                state.update(location="departed", station=obs.station,
                             responsible=obs.actor)
        if state["location"] == "in_transit":
            booking = self._effective_booking(student_id, at or self.clock())
            if booking is not None:
                state["next_station"] = self.store.sessions[
                    booking.then_session
                ].station
        return state

    def _has_station_duty(self, teacher_id, group, station, at):
        if teacher_id is None:
            return False, "missing_actor"
        teacher = self.store.teachers.get(teacher_id)
        sub = self._active_substitute(teacher_id, at)
        if teacher is not None:
            if teacher.group != group or not teacher.available(at):
                return False, f"teacher_{teacher_id}_off_duty"
            if station not in teacher.stations:
                return False, f"teacher_{teacher_id}_not_station_qualified"
            return True, None
        if sub is not None:
            if sub.group != group or not sub.covers(at, station=station):
                return False, f"substitute_{teacher_id}_out_of_scope"
            return True, None
        return False, f"teacher_{teacher_id}_unknown"

    def _has_escort_duty(self, teacher_id, group, at):
        if teacher_id is None:
            return False, "missing_attendant"
        teacher = self.store.teachers.get(teacher_id)
        sub = self._active_substitute(teacher_id, at)
        if teacher is not None:
            if teacher.group != group or not teacher.available(at):
                return False, f"teacher_{teacher_id}_off_duty"
            if not teacher.escort:
                return False, f"teacher_{teacher_id}_not_escort_qualified"
            return True, None
        if sub is not None:
            if sub.group != group or not sub.covers(at, escort=True):
                return False, f"substitute_{teacher_id}_out_of_scope"
            return True, None
        return False, f"teacher_{teacher_id}_unknown"

    def _active_substitute(self, teacher_id, at):
        for sub in self.store.substitutes:
            if sub.teacher == teacher_id and sub.from_time <= at < sub.to_time:
                return sub
        return None

    def _guardian_authorized(self, child, guardian, at):
        if guardian is None:
            return False
        explicit = [a for a in child.authorizations if a.guardian is not None]
        if explicit:
            return any(
                a.guardian == guardian and a.covers_time(at) for a in explicit
            )
        return guardian == child.guardian

    def _handover_exists(self, handover, move, student, exclude_id=None):
        if handover is None:
            return False
        return any(
            o.handover == handover and o.move == move and o.student == student
            and o.id != exclude_id
            for o in self.store.observations
        )

    def _matching_handover_out(self, obs):
        if obs.handover is None:
            return None
        return next(
            (o for o in self.store.observations
             if o.handover == obs.handover and o.move == HANDOVER_OUT
             and o.student == obs.student and o.verdict == ACCEPTED),
            None,
        )

    def _has_unmatched_handover(self, student_id):
        """已交出而无有效点收的学生仍在待核实，不能记作未到。"""
        for obs in self.store.observations:
            if (obs.student != student_id or obs.move != HANDOVER_OUT
                    or obs.verdict != ACCEPTED):
                continue
            matched = any(
                other.student == student_id
                and other.handover == obs.handover
                and other.move == HANDOVER_IN and other.verdict == ACCEPTED
                for other in self.store.observations
            )
            if not matched:
                return True
        return False

    def _role_for(self, teacher_id, booking, state, at):
        if state["location"] == "in_transit":
            ok, _ = self._has_escort_duty(teacher_id, booking.group, at)
            return "escort" if ok else None
        if state["location"] == "station":
            ok, _ = self._has_station_duty(
                teacher_id, booking.group, state["station"], at
            )
            return "station_duty" if ok else None
        ok, _ = self._has_station_duty(
            teacher_id, booking.group,
            self.store.sessions[booking.first_session].station, at
        )
        return "incoming_duty" if ok else None

    def _require_booking(self, booking_id):
        booking = self.store.bookings.get(booking_id)
        if booking is None:
            raise RuleError("unknown_booking", f"预约 {booking_id} 不存在")
        return booking

    def _require_observation(self, obs_id):
        obs = next((o for o in self.store.observations if o.id == obs_id), None)
        if obs is None:
            raise RuleError("unknown_observation", f"记录 {obs_id} 不存在")
        return obs
