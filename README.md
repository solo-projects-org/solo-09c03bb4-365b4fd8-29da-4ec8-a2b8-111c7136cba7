# 地质建模供数服务 · 单孔 / 单指标

复测或撤销化验后，告诉地质建模员**哪几米要重导、哪几米要撤下旧品位**。
FastAPI + SQLite，整米建档，厘米级深度计算，内容变化才换版，旧版确认不能清掉新版。

- 交互式文档：<http://127.0.0.1:8000/docs>
- 一键试跑脚本：[`demo/demo.py`](demo/demo.py)（纯标准库，45 项断言）
- 可逐条点击的请求集：[`api-requests.http`](api-requests.http)

---

## 一、做成了什么

| 需求 | 实现 |
| --- | --- |
| 单孔、单指标，建档填整米孔深 | 单例档案 `POST /archive`：孔号、指标、`total_depth_m`（正整数米） |
| 化验按样段号新增 / 更正 / 撤销 | `POST /assays`、`PUT/PATCH /assays/{seg_no}`、`POST /assays/{seg_no}/cancel`（另有 `DELETE`、`POST .../correct` 别名），并有 `assay_revision` 操作留痕 |
| 厘米整数、[起, 止) 含起不含止 | `start_cm/end_cm` 严格整数校验，`start < end`，且不得超出孔深 |
| 品位 + 原测/复测 | `grade`（有限数值）、`kind=original/retest`，也接受中文 `"原测"/"复测"` |
| 同一深度复测优先 | 优先级 `retest=2 > original=1`，按深度切分区间逐段判定 |
| 多条最高优先 → 冲突 | 并列最高的记录覆盖的深度标为冲突，输出合并后的冲突区间及候选样段 |
| 整米无缺测无冲突才加权出品位 | 按各样段在本米内**实际计入的厘米长度**加权：`Σgrade×length / 100` |
| 附采用样段和各自计入区间 | `adopted[].seg_no / grade / length_cm / intervals`；一个样段被复测从中间截断时，会给出两段不相邻区间 |
| 异常列出缺测/冲突区间，提示撤旧 | `status=abnormal`、`missing[]`、`conflicts[]`、`action=withdraw_old_value`、中文 `advisory`，不出品位 |
| 只有内容有变的米才换版并待处理 | 规范化内容（含采用样段/区间，不只品位）算 SHA-256，与该米最新版不同才追加 `v+1` 并置为 pending |
| 品位相同、采用样段变了也换版 | 样段号与计入区间都进规范化内容，测试 `test_same_grade_different_adopted_still_bumps_version` 锁定 |
| 查询待处理米段的最新内容和版号 | `GET /supply/pending`（或 `GET /supply`），每条直接带 `version` 与完整最新内容 |
| 迟到的旧版确认不能清新版 | `POST /supply/meters/{n}/confirm {"version": v}` 仅当 `v == pending_version` 才清除；旧版返回 **409 `stale_version`** 且状态不变；重复确认同版幂等 |
| 化验变动与供数状态一同生效 | 化验写入、留痕、全米重算、换版、待处理状态在**同一个 `BEGIN IMMEDIATE` 事务**，任何异常整体回滚（有注入故障的回滚测试） |
| 单孔一次设定品位下限并划段 | `PUT/POST /segments/min-grade`；`GET /segments/min-grade` 查下限，`GET /segments` 查段 |
| 相邻且品位不低于下限的米连成段 | 只有现行供数“出数”（`status=ok`）的米参与；未出数/异常米与低品位米都会断开分段 |
| 查询返回各段编号与首尾米号 | `GET /segments` 返回 `segment_id / start_meter / end_meter / meter_count` |
| 每笔化验按整笔生效后的供数重新划段 | 新增/更正/撤销在同一事务里先重算供数、再重算分段，响应带 `segment_changes` |
| 重叠新旧段一对一继承，重叠米数之和最大 | [`app/segments.py`](app/segments.py) 用区间 DP 求最大权非交叉匹配（新旧段均在深度轴上互不重叠，正重叠边必不交叉） |
| 并列取编号字典序更小、未继承排在最后 | 在保证总量最优的前提下按新段由浅到深逐位贪心，用同一 DP 表判定可行性 |
| 未继承的新段发新号，退役号不再分配 | 持久单调序号 `segment_id_seq` + `segment` 表保留退役行双保险；重启后也不复用 |
| 不枚举所有继承方案 | 复杂度 O(新段数 × 旧段数²)，没有指数级枚举 |
| 化验、供数、分段和编号一同生效 | 三者同一 `BEGIN IMMEDIATE` 事务，任一步失败整体回滚（有注入分段写失败的回滚测试） |
| 旧库和原供数规则照用 | 原表结构只做 `CREATE TABLE IF NOT EXISTS` 增量新增 3 张表，原接口/版本语义不变 |
| Docker Compose 启动 | [`Dockerfile`](Dockerfile) + [`docker-compose.yml`](docker-compose.yml)，SQLite 落命名卷，带 healthcheck |
| 附复测/撤销/旧版确认/拆段并段请求 | [`api-requests.http`](api-requests.http) 按顺序编号；[`demo/demo.py`](demo/demo.py) 自动试跑并断言 |

