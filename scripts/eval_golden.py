"""DEV-43 R-43-07：黄金集评估脚本（异步终态轮询 + 隔离装配 + 场景期望断言）。

用法：
  python scripts/eval_golden.py                       # 跑所有场景
  python scripts/eval_golden.py --scenario ok         # 只跑正常场景
  python scripts/eval_golden.py --scenario chunk3_fail --wait-timeout 10
  python scripts/eval_golden.py --output backup/dev-43-eval/golden_results.json

退出码：0 全部场景满足期望；1 任一场景超时/不符期望/构造失败。

设计约束（D-43-5）：
  - SQLite 内存库 + FakeModelGateway 离线跑通全链路（零真实模型调用）
  - 每个场景独立内存库 + 临时报告数据目录（不写真实 data/）
  - 评估专用小分块：69 条 demo → 5 块 × 14 条（1–14/15–28/29–42/43–56/57–69）
  - 真实 PromptLoader 装配（与 app.py 一致，不再使用 fallback 模板）
  - 输出真实 JSON（v2）与逐项 expectations，不虚构指标
"""
from __future__ import annotations

import argparse
import hashlib
import json
import platform
import sys
import tempfile
import time
import uuid
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.pool import StaticPool

from fastapi import FastAPI
from fastapi.testclient import TestClient

# --- 仓储 ---
from liveinsight.adapters.db import models as dbm
from liveinsight.adapters.db.repositories import (
    SqlCommentRepository,
    SqlConclusionRepository,
    SqlCitationRepository,
    SqlImportBatchRepository,
    SqlImportRejectionRepository,
    SqlReportRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
    SqlSessionRepository,
)
from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository

# --- 适配层 ---
from liveinsight.adapters.model_fake import FakeModelGateway
from liveinsight.adapters.prompt_loader import PromptLoader
from liveinsight.config import Settings

# --- 应用服务（按 app.py 构造模式） ---
from liveinsight.application.analysis import AnalysisAppService, AnalysisSettings
from liveinsight.application.analysis_pipeline import AnalysisPipeline
from liveinsight.application.evidence_service import EvidenceService
from liveinsight.application.qa import QAAppService
from liveinsight.application.reports import ReportAppService
from liveinsight.application.runs import RunRecordService

# --- 路由 ---
from liveinsight.api.routes_analyses import (
    router as analyses_router,
    set_analysis_service,
    page_router,
)
from liveinsight.api.routes_demo import router as demo_router
from liveinsight.api.routes_reports import router as reports_router
from liveinsight.api.routes_runs import router as runs_router
from liveinsight.api.routes_sessions import router as sessions_router


PROJECT_ROOT = Path(__file__).resolve().parents[1]
FIXTURES_DIR = PROJECT_ROOT / "tests" / "fixtures" / "golden"

SCENARIO_FIXTURES = {
    "ok": FIXTURES_DIR / "fake_ok.json",
    "chunk3_fail": FIXTURES_DIR / "fake_chunk3_fail.json",
    "schema_error": FIXTURES_DIR / "fake_schema_error.json",
    "empty": FIXTURES_DIR / "fake_empty.json",
}

EVAL_CHUNK_TARGET = 14          # 69 条 → ceil(69/14)=5 块，每块 ceil(69/5)=14 条
EVAL_CHUNK_CAP = 1200
EVAL_CHUNK_MAX = 20
DEFAULT_WAIT_TIMEOUT = 10.0
TERMINAL_STATUSES = ("succeeded", "failed")


# ============================================================
# 构造最小化 app + TestClient（与 app.py 对齐的隔离装配）
# ============================================================

