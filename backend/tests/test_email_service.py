"""Tests for EmailService (TF-764: SubscribeFlow-backed sending).

Escaping of user-supplied values (first_name etc.) now happens inside
SubscribeFlow's sandboxed, autoescaping Jinja2 environment
(TemplateRenderingService._create_jinja_env, autoescape=True) -- ExamCraft
passes raw values through as template variables and must NOT pre-escape
them (that would double-escape). These tests assert the SDK call
composition, not HTML string content.
"""

from unittest.mock import AsyncMock, patch

import pytest

from services.email_service import EmailService


def _mock_sdk_client():
    """Patch SubscribeFlowClient so EmailService._send never makes a real
    network call. Returns the mocked `emails.send` coroutine for assertions."""
    mock_client = AsyncMock()
    mock_response = AsyncMock()
    mock_response.id = "es_123"
    mock_response.status = "queued"
    mock_client.emails.send = AsyncMock(return_value=mock_response)
    return mock_client


@pytest.mark.asyncio
async def test_send_impersonation_started_email_calls_sdk_with_raw_variables():
    mock_client = _mock_sdk_client()
    with (
        patch("services.email_service.SubscribeFlowClient") as mock_client_cls,
        patch("services.email_service.SUBSCRIBEFLOW_EMAILS_API_KEY", "sf_live_test"),
    ):
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        mock_client_cls.return_value.__aexit__.return_value = None

        result = await EmailService.send_impersonation_started_email(
            to_email="target@example.com",
            to_name='<img src=x onerror="alert(1)">',
            admin_name="Admin",
            reason="Support <b>ticket</b>",
            started_at="2026-08-30T10:00:00+00:00",
            session_id=42,
        )

    mock_client.emails.send.assert_called_once_with(
        template_slug="impersonation-started",
        to="target@example.com",
        variables={
            "to_name": '<img src=x onerror="alert(1)">',
            "admin_name": "Admin",
            "reason": "Support <b>ticket</b>",
            "started_at": "2026-08-30T10:00:00+00:00",
        },
        idempotency_key="impersonation-started:42",
    )
    assert result == {"id": "es_123", "status": "queued"}


@pytest.mark.asyncio
async def test_send_welcome_email_calls_sdk_with_expected_variables():
    mock_client = _mock_sdk_client()
    with (
        patch("services.email_service.SubscribeFlowClient") as mock_client_cls,
        patch("services.email_service.SUBSCRIBEFLOW_EMAILS_API_KEY", "sf_live_test"),
    ):
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        mock_client_cls.return_value.__aexit__.return_value = None

        await EmailService.send_welcome_email(
            email="target@example.com", first_name="Käthe"
        )

    mock_client.emails.send.assert_called_once_with(
        template_slug="welcome",
        to="target@example.com",
        variables={
            "first_name": "Käthe",
            "dashboard_url": "http://localhost:3000/dashboard",
            "docs_url": "http://localhost:3000/docs",
        },
        idempotency_key=None,
    )


@pytest.mark.asyncio
async def test_send_skips_when_api_key_not_configured():
    with patch("services.email_service.SUBSCRIBEFLOW_EMAILS_API_KEY", ""):
        result = await EmailService.send_impersonation_started_email(
            to_email="target@example.com",
            to_name="A",
            admin_name="Admin",
            reason="Support",
            started_at=None,
        )
    assert result == {"id": "test-email-id", "status": "skipped"}


@pytest.mark.asyncio
async def test_send_forwards_idempotency_key_to_sdk():
    """The literal wiring point connecting the impersonation-email
    idempotency-key feature to the SDK: the tests in
    test_impersonation_*_email.py mock EmailService._send itself, so they
    would not catch a typo'd/renamed `idempotency_key` kwarg in the actual
    SDK call inside _send. This test calls _send directly, through the
    mocked SDK client."""
    mock_client = _mock_sdk_client()
    with (
        patch("services.email_service.SubscribeFlowClient") as mock_client_cls,
        patch("services.email_service.SUBSCRIBEFLOW_EMAILS_API_KEY", "sf_live_test"),
    ):
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        mock_client_cls.return_value.__aexit__.return_value = None

        await EmailService._send(
            template_slug="impersonation-started",
            to="target@example.com",
            variables={"to_name": "Target"},
            idempotency_key="impersonation-started:42",
        )

    mock_client.emails.send.assert_called_once_with(
        template_slug="impersonation-started",
        to="target@example.com",
        variables={"to_name": "Target"},
        idempotency_key="impersonation-started:42",
    )


@pytest.mark.asyncio
async def test_send_propagates_sdk_errors():
    mock_client = AsyncMock()
    mock_client.emails.send = AsyncMock(side_effect=RuntimeError("network down"))
    with (
        patch("services.email_service.SubscribeFlowClient") as mock_client_cls,
        patch("services.email_service.SUBSCRIBEFLOW_EMAILS_API_KEY", "sf_live_test"),
    ):
        mock_client_cls.return_value.__aenter__.return_value = mock_client
        mock_client_cls.return_value.__aexit__.return_value = None

        with pytest.raises(RuntimeError, match="network down"):
            await EmailService.send_impersonation_started_email(
                to_email="target@example.com",
                to_name="A",
                admin_name="Admin",
                reason="Support",
                started_at=None,
            )


class TestFormatDuration:
    """Direct unit tests for the branching logic in _format_duration --
    previously only indirectly exercised via impersonation-ended email tests."""

    def test_minutes_and_seconds(self):
        assert (
            EmailService._format_duration(
                "2026-08-30T10:00:00+00:00", "2026-08-30T10:12:34+00:00"
            )
            == "12 min 34 sec"
        )

    def test_minutes_only(self):
        assert (
            EmailService._format_duration(
                "2026-08-30T10:00:00+00:00", "2026-08-30T10:05:00+00:00"
            )
            == "5 min"
        )

    def test_seconds_only(self):
        assert (
            EmailService._format_duration(
                "2026-08-30T10:00:00+00:00", "2026-08-30T10:00:45+00:00"
            )
            == "45 sec"
        )

    def test_zero_duration(self):
        assert (
            EmailService._format_duration(
                "2026-08-30T10:00:00+00:00", "2026-08-30T10:00:00+00:00"
            )
            == "0 sec"
        )

    def test_negative_duration_clamped_to_zero(self):
        """ended_at before started_at (clock skew, bad data) must not raise
        or produce a nonsensical negative duration."""
        assert (
            EmailService._format_duration(
                "2026-08-30T10:12:00+00:00", "2026-08-30T10:00:00+00:00"
            )
            == "0 sec"
        )

    def test_missing_started_at_returns_unknown(self):
        assert (
            EmailService._format_duration(None, "2026-08-30T10:00:00+00:00")
            == "unknown"
        )

    def test_missing_ended_at_returns_unknown(self):
        assert (
            EmailService._format_duration("2026-08-30T10:00:00+00:00", None)
            == "unknown"
        )

    def test_malformed_non_empty_timestamp_returns_unknown(self):
        """Non-empty but unparsable input (not the "missing" early-return
        path) must hit the except branch, not raise."""
        assert (
            EmailService._format_duration(
                "not-a-timestamp", "2026-08-30T10:00:00+00:00"
            )
            == "unknown"
        )
