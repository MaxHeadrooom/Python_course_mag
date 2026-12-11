"""История выполнений, снимок политики повторов и durable backoff."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0002_execution_attempts"
down_revision = "0001_saved_analysis"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("analysis_jobs", sa.Column("correlation_id", sa.String(36), nullable=False, server_default=sa.text("'00000000-0000-0000-0000-000000000000'")))
    # Старые задания сохраняют политику ЛР3: ни одного автоматического повтора.
    op.add_column("analysis_jobs", sa.Column("retry_policy", postgresql.JSONB(), nullable=False, server_default=sa.text("'{\"max_attempts\": 1,\"base_seconds\": 0.1,\"cap_seconds\": 5.0,\"jitter\": 0.2}'::jsonb")))
    op.add_column("analysis_jobs", sa.Column("recovery_safe", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("analysis_jobs", sa.Column("next_run_at", sa.DateTime(timezone=True)))
    op.create_index("ix_analysis_jobs_next_run_at", "analysis_jobs", ["next_run_at"])
    op.create_table(
        "execution_attempts",
        sa.Column("job_id", sa.String(64), sa.ForeignKey("analysis_jobs.job_id"), primary_key=True),
        sa.Column("attempt_no", sa.Integer(), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("duration_ms", sa.Float(), nullable=False),
        sa.Column("error_code", sa.String(100)),
        sa.Column("retryable", sa.Boolean(), nullable=False),
        sa.CheckConstraint("attempt_no > 0", name="ck_execution_attempt_no"),
        sa.CheckConstraint("status IN ('running','succeeded','failed','cancelled','timed_out','interrupted')", name="ck_execution_status"),
        sa.CheckConstraint("(status = 'running') = (finished_at IS NULL)", name="ck_execution_finished"),
        sa.CheckConstraint("duration_ms >= 0", name="ck_execution_duration"),
    )


def downgrade():
    op.drop_table("execution_attempts")
    op.drop_index("ix_analysis_jobs_next_run_at", "analysis_jobs")
    for column in ("next_run_at", "recovery_safe", "retry_policy", "correlation_id"):
        op.drop_column("analysis_jobs", column)
