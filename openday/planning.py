"""承诺可行性规则（预约阶段）。

规则口径：
- 同组学生整体活动，不允许拆分一个组；不可拆的路线只确认整段。
- 场次按 [open, close) 放行，room_limit 只数学生；老师人数单独约束。
- 两站之间必须留足 route 声明的最短步行时间，途中学生仍占老师额度。
- 站点任职资格与路上随行资格分开，转运段只能由有 escort 资格的老师照看。
- 学生须满足年龄、站点许可；同一时刻不得持有两条仍可用的放行路线。
"""

from . import timeutil
from .bookings import CONFIRMED, LIVE_STATUSES


class Violation:
    def __init__(self, code, message):
        self.code = code
        self.message = message

    def __str__(self):
        return f"{self.code}: {self.message}"


def child_allowed_at_station(child, station, instant):
    """按学生许可判断某时刻能否进入某站点。"""
    explicit = [a for a in child.authorizations if a.station is not None]
    if explicit:
        return any(
            a.station == station and a.covers_time(instant) for a in explicit
        )
    return station in child.stations


def _active_bookings(store, ignore_id=None):
    """仍可放行、会与新承诺互斥的预约（含待改派单）。"""
    return [
        b for b in store.bookings.values()
        if b.status in LIVE_STATUSES and b.id != ignore_id
    ]


def _confirmed_bookings(store, ignore_id=None):
    """实际占用容量与师资的承诺；待改派单不再占用资源。"""
    return [
        b for b in store.bookings.values()
        if b.status == CONFIRMED and b.id != ignore_id
    ]


def structural_checks(store, student_ids, route_key, at, ignore_id=None):
    """结构性规则，与容量占用无关。返回 Violation 列表。"""
    violations = []
    children = [store.children.get(sid) for sid in student_ids]
    if not children or any(c is None for c in children):
        violations.append(Violation("unknown_student", "存在名册外学生"))
        return violations

    schools = {c.school for c in children}
    groups = {c.group for c in children}
    if len(schools) != 1:
        violations.append(Violation("mixed_school", "一条承诺只能属于一所学校"))
    if len(groups) != 1:
        violations.append(Violation("mixed_group", "同一条路线只能安排同一个组"))
        return violations

    group = groups.pop()
    school = schools.pop()
    group_members = {
        c.student for c in store.children.values()
        if c.school == school and c.group == group
    }
    if set(student_ids) != group_members:
        violations.append(Violation(
            "group_split",
            f"组 {group} 必须整体安排，期望 {sorted(group_members)}，"
            f"收到 {sorted(student_ids)}",
        ))

    route = store.route_between(*route_key)
    first = store.sessions.get(route_key[0])
    second = store.sessions.get(route_key[1])
    if route is None or first is None or second is None:
        violations.append(Violation("unknown_route", "路线或场次不存在"))
        return violations

    # 已关闭的场次不能再承接新承诺。
    for session in (first, second):
        if store.is_closed(session.id, at):
            violations.append(Violation(
                "session_closed", f"场次 {session.id} 已关闭，不能再排入"
            ))

    # 年龄与站点许可。
    for child in children:
        for session in (first, second):
            if child.age < session.min_age:
                violations.append(Violation(
                    "age_denied",
                    f"{child.student} 年龄 {child.age} 不满足 {session.id} 的 "
                    f"{session.min_age} 岁要求",
                ))
            if not child_allowed_at_station(child, session.station, session.open):
                violations.append(Violation(
                    "station_denied",
                    f"{child.student} 未获许进入站点 {session.station}",
                ))

    # 转运时间：第一场下课后加上最短步行时间，不得晚于第二场上课。
    earliest_arrival = timeutil.plus_minutes(first.close, route.walking_minutes)
    if earliest_arrival > second.open:
        violations.append(Violation(
            "transfer_too_tight",
            f"{first.id} 下课 {timeutil.iso(first.close)} 加步行 "
            f"{route.walking_minutes} 分钟为 {timeutil.iso(earliest_arrival)}，"
            f"晚于 {second.id} 上课 {timeutil.iso(second.open)}",
        ))

    # 同一学生不得同时持有两条仍可用的放行路线。
    active = _active_bookings(store, ignore_id=ignore_id)
    for booking in active:
        overlap = set(student_ids) & set(booking.students)
        if overlap:
            violations.append(Violation(
                "duplicate_route",
                f"{sorted(overlap)} 已有仍可用的路线 {booking.route}"
                f"（预约 {booking.id}）",
            ))

    if not violations:
        violations.extend(
            _teacher_coverage(store, children, first, second, ignore_id)
        )
    return violations


