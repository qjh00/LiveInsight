"""FastAPI 应用工厂：挂载路由、生命周期、统一异常处理、启动就绪检查。

create_app 是唯一构造入口；启动就绪检查在构造阶段执行，
任一失败则直接抛错，不返回可用的 app 对象（不进入半初始化状态）。
"""
from __future__ import annotations

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from liveinsight import __version__

from .api.middleware import APIKeyMiddleware, ApiAuditMiddleware, SecurityMiddleware
from .api.routes_analyses import router as analyses_router
from .api.routes_comments import router as comments_router
from .api.routes_demo import router as demo_router
from .api.routes_health import router as health_router
from .api.routes_imports import router as imports_router
from .api.routes_qa import router as qa_router
from .api.routes_reports import router as reports_router
from .api.routes_runs import router as runs_router
from .api.routes_data import router as data_router
from .api.routes_tasks import router as tasks_router
from .api.routes_sessions import router as sessions_router
from .api.routes_action_items import router as action_items_router
from .config import Settings, get_settings
from .errors import AppError, register_exception_handlers
from .logging import configure_logging
from .runtime import MigrationCheck, run_startup_checks


def create_app(
    settings: Settings | None = None,
    migration_check: MigrationCheck | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings)
    logger = logging.getLogger("liveinsight")

    # fail-closed：非回环绑定必须显式配置 allow_non_loopback=true
    if not settings.binding_is_loopback() and not settings.allow_non_loopback:
        raise AppError(
            "STARTUP_NON_LOOPBACK_FORBIDDEN",
            f"拒绝绑定非回环地址 {settings.host!r}：非回环绑定需显式设置 LIVEINSIGHT_ALLOW_NON_LOOPBACK=true",
            stage="startup",
            next_action="如需局域网/外网访问，请显式配置 allow_non_loopback；默认只绑定 127.0.0.1",
            status_code=503,
        )

    # 启动就绪检查：目录可写 / 数据库可打开 / 迁移版本匹配
    checks = run_startup_checks(settings, migration_check)
    logger.info(
        "启动就绪检查通过",
        extra={"checks": [c.name for c in checks], "env": settings.env},
    )

    # 方案 A+B：生成一次性启动令牌（仅存内存，重启即失效）
    from liveinsight.adapters.security.token import generate_token

    boot_token = generate_token()

    # 额外：如果设置了 LITEINSIGHT_BOOT_TOKEN_FILE，把 token 写进去
    # （供 Playwright / e2e 测试的 subprocess 父进程读取，绕过 stdout buffering）
    _token_file = os.environ.get("LITEINSIGHT_BOOT_TOKEN_FILE")
    if _token_file:
        try:
            Path(_token_file).write_text(boot_token, encoding="utf-8")
        except OSError:
            pass  # 非关键，失败就静默跳过

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # 预留挂载点：P1 多用户时在这里初始化认证器；当前 MVP 仅打印令牌
        # DEV-29 S3：飞书长连接渠道随应用启停（凭证齐全且非测试环境才启动）
        _start_im_channels(app, settings, _force_fake, logger)
        yield

    app = FastAPI(title="LiveInsight", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.startup_checks = checks
    app.state.boot_token = boot_token
    app.state.collection_enabled = settings.allow_real_collection

    # DEV-04: 数据库引擎挂到 app.state，路由层按需从 engine 构造仓储实例
    from liveinsight.adapters.db.engine import create_engine as _make_engine

    app.state.engine = _make_engine(settings)

    # DEV-47 R-47-03：启动时清理无主历史 processing 批次（服务重启后内存中必无活跃采集器）
    try:
        from liveinsight.adapters.db.repositories import SqlImportBatchRepository

        stale_count = SqlImportBatchRepository(app.state.engine).fail_stale_processing()
        if stale_count:
            logger.warning("启动清理：%d 个历史采集中断批次已标记为失败", stale_count)
    except Exception:
        logger.exception("启动清理历史采集中断批次失败")

    register_exception_handlers(app)
    app.include_router(health_router)
    app.include_router(sessions_router)
    app.include_router(action_items_router)
    app.include_router(imports_router)
    app.include_router(demo_router)
    app.include_router(comments_router)
    app.include_router(analyses_router)
    app.include_router(qa_router)
    app.include_router(reports_router)
    app.include_router(runs_router)
    app.include_router(data_router)
    app.include_router(tasks_router)

    # T3: 关键词与轻量趋势服务 + 路由（纯读，不调模型，不建 run）
    from liveinsight.application.keywords import KeywordsAppService
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlSessionRepository,
    )
    from .api.routes_keywords import router as keywords_router, set_keywords_service

    _keywords_svc = KeywordsAppService(
        comment_repo=SqlCommentRepository(app.state.engine),
        session_repo=SqlSessionRepository(app.state.engine),
    )
    set_keywords_service(_keywords_svc)
    app.include_router(keywords_router)
    app.state.keywords_service = _keywords_svc

    # DEV-34 RAG：历史结论检索服务 + 路由（纯本地检索，零模型调用）
    from liveinsight.application.rag_retriever import RAGRetriever
    from liveinsight.adapters.db.repositories import (
        SqlCitationRepository,
        SqlConclusionRepository,
        SqlRunRepository,
        SqlSessionRepository as _SqlSessRepoForRAG,
    )
    from .api.routes_rag import router as rag_router, set_rag_service

    _rag_svc = RAGRetriever(
        session_repo=_SqlSessRepoForRAG(app.state.engine),
        run_repo=SqlRunRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
    )
    set_rag_service(_rag_svc)
    app.include_router(rag_router)
    app.state.rag_service = _rag_svc

    # FR-COL-001 / FR-COL-002 / FR-MULTI-001：采集器 Pool（Fake/Playwright，按 Settings 选 provider）
    from liveinsight.adapters.collector.pool import CollectorPool
    from liveinsight.adapters.db.repositories import (
        SqlImportBatchRepository, SqlRecordingGapRepository,
    )
    from liveinsight.application.collection import CollectionAppService
    from liveinsight.api.routes_collection import router as collection_router

    _collector_pool = CollectorPool(settings)

    _collection_svc = CollectionAppService(
        session_repo=SqlSessionRepository(app.state.engine),
        batch_repo=SqlImportBatchRepository(app.state.engine),
        comment_repo=SqlCommentRepository(app.state.engine),
        gap_repo=SqlRecordingGapRepository(app.state.engine),
        pool=_collector_pool,
        allow_real_collection=settings.allow_real_collection,
        default_room_url=settings.collector_room_url,
    )
    app.state.collection_app = _collection_svc
    app.state.collector_pool = _collector_pool  # 暴露给 API 层（stop_all 等）
    app.include_router(collection_router)

    # 模板目录：src/liveinsight/web/templates（延迟导入 jinja2，避免无前端依赖时测试收集炸）
    templates_dir = Path(__file__).parent / "web" / "templates"
    try:
        from fastapi.templating import Jinja2Templates
        app.state.templates = Jinja2Templates(directory=str(templates_dir))
    except ImportError:
        app.state.templates = None  # 无 jinja2 时页面端点会返回 501，但 API 端点正常

    # FR-COL-002：Session 详情页（含采集控制台）
    from .api.routes_pages import router as pages_router
    app.include_router(pages_router)

    # DEV-SHARE-01：分享只读页面路由（/s/share/{share_token}）
    from .api.routes_share import router as share_router
    app.include_router(share_router)

    # DEV-35 VID-T5：视频上传页面 + 导入处理
    from .api.routes_video_import import router as video_import_router
    app.include_router(video_import_router)

    # 构造 AnalysisAppService + 绑定到 routes_analyses
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlConclusionRepository,
        SqlCitationRepository,
        SqlRunRepository,
        SqlSessionRepository,
        SqlSnapshotRepository,
    )
    from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository
    from liveinsight.adapters.model_fake import FakeModelGateway
    from liveinsight.application.analysis import AnalysisAppService
    from liveinsight.application.analysis_pipeline import AnalysisPipeline
    from liveinsight.application.evidence_service import EvidenceService

    _root = Path(__file__).resolve().parent.parent.parent

    # 选择模型网关：
    #   1. LIVEINSIGHT_FORCE_FAKE=1  → 强制 Fake（开发/测试安全开关，避免 pytest 读到系统环境变量 DASHSCOPE_API_KEY）
    #   2. 配了 model_api_key / DASHSCOPE_API_KEY → RealModelGateway
    #   3. 否则 FakeModelGateway（离线 fixture）
    _force_fake = os.environ.get("LIVEINSIGHT_FORCE_FAKE", "").strip() in ("1", "true", "yes")
    gw = None
    if not _force_fake:
        try:
            from liveinsight.adapters.model_real import RealModelGateway
            gw = RealModelGateway.from_settings(settings)
        except Exception:
            gw = None
    if gw is None:
        from liveinsight.adapters.model_fake import FakeModelGateway
        gw = FakeModelGateway(fixtures_path=_root / "tests" / "fixtures" / "fake_responses.json")
        _hint = "(强制 FORCE_FAKE=1)" if _force_fake else ""
        print(f"[LIVEINSIGHT INIT] 模型网关: FakeModelGateway（离线 fixture）{_hint}", flush=True)
        app.state.model_external = False   # SEC-004：数据不出本机
        app.state.model_external_name = ""
    else:
        print(f"[LIVEINSIGHT INIT] 模型网关: {gw._cfg}", flush=True)
        app.state.model_external = True    # SEC-004：评论文本将外发至模型服务
        app.state.model_external_name = gw._cfg.model_id

    # PromptLoader：读 prompts/registry.yaml → 返回 PromptEntry
    # Pipeline Map 阶段必须有 prompt 模板才能调真实 LLM（FakeModel 不关心 prompt 内容，RealModel 需要）
    from liveinsight.adapters.prompt_loader import PromptLoader
    prompt_loader = PromptLoader(_root)

    # FR-COL-002：SentimentInsightService（热词 + 情绪总结，采集停止后自动触发）
    from liveinsight.adapters.db.repositories_hotwords import (
        SqlHotwordRepository, SqlSessionInsightRepository,
    )
    from liveinsight.application.sentiment import SentimentInsightService
    _sentiment_svc = SentimentInsightService(
        comment_repo=SqlCommentRepository(app.state.engine),
        hotword_repo=SqlHotwordRepository(app.state.engine),
        insight_repo=SqlSessionInsightRepository(app.state.engine),
        model_gateway=gw,
        prompt_loader=prompt_loader,
    )
    app.state.sentiment_app = _sentiment_svc

    # FR-RT-001：RadarService（实时雷达轮询编排，API 层 toggle + 后台线程 poller）
    from liveinsight.adapters.db.repositories_radar import SqlRadarSnapshotRepository
    from liveinsight.application.radar import RadarService
    from liveinsight.api.routes_radar import router as radar_router, poller as _radar_poller

    _radar_svc = RadarService(
        radar_repo=SqlRadarSnapshotRepository(app.state.engine),
        session_repo=SqlSessionRepository(app.state.engine),
        comment_repo=SqlCommentRepository(app.state.engine),
        collection_app=_collection_svc,
        model_gateway=gw,
        prompt_loader=prompt_loader,
    )
    app.state.radar_service = _radar_svc
    _radar_poller.configure(
        service=_radar_svc,
        collection_app=_collection_svc,
        engine=app.state.engine,
    )
    _radar_poller.start()
    app.include_router(radar_router)

    _pipeline = AnalysisPipeline(
        model_gateway=gw, settings=settings, prompt_loader=prompt_loader,
    )
    _svc = AnalysisAppService(
        run_repo=SqlRunRepository(app.state.engine),
        snapshot_repo=SqlSnapshotRepository(app.state.engine),
        comment_repo=SqlCommentRepository(app.state.engine),
        run_chunk_repo=SqlRunChunkRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
        pipeline=_pipeline,
        evidence_svc=EvidenceService(),
        # DEV-28 REQ-28-01：提交入口会话预校验（不存在 → 404，不再漏到外键 500）
        session_repo=SqlSessionRepository(app.state.engine),
        rag_retriever=_rag_svc,  # DEV-34 RAG
    )
    from .api.routes_analyses import set_analysis_service, page_router
    set_analysis_service(_svc)
    app.include_router(page_router)
    app.state.analysis_service = _svc

    # DEV-32 T8：同房间多场对比服务 + 路由（与分析服务共用 gateway / prompt_loader / 仓储实例）
    from liveinsight.adapters.db.compare_repository import SqlCompareRepository
    from liveinsight.application.compare import CompareAppService
    from .api.routes_compare import (
        router as compare_router,
        page_router as compare_page_router,
        set_compare_service,
    )

    _compare_svc = CompareAppService(
        compare_repo=SqlCompareRepository(app.state.engine),
        session_repo=SqlSessionRepository(app.state.engine),
        run_repo=SqlRunRepository(app.state.engine),
        snapshot_repo=SqlSnapshotRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
        evidence_svc=EvidenceService(),
        model_gateway=gw,
        prompt_loader=prompt_loader,
    )
    set_compare_service(_compare_svc)
    app.include_router(compare_router)
    app.include_router(compare_page_router)
    app.state.compare_service = _compare_svc

    # DEV-32 T11 补充：对比报告导出服务（HTML + Markdown，幂等 + 原子写）
    from liveinsight.application.reports_compare import CompareReportAppService
    from .api.routes_compare import set_compare_report_service
    _compare_report_svc = CompareReportAppService(
        compare_repo=SqlCompareRepository(app.state.engine),
        compare_app=_compare_svc,
        data_dir=settings.data_dir,
        snapshot_repo=SqlSnapshotRepository(app.state.engine),
    )
    set_compare_report_service(_compare_report_svc)
    app.state.compare_report_service = _compare_report_svc

    # DEV-27 T3（UX-01）：启动恢复——超时 queued/running → interrupted（K3=600s，不自动重跑）
    from liveinsight.application.analysis import AnalysisSettings, recover_stale_runs
    _recovered = recover_stale_runs(_svc._run_repo, max_age_seconds=600)
    if _recovered:
        print(f"[LIVEINSIGHT INIT] 启动恢复：{_recovered} 个超时运行标记为 interrupted", flush=True)

    # DEV-15 QA 问答服务（与分析服务共用 pipeline + gateway + 仓储实例）
    from liveinsight.application.qa import QAAppService

    _qa_svc = QAAppService(
        run_repo=SqlRunRepository(app.state.engine),
        snapshot_repo=SqlSnapshotRepository(app.state.engine),
        comment_repo=SqlCommentRepository(app.state.engine),
        run_chunk_repo=SqlRunChunkRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
        session_repo=SqlSessionRepository(app.state.engine),
        pipeline=_pipeline,
        evidence_svc=EvidenceService(),
        # P6 修复：QAAppService 需要应用层 AnalysisSettings（含 max_range_comments），
        # 不是全局 config.Settings——传错类型会让 QA 范围校验必崩（AttributeError → failed）。
        settings=AnalysisSettings(),
        rag_retriever=_rag_svc,  # DEV-34 RAG
    )
    app.state.qa_service = _qa_svc

    # DEV-31 T7：Web 问答面板页面端点（与 JSON API 共用 QAAppService）
    from .api.routes_qa import page_router as qa_page_router

    app.include_router(qa_page_router)

    # DEV-29 REQ-29-01：任务服务（渠道无关的提交/查询门面，复用同一套业务服务）
    from liveinsight.adapters.db.channel_task_repository import SqlChannelTaskRepository
    from liveinsight.adapters.db.repositories import SqlSessionRepository
    from liveinsight.application.task_service import TaskService

    _task_svc = TaskService(
        run_repo=SqlRunRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
        channel_task_repo=SqlChannelTaskRepository(app.state.engine),
        analysis_app=_svc,
        qa_app=_qa_svc,
        session_repo=SqlSessionRepository(app.state.engine),
        # BUG-QA-006：多场对比任务在终端/飞书 /compare 命令下可提交
        compare_repo=SqlCompareRepository(app.state.engine),
        compare_app=_compare_svc,
        # DEV-46 R-46-05：飞书结果证据引用附带评论原文（最多 3 条展示）
        snapshot_repo=SqlSnapshotRepository(app.state.engine),
    )
    app.state.task_service = _task_svc

    # DEV-16 报告服务
    from liveinsight.application.reports import ReportAppService
    from liveinsight.adapters.db.repositories import (
        SqlReportRepository,
        SqlRunRepository,
        SqlSnapshotRepository,
        SqlConclusionRepository,
        SqlCitationRepository,
    )
    from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository

    _report_svc = ReportAppService(
        run_repo=SqlRunRepository(app.state.engine),
        snapshot_repo=SqlSnapshotRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
        run_chunk_repo=SqlRunChunkRepository(app.state.engine),
        report_repo=SqlReportRepository(app.state.engine),
        data_dir=settings.data_dir,
        templates_dir=Path(__file__).parent / "web" / "templates" / "reports",
    )
    app.state.report_service = _report_svc

    # DEV-17 运行记录服务
    from liveinsight.application.runs import RunRecordService

    _run_record_svc = RunRecordService(
        run_repo=SqlRunRepository(app.state.engine),
        chunk_repo=SqlRunChunkRepository(app.state.engine),
        snap_repo=SqlSnapshotRepository(app.state.engine),
        report_repo=SqlReportRepository(app.state.engine),
        analysis_app=_svc,
        qa_app=_qa_svc,
    )
    app.state.run_record_service = _run_record_svc

    # DEV-18 数据删除与审计
    from liveinsight.adapters.db.deletion_repository import SqlDeletionAuditRepository
    from liveinsight.application.data_management import DataManagementService
    from liveinsight.adapters.db.repositories import (
        SqlCommentRepository,
        SqlCitationRepository,
        SqlConclusionRepository,
        SqlImportBatchRepository,
        SqlImportRejectionRepository,
        SqlReportRepository,
        SqlRunRepository,
        SqlSnapshotRepository,
        SqlSessionRepository,
    )
    from liveinsight.adapters.db.run_chunk_repository import SqlRunChunkRepository

    _data_svc = DataManagementService(
        engine=app.state.engine,
        session_repo=SqlSessionRepository(app.state.engine),
        comment_repo=SqlCommentRepository(app.state.engine),
        batch_repo=SqlImportBatchRepository(app.state.engine),
        rejection_repo=SqlImportRejectionRepository(app.state.engine),
        run_repo=SqlRunRepository(app.state.engine),
        chunk_repo=SqlRunChunkRepository(app.state.engine),
        snap_repo=SqlSnapshotRepository(app.state.engine),
        conclusion_repo=SqlConclusionRepository(app.state.engine),
        citation_repo=SqlCitationRepository(app.state.engine),
        report_repo=SqlReportRepository(app.state.engine),
        audit_repo=SqlDeletionAuditRepository(app.state.engine),
        backup_dir=settings.backup_dir,
        log_dir=settings.log_dir,
    )
    app.state.data_management_service = _data_svc

    # DEV-13 启动恢复：遗留 running → interrupted
    _svc.mark_interrupted_on_startup()

    # 安全中间件：写端点令牌校验 + Origin 白名单
    app.add_middleware(
        SecurityMiddleware,
        boot_token=boot_token,
        allowed_origins=settings.effective_allowed_origins(),
    )

    # DEV-35 ENT-T1：API Key 鉴权中间件（对外 /api/v1/* 全部端点强制 Bearer）
    # 必须在 SecurityMiddleware 之后加——中间件栈顺序：后加的先执行
    from liveinsight.application.api_keys import ApiKeyAppService
    from liveinsight.adapters.db.repositories_api_keys import (
        SqlApiAuditLogRepository, SqlApiKeyRepository,
    )
    from liveinsight.domain.rate_limiter import MemoryRateLimiter
    from .api.routes_api_keys import get_api_key_service, router as api_keys_router, set_api_key_service

    _api_key_svc = ApiKeyAppService(
        key_repo=SqlApiKeyRepository(app.state.engine),
        audit_repo=SqlApiAuditLogRepository(app.state.engine),
    )
    set_api_key_service(_api_key_svc)
    app.state.api_key_service = _api_key_svc

    # DEV-35 ENT-T2：全局速率限制器（100 req/min 兜底，key 可覆盖）
    _rate_limiter = MemoryRateLimiter(global_max=100, window_sec=60.0)
    app.state.rate_limiter = _rate_limiter

    app.include_router(api_keys_router)
    app.add_middleware(
        APIKeyMiddleware,
        get_api_key_service=get_api_key_service,
        rate_limiter=_rate_limiter,
    )

    # DEV-35 ENT-T3：API 调用审计中间件（在 APIKeyMiddleware 之后加，洋葱模型中先执行→能拿到 api_key_id）
    _audit_svc = _api_key_svc  # 复用 ApiKeyAppService.log_audit
    app.add_middleware(
        ApiAuditMiddleware,
        get_audit_svc=lambda: _audit_svc,
    )

    # 一次性打印启动令牌（stdout，不落日志/文件/DB；DEV-03 不做文件备份，重启即失效）
    _print_boot_token(boot_token, settings)
    return app


