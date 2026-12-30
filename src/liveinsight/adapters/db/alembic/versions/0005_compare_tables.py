"""DEV-32 同房间多场对比：compare_runs / compare_run_inputs / compare_conclusions / compare_citations 四表。

Revision ID: 0005_compare_tables
Revises: 0004_qa_thread
Create Date: 2026-12-11

schema 单一事实源 = liveinsight.adapters.db.models.metadata；0001 的 create_all 在新库会建出这些表，
此处为已停留在 0004 的既有库幂等补齐。downgrade 按依赖反序删表。
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_compare_tables"
down_revision: Union[str, None] = "0004_qa_thread"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return sa.inspect(bind).has_table(name)


def _has_index(bind, table: str, index: str) -> bool:
    return any(i["name"] == index for i in sa.inspect(bind).get_indexes(table))


def upgrade() -> None:
    bind = op.get_bind()

    # ---------- compare_runs ----------
    if not _has_table(bind, "compare_runs"):
        op.create_table(
            "compare_runs",
            sa.Column("compare_run_id", sa.Text, primary_key=True),
            sa.Column("room_id", sa.Text, nullable=False),
            sa.Column("status", sa.Text, nullable=False),
            sa.Column("compare_question", sa.Text, nullable=True),
            sa.Column("request_id", sa.Text, nullable=True),
            sa.Column("summary", sa.Text, nullable=True),
            sa.Column("item_count", sa.Integer, nullable=True),
            sa.Column("model_id", sa.Text, nullable=True),
            sa.Column("prompt_id", sa.Text, nullable=True),
            sa.Column("prompt_version", sa.Text, nullable=True),
            sa.Column("prompt_sha256", sa.Text, nullable=True),
            sa.Column("stage_ms_json", sa.Text, nullable=True),
            sa.Column("started_at", sa.Float, nullable=False),
            sa.Column("finished_at", sa.Float, nullable=True),
            sa.Column("duration_ms", sa.Integer, nullable=True),
            sa.Column("error_kind", sa.Text, nullable=True),
            sa.Column("error_stage", sa.Text, nullable=True),
            sa.Column("error_detail_masked", sa.Text, nullable=True),
            sa.Column("report_html_path", sa.Text, nullable=True),
            sa.Column("report_md_path", sa.Text, nullable=True),
            sa.Column("report_sha256", sa.Text, nullable=True),
            sa.Column("created_at", sa.Float, nullable=False),
        )
    if not _has_index(bind, "compare_runs", "ix_compare_runs_room_started"):
        op.create_index("ix_compare_runs_room_started", "compare_runs", ["room_id", "started_at"])
    if not _has_index(bind, "compare_runs", "ix_compare_runs_status"):
        op.create_index("ix_compare_runs_status", "compare_runs", ["status"])
    if not _has_index(bind, "compare_runs", "uq_compare_runs_request_id"):
        op.create_index(
            "uq_compare_runs_request_id",
            "compare_runs",
            ["request_id"],
            unique=True,
            sqlite_where=sa.text("request_id IS NOT NULL"),
        )

    # ---------- compare_run_inputs ----------
    if not _has_table(bind, "compare_run_inputs"):
        op.create_table(
            "compare_run_inputs",
            sa.Column("compare_run_id", sa.Text, sa.ForeignKey("compare_runs.compare_run_id"), nullable=False),
            sa.Column("ordinal", sa.Integer, nullable=False),
            sa.Column("session_id", sa.Text, sa.ForeignKey("sessions.session_id"), nullable=False),
            sa.Column("session_name", sa.Text, nullable=False),
            sa.Column("theme_run_id", sa.Text, nullable=True),
            sa.Column("snapshot_id", sa.Text, nullable=True),
            sa.Column("coverage_json", sa.Text, nullable=True),
            sa.Column("comment_count", sa.Integer, nullable=True),
            sa.PrimaryKeyConstraint("compare_run_id", "ordinal"),
        )
    if not _has_index(bind, "compare_run_inputs", "ix_compare_inputs_run"):
        op.create_index("ix_compare_inputs_run", "compare_run_inputs", ["compare_run_id"])

    # ---------- compare_conclusions ----------
    if not _has_table(bind, "compare_conclusions"):
        op.create_table(
            "compare_conclusions",
            sa.Column("compare_conclusion_id", sa.Text, primary_key=True),
            sa.Column("compare_run_id", sa.Text, sa.ForeignKey("compare_runs.compare_run_id"), nullable=False),
            sa.Column("ordinal", sa.Integer, nullable=False),
            sa.Column("category", sa.Text, nullable=False),
            sa.Column("label", sa.Text, nullable=False),
            sa.Column("summary", sa.Text, nullable=False),
            sa.Column("evidence_status", sa.Text, nullable=False),
            sa.Column("created_at", sa.Float, nullable=False),
        )
    if not _has_index(bind, "compare_conclusions", "uq_compare_conclusions_run_ordinal"):
        op.create_index(
            "uq_compare_conclusions_run_ordinal",
            "compare_conclusions",
            ["compare_run_id", "ordinal"],
            unique=True,
        )
    if not _has_index(bind, "compare_conclusions", "ix_compare_conclusions_run"):
        op.create_index("ix_compare_conclusions_run", "compare_conclusions", ["compare_run_id"])

    # ---------- compare_citations ----------
    if not _has_table(bind, "compare_citations"):
        op.create_table(
            "compare_citations",
            sa.Column("compare_citation_id", sa.Text, primary_key=True),
            sa.Column(
                "compare_conclusion_id",
                sa.Text,
                sa.ForeignKey("compare_conclusions.compare_conclusion_id"),
                nullable=False,
            ),
            sa.Column("source_session_id", sa.Text, nullable=False),
            sa.Column("selection_key", sa.Text, nullable=False),
            sa.Column("status", sa.Text, nullable=False),
            sa.Column("reason", sa.Text, nullable=True),
            sa.Column("comment_excerpt", sa.Text, nullable=True),
            sa.Column("checked_at", sa.Float, nullable=False),
        )
    if not _has_index(bind, "compare_citations", "uq_compare_citations_conclusion_session_key"):
        op.create_index(
            "uq_compare_citations_conclusion_session_key",
            "compare_citations",
            ["compare_conclusion_id", "source_session_id", "selection_key"],
            unique=True,
        )
    if not _has_index(bind, "compare_citations", "ix_compare_citations_conclusion"):
        op.create_index("ix_compare_citations_conclusion", "compare_citations", ["compare_conclusion_id"])


def downgrade() -> None:
    bind = op.get_bind()
    # 按依赖反序删除
    if _has_table(bind, "compare_citations"):
        op.drop_table("compare_citations")
    if _has_table(bind, "compare_conclusions"):
        op.drop_table("compare_conclusions")
    if _has_table(bind, "compare_run_inputs"):
        op.drop_table("compare_run_inputs")
    if _has_table(bind, "compare_runs"):
        op.drop_table("compare_runs")
