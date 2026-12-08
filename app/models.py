"""请求/响应 Pydantic 模型。"""

from __future__ import annotations

from typing import Annotated, Any

from pydantic import BaseModel, BeforeValidator, Field, field_validator

from .coords import CoordinateError, normalize_coord


def _validate_coordinate(value: Any) -> int:
    """坐标校验/规范化：整数写法（含 4.0、4e0 等整值数字）照收，非整数 422。"""
    try:
        return normalize_coord(value)
    except CoordinateError as exc:
        # Pydantic 会把 ValueError 转成标准 422 校验错误。
        raise ValueError(str(exc)) from exc


# 任意精度整数坐标：BeforeValidator 在 Pydantic 内置 int 校验之前运行，
# 因此 Decimal / 整值 float 等精确或兼容输入都会先规范化为 int。
Coordinate = Annotated[int, BeforeValidator(_validate_coordinate)]


class LayerIn(BaseModel):
    """单个轴对齐矩形图层，提交顺序即从底到顶的叠放顺序。"""

    x0: Coordinate = Field(..., description="矩形左边界（整数坐标，含；接受 4 / 4.0 / 4e0 等整值写法）")
    y0: Coordinate = Field(..., description="矩形下边界（整数坐标，含）")
    x1: Coordinate = Field(..., description="矩形右边界（整数坐标，不含；可超出 64 位）")
    y1: Coordinate = Field(..., description="矩形上边界（整数坐标，不含；可超出 64 位）")
    color: str = Field(..., description="专色名称，同一名称视为同一色版")
    knockout: bool = Field(..., description="true=挖空（清掉矩形内下层各色墨再上本色）；false=叠印")

    @field_validator("color")
    @classmethod
    def _color_not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("color 不能为空")
        return value


class ManuscriptIn(BaseModel):
    """改稿提交：一稿至多 80 个矩形图层。"""

    layers: list[LayerIn] = Field(..., max_length=80)

    @field_validator("layers")
    @classmethod
    def _valid_rects(cls, layers: list[LayerIn]) -> list[LayerIn]:
        for index, layer in enumerate(layers):
            if layer.x0 >= layer.x1 or layer.y0 >= layer.y1:
                raise ValueError(f"第 {index} 层矩形无效：须满足 x0 < x1 且 y0 < y1")
        return layers


class PlateOut(BaseModel):
    """单个色版结果。"""

    color: str
    rects: list[list[int]] = Field(..., description="互不重叠的着墨矩形 [x0, y0, x1, y1]，精确 JSON 整数")
    region_hash: str = Field(..., description="墨区指纹：同指纹即墨区完全相同")
    reused: bool = Field(..., description="是否沿用最近签过的版")
    source_signoff_id: int | None = Field(None, description="沿用/比对所依据的签样 ID")
    source_manuscript_id: int | None = Field(None, description="该签样对应的打样稿号")


class ManuscriptOut(BaseModel):
    manuscript_id: int
    layer_count: int
    created_at: str


class ManuscriptDetailOut(ManuscriptOut):
    layers: list[LayerIn]


class PlatesOut(BaseModel):
    manuscript_id: int
    plates: list[PlateOut]


class SignoffIn(BaseModel):
    """工人签样：凭打样稿号 + 墨色签样，可与改稿同时提交。"""

    proof_manuscript_id: int = Field(..., gt=0, description="打样稿号")
    color: str
    worker: str

    @field_validator("color", "worker")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("字段不能为空")
        return value


class SignoffOut(BaseModel):
    signoff_id: int
    proof_manuscript_id: int
    color: str
    worker: str
    status: str = Field(..., description="approved=入账；returned=退回（保留原签样）")
    reason: str
    region_hash: str | None
    previous_signoff_id: int | None
    created_at: str
