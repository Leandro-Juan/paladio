"""add agent_workflow_runs table

Revision ID: a8b9c0d1e2f3
Revises: c2d3e4f5a6b7
Create Date: 2026-12-25 19:20:00.000000

"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8b9c0d1e2f3"
down_revision: str | Sequence[str] | None = "c2d3e4f5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create agent_workflow_runs table for durable LangGraph workflow threads."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_workflow_runs (
            id VARCHAR(64) PRIMARY KEY,
            thread_id VARCHAR(128) NOT NULL UNIQUE,
            trip_id VARCHAR NOT NULL REFERENCES trips(id) ON DELETE CASCADE,
            user_id VARCHAR NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            workflow_type VARCHAR(32) NOT NULL,
            trigger_type VARCHAR(48) NULL,
            status VARCHAR(32) NOT NULL DEFAULT 'running',
            summary TEXT NULL,
            interrupt_payload JSONB NULL,
            result_payload JSONB NULL,
            error_message TEXT NULL,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            completed_at TIMESTAMPTZ NULL
        );
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_workflow_runs_id ON agent_workflow_runs (id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_workflow_runs_thread_id ON agent_workflow_runs (thread_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_workflow_runs_trip_id ON agent_workflow_runs (trip_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_workflow_runs_user_id ON agent_workflow_runs (user_id);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_workflow_runs_workflow_type ON agent_workflow_runs (workflow_type);"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_agent_workflow_runs_status ON agent_workflow_runs (status);"
    )


def downgrade() -> None:
    """Drop agent_workflow_runs table."""
    op.execute("DROP TABLE IF EXISTS agent_workflow_runs;")
