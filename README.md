# 标签分色与签样接口（FastAPI + SQLite）

单款标签改稿后的印前分色与签样服务。Docker Compose 启动后访问
`http://localhost:8000/docs` 可在 Swagger UI 演示；`GET /healthz` 供容器健康检查。

## 快速开始

```bash
# 方式一：Docker Compose（标准命名卷 label-data → /data）
docker compose up --build -d
docker compose ps            # healthcheck 变为 healthy
curl http://localhost:8000/healthz

# 方式二：本地虚拟环境（Python 3.11/3.12）
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
LABEL_DB_PATH=./data/label.db .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000

# 全流程 curl 演示（服务启动后）
bash scripts/demo_api.sh http://127.0.0.1:8000

# 把“旧 SQLite 卷”挂回新服务（升级/换服务场景）
.venv/bin/python scripts/seed_old_volume.py demo/old-volume/label.db
docker compose -f docker-compose.oldvolume.yml up --build   # 宿主机 ./demo/old-volume → /data
# 或本地等价运行：
LABEL_DB_PATH=/workspace/demo/old-volume/label.db .venv/bin/uvicorn app.main:app --port 8000
```

## 一、业务规则落地

- **交稿**：每稿按从底到顶顺序提交至多 80 个轴对齐矩形图层，每个图层含整数坐标
  `[x0, y0, x1, y1)`、专色名、`knockout`（是否挖空）；交稿即返回自增稿号。
- **坐标数值契约（本次修复重点）**：
  - 只要 JSON 数字的数学值是整数就照收，与写法无关：`4`、`4.0`、`4.00`、
    `4e0`、`4.0E2`（=400）、`-3.0` 等价，统一规范化为**任意精度 Python int**；
  - 解析报文使用 `parse_float=Decimal` 保留数字词法，**全程不经过 float 舍入**：
    `9007199254740993.0`（2^53+1）不会被舍回 `9007199254740992`，
    因此“蓝色挖空边界挪一格”一定改变墨区指纹；
  - 坐标超出 SQLite 有符号 64 位范围（如 `10^20`、`99999999999999999999`）
    也能交稿，不再 `OverflowError` 报 500；
  - 非整数坐标（`4.5`、`1.2e0`、`1.0000000000000001`、`NaN` 等）**整稿 422**，
    校验在开写事务之前完成，三表不写任何行，当前稿原样保留；
  - `GET /manuscripts`、`GET /manuscripts/{id}`、`GET /manuscripts/{id}/plates`
    返回的坐标/矩形一律是精确 JSON 整数（响应中不会出现 `4.0` 或科学计数法）。
- **挖空 / 叠印**（`app/separation.py`，算法未改）：用所有图层边坐标切网格，
  自底向上处理：叠印追加本色墨保留下层墨；挖空先清空相交格全部下层墨再上本色。
  同色网格先按行合并水平条带、再纵向合并同 x 区间相邻条带，输出每种专色
  **互不重叠的整数着墨矩形**，并做去重+固定排序后的 SHA-256 墨区指纹。
- **色版沿用判定**：`GET /manuscripts/{id}/plates` 列出该稿所有有墨色版；
  与该色**最近一次 `approved` 签样**（`signoff_id` 最大）指纹相同则
  `reused=true` 并回指签样 ID 与打样稿号，否则给出制版矩形。`returned` 留痕
  不参与“最近有效签样”。
- **签样入账条件**：工人凭打样稿号 + 墨色提交。该色在**打样稿**与**当前最新稿**
  中都有墨且墨区指纹相同才 `approved`；否则记 `returned` 留痕，
  `previous_signoff_id` 指向上一笔有效签样，原签样保留。
- **原子性与中断恢复**：交稿/签样均在单个 `BEGIN IMMEDIATE` 事务内完成多表写入
  并在返回前显式 `COMMIT`；分色纯计算移到事务外。进程在提交前被杀，SQLite
  回滚整个事务（WAL 恢复），不会留下“有稿头无图层/色版”的半稿，未入账的稿可重交。
  写接口串行化，并发结果只有“改稿先落库→退回 / 签样先落库→入账”两种，均合规。

### 存储与旧卷兼容（SQLite，4 张表 + 1 个 additive 列）

- 表：`manuscripts`、`layers`（含 `stack_index`）、`plates`（每稿每色
  `rects_json` + `region_hash`）、`signoffs`（状态/原因/指纹/上一笔指针）。
- 本次给 `layers` 增加可空列 **`coords_json TEXT`**：保存四元组坐标的精确
  JSON 整数（任意精度），是新服务读取坐标的权威来源；`init_db()` 启动时
  对旧库执行幂等 `ALTER TABLE ... ADD COLUMN`，**不重建表、不搬迁旧数据**。