### 米段编号约定

`meter_no` 从 **1** 开始：第 n 米 = 厘米区间 `[(n-1)*100, n*100)`。
所有返回内容都同时带 `meter_no / start_cm / end_cm`，避免口径歧义。

---

## 二、用 Docker Compose 启动

```bash
docker compose up --build
# 首次建库，服务监听 http://localhost:8000
```

另开一个终端试跑完整业务剧本（复测 → 旧版确认被拒 → 新版确认 → 撤销 → 缺测/冲突）：

```bash
python3 demo/demo.py                      # 默认 http://127.0.0.1:8000
```

或在 VS Code / JetBrains 里打开 [`api-requests.http`](api-requests.http) 从上到下逐条发送。

停止并清空演示数据卷：

```bash
docker compose down -v
```

> `docker-compose.yml` 里为方便试跑设置了 `ALLOW_RESET=1`，允许 `POST /admin/reset`
> 一键清库重跑；正式/共享环境请改成 `"0"`（默认即关闭，接口返回 403）。

### 不用 Docker 的本地运行

需要 Python 3.11+：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt

uvicorn app.main:app --host 127.0.0.1 --port 8000
pytest -q
python demo/demo.py
```

数据库路径由 `DB_PATH` 控制，默认 `data/geo_supply.db`。

---

## 三、关键操作的 curl

```bash
B=http://127.0.0.1:8000

# 建档：3 米孔深
curl -s -X POST $B/archive -H 'Content-Type: application/json' \
  -d '{"hole_code":"ZK-001","indicator_code":"Au","total_depth_m":3}'

# 原测 S1（0..100cm，品位 2.0）
curl -s -X POST $B/assays -H 'Content-Type: application/json' \
  -d '{"seg_no":"S1","start_cm":0,"end_cm":100,"grade":2.0,"kind":"original"}'

# 复测：新样段号 S1R 覆盖同一深度，retest 优先 -> 米1 换 v2
curl -s -X POST $B/assays -H 'Content-Type: application/json' \
  -d '{"seg_no":"S1R","start_cm":0,"end_cm":100,"grade":3.0,"kind":"retest"}'

# 迟到的旧版确认 -> 409 stale_version，v2 仍待处理
curl -i -X POST $B/supply/meters/1/confirm \
  -H 'Content-Type: application/json' -d '{"version":1}'

# 确认当前版 v2 -> 200
curl -s -X POST $B/supply/meters/1/confirm \
  -H 'Content-Type: application/json' -d '{"version":2}'

# 撤销 S1 -> 该米变 abnormal，missing=[[0,100]]，action=withdraw_old_value
curl -s -X POST $B/assays/S1/cancel

# 看待处理米段的最新内容与版号
curl -s $B/supply/pending | python3 -m json.tool

# 设定品位下限 3.0，并按现行供数划段
curl -s -X PUT $B/segments/min-grade -H 'Content-Type: application/json' \
  -d '{"min_grade":3.0}'

# 查看高品位段（各段编号与首尾米号）
curl -s $B/segments | python3 -m json.tool
```

### 高品位段：拆段又并段（演示）

假设现行供数让米 1..3 连成一段 `[1,3]`（编号 1），对米 2 的样段做一次更正：

```bash
# 同笔更正把米2降到下限以下 -> [1,3] 拆成 [1,1] 与 [3,3]
# 浅部新段重叠 1 米继承编号 1；深部新段重叠 1 米但无法再继承 -> 发新号 2
curl -s -X PUT $B/assays/S2B -H 'Content-Type: application/json' -d '{"grade":1.0}'

# 同笔更正再把米2升回高品位 -> 两段并成 [1,3]，编号 1 延续、编号 2 退役
curl -s -X PUT $B/assays/S2B -H 'Content-Type: application/json' -d '{"grade":8.0}'

