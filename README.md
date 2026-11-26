# 联合开放日的改线与学生现场交接

《开放日接待交换记录》说明对接方已有的资料字段及业务口径。`data/source_records.json` 保存可供本地使用的合成记录，无真实机构数据和凭据。
使用 Python 3.11，资料读取、联调及测试只用标准库。用 `python3 -m json.tool data/source_records.json` 查阅本地交换记录。

在项目根目录运行 `python3 -m unittest discover -s tests -v` 检查合成资料的关联关系及已有的联调行为。

## 接口服务

`openday/` 是标准库实现的预约与交接服务，分三层：

| 模块 | 职责 |
| --- | --- |
| `models.py` / `bookings.py` / `observations.py` | 领域模型：场次、路线、学生许可、老师资格、预约单、现场观测 |
| `planning.py` | 承诺可行性规则：整组、容量、年龄/许可、步行转运时间、老师额度与随行资格 |
| `service.py` | 应用服务：预约生命周期、关闭改派、替班、核验裁定、责任回放、现场查询 |
| `api.py` / `main.py` | 标准库 HTTP 层，学校、馆方、厂区共用同一套结果 |

启动：

```bash
python3 -m openday.main data/source_records.json --port 8000
# 加 --ingest 可在启动时回放资料中的 observations（含晚报记录）
```

### 端点

| 方法与路径 | 用途 |
| --- | --- |
| `GET /reference` | 场次、路线、名册、师资与关闭等参考资料 |
| `POST /bookings` | 学校提交分组路线（草稿），先过全部承诺规则 |
| `POST /bookings/{id}/grouping` | 学校同意分组（确认前置条件） |
| `POST /bookings/{id}/confirm` | 整段确认；规则或容量不满足时转 `waitlisted` |
| `POST /bookings/{id}/claim` / `cancel` / `reassign` | 等位认领、撤单（自动补位）、待改派单改线 |
| `GET /bookings?school=` | 预约及状态历史 |
| `GET /schools/{school}/itinerary` | 学校查看哪些行程段仍可用、哪段受关闭影响 |
| `GET /schools/{school}/attendance` | 按实际记录派生出勤，待核实学生不记作未到 |
| `POST /closures` | 场地临时关闭；未进入路线转待改派，已签到不改写 |
| `POST /substitutes` | 临时替班授权，范围不得超出学校确认的边界 |
| `POST /observations` | 上传 checkin / handover_out / handover_in / guardian_release / leave |
| `POST /observations/{id}/approve` | 关闭后进入记录的批准 |
| `POST /observations/{id}/resolve` | 归属不明记录由当值人员核清结论 |
| `GET /observations?station=&student=` | 核验记录与裁定结论 |
| `GET /handovers/{handover}` | 交接双方、仍随行负责人、是否待点收 |
| `GET /teachers/{id}/assignments` | 现场人员查可接哪些人、去哪接 |
| `GET /stations/{station}/decision?student=` | 站点据当时有效预约与窗口放行/待核 |
| `GET /students/{id}/release-route` / `status` | 唯一可用放行路线、当前责任位置 |

### 关键口径如何落地

- **同组整体、路线不可拆**：`structural_checks` 校验名册中的整组成员与单一学校/组；未先 `grouping` 不能 `confirm`，确认只针对整段路线。
- **照看额度与转运时间**：老师 `limit` 按同一时刻在带人数核算，转运途中学生占位；站内任职 `stations` 与路上随行 `escort` 分开登记；第一站下课加最短步行时间不得晚于第二站上课。
- **等位不抢确认**：容量不足转 `waitlisted`，撤单空出名额只按顺序补位，新承诺不会挤掉仍能兑现的确认安排。
- **关闭与改派**：关闭后未进入的路线转 `open` 可改派；已签到学生必须实际交回/转交，已交给获准接领人的学生不会在改组时自动重新加入。
- **责任以现场记录为准**：预约只说明原计划，实际位置由已接受的 checkin、交接、签领、离开事件回放；pending 记录不移动位置。
- **晚报按发生时裁定**：观测携带 `at` 与 `reported_at`，裁定时通过预约状态历史还原 `at` 时刻有效的承诺与执勤范围；无法归属的记录保持 `pending` 留当值人员核清。
- **关闭窗口**：关闭后未经批准的进入签到只给地点线索（`pending` + `post_closure_needs_approval`），关闭前已发生的交接继续有效。
- **唯一放行路线**：同一学生存在两条仍可用路线时创建即拒；`release-route` 防御性校验多路线冲突。
