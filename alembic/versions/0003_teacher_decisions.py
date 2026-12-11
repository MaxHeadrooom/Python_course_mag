"""Отдельная история ручных решений преподавателя."""

import sqlalchemy as sa

from alembic import op

revision = "0003_teacher_decisions"
down_revision = "0002_execution_attempts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "teacher_decisions",
        sa.Column("decision_id", sa.String(36), primary_key=True),
        sa.Column("report_id", sa.String(64), sa.ForeignKey("analysis_reports.report_id"), nullable=False),
        sa.Column("teacher_id", sa.String(200), nullable=False),
        sa.Column("outcome", sa.String(30), nullable=False),
        sa.Column("rationale", sa.String(10000), nullable=False),
        sa.Column("feedback", sa.String(10000), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("outcome IN ('no_issue','needs_clarification','policy_violation')", name="ck_decision_outcome"),
        sa.CheckConstraint("outcome != 'policy_violation' OR length(btrim(rationale, E' \\t\\n\\r')) > 0", name="ck_decision_rationale"),
    )
    op.create_index("ix_teacher_decisions_report_id", "teacher_decisions", ["report_id"])


def downgrade():
    op.drop_table("teacher_decisions")
