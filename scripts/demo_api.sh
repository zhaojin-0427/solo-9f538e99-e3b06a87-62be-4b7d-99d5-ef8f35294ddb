#!/usr/bin/env bash
# 交稿 / 查版 / 签样 全流程演示（对已启动的服务发真实 HTTP 请求）。
#
# 用法：
#   bash scripts/demo_api.sh [BASE_URL]
# 默认 BASE_URL=http://127.0.0.1:8000
#
# 推荐先启动服务：
#   docker compose up --build        # 或： .venv/bin/uvicorn app.main:app --port 8000
set -u

BASE_URL="${1:-${BASE_URL:-http://127.0.0.1:8000}}"
PY="${PYTHON:-python3}"

hr() { printf '\n======================================================================\n'; printf '%s\n' "$*"; printf '======================================================================\n'; }
# 美化 JSON 输出。
pp() { "$PY" -m json.tool 2>/dev/null || cat; }
# 从 JSON 响应里取字段。
jget() { "$PY" -c "import sys,json; print(json.load(sys.stdin)$1)"; }

hr "0. 健康检查 GET /healthz"
curl -sS "$BASE_URL/healthz" | pp

hr "1. 交稿稿 A：红底 + 蓝色挖空竖条 [4,0,6,10]（坐标用 4.0/6.0 小数写法）"
A_BODY='{"layers":[
  {"x0":0,"y0":0,"x1":10,"y1":10,"color":"red","knockout":false},
  {"x0":4.0,"y0":0.0,"x1":6.0,"y1":10.0,"color":"blue","knockout":true}
]}'
A_RESP="$(curl -sS -X POST "$BASE_URL/manuscripts" -H 'Content-Type: application/json' -d "$A_BODY")"
echo "$A_RESP" | pp
A_ID="$(echo "$A_RESP" | jget "['manuscript_id']")"
echo ">> 稿 A 稿号 = $A_ID"

hr "2. 查稿 GET /manuscripts/$A_ID（坐标必须是精确 JSON 整数）"
curl -sS "$BASE_URL/manuscripts/$A_ID" | pp

hr "3. 查版 GET /manuscripts/$A_ID/plates（首次无签样，reused=false）"
curl -sS "$BASE_URL/manuscripts/$A_ID/plates" | pp

hr "4. 签样：凭稿 A 签 red / blue，均 approved"
for COLOR in red blue; do
  curl -sS -X POST "$BASE_URL/signoffs" -H 'Content-Type: application/json' \
    -d "{\"proof_manuscript_id\":$A_ID,\"color\":\"$COLOR\",\"worker\":\"demo-worker\"}" | pp
done

hr "5. 交稿稿 B：墨区与稿 A 完全相同（指数/小数写法混用）→ 查版应 reused=true"
B_BODY='{"layers":[
  {"x0":0,"y0":0,"x1":1e1,"y1":10,"color":"red","knockout":false},
  {"x0":4e0,"y0":0,"x1":6.0,"y1":1e1,"color":"blue","knockout":true}
]}'
B_RESP="$(curl -sS -X POST "$BASE_URL/manuscripts" -H 'Content-Type: application/json' -d "$B_BODY")"
B_ID="$(echo "$B_RESP" | jget "['manuscript_id']")"
echo ">> 稿 B 稿号 = $B_ID"
curl -sS "$BASE_URL/manuscripts/$B_ID/plates" | pp

hr "6. 交稿稿 C：蓝色挖空边界相邻挪一格 [5,0,7,10]（5.0/7.0 写法）→ blue 必须 reused=false"
C_BODY='{"layers":[
  {"x0":0,"y0":0,"x1":10,"y1":10,"color":"red","knockout":false},
  {"x0":5.0,"y0":0,"x1":7.0,"y1":10.0,"color":"blue","knockout":true}
]}'
C_RESP="$(curl -sS -X POST "$BASE_URL/manuscripts" -H 'Content-Type: application/json' -d "$C_BODY")"
C_ID="$(echo "$C_RESP" | jget "['manuscript_id']")"
echo ">> 稿 C 稿号 = $C_ID"
curl -sS "$BASE_URL/manuscripts/$C_ID/plates" | pp

hr "7. 凭旧稿 A 签 blue，但最新稿是变化后的稿 C → returned，保留原签样"
curl -sS -X POST "$BASE_URL/signoffs" -H 'Content-Type: application/json' \
  -d "{\"proof_manuscript_id\":$A_ID,\"color\":\"blue\",\"worker\":\"demo-worker\"}" | pp
echo ">> 最近有效 blue 签样仍为："
curl -sS "$BASE_URL/signoffs?color=blue&status=approved" | pp

hr "8. 超 64 位整数坐标（10^20 与 2^53+1 的 .0 记号）也能交稿，回查为精确整数"
BIG_BODY='{"layers":[
  {"x0":0,"y0":0,"x1":100000000000000000000,"y1":10,"color":"huge","knockout":false},
  {"x0":0,"y0":0,"x1":9007199254740993.0,"y1":10,"color":"bighole","knockout":true}
]}'
BIG_RESP="$(curl -sS -X POST "$BASE_URL/manuscripts" -H 'Content-Type: application/json' -d "$BIG_BODY")"
echo "$BIG_RESP" | pp
BIG_ID="$(echo "$BIG_RESP" | jget "['manuscript_id']")"
curl -sS "$BASE_URL/manuscripts/$BIG_ID" | pp
curl -sS "$BASE_URL/manuscripts/$BIG_ID/plates" | pp

hr "9. 非整数坐标 4.5 → 整稿 422，当前稿列表不变"
curl -sS -o /tmp/demo-422.json -w 'HTTP %{http_code}\n' -X POST "$BASE_URL/manuscripts" \
  -H 'Content-Type: application/json' \
  -d '{"layers":[{"x0":0,"y0":0,"x1":4.5,"y1":10,"color":"red","knockout":false}]}'
cat /tmp/demo-422.json | pp
echo ">> 当前稿列表："
curl -sS "$BASE_URL/manuscripts" | pp

hr "10. 签样留痕查询 GET /signoffs?color=blue"
curl -sS "$BASE_URL/signoffs?color=blue" | pp

hr "演示完成：$BASE_URL/docs 可打开 Swagger UI"
