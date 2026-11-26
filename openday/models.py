"""领域数据模型与参考资料加载。

字段口径来自《开放日接待交换记录》：
- 场次为带时区的 [open, close) 窗口；room_limit 只数学生。
- 老师 limit 是同一时刻可承担的学生数，转运途中的学生也占位。
- 站点任职资格（stations）与路上随行资格（escort）分开登记。
- authorization 可按站点、接领人和时段约束学生。
"""

from . import timeutil


class Session:
    def __init__(self, raw):
        self.id = raw["id"]
        self.station = raw["station"]
        self.open = timeutil.parse(raw["open"])
        self.close = timeutil.parse(raw["close"])
        if not self.open < self.close:
            raise ValueError(f"场次 {self.id} 的开放窗口无效")
        self.room_limit = int(raw["room_limit"])
        self.min_age = int(raw["min_age"])

    def to_dict(self):
        return {
            "id": self.id,
            "station": self.station,
            "open": timeutil.iso(self.open),
            "close": timeutil.iso(self.close),
            "room_limit": self.room_limit,
            "min_age": self.min_age,
        }


class Route:
    def __init__(self, raw):
        self.first = raw["first"]
        self.then = raw["then"]
        self.walking_minutes = int(raw["walking_minutes"])

    def to_dict(self):
        return {
            "first": self.first,
            "then": self.then,
            "walking_minutes": self.walking_minutes,
        }


class Child:
    def __init__(self, raw):
        self.student = raw["student"]
        self.school = raw["school"]
        self.age = int(raw["age"])
        self.group = raw["group"]
        self.stations = list(raw["stations"])
        self.guardian = raw.get("guardian")
        # 显式 authorization 优先；没有时以 stations/guardian 退化为全时段授权。
        self.authorizations = [
            Authorization(item) for item in raw.get("authorization", [])
        ]

    def to_dict(self):
        data = {
            "student": self.student,
            "school": self.school,
            "age": self.age,
            "group": self.group,
            "stations": list(self.stations),
        }
        if self.guardian is not None:
            data["guardian"] = self.guardian
        if self.authorizations:
            data["authorization"] = [item.to_dict() for item in self.authorizations]
        return data


class Authorization:
    """学生在 [from, to) 时段内对某站点 / 某接领人的许可。"""

    def __init__(self, raw):
        self.station = raw.get("station")
        self.guardian = raw.get("guardian")
        self.from_time = timeutil.parse(raw.get("from"))
        self.to_time = timeutil.parse(raw.get("to"))

    def covers_time(self, instant):
        if self.from_time is not None and instant < self.from_time:
            return False
        if self.to_time is not None and instant >= self.to_time:
            return False
        return True

    def to_dict(self):
        data = {}
        if self.station is not None:
            data["station"] = self.station
        if self.guardian is not None:
            data["guardian"] = self.guardian
        if self.from_time is not None:
            data["from"] = timeutil.iso(self.from_time)
        if self.to_time is not None:
            data["to"] = timeutil.iso(self.to_time)
        return data


class Teacher:
    def __init__(self, raw):
        self.id = raw["id"]
        self.group = raw["group"]
        self.limit = int(raw["limit"])
        self.stations = list(raw["stations"])
        # 站点任职与路上随行资格分开登记：缺省即无路上随行资格。
        self.escort = bool(raw.get("escort", False))
        self.from_time = timeutil.parse(raw["from"])
        self.to_time = timeutil.parse(raw["to"])

    def available(self, instant):
        return self.from_time <= instant < self.to_time

    def to_dict(self):
        return {
            "id": self.id,
            "group": self.group,
            "limit": self.limit,
            "stations": list(self.stations),
            "escort": self.escort,
            "from": timeutil.iso(self.from_time),
            "to": timeutil.iso(self.to_time),
        }


class Closure:
    def __init__(self, raw):
        self.session = raw["session"]
        self.at = timeutil.parse(raw["at"])

    def to_dict(self):
        return {"session": self.session, "at": timeutil.iso(self.at)}
