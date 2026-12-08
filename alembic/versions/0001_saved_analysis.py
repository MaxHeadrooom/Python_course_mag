"""Сдачи, задания, идемпотентность и атомарные отчёты."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0001_saved_analysis"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "submissions",
        sa.Column("submission_id", sa.String(200), primary_key=True),
        sa.Column("student_id", sa.String(200), nullable=False),
        sa.Column("assignment_id", sa.String(200), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
    )
    op.create_index("ix_submissions_student_id", "submissions", ["student_id"])
    op.create_index("ix_submissions_assignment_id", "submissions", ["assignment_id"])
    op.create_table(
        "analysis_jobs",
        sa.Column("job_id", sa.String(64), primary_key=True),
        sa.Column("submission_id", sa.String(200), sa.ForeignKey("submissions.submission_id"), nullable=False),
        sa.Column("submission_hash", sa.String(64), nullable=False),
        sa.Column("analyzer_id", sa.String(100), nullable=False),
        sa.Column("analyzer_version", sa.String(100), nullable=False),
        sa.Column("config_hash", sa.String(64), nullable=False),
        sa.Column("context_payload", postgresql.JSONB(), nullable=False),
        sa.Column("idempotency_scope", sa.String(300), nullable=False),
        sa.Column("idempotency_key", sa.String(200), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("report_id", sa.String(64)),
        sa.Column("error_payload", postgresql.JSONB()),
        sa.Column("cancel_requested", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.UniqueConstraint("idempotency_scope", "idempotency_key", name="uq_jobs_idempotency"),
        sa.UniqueConstraint("submission_hash", "analyzer_id", "config_hash", "attempt_no", name="uq_jobs_attempt"),
        sa.CheckConstraint("status IN ('pending','running','succeeded','failed','cancelled','timed_out')", name="ck_jobs_status"),
        sa.CheckConstraint("attempt_no > 0", name="ck_jobs_attempt"),
        sa.CheckConstraint("timeout_seconds > 0 AND timeout_seconds < 'Infinity'::double precision", name="ck_jobs_timeout"),
        sa.CheckConstraint("(status = 'succeeded') = (report_id IS NOT NULL)", name="ck_jobs_success_report"),
        sa.CheckConstraint("(status IN ('pending','running')) = (finished_at IS NULL)", name="ck_jobs_finished"),
        sa.CheckConstraint("status != 'pending' OR started_at IS NULL", name="ck_jobs_pending_start"),
        sa.CheckConstraint("status NOT IN ('running','succeeded','failed','timed_out') OR started_at IS NOT NULL", name="ck_jobs_started"),
    )
    op.create_index("ix_analysis_jobs_submission_id", "analysis_jobs", ["submission_id"])
    op.create_index("ix_analysis_jobs_status", "analysis_jobs", ["status"])
    op.create_table(
        "analysis_reports",
        sa.Column("report_id", sa.String(64), primary_key=True),
        sa.Column("job_id", sa.String(64), sa.ForeignKey("analysis_jobs.job_id"), nullable=False, unique=True),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
    )
    op.create_foreign_key("fk_jobs_report", "analysis_jobs", "analysis_reports", ["report_id"], ["report_id"])


def downgrade():
    op.drop_constraint("fk_jobs_report", "analysis_jobs", type_="foreignkey")
    op.drop_table("analysis_reports")
    op.drop_table("analysis_jobs")
    op.drop_table("submissions")
