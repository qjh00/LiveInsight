"""DEV-35 VID-T4：视频导入编排服务。

编排链路：
  视频文件 → FrameExtractor 抽帧 → RegionDetector 裁剪 → OCRAdapter 识别
  → SimHash 滚动去重 → 组装 CommentEvent → 批量入库（复用 CommentRepository.insert_batch）
"""
from __future__ import annotations

import hashlib
import re
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from liveinsight.domain.dedup import deduplicate_comments
from liveinsight.domain.models import CommentEvent


# 冒号/作者后粘连的 1-2 位数字且直接接中文（真实 OCR 幽灵数字形态）
_GLUED_DIGIT_PREFIX_RE = re.compile(r"^(\d{1,2})(?=[一-鿿])")


def flag_ocr_digit_variants(
    items: list[dict],
    *,
    time_window_sec: float = 10.0,
) -> set[int]:
    """跨帧共识：标记疑似 OCR 多识别出来的粘连数字条目。

    背景：RapidOCR 在滚动/压缩帧上会把冒号区域或背景笔画误识成数字，
    真实样本「Perleta.：全阻尼」在相邻采样帧被识别成「Perleta.:7全阻尼」，
    画面中并不存在 7。纯文本规则无法区分它与真实数量评论（如「3盒还有吗」），
    因此要求同时满足：
      1. 条目有非空作者，正文以 1-2 位数字直接接中文开头；
      2. 同一作者在时间窗内存在一条「去掉该数字前缀后正文完全相同」的条目；
      3. 干净版本的 OCR 置信度不低于可疑条目。
    仅返回待降级条目在输入序列中的位置集合；调用方负责移入可恢复过滤区，不删除。
    """
    demote: set[int] = set()
    for i, item in enumerate(items):
        author = str(item.get("author_name") or "").strip()
        content = str(item.get("content") or "").strip()
        if not author:
            continue
        m = _GLUED_DIGIT_PREFIX_RE.match(content)
        if not m:
            continue
        suffix = content[m.end():].strip()
        if len(suffix) < 2:
            continue
        ts = float(item.get("ts", item.get("timestamp_sec", 0.0)) or 0.0)
        conf = float(item.get("confidence", 0.0) or 0.0)
        for j, other in enumerate(items):
            if j == i:
                continue
            if str(other.get("author_name") or "").strip() != author:
                continue
            if str(other.get("content") or "").strip() != suffix:
                continue
            other_ts = float(other.get("ts", other.get("timestamp_sec", 0.0)) or 0.0)
            if abs(ts - other_ts) > time_window_sec:
                continue
            other_conf = float(other.get("confidence", 0.0) or 0.0)
            if other_conf + 1e-9 < conf:
                continue
            demote.add(i)
            break
    return demote


@dataclass
class VideoImportResult:
    session_id: str
    batch_id: str
    total_frames: int
    ocr_success_frames: int
    ocr_empty_frames: int
    raw_text_count: int
    dedup_removed: int
    final_count: int
    source_type: str = "video_extract"


@dataclass
class VideoPreviewResult:
    """DEV-48：识别预览结果（不写数据库，供人工确认后再导入）。"""
    session_id: str
    total_frames: int
    ocr_success_frames: int
    ocr_empty_frames: int
    raw_text_count: int
    dedup_removed: int
    items: list[dict] = field(default_factory=list)
    # DEV-49 版面整理统计
    badge_filtered_count: int = 0
    ui_filtered_count: int = 0
    merged_line_count: int = 0
    comment_count_before_dedup: int = 0
    # DEV-50：正常候选数 / 可恢复过滤项数 / 原始 OCR 诊断帧（仅落盘）
    kept_count: int = 0
    filtered_item_count: int = 0
    debug_frames: list[dict] = field(default_factory=list)