class _PromptCaptureGateway:
    """只包裹真实/假网关，记录每次调用的提示词 SHA-256，供独立重算校验（QA-43-04）。"""

    def __init__(self, inner) -> None:
        self._inner = inner
        self.fake = getattr(inner, "fake", False)
        inner_settings = getattr(inner, "_settings", None)
        if inner_settings is not None:
            self._settings = inner_settings
        self.model_id = getattr(inner, "model_id", "unknown")
        self.calls: list[dict] = []

    def call_structured(self, *args, **kwargs):
        prompt_text = kwargs.get("prompt_text", args[0] if args else "")
        self.calls.append({
            "prompt_id": kwargs.get("prompt_id"),
            "chunk_no": kwargs.get("chunk_no"),
            "sha256": hashlib.sha256(str(prompt_text).encode("utf-8")).hexdigest(),
        })
        return self._inner.call_structured(*args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def _recompute_prompt_fingerprints(calls: list[dict]) -> dict:
    """仅用捕获到的实际提示词文本哈希，独立重算 map 组合指纹与 merge 指纹。"""
    map_hashes: dict[int, str] = {}
    merge_sha = None
    for call in calls:
        if call.get("prompt_id") == "theme_map" and call.get("chunk_no") is not None:
            map_hashes[int(call["chunk_no"])] = str(call["sha256"])
        elif call.get("prompt_id") == "theme_merge":
            merge_sha = str(call["sha256"])
    canonical = "\n".join(f"{no}:{map_hashes[no]}" for no in sorted(map_hashes))
    map_combined = hashlib.sha256(canonical.encode("utf-8")).hexdigest() if map_hashes else None
    return {
        "map_chunk_count": len(map_hashes),
        "map_sha256": map_combined,
        "merge_sha256": merge_sha,
    }


def _build_client(fixture_path: Path, *, data_dir: Path) -> tuple[TestClient, FastAPI]:
    """构造 FastAPI TestClient；内存库 + 临时报告目录 + PromptLoader 真实装配。"""
    engine = sa.create_engine(
        "sqlite://", echo=False,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    dbm.metadata.create_all(engine)

    fake = _PromptCaptureGateway(FakeModelGateway(fixtures_path=fixture_path))

    run_repo = SqlRunRepository(engine)
    snapshot_repo = SqlSnapshotRepository(engine)
    comment_repo = SqlCommentRepository(engine)
    run_chunk_repo = SqlRunChunkRepository(engine)
    conclusion_repo = SqlConclusionRepository(engine)
    citation_repo = SqlCitationRepository(engine)
    report_repo = SqlReportRepository(engine)

    # 报告数据目录指向临时目录；分块参数与评估专用 AnalysisSettings 对齐（都用 14）
    settings = Settings(
        project_root=PROJECT_ROOT,
        data_dir=data_dir,
        analysis_chunk_target=EVAL_CHUNK_TARGET,
        analysis_chunk_cap=EVAL_CHUNK_CAP,
        analysis_chunk_max_count=EVAL_CHUNK_MAX,
    )
    eval_analysis_settings = AnalysisSettings(
        chunk_target=EVAL_CHUNK_TARGET, chunk_cap=EVAL_CHUNK_CAP, chunk_max=EVAL_CHUNK_MAX,
    )
    prompt_loader = PromptLoader(PROJECT_ROOT)
    pipeline = AnalysisPipeline(
        model_gateway=fake, settings=settings, prompt_loader=prompt_loader
    )
    evidence_svc = EvidenceService()

    analysis_svc = AnalysisAppService(
        run_repo=run_repo,
        snapshot_repo=snapshot_repo,
        comment_repo=comment_repo,
        run_chunk_repo=run_chunk_repo,
        conclusion_repo=conclusion_repo,
        citation_repo=citation_repo,
        pipeline=pipeline,
        evidence_svc=evidence_svc,
        settings=eval_analysis_settings,
    )

    qa_svc = QAAppService(
        run_repo=run_repo,
        snapshot_repo=snapshot_repo,
        comment_repo=comment_repo,
        run_chunk_repo=run_chunk_repo,
        conclusion_repo=conclusion_repo,
        citation_repo=citation_repo,
        pipeline=pipeline,
        evidence_svc=evidence_svc,
        settings=eval_analysis_settings,
    )

    report_svc = ReportAppService(
        run_repo=run_repo,
        snapshot_repo=snapshot_repo,
        conclusion_repo=conclusion_repo,
        citation_repo=citation_repo,
        run_chunk_repo=run_chunk_repo,
        report_repo=report_repo,
        data_dir=data_dir,
        templates_dir=PROJECT_ROOT / "src" / "liveinsight" / "web" / "templates" / "reports",
    )

    run_svc = RunRecordService(
        run_repo=run_repo,
        chunk_repo=run_chunk_repo,
        snap_repo=snapshot_repo,
        report_repo=report_repo,
        analysis_app=analysis_svc,
        qa_app=qa_svc,
    )

    app = FastAPI()
    app.state.engine = engine
    app.state.settings = settings
    app.state.analysis_service = analysis_svc
    app.state.qa_service = qa_svc
    app.state.report_service = report_svc
    app.state.run_record_service = run_svc
    app.state.prompt_loader = prompt_loader
    app.state.prompt_capture = fake
    app.state.eval_analysis_settings = eval_analysis_settings
    app.state.templates_dir = (
        PROJECT_ROOT / "src" / "liveinsight" / "web" / "templates"
    )

    set_analysis_service(analysis_svc)

    app.include_router(demo_router)
    app.include_router(analyses_router)
    app.include_router(page_router)
    app.include_router(reports_router)
    app.include_router(runs_router)
    app.include_router(sessions_router)

    return TestClient(app), app


# ============================================================
# 轮询与数据库只读统计
# ============================================================

def poll_terminal(
    client: TestClient, run_id: str, *, wait_timeout: float,
    interval: float = 0.05,
) -> dict:
    """轮询 GET /api/v1/analyses/{run_id} 直到终态或超时；返回终态视图（超时 status=timeout）。"""
    deadline = time.perf_counter() + max(0.0, wait_timeout)
    while True:
        r = client.get(f"/api/v1/analyses/{run_id}")
        if r.status_code == 200:
            data = r.json()
            if data.get("status") in TERMINAL_STATUSES:
                return data
        if time.perf_counter() >= deadline:
            return {"status": "timeout", "run_id": run_id, "_http_status": r.status_code}
        time.sleep(min(interval, max(0.0, deadline - time.perf_counter())))


def _read_db_stats(engine, run_id: str) -> dict:
    """从内存库只读统计结论/引用/块/提示词指纹（不输出评论原文）。"""
    out: dict = {}
    with engine.connect() as conn:
        run_row = conn.execute(
            sa.text(
                "select prompt_id, prompt_version, prompt_sha256, prompt_assembled_sha256, "
                "merge_prompt_id, merge_prompt_version, merge_prompt_sha256, "
                "merge_prompt_assembled_sha256, chunk_count, analyzed_count, total_in_range "
                "from runs where run_id = :rid"
            ),
            {"rid": run_id},
        ).mappings().first()
        out["run"] = dict(run_row) if run_row else {}
        out["conclusions"] = conn.execute(
            sa.text("select count(*) from conclusions where run_id = :rid"), {"rid": run_id}
        ).scalar_one()
        ev_rows = conn.execute(
            sa.text(
                "select evidence_status, count(*) as n from conclusions "
                "where run_id = :rid group by evidence_status"
            ),
            {"rid": run_id},
        ).all()
        out["conclusion_evidence_counts"] = {str(row[0]): int(row[1]) for row in ev_rows}
        cit_rows = conn.execute(
            sa.text(
                "select c.status, count(*) as n from citations c "
                "join conclusions k on k.conclusion_id = c.conclusion_id "
                "where k.run_id = :rid group by c.status"
            ),
            {"rid": run_id},
        ).all()
        out["citation_counts"] = {str(row[0]): int(row[1]) for row in cit_rows}
        chunk_rows = conn.execute(
            sa.text(
                "select chunk_no, status, error_kind, attempts from run_chunks "
                "where run_id = :rid order by chunk_no"
            ),
            {"rid": run_id},
        ).all()
        out["chunks"] = [
            {
                "chunk_no": int(row[0]),
                "status": row[1],
                "error_kind": row[2],
                "attempts": row[3],
            }
            for row in chunk_rows
        ]
    return out


def _prompt_meta(db_stats: dict) -> dict:
    r = db_stats.get("run", {})
    return {
        "map": {
            "prompt_id": r.get("prompt_id"),
            "version": r.get("prompt_version"),
            "sha256": r.get("prompt_sha256"),
            "assembled_sha256": r.get("prompt_assembled_sha256"),
        },
        "merge": {
            "prompt_id": r.get("merge_prompt_id"),
            "version": r.get("merge_prompt_version"),
            "sha256": r.get("merge_prompt_sha256"),
            "assembled_sha256": r.get("merge_prompt_assembled_sha256"),
        },
    }


def _expect(name: str, expected, actual) -> dict:
    passed = actual == expected
    return {"name": name, "expected": expected, "actual": actual, "passed": passed}


def _active_prompts() -> dict:
    loader = PromptLoader(PROJECT_ROOT)
    out = {}
    for pid in ("theme_map", "theme_merge"):
        entry = loader.load(pid)
        out[pid] = {"version": entry.version, "sha256": entry.sha256}
    return out


# ============================================================
# 单场景评估
# ============================================================

def run_scenario(scenario: str, *, wait_timeout: float = DEFAULT_WAIT_TIMEOUT) -> dict:
    fixture_path = SCENARIO_FIXTURES[scenario]
    print(f"\n[{scenario}] fixture={fixture_path.name}", flush=True)

    tmp_dir_obj = tempfile.TemporaryDirectory(prefix=f"li_eval_{scenario}_")
    data_dir = Path(tmp_dir_obj.name)
    result: dict = {"fixture": fixture_path.name}
    try:
        try:
            client, app = _build_client(fixture_path, data_dir=data_dir)
        except Exception as e:  # noqa: BLE001
            result.update({
                "error": f"构造 app 失败: {type(e).__name__}: {str(e)[:200]}",
                "expectations": [_expect("build_app", True, False)],
                "expectation_passed": False,
                "ok_complete": False,
            })
            return result

        try:
            r = client.post("/api/v1/demo/load")
            demo_data = r.json()
            sid = demo_data.get("session_id", "")
            result["demo"] = {
                "http_status": r.status_code,
                "session_id": sid,
                "status": demo_data.get("status", ""),
                "accepted_rows": demo_data.get("accepted_rows", 0),
                "inserted_rows": demo_data.get("inserted_rows", 0),
            }
            if not sid:
                result.update({
                    "error": "demo load 未返回 session_id",
                    "expectations": [_expect("demo_session", True, False)],
                    "expectation_passed": False,
                    "ok_complete": False,
                })
                return result

            t_submit = time.perf_counter()
            r = client.post(
                "/api/v1/analyses/theme",
                json={"session_id": sid, "request_id": f"eval-{scenario}-{uuid.uuid4().hex[:8]}"},
            )
            submit_body = r.json()
            run_id = submit_body.get("run_id", "")
            submit_http = r.status_code
            submit_status = submit_body.get("status", "")

            terminal = {}
            if run_id:
                terminal = poll_terminal(client, run_id, wait_timeout=wait_timeout)
            elapsed_ms = int((time.perf_counter() - t_submit) * 1000)

            db_stats = _read_db_stats(app.state.engine, run_id) if run_id else {
                "run": {}, "conclusions": 0, "conclusion_evidence_counts": {},
                "citation_counts": {}, "chunks": [],
            }
            run_row = db_stats.get("run", {})
            p_meta = _prompt_meta(db_stats)
            recomputed = _recompute_prompt_fingerprints(
                getattr(app.state.prompt_capture, "calls", [])
            )

            reports_info: dict = {}
            terminal_status = terminal.get("status", "timeout" if not terminal else "")
            if terminal_status == "succeeded":
                for fmt in ("html", "markdown"):
                    rpt = client.post(
                        f"/api/v1/reports/{run_id}/export",
                        params={"format": fmt, "force": True},
                    )
                    if rpt.status_code == 200:
                        rdata = rpt.json()
                        reports_info[fmt] = {
                            "generated": True,
                            "report_id": rdata.get("report_id"),
                            "sha256": rdata.get("file_sha256"),
                        }
                    else:
                        reports_info[fmt] = {
                            "generated": False,
                            "http_status": rpt.status_code,
                            "detail": rpt.text[:100],
                        }

            result.update({
                "submit_http_status": submit_http,
                "submit_status": submit_status,
                "run_id": run_id,
                "terminal_status": terminal_status,
                "error_kind": terminal.get("error_kind"),
                "error_stage": terminal.get("error_stage"),
                "duration_ms": terminal.get("duration_ms"),
                "poll_elapsed_ms": elapsed_ms,
                "chunk_count": terminal.get("chunk_count", run_row.get("chunk_count")),
                "analyzed_count": terminal.get("analyzed_count", run_row.get("analyzed_count")),
                "total_in_range": terminal.get("total_in_range", run_row.get("total_in_range")),
                "conclusion_count": db_stats["conclusions"],
                "conclusion_evidence_counts": db_stats["conclusion_evidence_counts"],
                "citation_counts": db_stats["citation_counts"],
                "chunks": db_stats["chunks"],
                "prompt": p_meta,
                "prompt_recompute": recomputed,
                "reports": reports_info,
            })

            expectations: list[dict] = [
                _expect("submit_http_status", True, submit_http in (200, 202)),
                _expect("demo_http_status", True, result["demo"]["http_status"] in (200, 201)),
                _expect("terminal_status", EXPECTED_TERMINAL[scenario], terminal_status),
                _expect("chunk_count", 5, result["chunk_count"]),
                _expect("analyzed_count", 69, result["analyzed_count"]),
            ]
            if scenario == "ok":
                active = _active_prompts()
                expectations.extend([
                    _expect("chunks_all_succeeded", True,
                            len(db_stats["chunks"]) == 5
                            and all(c["status"] == "succeeded" for c in db_stats["chunks"])),
                    _expect("conclusions_positive", True, db_stats["conclusions"] >= 1),
                    _expect("conclusion_evidence_counts_present", True,
                            bool(db_stats["conclusion_evidence_counts"])),
                    _expect("conclusion_evidence_all_valid", True,
                            db_stats["conclusion_evidence_counts"].get("valid", 0) > 0
                            and sum(v for k, v in db_stats["conclusion_evidence_counts"].items()
                                    if k != "valid") == 0
                            and db_stats["conclusion_evidence_counts"].get("valid", 0)
                            == db_stats["conclusions"]),
                    _expect("citation_invalid_zero", 0, db_stats["citation_counts"].get("invalid", 0)),
                    _expect("citation_valid_positive", True, db_stats["citation_counts"].get("valid", 0) > 0),
                    _expect("report_html_generated", True,
                            reports_info.get("html", {}).get("generated") is True),
                    _expect("report_markdown_generated", True,
                            reports_info.get("markdown", {}).get("generated") is True),
                    _expect("prompt_map_fields", True, bool(
                        p_meta["map"]["prompt_id"] and p_meta["map"]["version"]
                        and p_meta["map"]["sha256"] and p_meta["map"]["assembled_sha256"]
                    )),
                    _expect("prompt_merge_fields", True, bool(
                        p_meta["merge"]["prompt_id"] and p_meta["merge"]["version"]
                        and p_meta["merge"]["sha256"] and p_meta["merge"]["assembled_sha256"]
                    )),
                    _expect("prompt_map_active_match", True,
                            p_meta["map"]["prompt_id"] == "theme_map"
                            and str(p_meta["map"]["version"]) == str(active["theme_map"]["version"])
                            and p_meta["map"]["sha256"] == active["theme_map"]["sha256"]),
                    _expect("prompt_merge_active_match", True,
                            p_meta["merge"]["prompt_id"] == "theme_merge"
                            and str(p_meta["merge"]["version"]) == str(active["theme_merge"]["version"])
                            and p_meta["merge"]["sha256"] == active["theme_merge"]["sha256"]),
                    _expect("prompt_map_assembled_recomputed", True,
                            recomputed["map_chunk_count"] == 5
                            and recomputed["map_sha256"] == p_meta["map"]["assembled_sha256"]),
                    _expect("prompt_merge_assembled_recomputed", True,
                            recomputed["merge_sha256"] is not None
                            and recomputed["merge_sha256"] == p_meta["merge"]["assembled_sha256"]),
                ])
            else:
                expectations.extend([
                    _expect("error_kind", "MAP_CHUNK_FAILED", result["error_kind"]),
                    _expect("error_stage", "map", result["error_stage"]),
                    _expect("conclusions_zero", 0, db_stats["conclusions"]),
                    _expect("conclusion_evidence_counts_empty", {},
                            db_stats["conclusion_evidence_counts"]),
                    _expect("reports_not_exported", {}, reports_info),
                    _expect("prompt_map_identity_nonempty", True, bool(
                        p_meta["map"]["prompt_id"] and p_meta["map"]["version"]
                        and p_meta["map"]["sha256"]
                    )),
                ])
                if scenario == "chunk3_fail":
                    chunk_by_no = {c["chunk_no"]: c for c in db_stats["chunks"]}
                    chunk_statuses = {n: chunk_by_no.get(n, {}).get("status") for n in range(1, 6)}
                    expectations.extend([
                        _expect("chunk3_failed", True, chunk_statuses.get(3) == "failed"),
                        _expect("chunk3_only_failed", True, chunk_statuses == {
                            1: "succeeded", 2: "succeeded", 3: "failed",
                            4: "succeeded", 5: "succeeded",
                        }),
                        _expect("chunks_succeeded_1_2_4_5", True, all(
                            chunk_statuses.get(n) == "succeeded" for n in (1, 2, 4, 5)
                        )),
                        _expect("chunks_recorded", 5, len(db_stats["chunks"])),
                    ])

            failed = [e for e in expectations if not e["passed"]]
            result["expectations"] = expectations
            result["expectation_passed"] = not failed
            result["failed_expectations"] = [e["name"] for e in failed]
            result["ok_complete"] = not failed
            print(
                f"  terminal={terminal_status} error_kind={result['error_kind']} "
                f"chunks={len(db_stats['chunks'])} conclusions={db_stats['conclusions']} "
                f"passed={not failed}"
            )
        except Exception as e:  # noqa: BLE001
            result["error"] = f"{type(e).__name__}: {str(e)[:200]}"
            result["expectations"] = [_expect("no_exception", True, False)]
            result["expectation_passed"] = False
            result["ok_complete"] = False
            print(f"  !! EXCEPTION: {type(e).__name__}: {str(e)[:80]}")
    finally:
        tmp_dir_obj.cleanup()
    return result


EXPECTED_TERMINAL = {
    "ok": "succeeded",
    "chunk3_fail": "failed",
    "schema_error": "failed",
    "empty": "failed",
}


# ============================================================
# 主入口
# ============================================================

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="DEV-43 黄金集评估脚本")
    parser.add_argument("--scenario", choices=list(SCENARIO_FIXTURES),
                        help="只跑指定场景（默认全跑）")
    parser.add_argument("--output",
                        default=str(PROJECT_ROOT / "data" / "golden_results.json"),
                        help="JSON 输出路径")
    parser.add_argument("--wait-timeout", type=float, default=DEFAULT_WAIT_TIMEOUT,
                        help="单场景终态轮询超时秒数（默认 10）")
    args = parser.parse_args(argv)

    print("=" * 60)
    print("  LiveInsight 黄金集评估（DEV-43）")
    print(f"  Python {sys.version.split()[0]}  ·  {platform.system()} {platform.release()}")
    print(f"  Project: {PROJECT_ROOT}")
    print("=" * 60)

    scenarios_to_run = [args.scenario] if args.scenario else list(SCENARIO_FIXTURES)
    start_time = time.time()

    results = {
        "version": "v2",
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "project_version": "DEV-43",
        "test_environment": {
            "python": sys.version.split()[0],
            "platform": f"{platform.system()} {platform.release()}",
            "fixtures_dir": str(FIXTURES_DIR),
            "fake_model": True,
            "prompt_loader_root": str(PROJECT_ROOT),
            "chunk_target": EVAL_CHUNK_TARGET,
            "wait_timeout": args.wait_timeout,
        },
        "scenarios": {},
        "limits_and_known_issues": [
            "假模型输出固定文本，与真实模型主题分布不同",
            "评估隔离小分块 chunk_target=14：69 条 demo 稳定分为 5 块 × 14 条",
            "chunk3_fail 缺 chunk 3（块 1、2、4、5 有响应）",
            "empty fixture {} → FakeModelGateway 返回 UNKNOWN，映射为 MAP_CHUNK_FAILED",
            "schema_error 故意把 theme_id 改成 int 触发 Pydantic 校验失败",
            "DEV-44（QA-43-02 修复）：块级状态按实际模型调用结果落库，chunk3_fail 的块 1/2/4/5 为 succeeded、"
            "块 3 为 failed，整次 run 仍按 MAP_CHUNK_FAILED 终态失败且不执行 Reduce",
        ],
    }

    for sc in scenarios_to_run:
        results["scenarios"][sc] = run_scenario(sc, wait_timeout=args.wait_timeout)

    elapsed = time.time() - start_time
    results["elapsed_sec"] = round(elapsed, 1)
    ok_count = sum(1 for r in results["scenarios"].values() if r.get("ok_complete"))
    all_passed = ok_count == len(scenarios_to_run)
    results["ok_complete"] = all_passed
    results["all_passed"] = all_passed
    failed_expectations = {
        sc: r.get("failed_expectations", [])
        for sc, r in results["scenarios"].items()
        if r.get("failed_expectations")
    }
    results["failed_expectations"] = failed_expectations

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("\n" + "=" * 60)
    print(f"  评估完成：{ok_count}/{len(scenarios_to_run)} 场景满足期望")
    print(f"  总耗时：{elapsed:.1f}s")
    print(f"  结果文件：{out_path}")
    if failed_expectations:
        print("  未满足期望：")
        for sc, names in failed_expectations.items():
            print(f"    - {sc}: {', '.join(names)}")
    print("=" * 60)
    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
