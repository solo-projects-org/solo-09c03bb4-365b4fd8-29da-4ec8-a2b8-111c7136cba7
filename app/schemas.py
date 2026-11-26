"""请求 / 响应用到的 Pydantic 模型与输入归一化。"""
from __future__ import annotations

import math
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

Kind = Literal["original", "retest"]

# 允许直接传中文“原测 / 复测”
KIND_INPUT_ALIASES = {
    "original": "original",
    "原测": "original",
    "retest": "retest",
    "复测": "retest",
}


def _strict_int(v: object) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise ValueError("必须是整数（厘米），不接受小数或布尔值")
    return v


class ArchiveIn(BaseModel):
    hole_code: str = Field(default="ZK-001", min_length=1, max_length=64)
    indicator_code: str = Field(default="Au", min_length=1, max_length=32)
    total_depth_m: int = Field(..., description="整米孔深，单位：米，正整数")

    @field_validator("hole_code", "indicator_code")
    @classmethod
    def _strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("不能为空")
        return v

    @field_validator("total_depth_m", mode="before")
    @classmethod
    def _depth_int(cls, v: object) -> int:
        v = _strict_int(v)
        if v <= 0:
            raise ValueError("total_depth_m 必须为正整数")
        return v


class AssayIn(BaseModel):
    """新增化验。深度为整数厘米，[start_cm, end_cm)。"""

    seg_no: str = Field(..., min_length=1, max_length=64, description="样段号")
    start_cm: int
    end_cm: int
    grade: float = Field(..., description="品位（任意有限数值，不限制正负）")
    kind: Kind

    @field_validator("seg_no")
    @classmethod
    def _seg_strip(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("样段号不能为空")
        return v

    @field_validator("start_cm", "end_cm", mode="before")
    @classmethod
    def _cm_int(cls, v: object) -> int:
        return _strict_int(v)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind_alias(cls, v: object) -> object:
        if isinstance(v, str):
            key = v.strip()
            mapped = KIND_INPUT_ALIASES.get(key) or KIND_INPUT_ALIASES.get(key.lower())
            if mapped:
                return mapped
        return v

    @field_validator("grade")
    @classmethod
    def _grade_finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("grade 必须是有限数值")
        return v

    @model_validator(mode="after")
    def _check_range(self) -> "AssayIn":
        if self.start_cm < 0:
            raise ValueError("start_cm 不能为负")
        if self.start_cm >= self.end_cm:
            raise ValueError("必须满足 start_cm < end_cm（含起不含止）")
        return self


class AssayCorrectionIn(BaseModel):
    """更正：所有字段均可只传需要修改的部分。"""

    start_cm: int | None = None
    end_cm: int | None = None
    grade: float | None = None
    kind: Kind | None = None

    @field_validator("start_cm", "end_cm", mode="before")
    @classmethod
    def _cm_int(cls, v: object) -> int | None:
        if v is None:
            return None
        return _strict_int(v)

    @field_validator("kind", mode="before")
    @classmethod
    def _kind_alias(cls, v: object) -> object:
        if isinstance(v, str):
            key = v.strip()
            mapped = KIND_INPUT_ALIASES.get(key) or KIND_INPUT_ALIASES.get(key.lower())
            if mapped:
                return mapped
        return v

    @field_validator("grade")
    @classmethod
    def _grade_finite(cls, v: float | None) -> float | None:
        if v is not None and not math.isfinite(v):
            raise ValueError("grade 必须是有限数值")
        return v

    @model_validator(mode="after")
    def _check_range(self) -> "AssayCorrectionIn":
        if self.start_cm is not None and self.start_cm < 0:
            raise ValueError("start_cm 不能为负")
        if (
            self.start_cm is not None
            and self.end_cm is not None
            and self.start_cm >= self.end_cm
        ):
            raise ValueError("必须满足 start_cm < end_cm（含起不含止）")
        return self


class CancelIn(BaseModel):
    reason: str | None = Field(default=None, max_length=500)


class ConfirmIn(BaseModel):
    version: int = Field(..., description="确认处理的版号；必须等于该米当前待处理版号")

    @field_validator("version", mode="before")
    @classmethod
    def _version_int(cls, v: object) -> int:
        return _strict_int(v)


class MinGradeIn(BaseModel):
    """高品位段划分下限：品位 >= min_grade 的相邻出数米连成一段。"""

    min_grade: float = Field(..., description="品位下限（有限数值，可正可负）")

    @field_validator("min_grade", mode="before")
    @classmethod
    def _number_only(cls, v: object) -> float:
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ValueError("min_grade 必须是数值，不接受字符串或布尔值")
        value = float(v)
        if not math.isfinite(value):
            raise ValueError("min_grade 必须是有限数值")
        return value
