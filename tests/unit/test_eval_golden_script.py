"""DEV-43 R-43-07：eval_golden 脚本 / 夹具 / 提示词指纹 / 超时与退出码测试。"""
from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = ROOT / "scripts" / "eval_golden.py"
GOLDEN = ROOT / "tests" / "fixtures" / "golden"


def _load_script():
    spec = importlib.util.spec_from_file_location("eval_golden_dev43", SCRIPT_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _key_no(k: str) -> int:
    m = re.fullmatch(r"c(\d{6})", k)
    assert m, k
    return int(m.group(1))


class TestGoldenFixturesStatic:
    RANGES = {"1": (1, 14), "2": (15, 28), "3": (29, 42), "4": (43, 56), "5": (57, 69)}

    @pytest.mark.parametrize("name", ["fake_ok.json", "fake_chunk3_fail.json", "fake_schema_error.json"])
    def test_all_evidence_keys_within_69_and_chunk_ranges(self, name):
        doc = json.loads((GOLDEN / name).read_text(encoding="utf-8"))
        for chunk_key, chunk in (doc.get("theme_map") or {}).items():
            lo, hi = self.RANGES[chunk_key]
            for theme in chunk.get("themes", []):
                for ek in theme.get("evidence_keys", []):
                    n = _key_no(ek)
                    assert lo <= n <= hi, (name, chunk_key, ek)
        for section in ("theme_merge", "qa_map", "qa_reduce"):
            for block in (doc.get(section) or {}).values():
                items = list(block.get("themes", []) or []) + list(block.get("answers", []) or [])
                for item in items:
                    for ek in item.get("evidence_keys", []):
                        assert 1 <= _key_no(ek) <= 69, (name, section, ek)

    def test_chunk_sets(self):
        ok = json.loads((GOLDEN / "fake_ok.json").read_text(encoding="utf-8"))
        fail = json.loads((GOLDEN / "fake_chunk3_fail.json").read_text(encoding="utf-8"))
        assert set(ok["theme_map"].keys()) == {"1", "2", "3", "4", "5"}
        assert set(ok["qa_map"].keys()) == {"1", "2", "3", "4", "5"}
        assert set(fail["theme_map"].keys()) == {"1", "2", "4", "5"}
        assert set(fail["qa_map"].keys()) == {"1", "2", "4", "5"}
        assert fail["theme_merge"] == {}
        assert "chunk 3" in fail["_meta"]["description"]

    def test_schema_error_keeps_int_theme_id_and_empty_is_minimal(self):
        se = json.loads((GOLDEN / "fake_schema_error.json").read_text(encoding="utf-8"))
        assert isinstance(se["theme_map"]["1"]["themes"][0]["theme_id"], int)
        empty = json.loads((GOLDEN / "fake_empty.json").read_text(encoding="utf-8"))
        assert "theme_map" not in empty


class TestEvalGoldenAssemblyAndScenarios:
    def test_build_client_isolated_prompt_loader_and_chunk_settings(self, tmp_path):
        script = _load_script()
        data_dir = tmp_path / "eval_data"
        data_dir.mkdir()
        client, app = script._build_client(script.SCENARIO_FIXTURES["ok"], data_dir=data_dir)
        settings = app.state.settings
        assert settings.data_dir == data_dir.resolve()
        assert settings.analysis_chunk_target == 14
        assert app.state.eval_analysis_settings.chunk_target == 14
        pipeline = app.state.analysis_service._pipeline
        assert pipeline._prompt_loader is not None
        assert pipeline._prompt_loader._root == ROOT.resolve()
        entry = pipeline._prompt_loader.load("theme_map")
        assert entry.version and entry.sha256
        assert app.state.report_service._data_dir == data_dir.resolve()

    def test_ok_scenario_terminal_fingerprint_and_reports(self, tmp_path):
        script = _load_script()
        real_reports = ROOT / "data" / "reports"
        before = sorted(p.name for p in real_reports.iterdir()) if real_reports.exists() else None
        res = script.run_scenario("ok", wait_timeout=10.0)
        assert res["expectation_passed"] is True, res.get("failed_expectations")
        assert res["terminal_status"] == "succeeded"
        assert res["chunk_count"] == 5 and res["analyzed_count"] == 69
        assert res["conclusion_count"] >= 1
        # QA-43-01：结论证据状态计数必须进入报告，且 ok 场景全部 valid
        assert res["conclusion_evidence_counts"] == {"valid": res["conclusion_count"]}
        assert "conclusion_evidence_all_valid" in {
            e["name"] for e in res["expectations"] if e["passed"]
        }
        assert res["citation_counts"].get("invalid", 0) == 0
        assert res["citation_counts"].get("valid", 0) > 0
        assert len(res["chunks"]) == 5 and all(c["status"] == "succeeded" for c in res["chunks"])
        assert res["reports"]["html"]["generated"] is True
        assert res["reports"]["markdown"]["generated"] is True
        active = script._active_prompts()
        assert str(res["prompt"]["map"]["version"]) == str(active["theme_map"]["version"])
        assert res["prompt"]["map"]["sha256"] == active["theme_map"]["sha256"]
        assert res["prompt"]["merge"]["sha256"] == active["theme_merge"]["sha256"]
        assert res["prompt"]["map"]["assembled_sha256"]
        assert res["prompt"]["merge"]["assembled_sha256"]
        # QA-43-04：用捕获的实际提示词文本哈希独立重算，必须与运行记录一致
        recomputed = res["prompt_recompute"]
        assert recomputed["map_chunk_count"] == 5
        assert recomputed["map_sha256"] == res["prompt"]["map"]["assembled_sha256"]
        assert recomputed["merge_sha256"] == res["prompt"]["merge"]["assembled_sha256"]
        passed_names = {e["name"] for e in res["expectations"] if e["passed"]}
        assert {"prompt_map_assembled_recomputed", "prompt_merge_assembled_recomputed"} <= passed_names
        after = sorted(p.name for p in real_reports.iterdir()) if real_reports.exists() else None
        assert after == before, "评估运行不得写入真实 data/reports"

    @pytest.mark.parametrize("scenario", ["chunk3_fail", "schema_error", "empty"])
    def test_failed_scenarios_zero_conclusions_and_map_chunk_failed(self, scenario):
        script = _load_script()
        res = script.run_scenario(scenario, wait_timeout=10.0)
        assert res["expectation_passed"] is True, res.get("failed_expectations")
        assert res["terminal_status"] == "failed"
        assert res["error_kind"] == "MAP_CHUNK_FAILED"
        assert res["error_stage"] == "map"
        assert res["conclusion_count"] == 0
        assert res["conclusion_evidence_counts"] == {}
        assert "conclusion_evidence_counts_empty" in {
            e["name"] for e in res["expectations"] if e["passed"]
        }
        assert res["reports"] == {}
        assert len(res["chunks"]) == 5
        if scenario == "chunk3_fail":
            by_no = {c["chunk_no"]: c for c in res["chunks"]}
            assert [by_no[n]["status"] for n in (1, 2, 4, 5)] == ["succeeded"] * 4
            assert [by_no[n]["error_kind"] for n in (1, 2, 4, 5)] == [None] * 4
            assert by_no[3]["status"] == "failed"
            assert by_no[3]["error_kind"] == "MODEL_UNKNOWN_ERROR"
            passed_names = {e["name"] for e in res["expectations"] if e["passed"]}
            assert {"chunk3_only_failed", "chunks_succeeded_1_2_4_5"} <= passed_names

    def test_timeout_is_reported_not_crash(self, tmp_path, monkeypatch):
        script = _load_script()
        monkeypatch.setattr(script, "poll_terminal", lambda *a, **k: {"status": "timeout"})
        res = script.run_scenario("ok", wait_timeout=0.01)
        assert res["terminal_status"] == "timeout"
        assert res["expectation_passed"] is False
        assert res["ok_complete"] is False
        assert "terminal_status" in res["failed_expectations"]

    def test_poll_terminal_timeout_direct(self):
        script = _load_script()

        class _Resp:
            status_code = 200
            def json(self):
                return {"status": "running", "run_id": "run_x"}

        class _Client:
            def get(self, url):
                return _Resp()

        out = script.poll_terminal(_Client(), "run_x", wait_timeout=0.05, interval=0.01)
        assert out["status"] == "timeout"

    def test_cli_exit_code_and_output_contract(self, tmp_path):
        script = _load_script()
        out = tmp_path / "golden.json"
        rc = script.main(["--scenario", "ok", "--output", str(out), "--wait-timeout", "5"])
        assert rc == 0
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["version"] == "v2"
        assert data["all_passed"] is True and data["ok_complete"] is True
        assert data["test_environment"]["chunk_target"] == 14
        sc = data["scenarios"]["ok"]
        assert sc["expectations"] and all(e["passed"] for e in sc["expectations"])
        assert data["failed_expectations"] == {}

    def test_cli_exit_1_when_expectation_fails(self, tmp_path, monkeypatch):
        script = _load_script()
        monkeypatch.setattr(script, "poll_terminal", lambda *a, **k: {"status": "timeout"})
        out = tmp_path / "golden_fail.json"
        rc = script.main(["--scenario", "ok", "--output", str(out)])
        assert rc == 1
        data = json.loads(out.read_text(encoding="utf-8"))
        assert data["all_passed"] is False
        assert data["failed_expectations"]
