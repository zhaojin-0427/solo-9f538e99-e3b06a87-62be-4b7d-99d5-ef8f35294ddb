"""分色核心算法。

规则（从底到顶依次处理图层）：
- 叠印图层：在其矩形区域内，给每个有墨网格追加本色墨，不清除任何下层墨。
- 挖空图层：在其矩形区域内，先清掉该格内所有下层墨，再上本色墨。
输出每种专色互不重叠的着墨矩形（整数坐标），并计算墨区指纹，
便于判断“墨区与最近签过的版完全相同”。
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
from typing import Iterable

Rect = tuple[int, int, int, int]  # (x0, y0, x1, y1)


@dataclass(frozen=True)
class Layer:
    x0: int
    y0: int
    x1: int
    y1: int
    color: str
    knockout: bool


def _normalise(rects: Iterable[Rect]) -> list[Rect]:
    """矩形列表规范化：去重 + 固定排序，作为墨区比对的唯一表示。"""
    return sorted({tuple(int(v) for v in r) for r in rects})


def region_hash(rects: Iterable[Rect]) -> str:
    canonical = ";".join(",".join(str(v) for v in r) for r in _normalise(rects))
    return sha256(canonical.encode("utf-8")).hexdigest()


def separate(layers: list[Layer]) -> dict[str, list[Rect]]:
    """按从底到顶的图层顺序计算各专色最终着墨区。

    返回 {色名: 互不重叠的整数坐标矩形列表}。
    """
    # 由所有矩形边坐标切分出网格：网格内不存在任何图层边界，墨色恒定。
    xs = sorted({v for layer in layers for v in (layer.x0, layer.x1)})
    ys = sorted({v for layer in layers for v in (layer.y0, layer.y1)})

    # 每个网格 -> 该格最终留存的墨色集合。
    cell_inks: dict[tuple[int, int, int, int], set[str]] = {}
    for i in range(len(xs) - 1):
        for j in range(len(ys) - 1):
            cell_inks[(xs[i], ys[j], xs[i + 1], ys[j + 1])] = set()

    for layer in layers:
        for cell, inks in cell_inks.items():
            cx0, cy0, cx1, cy1 = cell
            # 轴对齐矩形相交判定（开区间，边界相接不相交）。
            if layer.x0 < cx1 and cx0 < layer.x1 and layer.y0 < cy1 and cy0 < layer.y1:
                if layer.knockout:
                    inks.clear()
                inks.add(layer.color)

    # 按颜色汇总网格。
    cells_by_color: dict[str, list[Rect]] = defaultdict(list)
    for cell, inks in cell_inks.items():
        for color in inks:
            cells_by_color[color].append(cell)

    return {
        color: _merge_rects(_normalise(cells))
        for color, cells in sorted(cells_by_color.items())
    }


def _merge_rects(cells: list[Rect]) -> list[Rect]:
    """把同色相邻网格合并成尽量少、且互不重叠的矩形。

    步骤：
    1. 逐行把连续 x 区间合并为水平条带；
    2. 相邻行之间，x 区间完全一致的条带向上合并（合并后仍保持互不重叠）。
    """
    if not cells:
        return []

    # 按 y 带、x 起点排序后做行内合并，每行独立处理。
    cells = sorted(cells, key=lambda r: (r[1], r[0], r[2], r[3]))
    bands: list[Rect] = []
    current_y: int | None = None
    cur: Rect | None = None
    for x0, y0, x1, y1 in cells:
        if y0 != current_y:
            if cur is not None:
                bands.append(cur)
            cur = (x0, y0, x1, y1)
            current_y = y0
        elif cur is not None and x0 == cur[2] and y1 == cur[3]:
            cur = (cur[0], cur[1], x1, cur[3])
        else:
            bands.append(cur)
            cur = (x0, y0, x1, y1)
    if cur is not None:
        bands.append(cur)

    # 垂直合并：按 y 顺序处理条带，同 x 区间且与上一条 y 相接则向上合并；
    # 多色行交错时通过 last 字典回溯本区间的最近条带，不依赖相邻位置。
    bands = sorted(bands, key=lambda r: (r[1], r[0]))
    merged: list[Rect] = []
    last: dict[tuple[int, int], int] = {}
    for x0, y0, x1, y1 in bands:
        key = (x0, x1)
        prev_index = last.get(key)
        if prev_index is not None and merged[prev_index][3] == y0:
            bx0, by0, _, _ = merged[prev_index]
            merged[prev_index] = (bx0, by0, x1, y1)
            last[key] = prev_index
        else:
            last[key] = len(merged)
            merged.append((x0, y0, x1, y1))

    return sorted(merged)
