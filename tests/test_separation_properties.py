"""分色性质测试：在小网格上全枚举图层组合，校验墨区正确性与矩形互不重叠。"""

from __future__ import annotations

import itertools

from app.separation import Layer, region_hash, separate

GRID = 4  # 4x4 单位网格，坐标 0..4


def _reference_ink(layers):
    """直接逐网格按规则模拟，作为参考实现。"""
    expected: dict[str, set[tuple[int, int]]] = {}
    for gx in range(GRID):
        for gy in range(GRID):
            inks: set[str] = set()
            for layer in layers:
                if (
                    layer.x0 <= gx < layer.x1
                    and layer.y0 <= gy < layer.y1
                ):
                    if layer.knockout:
                        inks.clear()
                    inks.add(layer.color)
            for color in inks:
                expected.setdefault(color, set()).add((gx, gy))
    return expected


def test_all_layer_combinations_on_small_grid():
    # 取一批有代表性的图层（整版、半版、角块、条带），全枚举叠放组合。
    candidates = [
        Layer(0, 0, 4, 4, "a", False),
        Layer(0, 0, 2, 4, "b", False),
        Layer(2, 0, 4, 4, "a", True),
        Layer(1, 1, 3, 3, "c", True),
        Layer(0, 2, 4, 4, "b", True),
    ]
    checked = 0
    for r in range(1, len(candidates) + 1):
        for combo in itertools.combinations(candidates, r):
            result = separate(list(combo))
            expected = _reference_ink(combo)

            assert set(result) == set(expected)
            for color, rects in result.items():
                # 1) 同版矩形互不重叠。
                for i, a in enumerate(rects):
                    for b in rects[i + 1:]:
                        assert not (
                            a[0] < b[2] and b[0] < a[2]
                            and a[1] < b[3] and b[1] < a[3]
                        ), f"{color} 矩形重叠: {a} {b}"
                # 2) 矩形覆盖的单位格集合与参考实现完全一致。
                covered: set[tuple[int, int]] = set()
                for x0, y0, x1, y1 in rects:
                    for gx in range(x0, x1):
                        for gy in range(y0, y1):
                            assert (gx, gy) not in covered
                            covered.add((gx, gy))
                assert covered == expected[color]
            checked += 1
    assert checked > 20


def test_hash_distinguishes_distinct_regions():
    h1 = region_hash([(0, 0, 1, 1)])
    h2 = region_hash([(0, 0, 1, 1), (1, 1, 2, 2)])
    h3 = region_hash([(1, 1, 2, 2), (0, 0, 1, 1)])
    assert h1 != h2
    assert h2 == h3