- 旧卷（修复前 schema，无 `coords_json`）直接挂回即可：旧图层坐标在
  `x0..y1` INTEGER 列中（旧服务能成功落库的坐标必在 int64 内），读取时
  回退到这些列并统一转 int；旧稿/旧签样的判定始终以当时入账的
  `plates.region_hash`、`plates.rects_json`、`signoffs.region_hash` 为准。
- 默认库 `./data/label.db`；Docker 内为 `/data/label.db`（命名卷
  `label-data` 或 `docker-compose.oldvolume.yml` 的 `./demo/old-volume` 绑定挂载），
  可用环境变量 `LABEL_DB_PATH` 覆盖。WAL + `busy_timeout=30000`。

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/manuscripts` | 交稿（≤80 层），精确整数坐标契约，返回稿号，同步分色入库 |
| GET | `/manuscripts` | 稿样列表 |
| GET | `/manuscripts/{id}` | 稿样详情（含图层，底→顶顺序，精确整数） |
| GET | `/manuscripts/{id}/plates` | 现稿各色版：矩形、指纹、是否沿用及回指签样 |
| POST | `/signoffs` | 签样入账 / 退回（approved / returned） |
| GET | `/signoffs` | 签样留痕，支持 `?color=&status=approved|returned` |
| GET | `/healthz` | 健康检查（`SELECT 1`），供 Docker healthcheck |
| GET | `/docs` | Swagger UI；`/` 重定向到 `/docs` |

入参校验（Pydantic，422 标准结构）：图层数 0–80、`x0<x1` 且 `y0<y1`、
坐标为整值数字、色名/工号非空白、稿号为正整数；不存在的稿号/打样稿号返回 404。

### 目录结构

```
app/
  coords.py                 # 【新】精确数字解析/规范化、int64 绑定、coords_json 读写
  separation.py             # 挖空/叠印分色、矩形合并、墨区指纹（未改逻辑）
  models.py                 # Coordinate 精确整数类型 + Pydantic 模型与校验
  db.py                     # SQLite 连接、建表、coords_json additive 迁移、请求事务
  main.py                   # 路由：精确报文解析、原子交稿、查版沿用、签样判定、/healthz
tests/
  test_separation.py                # 9 个分色单测
  test_separation_properties.py     # 2 个全枚举/指纹性质测试
  test_api.py                       # 9 个接口端到端测试（原有，全绿）
  test_coordinate_contract.py       # 【新】24 个数值契约/相邻一格回归
  test_old_volume_and_recovery.py   # 【新】2 个旧卷挂回/旧签样/中断重启恢复
scripts/
  seed_old_volume.py        # 播种与修复前完全同构的旧 SQLite 卷（演示/自测）
  crash_writer.py           # 写事务中途 SIGKILL 的中断模拟器
  demo_api.sh               # 全流程 curl 演示脚本
