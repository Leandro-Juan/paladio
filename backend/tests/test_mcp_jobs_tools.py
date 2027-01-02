from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from app.celery_app import app as real_celery_app
from app.mcp.tools import jobs as jobs_tools


def _user_context():
    return SimpleNamespace(
        user=SimpleNamespace(id="user_1"),
        session=AsyncMock(),
    )


@pytest.mark.asyncio
async def test_get_job_status_uses_real_celery_app(monkeypatch):
    monkeypatch.setattr(
        jobs_tools, "get_user_context", AsyncMock(return_value=_user_context())
    )
    monkeypatch.setattr(jobs_tools, "log_agent_action", AsyncMock())

    mock_res = MagicMock()
    mock_res.status = "STARTED"
    mock_res.ready.return_value = False
    mock_res.result = None

    with patch("celery.result.AsyncResult", return_value=mock_res) as mock_async_result:
        result = await jobs_tools.get_job_status("job-123")

    mock_async_result.assert_called_once_with("job-123", app=real_celery_app)
    assert result.ok is True
    assert result.data["status"] == "started"


@pytest.mark.asyncio
async def test_cancel_job_revokes_via_real_celery_app(monkeypatch):
    monkeypatch.setattr(
        jobs_tools, "get_user_context", AsyncMock(return_value=_user_context())
    )
    monkeypatch.setattr(jobs_tools, "log_agent_action", AsyncMock())

    mock_res = MagicMock()
    mock_res.revoke = MagicMock()

    with patch("celery.result.AsyncResult", return_value=mock_res) as mock_async_result:
        result = await jobs_tools.cancel_job("job-456")

    mock_async_result.assert_called_once_with("job-456", app=real_celery_app)
    mock_res.revoke.assert_called_once_with(terminate=True)
    assert result.ok is True


@pytest.mark.asyncio
async def test_job_tools_fail_fast_when_celery_raises(monkeypatch):
    monkeypatch.setattr(
        jobs_tools, "get_user_context", AsyncMock(return_value=_user_context())
    )
    monkeypatch.setattr(jobs_tools, "log_agent_action", AsyncMock())

    with patch("celery.result.AsyncResult", side_effect=RuntimeError("redis down")):
        status_result = await jobs_tools.get_job_status("job-789")
        cancel_result = await jobs_tools.cancel_job("job-789")

    assert status_result.ok is False
    assert "redis down" in (status_result.error or "")
    assert cancel_result.ok is False
    assert "redis down" in (cancel_result.error or "")
