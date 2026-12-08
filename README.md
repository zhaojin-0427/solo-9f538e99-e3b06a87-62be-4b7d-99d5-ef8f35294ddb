# 标签分色与签样接口（FastAPI + SQLite）

单款标签改稿后的印前分色与签样服务。Docker Compose 启动后访问
`http://localhost:8000/docs` 可直接在 Swagger UI 演示。

## 一、实现内容

### 业务规则落地

- **交稿**：每稿按从底到顶顺序提交至多 80 个轴对齐矩形图层，每个图层含整数坐标
  `[x0, y0, x1, y1)`、专色名、`knockout`（是否挖空）；交稿即返回自增稿号。
- **挖空 / 叠印**（`app/separation.py`）：
  - 用所有图层的边坐标把平面切成网格（每格内无图层边界，墨色恒定），自底向上处理：
  - 叠印（`knockout=false`）：矩形相交网格内追加本色墨，保留下层各色墨；
  - 挖空（`knockout=true`）：先清空相交网格内全部下层墨，再上本色墨。
  - 同色网格先按行合并为水平条带，再把相邻行同 x 区间条带纵向合并，
    输出每种专色**互不重叠的整数着墨矩形**供制版。
- **色版沿用判定**：墨区规范化（去重+固定排序）后做 SHA-256 指纹。
  `GET /manuscripts/{id}/plates` 列出该稿所有有墨色版；与该色**最近一次 approved
  签样**指纹相同则 `reused=true` 并回指签样 ID 与打样稿号，否则给出制版矩形。
- **签样**：工人凭打样稿号 + 墨色提交。入账条件——该色在打样稿与当前最新稿中
  **都有墨且墨区指纹相同**；不满足则记 `returned` 留痕并**保留原签样**
  （`previous_signoff_id` 指向上一笔有效签样）。签样可与改稿同时提交：
  写接口统一 `BEGIN IMMEDIATE` + WAL + `busy_timeout`，SQLite 写事务串行化，
  并发结果只有“改稿先落库→退回 / 签样先落库→入账”两种，均符合规则。

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/manuscripts` | 交稿（≤80 层），返回稿号，同步完成分色入库 |
| GET | `/manuscripts` | 稿样列表 |
| GET | `/manuscripts/{id}` | 稿样详情（含图层，底→顶顺序） |
| GET | `/manuscripts/{id}/plates` | 现稿各色版：墨区矩形、指纹、是否沿用 |
| POST | `/signoffs` | 签样入账 / 退回（approved / returned） |
| GET | `/signoffs` | 签样留痕，支持 `?color=&status=approved|returned` 过滤 |
| GET | `/docs` | Swagger UI；`/` 重定向到 `/docs` |

入参校验（Pydantic，422）：图层数 0–80、`x0<x1` 且 `y0<y1`、色名/工号非空白、
稿号为正整数；不存在的稿号返回 404。

### 存储（SQLite，4 张表）

`manuscripts`（稿）、`layers`（图层，含 stack_index 叠放顺序）、
`plates`（每稿每色的着墨矩形 JSON + 墨区指纹）、`signoffs`（签样留痕，
含状态、原因、指纹、上一笔签样指针）。默认库文件 `./data/label.db`，
Docker 内位于命名卷 `/data`，可用环境变量 `LABEL_DB_PATH` 覆盖。

### 目录结构

```
app/
  separation.py   # 挖空/叠印分色、矩形合并、墨区指纹
  models.py       # Pydantic 请求/响应模型与校验
  db.py           # SQLite 连接、建表、请求级事务依赖
  main.py         # FastAPI 路由与签样判定
tests/            # 9 个分色单测 + 8 个接口端到端测试
Dockerfile, docker-compose.yml, requirements*.txt, pytest.ini
```

## 二、实测结果

环境：Python 3.11（虚拟环境 `.venv`），FastAPI 0.115.6 / Pydantic 2.10.4 /
SQLite（WAL 模式）。

1. **单元 + 接口测试全绿**：`python -m pytest -q` → **20 passed**。
   覆盖：叠印保墨、挖空清墨（含矩形只清内部）、L 形条带合并且同版矩形互不重叠、
   分离条带不跨间隙合并、小网格全枚举属性测试（矩形并集恰为该色有墨格且互不重叠）、
   指纹稳定性与顺序无关、空稿、81 层/坏矩形/空白色名 422、签样入账、
   同墨区改稿沿用、墨区变化不沿用、退回保留原签样、无墨色退回、未知稿号 404、
   改稿与签样并发。
2. **真实 uvicorn 冒烟**（curl 全流程）：
   - `/docs` 200、`/openapi.json` 200、`/` 307→`/docs`；
   - 红底 + 蓝色挖空竖条：红版正确分裂为 `[0,0,4,10]`、`[6,0,10,10]`，
     蓝版 `[4,0,6,10]`，两版矩形互不重叠；
   - 同墨区二稿两色均 `reused=true` 且回指稿 1 的签样；蓝条变窄的三稿两色均
     `reused=false` 并给出新矩形；
   - 拿旧稿号签已变化的蓝版 → `returned`，`previous_signoff_id` 指向原签样；
   - 签不存在的墨色 → `returned`（打样稿中无墨）；81 层提交 → 422。
3. **持久化**：落库后直接打开 SQLite 文件核对 4 表行数与 WAL 模式正常。
4. **性能**：80 层、6 色、160 条唯一边坐标的极端稿，分色耗时约 **0.8 ms**。

> 本沙箱未安装 Docker，无法实际执行 `docker compose up`；已对 compose 文件做
> YAML/结构校验。部署机执行：
>
> ```bash
> docker compose up --build
> # 浏览器打开 http://localhost:8000/docs
> ```

## 三、待补事项

- 未做鉴权/权限（工人身份目前仅记录 `worker` 字符串），上生产需加认证与审计。
- 分色采用边坐标网格切分，着墨矩形为网格合并结果，保证正确且互不重叠；
  若未来坐标跨度/图层数显著增大，可再换扫描线/区间树做性能优化。
- 无多租户/多款产品概念，当前全局稿号序列；多款管理需加产品维度。
- 未集成打样文件导出（如 PDF/TIFF 1-bit 版），目前仅输出矩形数据。
- 未做容器健康检查（可加 `healthcheck` 调 `/openapi.json`）与 CI 流水线。