Dockerfile, docker-compose.yml, docker-compose.oldvolume.yml  # 标准卷 / 旧卷绑定挂载
demo/output/                # 本次真实运行的 curl 转录与服务日志（证据）
```

## 二、本次修复内容与实测结果（2026-12-08）

### 修复内容

| 问题 | 根因 | 修复 |
| --- | --- | --- |
| 蓝边挪一格仍提示沿用旧版 | 带小数点/指数的坐标经标准 `json` 解析为 float，超大整值记号被舍入（如 `9007199254740993.0→9007199254740992`）；框架先于业务用 float 校验，相邻差异被抹平 | 新增 `app/coords.py`：`parse_float=Decimal` 精确解析原始报文，`Coordinate` 类型把任意整值数字规范化为任意精度 `int`；`POST /manuscripts` 自行解析+校验作为唯一权威路径，并在 OpenAPI 补注册 `ManuscriptIn`（Swagger 坐标仍显示 `integer`） |
| 超 SQLite 64 位整数范围交稿 500 | `sqlite3` 绑定超 int64 的 Python int 抛 `OverflowError` | 坐标经 `db_coord()` 在 int64 内直绑、超范围退化为十进制文本；新增 `layers.coords_json` 以精确 JSON 整数保存四元组，查稿/查版优先读它；`plates.rects_json` 本就是 JSON 文本，天然支持大整数 |
| 非整数坐标可能落库/行为不明确 | 需整稿拒绝且不留痕 | 坐标校验在事务前；非整数（含 `4.5`、指数小数值、`NaN/Infinity`）→ `RequestValidationError` 422；解析器直接拒绝 `NaN/Infinity` 常量，避免错误体无法 JSON 编码 |
| 旧卷挂回/升级中断可靠性 | 需保证旧 schema 与旧入账墨区可用、交稿原子 | `init_db()` 幂等 additive 迁移补 `coords_json`，旧行回退整数列；交稿/签样单事务 + 返回前显式 commit；分色移到事务外；连接 `check_same_thread=False` 适配 FastAPI 同步生成器依赖的线程池驱动 |
| 演示/运维 | 缺健康检查与旧卷挂载方式 | 新增 `/healthz` 与 compose healthcheck；新增 `docker-compose.oldvolume.yml`（绑定 `./demo/old-volume:/data`）、旧卷播种与中断模拟脚本、`demo_api.sh` |

业务判定逻辑（最近 approved 签样同指纹沿用；旧稿签样需打样稿与最新稿同色同区
才入账；退回保留原签样）**保持不变**，并由新增测试与真实 curl 流程再次覆盖。

### 自动化自测：`python -m pytest -q` → **46 passed**（连跑 3 次稳定）

- 原有 20 个测试（9 接口 + 9 分色 + 2 性质）全部保持通过；
- 新增 `tests/test_coordinate_contract.py`（24 项）：
  - 9 种整值数字写法参数化（`4`/`4.0`/`4.00`/`4e0`/`4E0`/`4.0e0`/`4.0E2=400`/
    `1.000e1=10`）回查类型为 `int`、响应文本为整数 token；
  - 负坐标 `-3.0`、`-2.0` 与 int64 下界外 `-9223372036854775809` 精确往返；
  - 5 个超范围/高精度 token（`10^20`、`99999999999999999999`、其 `.0` 形式、
    `1e30`、`9007199254740993.0`）201 且详情/色版/`coords_json` 三处精确一致；
  - 7 个非整数 token 与好坏混合稿均 422，三表计数为 0、稿列表不变；被拒后重交
    合法稿稿号从 1 开始；
  - **相邻坐标回归（核心故障）**：蓝挖空 `[4,0,6,10]` 签样后，`5.0/7.0` 右移
    一格 → 蓝矩形 `[[5,0,7,10]]`、哈希变化、`reused=false`、`source_signoff_id=None`，
    红版分裂位置同步变为 `[0,0,5,10],[7,0,10,10]` 且不沿用；回到 `[4,0,6,10]`
    （整数写法）→ 两色 `reused=true` 回指原签样；
  - 2^53 尺度相邻一格（`9007199254740992.0` 签样 → `9007199254740993.0`）
    证明不再被 float 舍入误判同区。
- 新增 `tests/test_old_volume_and_recovery.py`（2 项）：
  - 用与修复前完全同构的旧 schema（无 `coords_json`）播种稿 1 + 蓝签样
    id=1(approved)/id=2(returned,prev=1) + 红签样 id=3(approved)；新服务迁移后
    旧稿/旧签样/旧指纹可读，稿 1 蓝沿用 id=1、红沿用 id=3；同区新稿沿用、
    挪一格不沿用；凭旧稿 1 签变化后的最新稿 → returned 且 `previous=1`；
    再交回同区稿后凭旧稿 1 签 → approved，新签样成为最近有效签样并被查版回指；
  - 中断恢复：注入 `region_hash` 异常使写事务中途失败 → 500 且四表行数不变；
    `scripts/crash_writer.py` 插入未提交稿头后 **SIGKILL（退出码 137）** →
    `PRAGMA integrity_check=ok`、无 `crash-marker` 行、最大稿号仍为 2；
    重新加载模块并重启 TestClient → 旧稿旧签样全可见；重交成功得稿号 3。

### 真实服务演示（uvicorn + curl，非 TestClient）

沙箱无 Docker 守护进程（容器内 uid=1000、无 sudo、用户命名空间被禁，
`/var/run/docker.sock` 不存在），因此无法在本沙箱字面执行 `docker compose up`；
改为用与 Dockerfile `CMD` 完全相同的 `uvicorn app.main:app`、相同的
`LABEL_DB_PATH`/WAL SQLite 卷跑真实 HTTP 全流程，并用真实 Docker Compose
v2.32.4 客户端对两份 compose 做 `config --quiet` 校验（均 valid）。转录与日志在
`demo/output/`：

1. **全新库**（端口 8001，`demo-fresh-transcript.txt`）：`bash scripts/demo_api.sh`
   全 10 步。稿 A=1（红底+蓝挖空 `[4.0,0,6.0,10.0]`）签 red=签样 1、blue=签样 2；
   稿 B=2 用 `1e1`/`4e0`/`6.0` 混用同区 → 红蓝均 `reused=true` 回指签样 1/2；
   稿 C=3 蓝边挪到 `[5.0,0,7.0,10.0]` → blue `[[5,0,7,10]] reused=false`，
   red 同步分裂为 `[0,0,5,10],[7,0,10,10]` 且不沿用；凭稿 A 签 blue 对最新稿 C
   → `returned`（previous=2），最近有效 blue 仍只有签样 2；稿 4 提交
   `100000000000000000000` 与 `9007199254740993.0` → 201 且查稿/查版返回精确整数；
   `4.5` → **HTTP 422**（`坐标 4.5 不是整数`），稿列表仍为 1–4。
2. **旧卷挂回**（`demo/old-volume/label.db`，由 `scripts/seed_old_volume.py`
   按旧 schema 播种；服务启动自动迁移）：`oldvolume-flow.txt` 显示重启式挂回后
   `GET /manuscripts/1` 旧坐标原样、稿 1 查版 blue→旧签样 1、red→旧签样 3
   （其间 returned 的 id=2 不影响判定）；追加挪一格稿 m6 → blue 不沿用；
   凭**旧稿 1** 签 blue 对变化中的最新稿 → `returned`；交回旧墨区 m7 后再凭
   旧稿 1 签 → `approved`（签样 8，指纹与旧卷 `29c3fcc4…` 一致），m7 蓝版
   `reused=true` 回指签样 8 / 打样稿 1。
3. **中断与重启**（`restart-recovery.txt` + `uvicorn-*.log`）：
   - `crash_writer.py` 对在线库写入未提交稿头（lastrowid=8）后被 SIGKILL，
     退出码 137；新连接检查 `integrity_check=ok`、崩溃标记 0 行、最大稿号 7；
   - 对运行中的 uvicorn（PID 982）`kill -9` 模拟服务中断/升级，端口立即关闭；
     用同一 DB 路径重启 → `/healthz=ok`，稿 1–7 与 8 笔签样（含旧卷 1/2/3）
     全部可查，签样链 `(1 approved prev=None) → (2 returned prev=1) →
     (5 approved prev=1) → (6 returned prev=5) → (7 returned prev=5) →
     (8 approved prev=5)` 完整；
   - 重交此前未入账的 `crash-resubmit` 稿 → **201 稿号 8**，查稿/查版精确。
4. **Compose 校验**：`docker compose -f docker-compose.yml config --quiet`
   与 `-f docker-compose.oldvolume.yml config --quiet` 均通过；渲染确认标准文件
   挂载命名卷 `label-data:/data`、oldvolume 文件绑定 `./demo/old-volume:/data`，
   两者均含 `/healthz` healthcheck 与 `LABEL_DB_PATH=/data/label.db`。
   Swagger `/docs` 200、`/openapi.json` 200（version 1.1.0，POST 请求体
   `$ref ManuscriptIn`，`x0` 等字段 schema 为 `integer`），`/` 307→`/docs`。
5. **性能**（本机沙箱，80 层/6 色/91 条唯一边的随机稿）：`separate()` 平均
   **约 27 ms/稿**（100 次均值）；精确解析单层报文约 **4 µs**，开销可忽略。

## 三、待补事项

- **本沙箱无法实际运行 Docker 守护进程**（无 root/ sudo、用户命名空间被禁、
  无 docker.sock），故 `docker compose up --build` 的容器内运行未在本机执行；
  已用真实 Compose 解析器校验文件、用与镜像相同的 uvicorn 命令和同一 SQLite 卷
  完成等价真机 HTTP 演示。部署机上按 README 快速开始执行
  `docker compose up --build -d` 即可；旧卷迁移用
  `docker compose -f docker-compose.oldvolume.yml up --build`（或把原
  `label.db` 所在卷挂到 `/data`）。建议在有 Docker 的环境补一次容器内冒烟
  （healthcheck 转 healthy、`bash scripts/demo_api.sh` 指向映射端口）。
- 未做鉴权/权限（工人身份仍仅记录 `worker` 字符串），上生产需加认证与审计。
- 分色为边坐标网格 + 矩形合并，坐标现在支持任意精度，但网格单元数仍随边坐标数
  平方增长；若图层数/边坐标规模显著增大，可换扫描线/区间树优化。
- 无多租户/多款产品维度，全局稿号序列；多款管理需加产品维度。
- 未集成打样文件导出（PDF/TIFF 1-bit 版），目前仅输出矩形数据。
- 未加 CI 流水线；建议把 `python -m pytest -q` 与 `docker compose config`
  纳入 CI，并在容器环境跑一遍 `scripts/demo_api.sh`。
