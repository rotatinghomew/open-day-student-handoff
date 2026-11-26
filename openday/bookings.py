"""预约条目及其生命周期状态。"""

from . import timeutil

# 草稿：学校已提交分组方案，等待学校同意分组后确认。
DRAFT = "draft"
# 已确认：占用容量与师资，是可执行的承诺。
CONFIRMED = "confirmed"
# 等位：容量不足进入队列，空出名额时按顺序尝试。
WAITLISTED = "waitlisted"
# 改派候选：路线上某场地下发关闭、本组尚未进入，可改派。
OPEN = "open"
# 已取消（被改派/撤单），不再构成承诺。
CANCELLED = "cancelled"

ACTIVE_STATUSES = (DRAFT, CONFIRMED, WAITLISTED, OPEN)
LIVE_STATUSES = (CONFIRMED, OPEN)


class BookingItem:
    def __init__(self, item_id, school, group, route, students,
                 first_session, then_session, created_at,
                 status=DRAFT, version=1):
        self.id = item_id
        self.school = school
        self.group = group
        self.route = route                      # "A1->B1" 形式
        self.students = list(students)
        self.first_session = first_session
        self.then_session = then_session
        self.created_at = created_at
        self.status = status
        self.version = version
        self.grouping_accepted = False
        self.history = [
            {"at": timeutil.iso(created_at), "status": status, "version": version}
        ]

    def set_status(self, status, instant, note=None):
        self.status = status
        self.version += 1
        entry = {"at": timeutil.iso(instant), "status": status,
                 "version": self.version}
        if note:
            entry["note"] = note
        self.history.append(entry)

    def to_dict(self):
        return {
            "id": self.id,
            "school": self.school,
            "group": self.group,
            "route": self.route,
            "first_session": self.first_session,
            "then_session": self.then_session,
            "students": list(self.students),
            "status": self.status,
            "version": self.version,
            "grouping_accepted": self.grouping_accepted,
            "history": list(self.history),
        }
