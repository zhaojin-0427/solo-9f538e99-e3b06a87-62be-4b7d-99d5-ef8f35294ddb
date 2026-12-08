"""分色算法单元测试。"""

from __future__ import annotations

from app.separation import Layer, region_hash, separate


def test_overprint_keeps_under_ink():
    # 底层红 0..10，上层蓝叠印 5..8 → 重叠区红+蓝两墨共存。
    layers = [
        Layer(0, 0, 10, 10, "red", knockout=False),
        Layer(5, 0, 8, 10, "blue", knockout=False),
    ]
    result = separate(layers)
    assert result["red"] == [(0, 0, 10, 10)]
    assert result["blue"] == [(5, 0, 8, 10)]


def test_knockout_clears_under_colors():
    # 底层红、绿叠印；上层黄挖空 → 挖空区内红绿墨全清，只留黄。
    layers = [
        Layer(0, 0, 10, 10, "red", knockout=False),
        Layer(2, 2, 8, 8, "green", knockout=False),
        Layer(4, 0, 6, 10, "yellow", knockout=True),
    ]
    result = separate(layers)
    # 红色被中间竖条挖空，分成左右两块。
    assert result["red"] == [(0, 0, 4, 10), (6, 0, 10, 10)]
    # 绿色只在挖空竖条之外留存（x 4..6 内被清）。
    assert result["green"] == [(2, 2, 4, 8), (6, 2, 8, 8)]
    assert result["yellow"] == [(4, 0, 6, 10)]
    _assert_disjoint(result)


def test_knockout_only_clears_inside_rectangle():
    layers = [
        Layer(0, 0, 10, 10, "red", knockout=False),
        Layer(5, 5, 8, 8, "red", knockout=True),
    ]
    result = separate(layers)
    # 同色挖空：挖空后重新上本色，整版红色仍然连续。
    assert result["red"] == [(0, 0, 10, 10)]


def test_vertical_band_merge():
    # 两个上下相邻同色矩形应合并为一个矩形。
    layers = [
        Layer(0, 0, 5, 5, "black", knockout=False),
        Layer(0, 5, 5, 10, "black", knockout=False),
    ]
    result = separate(layers)
    assert result["black"] == [(0, 0, 5, 10)]


def test_merging_touching_grids_keeps_disjoint():
    layers = [
        Layer(0, 0, 4, 4, "a", knockout=False),
        Layer(4, 0, 8, 4, "b", knockout=False),
        Layer(0, 4, 8, 8, "a", knockout=True),
    ]
    result = separate(layers)
    _assert_disjoint(result)
    # a 的墨区：下排整行 + 上排左半，L 形由两个互不重叠矩形表示。
    assert result["a"] == [(0, 0, 4, 4), (0, 4, 8, 8)]
    assert result["b"] == [(4, 0, 8, 4)]


def test_empty_submission():
    assert separate([]) == {}


def test_region_hash_stable_and_order_independent():
    h1 = region_hash([(0, 0, 1, 1), (2, 2, 3, 3)])
    h2 = region_hash([(2, 2, 3, 3), (0, 0, 1, 1)])
    assert h1 == h2
    assert region_hash([(0, 0, 1, 2)]) != h1


def test_partial_overlap_grid_splits_correctly():
    layers = [
        Layer(0, 0, 10, 10, "cyan", knockout=False),
        Layer(5, 5, 15, 15, "magenta", knockout=True),
    ]
    result = separate(layers)
    _assert_disjoint(result)
    # 品红挖空区含部分青版外区域；青版被挖掉 5..10 x 5..10。
    assert result["magenta"] == [(5, 5, 15, 15)]
    assert result["cyan"] == [
        (0, 0, 10, 5),
        (0, 5, 5, 10),
    ]


def test_separated_bands_do_not_merge_across_gap():
    # 同 x 区间存在上下两个分离条带（中间隔着其他色），不能跨间隙合并。
    layers = [
        Layer(0, 0, 5, 4, "a", knockout=False),
        Layer(0, 4, 5, 6, "b", knockout=True),
        Layer(0, 6, 5, 10, "a", knockout=False),
    ]
    result = separate(layers)
    assert result["a"] == [(0, 0, 5, 4), (0, 6, 5, 10)]
    assert result["b"] == [(0, 4, 5, 6)]
    _assert_disjoint(result)


def _assert_disjoint(result):
    for color, rects in result.items():
        for i, a in enumerate(rects):
            for b in rects[i + 1 :]:
                assert not _intersects(a, b), f"{color} 版矩形重叠: {a} vs {b}"


def _intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]
