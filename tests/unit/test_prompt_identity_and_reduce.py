"""DEV-38 REQ-38-02/03/05 单元测试（先红）。

覆盖：
  1. 紧凑评论格式（无 occurred_at）与 selection_keys 30 条预览保持不变；
  2. prompt_fingerprint / combine_prompt_fingerprints 确定性；
  3. Reduce 不再裁剪 20 个 evidence_keys（移除 _slim_map_output_for_reduce）；
  4. 管线 prompt_info / build_obs_patch 带模板 sha256 与拼装后 assembled_sha256。
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.application import analysis_pipeline as ap
from liveinsight.application.analysis_pipeline import AnalysisPipeline, build_obs_patch
from liveinsight.config import Settings
from liveinsight.domain.model_contract import (
    ModelCallResult,
    QAMapOutput,
    QAMergeOutput,
    QAItem,
)
from liveinsight.domain.prompt_assembler import (
    _format_chunk_comments,
    _format_selection_keys,
    combine_prompt_fingerprints,
    prompt_fingerprint,
)

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class TestPromptFormattingAndFingerprints:
    def test_compact_comments_drop_occurred_at_and_use_array(self):
        text = _format_chunk_comments(
            [
                {"selection_key": "c000001", "content": "尺码合适", "occurred_at": 1730000000.0},
                {"selection_key": "c000002", "content": "价格多少", "occurred_at": 1730000001.0},
            ],
            ["c000001", "c000002"],
        )
        assert "occurred_at" not in text
        assert "selection_key" not in text
        lines = text.splitlines()
        assert lines[0] == '["c000001", "尺码合适"]'
        assert lines[1] == '["c000002", "价格多少"]'

    def test_selection_keys_preview_30_with_remainder_marker(self):
        keys = [f"c{i:06d}" for i in range(40)]
        out = _format_selection_keys(keys)
        assert "c000029" in out
        assert "c000030" not in out
        assert "…(+10)" in out

    def test_prompt_fingerprint_deterministic_and_changes(self):
        fp1 = prompt_fingerprint("提示词A")
        fp2 = prompt_fingerprint("提示词A")
        fp3 = prompt_fingerprint("提示词B")
        assert fp1 == hashlib.sha256("提示词A".encode("utf-8")).hexdigest()
        assert len(fp1) == 64
        assert fp1 == fp2
        assert fp1 != fp3

    def test_combine_prompt_fingerprints_order_independent(self):
        a = prompt_fingerprint("prompt-a")
        b = prompt_fingerprint("prompt-b")
        expected = hashlib.sha256(f"1:{a}\n2:{b}".encode("utf-8")).hexdigest()
        assert combine_prompt_fingerprints({2: b, 1: a}) == expected
        assert combine_prompt_fingerprints({1: a, 2: b}) == expected


class TestReduceNoEvidenceTruncation:
    def test_slim_function_removed(self):
        assert not hasattr(ap, "_slim_map_output_for_reduce")

    @pytest.mark.parametrize("key_count", [20, 50])
    def test_reduce_prompt_keeps_all_evidence_keys_and_records_fingerprints(self, key_count):
        keys = [f"c{i:06d}" for i in range(1, key_count + 1)]
        captured: list[tuple[str, str]] = []

        class _CaptureGateway:
            fake = True

            def call_structured(
                self,
                prompt_text: str,
                output_schema,
                *,
                chunk_no=None,
                chunk_count=None,
                prompt_id=None,
                prompt_version=None,
            ):
                captured.append((prompt_id, prompt_text))
                item = QAItem(
                    question="观众关心什么？",
                    answer_summary="有评论询问相关细节。",
                    evidence_keys=keys,
                    confidence="high",
                )
                if output_schema is QAMapOutput:
                    parsed = QAMapOutput(chunk_id="b1", answers=[item])
                else:
                    parsed = QAMergeOutput(answers=[item])
                return ModelCallResult(
                    success=True,
                    parsed=parsed,
                    error_kind=None,
                    attempts=1,
                    duration_ms=1,
                    model_id="fake",
                    fake=True,
                )

        class _Loader:
            def load(self, prompt_id, version=None):
                return SimpleNamespace(
                    prompt_id=prompt_id,
                    version=8,
                    sha256="ab" * 32,
                    content="{comments_block}\nkeys={selection_keys}" if prompt_id == "qa_map" else "{qa_summaries}",
                )

        pipeline = AnalysisPipeline(
            model_gateway=_CaptureGateway(),
            settings=Settings(project_root=PROJECT_ROOT, analysis_chunk_target=1000),
            prompt_loader=_Loader(),
        )
        comments = [
            {"selection_key": k, "comment_id": k, "content": f"评论{i}", "occurred_at": float(i)}
            for i, k in enumerate(keys)
        ]
        result = pipeline.run_qa_analysis(
            snapshot_id="snp_reduce_keep_20",
            snapshot_comments=comments,
            question="观众关心什么？",
        )
        assert result.success, result.error_detail
        map_prompts = [p for pid, p in captured if pid == "qa_map"]
        reduce_prompts = [p for pid, p in captured if pid == "qa_reduce"]
        assert len(map_prompts) == 1 and len(reduce_prompts) == 1
        # 所有 20 个 evidence_keys 必须完整出现在 Reduce 提示词中
        for k in keys:
            assert k in reduce_prompts[0], f"Reduce 输入丢失证据 key: {k}"

        map_info = result.prompt_info["map"]
        merge_info = result.prompt_info["merge"]
        assert map_info["sha256"] == "ab" * 32  # 模板指纹保留
        assert map_info["assembled_sha256"] == combine_prompt_fingerprints(
            {1: prompt_fingerprint(map_prompts[0])}
        )
        assert merge_info["assembled_sha256"] == prompt_fingerprint(reduce_prompts[0])

        patch = build_obs_patch(result)
        assert patch["prompt_sha256"] == "ab" * 32
        assert patch["prompt_assembled_sha256"] == map_info["assembled_sha256"]
        assert patch["merge_prompt_sha256"] == "ab" * 32
        assert patch["merge_prompt_assembled_sha256"] == merge_info["assembled_sha256"]

    def test_assembled_fingerprint_changes_when_comment_format_changes(self):
        """模板指纹不变，但评论内容改变或格式改变时拼装后指纹必须变化。"""
        class _Loader:
            def load(self, prompt_id, version=None):
                return SimpleNamespace(
                    prompt_id=prompt_id,
                    version=8,
                    sha256="cd" * 32,
                    content="{comments_block}",
                )

        pipeline = AnalysisPipeline(
            model_gateway=FakeModelGateway(),
            settings=Settings(project_root=PROJECT_ROOT),
            prompt_loader=_Loader(),
        )
        template_entry = _Loader().load("qa_map")
        from liveinsight.domain.prompt_assembler import assemble_map_prompt

        # 直接验证拼装函数对同模板不同数据/格式产生不同指纹
        p1 = assemble_map_prompt(
            template=template_entry.content,
            chunk_comments=[{"selection_key": "c1", "content": "a", "occurred_at": 1.0}],
            selection_keys_in_chunk=["c1"],
            snapshot_id="s",
            chunk_index=1,
            chunk_count=1,
        )
        p2 = assemble_map_prompt(
            template=template_entry.content,
            chunk_comments=[{"selection_key": "c1", "content": "b", "occurred_at": 1.0}],
            selection_keys_in_chunk=["c1"],
            snapshot_id="s",
            chunk_index=1,
            chunk_count=1,
        )
        assert prompt_fingerprint(p1) != prompt_fingerprint(p2)
        assert template_entry.sha256 == "cd" * 32  # 模板指纹不变
        assert pipeline is not None