# 查询：只剩 编号1 [1,3]；编号 2 以后也不会再分配
curl -s $B/segments | python3 -m json.tool
```

---

## 四、API 一览

| 方法 & 路径 | 说明 |
| --- | --- |
| `POST /archive` / `GET /archive` | 建单例档案 / 查档案 |
| `POST /assays` | 新增化验（样段号唯一，重复 409） |
| `GET /assays?status=all\|active\|canceled` | 化验列表 |
| `GET /assays/{seg_no}` | 化验详情 |
| `PUT /assays/{seg_no}`（也支持 `PATCH`、`POST .../correct`） | 更正，可只传变动字段 |
| `POST /assays/{seg_no}/cancel`（也支持 `DELETE`） | 撤销（软撤销，幂等） |
| `GET /supply/pending`（别名 `GET /supply`） | **待处理米段的最新内容 + 版号** |
| `GET /supply/meters` | 全部米段最新内容/版号/待处理状态 |
| `GET /supply/meters/{n}` | 单米最新内容（无版本时返回隐式 v0 全缺测基线） |
| `GET /supply/meters/{n}/versions` | 单米全部历史版本 |
| `POST /supply/meters/{n}/confirm` | 确认某版；JSON body `{"version": n}` 或 `?version=n`；另有 `POST /supply/confirm` |
| `PUT/POST /segments/min-grade` | **一次设定品位下限**，并按现行供数立即划段、继承编号（body `{"min_grade": 3.0}`） |
| `GET /segments/min-grade` | 查看当前下限（`configured / min_grade`） |
| `GET /segments` | **现行高品位段：编号 + 首尾米号** |
| `POST /admin/reset` | 演示清库（需 `ALLOW_RESET=1`） |

### 高品位段示例

设定下限 `min_grade=3.0` 后，某次化验更正使 `[1,3]` 拆成 `[1,1]` 与 `[3,3]`：

```json
{
  "configured": true, "min_grade": 3.0,
  "segments": [
    {"segment_id": 1, "start_meter": 1, "end_meter": 1, "meter_count": 1},
    {"segment_id": 2, "start_meter": 3, "end_meter": 3, "meter_count": 1}
  ],
  "inherited": [
    {"segment_id": 1, "start_meter": 1, "end_meter": 1,
     "from_start_meter": 1, "from_end_meter": 3, "overlap_meters": 1}
  ],
  "created": [{"segment_id": 2, "start_meter": 3, "end_meter": 3}],
  "retired": [],
  "total_overlap_meters": 1
}
```

### 供数内容示例

整米干净时：

```json
{
  "meter_no": 2, "start_cm": 100, "end_cm": 200,
  "status": "ok", "grade": 6.0, "version": 3,
  "adopted": [
    {"seg_no": "S2A", "kind": "original", "grade": 4.0,
     "length_cm": 50, "intervals": [[100, 150]]},
    {"seg_no": "S2B", "kind": "original", "grade": 8.0,
     "length_cm": 50, "intervals": [[150, 200]]}
  ],
  "missing": [], "conflicts": [],
  "action": "export_grade", "pending": true
}
```

异常时（撤旧）：

```json
{
  "meter_no": 3, "status": "abnormal", "grade": null, "adopted": [],
  "missing": [],
  "conflicts": [{
    "start_cm": 240, "end_cm": 260, "length_cm": 20,
    "candidates": [
      {"seg_no": "R3A", "kind": "retest", "grade": 9.0},
      {"seg_no": "R3B", "kind": "retest", "grade": 7.0}
    ]
  }],
  "action": "withdraw_old_value",
  "advisory": "该米存在缺测或冲突，本次不出新品位；如已下发过旧品位，请撤下旧值。"
}
```

---

## 五、关键语义说明

1. **逐深度判定**：取米边界和所有化验端点做切分，相邻端点之间覆盖集合不变；
   每段按“最高优先级的并列记录数”决定唯一采用 / 冲突 / 缺测，最后把同性质的
   相邻片段合并成区间输出。
2. **换版比较的是完整供数内容**：状态、品位、采用样段号、样段类型/品位、
   计入区间、缺测与冲突区间全部进规范化 JSON（键排序）再算 SHA-256。
   因此同品位但采用样段或区间变化一定换版。
3. **版本号按米独立递增**：每次内容变化 `latest_version += 1` 并自动成为新的
   `pending_version`；已确认版号保留在 `confirmed_version`，历史版本不覆盖。
4. **确认的防旧版机制**：只有请求版号等于当前 `pending_version` 才执行
   `UPDATE ... WHERE pending_version = ?`；旧版得到 409 `stale_version`，
   响应同时给出 `latest_version/pending_version`，状态原封不动。
5. **隐式 v0 基线**：建档本身不产生版本（所有米等于“整米缺测”基线）；
   某米第一次偏离基线才出 v1。之后即使内容回落到与 v1 相同，只要相对最新版
   变了就会再换新版（如撤销复测回落到原测），保证“当前供数内容”可追踪。
6. **事务边界**：一次化验请求内完成「写 assay + 写 revision + 全孔重算 +
   写 supply_version + 更新 meter_state + 重算高品位段/继承编号」，显式
   `BEGIN IMMEDIATE`，出错 `ROLLBACK`。SQLite 单文件落在 `/data` 卷，重启不丢。
7. **高品位段划段口径**：只有现行供数 `status=ok` 的米参与；品位 `>= min_grade`
   且米号相邻才连段。未出数（无版本或异常）的米必然断开。
8. **编号继承的最优性**：新旧段在深度轴上各自互不重叠，因此两条正重叠的继承边
   不可能交叉 —— 最大重叠总量等价于区间上的非交叉匹配，用 DP 精确求出；
   并列时按新段由浅到深比较数字编号（未继承视为 `+∞`，排在所有旧号之后），
   逐位贪心取最小，同时用 DP 表保证总量仍最优。
9. **编号不复用**：`segment_id_seq` 单调递增记录已发出的最大号，`segment` 表
   永久保留退役行；两处取最大值 +1，即使重启或序号行异常也不会重发旧号。
   唯一的例外是演示用的 `POST /admin/reset`（会清空全部数据）。

---

## 六、交付前自测结果

执行环境：Linux + Python 3.11.2（沙箱内通过 get-pip + venv 安装
fastapi 0.165.0 / uvicorn 0.54.0 / pytest 9.2.0 / httpx 0.28.1）。

- `pytest -q`：**40 passed**。覆盖跨米加权、同样段多段计入区间、
  复测优先、双复测冲突、原测重叠冲突、缺测合并、同品位换采用样段必换版、
  完整复测/撤销/旧版确认流程、更正换版、低优先级不换版、中文 kind、
  输入校验、越界米段、**注入供数写失败后化验与版本整体回滚**、重置开关、
  PATCH/query 版号别名；新增高品位段：划段断开规则、阈值含等号、
  最大重叠继承、并列字典序（逐位、未继承排最后）、**DP 与穷举 2000 组随机
  用例逐一比对**、同笔更正拆段又并段、异常米断段、阈值变更即时重划、
  退役号不复用、**重启后编号持久且不复用**、注入分段写失败整体回滚。
- `python3 demo/demo.py` 对真实 uvicorn 进程（临时 SQLite）：
  **45 项断言全部通过**，含第 11–15 步“设定下限 → 拆段 → 并段 → 查询编号”，
  完整输出见 [`demo/DEMO_OUTPUT.txt`](demo/DEMO_OUTPUT.txt)。
- **重启持久化实测**：写入后杀掉 uvicorn、用同一 DB 文件重启，
  `GET /supply/pending` 仍返回 `[(1,v4,abnormal),(2,v3,ok),(3,v3,abnormal)]`，
  此时用 v1 确认米1 仍返回 `409 stale_version`。分段同样持久：重启后
  `GET /segments` 与下限保持原值；把编号 1 的段撤空退役后再重启、再新建段，
  发到的是编号 2，绝不复用退役号 1。
- `docker-compose.yml` 已用 PyYAML 解析核对，Dockerfile 基于
  `python:3.12-slim` 并固定了与自测相同的依赖版本。

### 未完成项 / 已知边界（如实说明）

1. **本沙箱没有 docker / compose / podman 守护进程**，因此
   `docker compose up --build` 没能在交付环境真实跑过；只做了 YAML 解析与
   Dockerfile/依赖核对。镜像构建与 compose 启动需在有 Docker 的机器上最终确认，
   应用本身已用等价的本地 uvicorn 方式实测。
2. 按题意做**单孔、单指标单例**，没有多孔/多指标的路径与隔离；若以后扩展，
   所有表与唯一约束需要加 `hole_id/indicator` 维度。
3. 无鉴权、无分页（样段/版本量按单钻孔场景设计）、CORS 全开；
   `ALLOW_RESET=1` 仅建议试用环境。
4. 品位规范化输出保留 6 位小数（内部计算不先舍入，仅在成稿内容上 round），
   以保证哈希稳定；如业务要求其他精度可在 `domain.round_grade` 调整。
5. 没有做“批量导入化验”接口；批量场景可在一个事务里循环同一 service 逻辑，
   当前每个请求独立事务。
6. 分段接口按题意是**单孔单例**：`segment_config` 只有 `id=1` 一行；
   若扩成多孔，需要改为按孔存下限，并给 `segment` 加孔维度。
7. `GET /segments` 只返回当前活动段。退役段永久留在 `segment` 表里用于
   防复用与追溯，但暂未提供“历史段列表”查询接口。
8. 一次化验只有在其供数内容发生变化时才可能改变分段；若供数内容不变
   （如新增被完全压住的原测），`segment_changes` 会显示段未变化，这是预期行为。