def _start_im_channels(app: FastAPI, settings: Settings, force_fake: bool, logger: logging.Logger) -> None:
    """按配置启动 IM 渠道（渠道插件边界，DEV-29 S4 REQ-29-04）。

    IM_CHANNELS 决定启用哪些渠道（未列渠道完全不装配）；渠道由注册表显式登记，
    未注册名字告警跳过。任一渠道启动失败只降级该渠道，Web 服务与其他渠道不受影响。
    """
    try:
        from liveinsight.adapters.channel.registry import ChannelContext, select_channel_starters
        from liveinsight.adapters.db.repositories import SqlSessionRepository

        ctx = ChannelContext(
            settings=settings,
            task_service=app.state.task_service,
            session_lister=lambda limit: SqlSessionRepository(app.state.engine).list(limit=limit),
            force_fake=force_fake,
            keywords_app=getattr(app.state, "keywords_service", None),
        )
        handles = []
        for name, starter in select_channel_starters(
            settings.im_channel_names(), force_fake=force_fake, logger=logger
        ):
            try:
                handle = starter(ctx)
                handle.start()
            except Exception:
                logger.exception("渠道启动失败：%s（Web 服务与其他渠道继续运行）", name)
                continue
            handles.append((name, handle))
            logger.info("IM 渠道已启动", extra={"platform": name})
        app.state.im_channels = handles
    except Exception:
        logger.exception("IM 渠道装配失败：Web 服务继续运行，IM 不可用")


def _print_boot_token(token: str, settings: Settings) -> None:
    """控制台一次性打印启动令牌。刻意不用 logger.info——日志里不能出现明文令牌。"""
    sep = "=" * 60
    print(f"\n{sep}")
    print(f"LiveInsight 已启动: http://{settings.host}:{settings.port}")
    print(f"本次会话写令牌（仅当次启动有效，重启后作废）:")
    print(f"  X-Session-Token: {token}")
    print(f"{sep}\n")