def _care_intervals(first, second):
    """全程照看区间：站内两段 + 转运一段。"""
    return [
        (first.open, first.close, "station", first.station),
        (first.close, second.open, "escort", None),
        (second.open, second.close, "station", second.station),
    ]


def _teacher_coverage(store, children, first, second, ignore_id=None):
    violations = []
    group = children[0].group
    size = len(children)
    intervals = _care_intervals(first, second)

    for start, end, kind, station in intervals:
        # 每个已确认组在该区间需要一名合格老师；老师同时在带学生数受 limit 约束。
        groups = [(group, size)]
        for booking in _confirmed_bookings(store, ignore_id=ignore_id):
            groups.append((booking.group, len(booking.students)))
        eligible_by_group = []
        for other_group, other_size in groups:
            teachers = store.teachers_for_group(other_group)
            eligible = []
            for teacher in teachers:
                if not (teacher.from_time <= start and end <= teacher.to_time):
                    continue
                if kind == "station":
                    if station not in teacher.stations:
                        continue
                elif not teacher.escort:
                    # 路上随行资格与站点任职分开登记。
                    continue
                if teacher.limit < other_size:
                    continue
                eligible.append(teacher)
            eligible_by_group.append(eligible)
        if any(not eligible for eligible in eligible_by_group):
            where = f"站点 {station}" if kind == "station" else "转运途中"
            missing = groups[[i for i, e in enumerate(eligible_by_group)
                              if not e][0]][0]
            violations.append(Violation(
                "no_teacher_coverage",
                f"组 {missing} 在 {timeutil.iso(start)} 至 {timeutil.iso(end)} "
                f"（{where}）没有可照看全部学生的合格老师",
            ))
            continue
        if not _interval_feasible(eligible_by_group, groups):
            violations.append(Violation(
                "teacher_overlimit",
                f"组 {group} 在 {timeutil.iso(start)} 至 {timeutil.iso(end)} "
                f"加入后，合格老师的同时在带额度无法分配",
            ))
    return violations


def _interval_feasible(eligible_by_group, groups):
    """回溯判断能否把每个组分配给一名额度足够的合格老师。"""
    limits = {}
    for eligible in eligible_by_group:
        for teacher in eligible:
            limits[teacher.id] = teacher.limit
    loads = {teacher_id: 0 for teacher_id in limits}
    order = sorted(range(len(groups)), key=lambda i: len(eligible_by_group[i]))

    def assign(index):
        if index == len(order):
            return True
        i = order[index]
        size = groups[i][1]
        for teacher in eligible_by_group[i]:
            if loads[teacher.id] + size <= teacher.limit:
                loads[teacher.id] += size
                if assign(index + 1):
                    return True
                loads[teacher.id] -= size
        return False

    return assign(0)


def capacity_checks(store, student_ids, route_key, ignore_id=None):
    """确认时的场次容量检查；老师额度在 structural_checks 中按确认单核算。"""
    violations = []
    first = store.sessions.get(route_key[0])
    second = store.sessions.get(route_key[1])
    if first is None or second is None:
        return [Violation("unknown_route", "场次不存在")]
    size = len(student_ids)
    for session in (first, second):
        used = sum(
            len(b.students)
            for b in store.bookings.values()
            if b.status == CONFIRMED and b.id != ignore_id
            and session.id in (b.first_session, b.then_session)
        )
        if used + size > session.room_limit:
            violations.append(Violation(
                "room_full",
                f"场次 {session.id} 容量 {session.room_limit}，已确认 {used}，"
                f"本组再进 {size} 人会超限",
            ))
    return violations
