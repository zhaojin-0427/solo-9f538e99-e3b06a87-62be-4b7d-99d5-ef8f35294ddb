"""整数坐标的精确解析、规范化与 SQLite 持久化辅助。

业务上坐标必须是整数，但 JSON 数字的书写形式很多：

- 整数记号：``4``、``-3``；
- 小数记号（数学值仍是整数）：``4.0``、``4.00``；
- 指数记号：``4e0``、``4.0E2``（=400）。

标准库 :func:`json.loads` 会把带小数点或指数的记号解析成 :class:`float`，
而 float 只有 53 位尾数：像 ``9007199254740993.0`` 这样的整数坐标会被
舍入成 ``9007199254740992.0``。于是“蓝色挖空边界挪一格”在墨区指纹里
看不出来，查版就会错误地提示沿用旧版；坐标超出 SQLite 64 位整数范围时，
直接绑定 Python int 还会触发 ``OverflowError`` 导致 500。

本模块的对策：

1. 解析报文时用 ``parse_float=Decimal`` 保留每个数字词法的精确值，
   只接受数学值为整数的数字，统一规范化为**任意精度** Python ``int``；
2. 非整数坐标抛 :class:`CoordinateError`，由 Pydantic / 路由转成 422，
   整稿不落库；
3. 坐标在 ``layers.coords_json`` 中以精确 JSON 整数文本保存（新旧卷通用），
   绑定旧版 INTEGER 坐标列时仅对 int64 范围内的值直接绑定，超范围退化为
   十进制文本，读取一律以 ``coords_json`` / 旧列还原出的精确整数为准。
"""

from __future__ import annotations

import json
import math
from decimal import Decimal, InvalidOperation
from typing import Any

# SQLite 有符号 64 位整数范围；sqlite3 绑定 Python int 超出该范围会 OverflowError。
INT64_MAX = (1 << 63) - 1
INT64_MIN = -(1 << 63)


class CoordinateError(ValueError):
    """坐标不是整数、不是有限数字，或无法精确表示。"""


def normalize_coord(value: Any) -> int:
    """把 JSON 数字规范化为精确的 Python 整数。

    接受：``int``（任意精度）、精确解析得到的 :class:`Decimal`、
    整数值 ``float``（仅用于未经精确解析的兼容路径）、十进制数字字符串。
    非整数、NaN/Inf、布尔值一律拒绝。
    """
    if isinstance(value, bool):
        raise CoordinateError("坐标不能是布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise CoordinateError("坐标必须是有限整数")
        if value != value.to_integral_value():
            raise CoordinateError(f"坐标 {value} 不是整数")
        return int(value)
    if isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            raise CoordinateError(f"坐标 {value!r} 不是整数")
        return int(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise CoordinateError("坐标不能为空")
        try:
            dec = Decimal(text)
        except InvalidOperation as exc:
            raise CoordinateError(f"坐标 {value!r} 不是合法数字") from exc
        return normalize_coord(dec)
    raise CoordinateError(f"坐标类型 {type(value).__name__} 不是数字")


def _reject_json_constant(constant: str) -> Any:
    # 严格 JSON 不允许 NaN/Infinity；Python json 默认会宽松接受并产生
    # 非有限 float，进而可能让 422 错误体本身无法 JSON 编码。
    raise ValueError(f"非法 JSON 数字常量 {constant}（坐标必须是有限整数）")


def parse_json_exact(body: bytes | str) -> Any:
    """解析 JSON 报文并保留数字词法精度。

    整数记号仍解析为任意精度 ``int``；小数/指数记号解析为
    :class:`~decimal.Decimal`（不会经过 float 舍入）；
    ``NaN``/``Infinity`` 等非有限常量直接拒绝。
    """
    return json.loads(
        body,
        parse_float=Decimal,
        parse_int=int,
        parse_constant=_reject_json_constant,
    )


def coords_to_json(x0: int, y0: int, x1: int, y1: int) -> str:
    """把一个图层的四元组坐标序列化为精确 JSON 文本（大整数不丢精度）。"""
    return json.dumps([x0, y0, x1, y1], separators=(",", ":"))


def coords_from_json(text: str) -> tuple[int, int, int, int]:
    """从 ``coords_json`` 还原四元组精确整数坐标。"""
    vals = json.loads(text)
    if not isinstance(vals, list) or len(vals) != 4:
        raise CoordinateError("coords_json 内容必须是 [x0, y0, x1, y1]")
    return (
        normalize_coord(vals[0]),
        normalize_coord(vals[1]),
        normalize_coord(vals[2]),
        normalize_coord(vals[3]),
    )


def db_coord(value: int) -> int | str:
    """坐标写入旧版 INTEGER 列时的绑定值。

    int64 范围内直接绑定 Python int（SQLite 原生 INTEGER，与旧行为一致）；
    超范围时退化为规范十进制文本（该列可能按亲和性转 REAL，但精确值以
    ``coords_json`` 为准）。
    """
    if INT64_MIN <= value <= INT64_MAX:
        return value
    return str(value)


def coord_from_db(value: Any) -> int:
    """读取数据库坐标列（INTEGER/REAL/TEXT）并还原为精确整数。

    旧卷的坐标均由旧服务在 int64 范围内写入，不会出现有损 REAL；
    这里对 TEXT/Decimal 走十进制精确转换，对 float 仅接受整数值。
    """
    if isinstance(value, str):
        return normalize_coord(Decimal(value.strip()))
    return normalize_coord(value)