class VideoImportService:
    """视频评论导入编排。"""

    def __init__(
        self,
        *,
        frame_extractor,
        region_detector,
        ocr,
        comment_repo,
        session_repo,
        batch_repo,
        dedup_time_window_sec: float = 60.0,
        dedup_sim_threshold: int = 8,
    ) -> None:
        self._extractor = frame_extractor
        self._detector = region_detector
        self._ocr = ocr
        self._comment_repo = comment_repo
        self._session_repo = session_repo
        self._batch_repo = batch_repo
        self._dedup_window = dedup_time_window_sec
        self._dedup_threshold = dedup_sim_threshold

    # -------------------------------------------------- 主入口

    def import_video(
        self,
        *,
        session_id: str,
        video_path: str,
        video_start_time: float,
        target_fps: float = 2.0,
        min_confidence: float = 0.5,
    ) -> VideoImportResult:
        # 1. Session 存在性校验
        if self._session_repo.get(session_id) is None:
            raise ValueError(f"Session 不存在: {session_id}")

        # 2. 创建批次（processing 状态）
        from liveinsight.domain.models import ImportBatch
        file_sha = self._sha256(video_path)
        batch_id = f"ib_{uuid.uuid4().hex[:12]}"
        now = time.time()
        batch = ImportBatch(
            batch_id=batch_id,
            session_id=session_id,
            source_type="video_extract",
            file_name=Path(video_path).name,
            file_sha256=file_sha,
            total_rows=0, accepted_rows=0, rejected_rows=0, dedup_rows=0,
            status="processing",
            error_summary=None,
            imported_at=now,
            operator=None,
        )
        self._batch_repo.create(batch)

        # 3. 抽帧 + OCR
        total_frames = 0
        ocr_ok = 0
        ocr_empty = 0
        raw_comments: list[dict] = []

        for frame in self._extractor.extract(video_path, target_fps=target_fps):
            total_frames += 1
            sub = self._detector.crop(frame.image)
            blocks = self._ocr.detect(sub) if sub.size > 0 else []

            if not blocks:
                ocr_empty += 1
                continue

            best = max(blocks, key=lambda b: b.confidence)
            if best.confidence < min_confidence:
                ocr_empty += 1
                continue

            ocr_ok += 1
            absolute_ts = video_start_time + frame.timestamp_sec
            raw_comments.append({"text": best.text, "ts": absolute_ts})

        # 4. SimHash 去重
        raw_count = len(raw_comments)
        deduped = deduplicate_comments(
            raw_comments,
            time_window_sec=self._dedup_window,
            sim_threshold=self._dedup_threshold,
        )
        removed = raw_count - len(deduped)

        # 5. 组装 CommentEvent + 批量入库
        events = [
            CommentEvent(
                source="video",
                source_type="video_extract",
                channel_id=session_id,
                author_name="video_extract",
                content=c["text"],
                occurred_at=c["ts"],
                message_id=None,
                author_id=None,
                metadata={"imported_at": now},
            )
            for c in deduped
        ]

        if events:
            stats = self._comment_repo.insert_batch(session_id, batch_id, events)
        else:
            from liveinsight.adapters.db.repositories import InsertStats
            stats = InsertStats(accepted=0, inserted=0, dedup=0)

        # 6. 批次收尾
        from liveinsight.adapters.db.repositories import InsertStats
        final_stats = InsertStats(
            accepted=raw_count,
            inserted=stats.inserted,
            dedup=removed,
        )
        self._batch_repo.finish(batch_id, final_stats, status="done")

        return VideoImportResult(
            session_id=session_id,
            batch_id=batch_id,
            total_frames=total_frames,
            ocr_success_frames=ocr_ok,
            ocr_empty_frames=ocr_empty,
            raw_text_count=raw_count,
            dedup_removed=removed,
            final_count=stats.inserted,
        )

    # -------------------------------------------------- DEV-48 预览/确认

    def preview_video(
        self,
        *,
        session_id: str,
        video_path: str,
        video_start_time: float,
        target_fps: float = 2.0,
        min_confidence: float = 0.5,
    ) -> VideoPreviewResult:
        """识别预览：抽帧 → 裁剪 → OCR → DEV-49 版面整理 → 去重；不写库。"""
        from liveinsight.application.video_layout import assemble_frame_comment_layout

        if self._session_repo.get(session_id) is None:
            raise ValueError(f"Session 不存在: {session_id}")

        total_frames = 0
        ocr_ok = 0
        ocr_empty = 0
        raw_blocks_total = 0
        badge_filtered = 0
        ui_filtered = 0
        merged_lines = 0
        kept_raw: list[dict] = []
        filtered_raw: list[dict] = []
        debug_frames: list[dict] = []

        for frame in self._extractor.extract(video_path, target_fps=target_fps):
            total_frames += 1
            sub = self._detector.crop(frame.image)
            blocks = self._ocr.detect(sub) if sub is not None and sub.size > 0 else []

            # DEV-50：保留每帧原始 OCR 证据（仅写入预览 JSON，供漏判排查）
            if blocks:
                debug_frames.append({
                    "t": round(float(frame.timestamp_sec), 3),
                    "crop_w": int(sub.shape[1]) if sub is not None and getattr(sub, "size", 0) else 0,
                    "crop_h": int(sub.shape[0]) if sub is not None and getattr(sub, "size", 0) else 0,
                    "blocks": [
                        {
                            "text": getattr(b, "text", ""),
                            "confidence": round(float(getattr(b, "confidence", 0.0) or 0.0), 4),
                            "bbox": list(getattr(b, "bbox")) if getattr(b, "bbox", None) else None,
                        }
                        for b in blocks
                    ],
                })

            layout = assemble_frame_comment_layout(
                sub, blocks or [], min_confidence=min_confidence,
            )
            if layout.raw_blocks == 0:
                ocr_empty += 1
                continue
            ocr_ok += 1
            raw_blocks_total += layout.raw_blocks
            badge_filtered += layout.badge_filtered
            ui_filtered += layout.ui_filtered
            merged_lines += layout.merged_line_count

            def _to_raw(c, *, is_filtered: bool) -> dict:
                # 跨帧相似去重指纹带上作者，避免不同用户相同评论被误合并
                dedup_text = f"{c.author_name} {c.content}".strip() if c.author_name else c.content
                return {
                    "text": dedup_text,
                    "content": c.content,
                    "author_name": c.author_name,
                    "ts": video_start_time + frame.timestamp_sec,
                    "confidence": c.confidence,
                    "timestamp_sec": round(float(frame.timestamp_sec), 3),
                    "filtered": is_filtered,
                    "filter_reason": c.filter_reason,
                    "bbox": list(c.bbox) if c.bbox else None,
                    "raw_lines": list(c.raw_lines),
                    "author_source": c.author_source,
                }

            for c in layout.comments:
                kept_raw.append(_to_raw(c, is_filtered=False))
            for c in layout.filtered:
                filtered_raw.append(_to_raw(c, is_filtered=True))

        raw_count = len(kept_raw) + len(filtered_raw)
        kept_dedup = deduplicate_comments(
            kept_raw,
            time_window_sec=self._dedup_window,
            sim_threshold=self._dedup_threshold,
        )
        filtered_dedup = deduplicate_comments(
            filtered_raw,
            time_window_sec=self._dedup_window,
            sim_threshold=self._dedup_threshold,
        )
        removed = raw_count - len(kept_dedup) - len(filtered_dedup)

        # DEV-50 R-50-09：跨帧共识降级「冒号后 OCR 幽灵数字」条目。
        # 不删除：移动到尾部可恢复过滤区，用户可勾选导回。
        digit_demote = flag_ocr_digit_variants(kept_dedup)
        kept_final: list[dict] = []
        demoted_items: list[dict] = []
        for idx, raw in enumerate(kept_dedup):
            if idx in digit_demote:
                demoted = dict(raw)
                demoted["filtered"] = True
                demoted["filter_reason"] = "ocr_digit_artifact"
                demoted_items.append(demoted)
            else:
                kept_final.append(raw)
        filtered_final = filtered_dedup + demoted_items

        def _to_item(idx: int, item: dict) -> dict:
            content = str(item.get("content", item.get("text", ""))).strip()
            author_name = str(item.get("author_name", "")).strip()
            return {
                "index": idx,
                "text": content,  # 兼容旧前端/测试
                "content": content,
                "author_name": author_name,
                "author_display": author_name or "未识别用户",
                "confidence": item.get("confidence", 0.0),
                "occurred_at": item["ts"],
                "timestamp_sec": item.get("timestamp_sec", 0.0),
                "filtered": bool(item.get("filtered", False)),
                "filter_reason": str(item.get("filter_reason", "") or ""),
                "bbox": item.get("bbox"),
                "raw_lines": item.get("raw_lines") or [],
                "author_source": (
                    item.get("author_source")
                    or ("placeholder" if not author_name else "")
                ),
            }

        # 稳定 index：正常候选在前，可恢复过滤项统一在尾部
        items = [_to_item(idx, item) for idx, item in enumerate(kept_final)]
        base = len(items)
        items.extend(
            _to_item(base + idx, item) for idx, item in enumerate(filtered_final)
        )
        return VideoPreviewResult(
            session_id=session_id,
            total_frames=total_frames,
            ocr_success_frames=ocr_ok,
            ocr_empty_frames=ocr_empty,
            raw_text_count=raw_blocks_total,
            dedup_removed=removed,
            items=items,
            badge_filtered_count=badge_filtered,
            ui_filtered_count=ui_filtered,
            merged_line_count=merged_lines,
            comment_count_before_dedup=raw_count,
            kept_count=len(kept_final),
            filtered_item_count=len(filtered_final),
            debug_frames=debug_frames,
        )

    def confirm_preview(
        self,
        *,
        session_id: str,
        items: list[dict],
        file_name: str | None = None,
        file_sha256: str | None = None,
    ) -> VideoImportResult:
        """确认导入：仅把人工选中的预览条目写入当前场次，创建 video_extract 批次并收尾。"""
        if self._session_repo.get(session_id) is None:
            raise ValueError(f"Session 不存在: {session_id}")
        selected = []
        for it in items:
            content = str(it.get("content", it.get("text", ""))).strip()
            if not content:
                continue
            selected.append({
                "author_name": str(it.get("author_name") or "").strip(),
                "content": content,
                "occurred_at": float(it.get("occurred_at", time.time())),
            })
        if not selected:
            raise ValueError("未选择任何评论")

        from liveinsight.adapters.db.repositories import InsertStats
        from liveinsight.domain.models import CommentEvent, ImportBatch

        now = time.time()
        batch_id = f"ib_{uuid.uuid4().hex[:12]}"
        batch = ImportBatch(
            batch_id=batch_id,
            session_id=session_id,
            source_type="video_extract",
            file_name=(file_name or "recording.mp4")[:200],
            file_sha256=file_sha256,
            total_rows=len(selected), accepted_rows=0, rejected_rows=0, dedup_rows=0,
            status="processing",
            error_summary=None,
            imported_at=now,
            operator=None,
        )
        self._batch_repo.create(batch)

        events = [
            CommentEvent(
                source="video",
                source_type="video_extract",
                channel_id=session_id,
                author_name=it.get("author_name") or "video_extract",
                content=it["content"],
                occurred_at=it["occurred_at"],
                message_id=None,
                author_id=None,
                metadata={"imported_at": now},
            )
            for it in selected
        ]
        try:
            stats = self._comment_repo.insert_batch(session_id, batch_id, events)
            final_stats = InsertStats(
                accepted=len(selected),
                inserted=stats.inserted,
                dedup=stats.dedup,
            )
            self._batch_repo.finish(batch_id, final_stats, status="done")
        except Exception as exc:  # noqa: BLE001
            try:
                self._batch_repo.finish(
                    batch_id,
                    InsertStats(accepted=0, inserted=0, dedup=0),
                    status="failed",
                    error_summary=f"录屏评论导入失败: {exc}",
                )
            except Exception:
                pass
            raise

        return VideoImportResult(
            session_id=session_id,
            batch_id=batch_id,
            total_frames=len(selected),
            ocr_success_frames=len(selected),
            ocr_empty_frames=0,
            raw_text_count=len(selected),
            dedup_removed=0,
            final_count=stats.inserted,
            source_type="video_extract",
        )

    # -------------------------------------------------- 内部

    @staticmethod
    def _sha256(path: str) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        return h.hexdigest()
