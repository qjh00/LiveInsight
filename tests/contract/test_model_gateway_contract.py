"""ModelGateway 协议契约测试（真实冒烟暴露的集成缝隙回归，2026-12-10）。

背景：RealModelGateway.call_structured 签名偏离 ports/model_gateway.py 协议
（缺 chunk_count/prompt_version），管线按协议关键字传参 → 真实调用必抛 TypeError，
又被块级裸 except 吞成 UNKNOWN 黑盒；Fake/Http 与协议一致，故假模型测试全绿拦不住。

用例 1：三个网关实现必须接受协议规定的调用形态（签名契约）。
用例 2：块级异常必须保留异常类型与信息（不再裸吞）。
"""
from __future__ import annotations

import pytest
from pydantic import BaseModel

from tests.conftest import make_settings


# ============================================================
# 用例 1：签名契约
# ============================================================

PROTOCOL_CALL_KWARGS = {
    "chunk_no": 1,
    "chunk_count": 2,
    "prompt_id": "theme_map",
    "prompt_version": 1,
}


@pytest.mark.parametrize("gw_path", [
    "liveinsight.adapters.model_fake:FakeModelGateway",
    "liveinsight.adapters.model_http:HttpModelGateway",
    "liveinsight.adapters.model_real:RealModelGateway",
])
def test_call_structured_accepts_protocol_shape(gw_path):
    """协议约定关键字调用形态，任何实现不得缺参数（否则真实装配 TypeError）。"""
    from inspect import signature

    mod_name, cls_name = gw_path.split(":")
    mod = __import__(mod_name, fromlist=[cls_name])
    gw_cls = getattr(mod, cls_name)

    sig = signature(gw_cls.call_structured)
    try:
        sig.bind(
            None, prompt_text="x", output_schema=BaseModel, **PROTOCOL_CALL_KWARGS
        )
    except TypeError as exc:
        pytest.fail(f"{cls_name}.call_structured 与 ModelGateway 协议签名不一致: {exc}")


# ============================================================
# 用例 2：异常细节保留
# ============================================================

class RaisingGateway:
    """调用即抛 TypeError 的桩网关（模拟签名错位/内部缺陷场景）。"""

    fake = False
    _model_id = "stub"

    def call_structured(self, prompt_text, output_schema, *, chunk_no=None,
                        chunk_count=None, prompt_id=None, prompt_version=None):
        raise TypeError("got an unexpected keyword argument 'chunk_count'")


def _mini_comments() -> list[dict]:
    return [
        {"selection_key": "c000001", "content": "尺码偏小建议拍大一码",
         "occurred_at": 1700000000.0, "nickname": "甲"},
        {"selection_key": "c000002", "content": "发货有点慢等了五天",
         "occurred_at": 1700000010.0, "nickname": "乙"},
    ]


def test_map_chunk_preserves_exception_detail(tmp_path):
    """块级异常不得裸吞：error_detail 必须含异常类型与信息，供定位根因。"""
    from liveinsight.application.analysis_pipeline import AnalysisPipeline

    settings = make_settings(tmp_path)
    pipeline = AnalysisPipeline(
        model_gateway=RaisingGateway(), settings=settings, prompt_loader=None
    )
    result = pipeline.run_theme_analysis(
        "snap_contract_01", _mini_comments(), run_id=None, run_chunk_repo=None
    )
    assert result.success is False
    assert result.error_detail, "块级异常必须保留 error_detail，不得为空"
    assert "TypeError" in result.error_detail, (
        f"error_detail 应含异常类型，实际: {result.error_detail}"
    )
