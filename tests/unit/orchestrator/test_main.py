"""Tests for ``investo.__main__`` — env validation + exit codes.

Pins AC-007-1 (5-var validation), AC-007-2 (chat-ID disjointness),
AC-007-3 (best-effort alert when token+operator-id available even on
ConfigError), AC-003-7 (top-level exception → alert(stage="orchestrator")
+ exit 1), and the complete/none/content-partial → 0/1/2 exit-code mapping.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import investo.__main__ as main_mod
from investo.models import (
    ContentCompleteness,
    FailureContext,
    NumericContainmentOutcome,
    PipelineResult,
    PipelineStatus,
    SegmentFinalizationOutcome,
    SendResult,
    SourceOutcome,
)
from investo.models.segments import CRYPTO, DOMESTIC_EQUITY, US_EQUITY

_VALID_ENV: dict[str, str] = {
    "CLAUDE_CODE_OAUTH_TOKEN": "fake-claude-token",
    "TELEGRAM_BOT_TOKEN": "1234567890:AAFakeBotTokenThatLooksLikeARealOneXYZ",
    "TELEGRAM_BRIEFING_CHANNEL_ID": "@example_public_channel",
    "TELEGRAM_OPERATOR_CHAT_ID": "12345678",
    "SITE_URL_BASE": "https://example.github.io/investo",
}


@pytest.mark.parametrize(
    ("mode", "expected_exit"), [("off", 0), ("shadow", 0), ("active", 1), ("unknown", 1)]
)
def test_event_body_enrichment_is_opt_in_and_operationally_gated(
    monkeypatch: pytest.MonkeyPatch, mode: str, expected_exit: int
) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_EVENT_BRIEFING_MODE", "off")
    monkeypatch.setenv("INVESTO_EVENT_ENRICHMENT_MODE", mode)
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == expected_exit
    if expected_exit:
        assert calls == []
    elif mode == "off":
        assert "event_enrichment_policy" not in calls[0]
    else:
        assert calls[0]["event_enrichment_policy"].mode == "shadow"


@pytest.mark.parametrize(
    ("mode", "target", "manifest", "expected_exit"),
    [
        ("off", None, None, 0),
        ("shadow", None, None, 0),
        ("active", None, None, 1),
        ("active", "2026-09-25", "saved-news-manifest.json", 0),
        ("shadow", None, "saved-news-manifest.json", 1),
        ("off", "2026-09-25", "saved-news-manifest.json", 1),
    ],
)
def test_news_window_boot_gate_and_replay_manifest_forwarding(
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    target: str | None,
    manifest: str | None,
    expected_exit: int,
) -> None:
    _set_env(monkeypatch)
    for name in (
        "INVESTO_DRY_RUN",
        "INVESTO_TARGET_DATE",
        "INVESTO_NEWS_START_UTC",
        "INVESTO_NEWS_END_UTC",
        "INVESTO_NEWS_MANIFEST_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("INVESTO_NEWS_WINDOW_MODE", mode)
    if target is not None:
        monkeypatch.setenv("INVESTO_TARGET_DATE", target)
    if manifest is not None:
        monkeypatch.setenv("INVESTO_NEWS_MANIFEST_PATH", manifest)
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == expected_exit
    if expected_exit:
        assert calls == []
    elif mode == "off":
        assert "news_window_config" not in calls[0]
        assert "news_manifest_path" not in calls[0]
    else:
        assert calls[0]["news_window_config"].mode == mode
        if manifest:
            assert calls[0]["news_manifest_path"] == Path(manifest)
            assert calls[0]["target_date"] == date.fromisoformat(target or "")


@pytest.fixture(autouse=True)
def _isolate_boot_alert_state(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[None]:
    """Each test gets its own boot-alert dedup ledger so ordering is irrelevant.

    Without this fixture the first test exercising ``_attempt_boot_alert``
    persists a ConfigError fingerprint into ``archive/_meta/operator_state/``
    (cwd-relative) and the next test sees the dedup window block its
    alert. u31 Step 2 introduced the dedup; this autouse fixture pins
    the ledger to a per-test temp dir.
    """
    monkeypatch.setenv("INVESTO_OPERATOR_STATE_DIR", str(tmp_path))
    yield


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Clear all 5 required env vars + any test-leaked values."""
    for name in main_mod._REQUIRED_ENV_VARS:
        monkeypatch.delenv(name, raising=False)
    yield


def _set_env(monkeypatch: pytest.MonkeyPatch, **overrides: str | None) -> None:
    """Set the 5 valid env vars, with overrides. ``None`` deletes."""
    env = dict(_VALID_ENV)
    for name, value in overrides.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    for name in main_mod._REQUIRED_ENV_VARS:
        if name in env:
            monkeypatch.setenv(name, env[name])
        else:
            monkeypatch.delenv(name, raising=False)


def _make_pipeline_result(
    status: PipelineStatus = PipelineStatus.SUCCESS,
    *,
    stages: dict[str, str] | None = None,
    stage_timings: dict[str, float] | None = None,
    briefing_url: str | None = None,
    source_outcomes: tuple[SourceOutcome, ...] = (),
    content_completeness: ContentCompleteness = "complete",
    segment_outcomes: tuple[SegmentFinalizationOutcome, ...] = (),
    publication_committed: bool = False,
) -> PipelineResult:
    return PipelineResult(
        target_date=date(2026, 4, 27),
        status=status,
        stages=stages or {},
        stage_timings=stage_timings or {},
        duration_seconds=1.0,
        briefing_url=briefing_url,
        source_outcomes=source_outcomes,
        content_completeness=content_completeness,
        segment_outcomes=segment_outcomes,
        publication_committed=publication_committed,
    )


@contextlib.contextmanager
def _stub_pipeline(
    monkeypatch: pytest.MonkeyPatch,
    *,
    result: PipelineResult | None = None,
    raise_exc: BaseException | None = None,
) -> Iterator[list[dict[str, Any]]]:
    """Replace ``run_pipeline`` in __main__'s import binding so tests
    don't need real u1-u4 wiring. Returns a list capturing the kwargs
    passed to each call.
    """
    captured: list[dict[str, Any]] = []

    async def _fake_run_pipeline(
        target_date: date | None = None,
        **kwargs: Any,
    ) -> PipelineResult:
        captured.append({"target_date": target_date, **kwargs})
        if raise_exc is not None:
            raise raise_exc
        return result if result is not None else _make_pipeline_result()

    monkeypatch.setattr(main_mod, "run_pipeline", _fake_run_pipeline)
    yield captured


@contextlib.contextmanager
def _capture_alerts(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[FailureContext]]:
    """Intercept the boot-alert path by replacing OperatorAlerter in
    __main__'s import binding with a stub that records ``alert`` calls.
    """
    captured: list[FailureContext] = []

    class _StubAlerter:
        def __init__(self, **kwargs: Any) -> None:
            self._kwargs = kwargs

        async def alert(self, ctx: FailureContext) -> SendResult:
            captured.append(ctx)
            return SendResult(ok=True, message_id=1)

    monkeypatch.setattr(main_mod, "OperatorAlerter", _StubAlerter)
    yield captured


# ---------------------------------------------------------------------------
# AC-007-1 — missing env vars
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("missing", list(main_mod._REQUIRED_ENV_VARS))
def test_main_returns_1_when_required_var_missing(
    monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    """Each of the 5 required env vars individually missing → exit 1."""
    _set_env(monkeypatch, **{missing: None})
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch):
        assert main_mod.main() == 1


def test_main_treats_empty_string_as_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GitHub Secrets surface as empty string when unset; treat that
    the same as absent.
    """
    _set_env(monkeypatch, CLAUDE_CODE_OAUTH_TOKEN="")
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch):
        assert main_mod.main() == 1


def test_main_returns_1_with_multiple_missing_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_env(
        monkeypatch,
        CLAUDE_CODE_OAUTH_TOKEN=None,
        TELEGRAM_BRIEFING_CHANNEL_ID=None,
        SITE_URL_BASE=None,
    )
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch):
        assert main_mod.main() == 1


# ---------------------------------------------------------------------------
# AC-007-2 — chat-ID disjointness
# ---------------------------------------------------------------------------


def test_main_rejects_equal_channel_and_operator_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Briefing channel == operator chat → ConfigError → exit 1."""
    _set_env(
        monkeypatch,
        TELEGRAM_BRIEFING_CHANNEL_ID="same-id",
        TELEGRAM_OPERATOR_CHAT_ID="same-id",
    )
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        rc = main_mod.main()
    assert rc == 1
    # Pipeline never invoked — disjointness is checked before
    # construction per CLAUDE.md #5.
    assert calls == []


@pytest.mark.parametrize(
    ("channel", "operator"),
    [
        # H2 regression — without strip(), each of these pairs would
        # bypass the disjointness check (raw strings unequal) but
        # Telegram resolves both to the same chat. The fix strips both
        # sides so the check is whitespace-tolerant.
        ("@invest_brief", " @invest_brief"),  # leading space on operator.
        ("@invest_brief", "@invest_brief "),  # trailing space on operator.
        (" @invest_brief", "@invest_brief"),  # leading space on channel.
        ("@invest_brief\n", "@invest_brief"),  # trailing newline.
        ("@invest_brief\t", "\t@invest_brief"),  # mixed whitespace.
    ],
)
def test_main_rejects_chat_ids_equal_after_whitespace_strip(
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
    operator: str,
) -> None:
    """H2 regression — chat-ID disjointness MUST be whitespace-
    tolerant. A single stray space in one of the two GitHub Secrets
    used to silently bypass CLAUDE.md #5 and route operator alerts to
    the public channel.
    """
    _set_env(
        monkeypatch,
        TELEGRAM_BRIEFING_CHANNEL_ID=channel,
        TELEGRAM_OPERATOR_CHAT_ID=operator,
    )
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        rc = main_mod.main()
    assert rc == 1
    # Disjointness rejected → pipeline never invoked.
    assert calls == []


# ---------------------------------------------------------------------------
# AC-007-3 — best-effort alert on ConfigError when token+operator present
# ---------------------------------------------------------------------------


def test_main_attempts_boot_alert_on_config_error_when_alert_prereqs_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``TELEGRAM_BOT_TOKEN`` + ``TELEGRAM_OPERATOR_CHAT_ID`` present
    but other vars missing → ConfigError → boot-alert attempted with
    stage="orchestrator".
    """
    _set_env(monkeypatch, CLAUDE_CODE_OAUTH_TOKEN=None, SITE_URL_BASE=None)
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch) as alerts:
        assert main_mod.main() == 1

    assert len(alerts) == 1
    assert alerts[0].stage == "orchestrator"
    assert alerts[0].error_type == "ConfigError"


def test_main_retries_boot_alert_delivery_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Boot/top-level alerts follow FR-007's retry slice too."""
    _set_env(monkeypatch, CLAUDE_CODE_OAUTH_TOKEN=None, SITE_URL_BASE=None)
    alerts: list[FailureContext] = []

    class _FlakyAlerter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def alert(self, ctx: FailureContext) -> SendResult:
            alerts.append(ctx)
            if len(alerts) == 1:
                return SendResult(ok=False, error="temporary telegram failure")
            return SendResult(ok=True, message_id=2)

    monkeypatch.setattr(main_mod, "OperatorAlerter", _FlakyAlerter)
    with _stub_pipeline(monkeypatch):
        assert main_mod.main() == 1

    assert len(alerts) == 2
    assert alerts[0].stage == "orchestrator"


def test_main_skips_boot_alert_when_bot_token_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without TELEGRAM_BOT_TOKEN, alert prereq fails → no alert
    attempt (we have no way to authenticate the bot). Pipeline still
    exits 1; GHA email default is the operator's only signal.
    """
    _set_env(monkeypatch, TELEGRAM_BOT_TOKEN=None)
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch) as alerts:
        assert main_mod.main() == 1
    assert alerts == []


def test_main_skips_boot_alert_when_operator_chat_id_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_env(monkeypatch, TELEGRAM_OPERATOR_CHAT_ID=None)
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch) as alerts:
        assert main_mod.main() == 1
    assert alerts == []


# ---------------------------------------------------------------------------
# Site URL parsing
# ---------------------------------------------------------------------------


def test_main_rejects_malformed_site_url_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unparseable URL → ConfigError → exit 1."""
    _set_env(monkeypatch, SITE_URL_BASE="not-a-url")
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch):
        assert main_mod.main() == 1


def test_validate_env_marks_malformed_site_url_as_bad_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from investo.orchestrator.errors import ConfigError as _ConfigError

    _set_env(monkeypatch, SITE_URL_BASE="not-a-url")
    with pytest.raises(_ConfigError) as exc_info:
        main_mod._validate_env()
    assert exc_info.value.missing_vars == ()
    assert exc_info.value.bad_value_var == "SITE_URL_BASE"


def test_main_accepts_https_site_url_base(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Happy URL parses cleanly and is forwarded to run_pipeline."""
    _set_env(monkeypatch)
    with (
        _stub_pipeline(monkeypatch) as calls,
        _capture_alerts(monkeypatch),
    ):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert "site_url_base" in calls[0]
    assert "example.github.io/investo" in str(calls[0]["site_url_base"])


# ---------------------------------------------------------------------------
# u27 — OpenAI opt-in cost guard
# ---------------------------------------------------------------------------


def test_validate_env_accepts_openai_visuals_disabled_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default (flag absent) keeps OPENAI_API_KEY optional."""
    _set_env(monkeypatch)
    monkeypatch.delenv("INVESTO_OPENAI_VISUALS", raising=False)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    # Does not raise — OpenAI surface stays disabled by default.
    main_mod._validate_env()


def test_validate_env_accepts_openai_visuals_explicit_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Explicit ``INVESTO_OPENAI_VISUALS=0`` (workflow default) is fine
    even without the API key — the surface stays disabled.
    """
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_OPENAI_VISUALS", "0")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    main_mod._validate_env()


def test_validate_env_rejects_openai_opt_in_without_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``INVESTO_OPENAI_VISUALS=1`` without ``OPENAI_API_KEY`` →
    ConfigError. Fails closed at boot per CLAUDE.md #4 (free APIs only)
    so the operator cannot accidentally enable a cost-bearing surface
    without configuring the matching secret.
    """
    from investo.orchestrator.errors import ConfigError as _ConfigError

    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_OPENAI_VISUALS", "1")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(_ConfigError) as exc_info:
        main_mod._validate_env()
    assert exc_info.value.missing_vars == ("OPENAI_API_KEY",)


def test_validate_env_accepts_openai_opt_in_with_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both flag and key set → passes. (Behaviour beyond
    ``_validate_env`` — the visuals layer reads the key directly — is
    not exercised here; this only pins the boot-time check.)"""
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_OPENAI_VISUALS", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234")
    main_mod._validate_env()


# ---------------------------------------------------------------------------
# Exit-code mapping (public content completeness → int)
# ---------------------------------------------------------------------------


_CONTENT_PARTIAL_OUTCOMES = (
    SegmentFinalizationOutcome(segment=DOMESTIC_EQUITY, state="finalized"),
    SegmentFinalizationOutcome(
        segment=US_EQUITY,
        state="trust_blocked",
        issue_codes=("entity.fact_contradiction",),
    ),
    SegmentFinalizationOutcome(segment=CRYPTO, state="finalized"),
)

_COMPLETE_WITH_DEGRADED_OUTCOMES = (
    SegmentFinalizationOutcome(
        segment=DOMESTIC_EQUITY,
        state="finalized_degraded",
        issue_codes=("numeric.anchor_assertion",),
        numeric_containment_outcomes=(
            NumericContainmentOutcome(
                target_date=date(2026, 4, 27),
                segment=DOMESTIC_EQUITY,
                symbol="^KS11",
                region_id="section:2",
                line_kind="table_row",
                action="excluded",
                issue_codes=("numeric.anchor_assertion",),
                claim_digest="0" * 64,
            ),
        ),
    ),
    SegmentFinalizationOutcome(segment=US_EQUITY, state="finalized"),
    SegmentFinalizationOutcome(segment=CRYPTO, state="finalized"),
)


@pytest.mark.parametrize(
    ("status", "content_completeness", "segment_outcomes", "expected_rc"),
    [
        (PipelineStatus.SUCCESS, "complete", (), 0),
        (PipelineStatus.PARTIAL, "complete", (), 0),
        (PipelineStatus.PARTIAL, "partial", _CONTENT_PARTIAL_OUTCOMES, 2),
        (PipelineStatus.FAILED, "none", (), 1),
        (PipelineStatus.FAILED, "complete", (), 1),
        (PipelineStatus.FAILED, "partial", _CONTENT_PARTIAL_OUTCOMES, 1),
    ],
)
def test_main_exit_code_maps_public_content_disposition(
    monkeypatch: pytest.MonkeyPatch,
    status: PipelineStatus,
    content_completeness: ContentCompleteness,
    segment_outcomes: tuple[SegmentFinalizationOutcome, ...],
    expected_rc: int,
) -> None:
    """A failed uncommitted publication overrides its partial finalized count."""
    _set_env(monkeypatch)
    result = _make_pipeline_result(
        status,
        content_completeness=content_completeness,
        segment_outcomes=segment_outcomes,
    )
    with _stub_pipeline(monkeypatch, result=result), _capture_alerts(monkeypatch):
        assert main_mod.main() == expected_rc


def test_main_writes_bounded_github_outputs_for_content_partial(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _set_env(monkeypatch)
    output_path = tmp_path / "github-output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_path))
    result = _make_pipeline_result(
        PipelineStatus.PARTIAL,
        content_completeness="partial",
        segment_outcomes=_CONTENT_PARTIAL_OUTCOMES,
        publication_committed=True,
    )

    with _stub_pipeline(monkeypatch, result=result), _capture_alerts(monkeypatch):
        assert main_mod.main() == 2

    assert output_path.read_text(encoding="utf-8").splitlines() == [
        "pipeline_status=partial",
        "content_completeness=partial",
        "publication_committed=true",
        "expected_segments=3",
        "finalized_segments=2",
        "published_segments=2",
    ]


def test_github_outputs_count_finalized_degraded_as_published_document(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_path = tmp_path / "github-output.txt"
    summary_path = tmp_path / "github-summary.md"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_path))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    result = _make_pipeline_result(
        PipelineStatus.SUCCESS,
        content_completeness="complete",
        segment_outcomes=_COMPLETE_WITH_DEGRADED_OUTCOMES,
        publication_committed=True,
    )

    main_mod._write_github_outputs(result)
    main_mod._write_github_step_summary(result)

    output = output_path.read_text(encoding="utf-8")
    assert "finalized_segments=3" in output
    assert "published_segments=3" in output
    summary = summary_path.read_text(encoding="utf-8")
    assert "Public segments: `3/3` finalized, `3` published" in summary


def test_github_outputs_report_zero_published_without_commit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    output_path = tmp_path / "github-output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_path))
    result = _make_pipeline_result(
        PipelineStatus.PARTIAL,
        content_completeness="partial",
        segment_outcomes=_CONTENT_PARTIAL_OUTCOMES,
    )

    main_mod._write_github_outputs(result)

    assert "publication_committed=false" in output_path.read_text(encoding="utf-8")
    assert "published_segments=0" in output_path.read_text(encoding="utf-8")


def test_main_writes_redacted_github_step_summary_for_partial_result(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Any,
) -> None:
    _set_env(monkeypatch)
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    result = _make_pipeline_result(
        PipelineStatus.PARTIAL,
        stages={
            "collect": "ok",
            "visual_assets": "failed: Telegram 1234567890:AAFakeBotTokenThatLooksLikeARealOneXYZ",
            "notify_briefing": (
                "failed: Telegram 1234567890:AAFakeBotTokenThatLooksLikeARealOneXYZ chat 12345678"
            ),
        },
        stage_timings={
            "collect": 0.12,
            "visual_assets": 0.23,
            "generate:crypto": 12.34,
            "notify_briefing": 0.34,
        },
        briefing_url="https://example.github.io/investo/archive/domestic-equity/2026/04/2026-04-27/",
        source_outcomes=(
            SourceOutcome.ok("fast-source", "news", item_count=2, elapsed_s=0.1),
            SourceOutcome.zero("slow-source", "macro", elapsed_s=9.87),
        ),
    )

    with _stub_pipeline(monkeypatch, result=result), _capture_alerts(monkeypatch):
        assert main_mod.main() == 0

    summary = summary_path.read_text(encoding="utf-8")
    assert "Status: `partial`" in summary
    assert "/archive/domestic-equity/2026/04/2026-04-27/" in summary
    assert "visual_assets" in summary
    assert "generate:crypto" in summary
    assert "timing" in summary
    assert "### Slowest Sources" in summary
    assert "slow-source" in summary
    assert "9.87" in summary
    assert "notify_briefing" in summary
    assert "[REDACTED]" in summary
    assert "AAFakeBotToken" not in summary
    assert "12345678" not in summary


def test_github_step_summary_reports_public_document_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    result = _make_pipeline_result(
        PipelineStatus.PARTIAL,
        content_completeness="partial",
        segment_outcomes=_CONTENT_PARTIAL_OUTCOMES,
        publication_committed=True,
    )

    main_mod._write_github_step_summary(result)

    summary = summary_path.read_text(encoding="utf-8")
    assert "Content completeness: `partial`" in summary
    assert "Publication committed: `true`" in summary
    assert "Public segments: `2/3` finalized, `2` published" in summary
    assert "### Public Documents" in summary
    assert "| domestic-equity | finalized | - |" in summary
    assert "| us-equity | trust_blocked | entity.fact_contradiction |" in summary
    assert "| crypto | finalized | - |" in summary


def test_github_step_summary_exposes_only_bounded_residual_codes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    result = _make_pipeline_result(
        PipelineStatus.PARTIAL,
        content_completeness="none",
        segment_outcomes=(
            SegmentFinalizationOutcome(
                segment=US_EQUITY,
                state="trust_blocked",
                issue_codes=(
                    "markdown.href_ellipsis",
                    "document.fallback_exhausted",
                ),
            ),
        ),
    )

    main_mod._write_github_step_summary(result)

    summary = summary_path.read_text(encoding="utf-8")
    assert (
        "| us-equity | trust_blocked | document.fallback_exhausted, markdown.href_ellipsis |"
    ) in summary
    for forbidden in (
        "private label",
        "example.invalid",
        "synthetic-secret",
        "section:2",
        "inline_link",
        "https://example.invalid/path/...",
    ):
        assert forbidden not in summary


def test_github_step_summary_bounds_finalization_code_count(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    summary_path = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary_path))
    codes = tuple(f"gate.issue_{index}" for index in range(10))
    result = _make_pipeline_result(
        PipelineStatus.PARTIAL,
        content_completeness="none",
        segment_outcomes=(
            SegmentFinalizationOutcome(
                segment=DOMESTIC_EQUITY,
                state="trust_blocked",
                issue_codes=codes,
            ),
        ),
    )

    main_mod._write_github_step_summary(result)

    summary = summary_path.read_text(encoding="utf-8")
    assert "gate.issue_7" in summary
    assert "gate.issue_8" not in summary
    assert "... (+2)" in summary


# ---------------------------------------------------------------------------
# AC-003-7 — top-level exception → alert + exit 1
# ---------------------------------------------------------------------------


def test_main_top_level_exception_attempts_alert_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``run_pipeline`` raises an unexpected programmer error
    (KeyError, etc.) → main() catches per AC-003-7, attempts alert
    with stage="orchestrator", returns 1. Does NOT propagate the
    exception.
    """
    _set_env(monkeypatch)
    with (
        _stub_pipeline(monkeypatch, raise_exc=KeyError("missing fixture")),
        _capture_alerts(monkeypatch) as alerts,
    ):
        assert main_mod.main() == 1
    # Alert was attempted with stage="orchestrator".
    assert len(alerts) == 1
    assert alerts[0].stage == "orchestrator"
    assert alerts[0].error_type == "KeyError"


def test_main_top_level_exception_does_not_mask_failure_when_alert_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Top-level exception with no alert prereqs → exit 1 without
    raising even though no alert can be sent.
    """
    _set_env(monkeypatch, TELEGRAM_BOT_TOKEN=None)
    with (
        _stub_pipeline(monkeypatch, raise_exc=RuntimeError("synthetic")),
        _capture_alerts(monkeypatch) as alerts,
    ):
        assert main_mod.main() == 1
    assert alerts == []  # no alert prereq.


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_main_happy_path_runs_pipeline_and_exits_0(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """All env vars valid, run_pipeline returns SUCCESS → exit 0."""
    _set_env(monkeypatch)
    with (
        _stub_pipeline(monkeypatch) as calls,
        _capture_alerts(monkeypatch) as alerts,
    ):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert alerts == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("repository", "event", "target", "profile", "confirmed", "expected_exit"),
    [
        ("murphyGo/automation-runtime", "schedule", "", "article_v2", "", 0),
        ("murphyGo/investo", "schedule", "", "article_v2", "", 1),
        ("murphyGo/automation-runtime", "workflow_dispatch", "", "article_v2", "", 1),
        ("murphyGo/automation-runtime", "schedule", "live", "article_v2", "", 1),
        ("murphyGo/automation-runtime", "schedule", "", "chief_editor", "live", 0),
        ("murphyGo/automation-runtime", "workflow_dispatch", "live", "chief_editor", "live", 0),
        ("murphyGo/automation-runtime", "workflow_dispatch", "", "chief_editor", "live", 1),
        (
            "murphyGo/automation-runtime",
            "workflow_dispatch",
            "2024-01-01",
            "chief_editor",
            "live",
            1,
        ),
        ("murphyGo/automation-runtime", "workflow_dispatch", "live", "chief_editor", "", 1),
        ("murphyGo/investo", "workflow_dispatch", "live", "chief_editor", "live", 1),
    ],
)
async def test_article_trial_boot_boundary(
    monkeypatch: pytest.MonkeyPatch,
    repository: str,
    event: str,
    target: str,
    profile: str,
    confirmed: str,
    expected_exit: int,
) -> None:
    _set_env(monkeypatch)
    live = main_mod.resolve_target_date(main_mod.datetime.now(main_mod.UTC)).isoformat()
    for name, value in {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": repository,
        "GITHUB_EVENT_NAME": event,
        "GITHUB_REF": "refs/heads/main",
        "INVESTO_RUNTIME_VISIBILITY": "private",
        "INVESTO_LLM_PROVIDER": "codex",
        "INVESTO_CODEX_MODEL": "gpt-6-astra",
        "INVESTO_CODEX_HOME": "/synthetic/codex-home",
        "INVESTO_EVENT_BRIEFING_MODE": "active",
        "INVESTO_EVENT_ARTICLE_TRIAL": "1",
        "INVESTO_EVENT_GENERATION_PROFILE": profile,
        "INVESTO_CONFIRMED_EDITION_DATE": live if confirmed == "live" else confirmed,
        "INVESTO_TARGET_DATE": live if target == "live" else target,
    }.items():
        monkeypatch.setenv(name, value)

    def runner(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("boot test must not access the model")

    async def checkpoint() -> None:
        pytest.fail("boot test must not checkpoint authentication")

    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert (
            await main_mod._async_main(llm_runner=runner, before_publication=checkpoint)
            == expected_exit
        )
    if expected_exit == 0:
        assert calls[0]["event_config"].v3_segments == (DOMESTIC_EQUITY, US_EQUITY)
        assert calls[0]["target_date"] is None
        if profile == "chief_editor":
            assert main_mod.resolve_target_date(calls[0]["run_started_at"]).isoformat() == live
    else:
        assert calls == []


def test_main_does_not_invoke_run_pipeline_on_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """ConfigError fails fast — no pipeline invocation, no httpx
    client constructed.
    """
    _set_env(monkeypatch, SITE_URL_BASE=None)
    with (
        _stub_pipeline(monkeypatch) as calls,
        _capture_alerts(monkeypatch),
    ):
        assert main_mod.main() == 1
    assert calls == []


# ---------------------------------------------------------------------------
# _missing_env_vars helper
# ---------------------------------------------------------------------------


def test_missing_env_vars_returns_in_declaration_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Order of returned names matches declaration order — operator
    alert text shows them in the AC-007-1 contract order.
    """
    # Set only the 2nd and 4th — the 1st, 3rd, 5th should report missing.
    _set_env(
        monkeypatch,
        CLAUDE_CODE_OAUTH_TOKEN=None,
        TELEGRAM_BRIEFING_CHANNEL_ID=None,
        SITE_URL_BASE=None,
    )
    missing = main_mod._missing_env_vars()
    assert missing == (
        "CLAUDE_CODE_OAUTH_TOKEN",
        "TELEGRAM_BRIEFING_CHANNEL_ID",
        "SITE_URL_BASE",
    )


def test_missing_env_vars_empty_tuple_when_all_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _set_env(monkeypatch)
    assert main_mod._missing_env_vars() == ()


# ---------------------------------------------------------------------------
# Best-effort alert robustness — never lets exceptions propagate
# ---------------------------------------------------------------------------


def test_main_alert_construction_failure_silenced(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If FailureContext construction fails for some reason (e.g. pydantic
    validation rejects a synthetic edge case), the alert path swallows
    silently — pipeline still exits 1.
    """
    _set_env(monkeypatch, CLAUDE_CODE_OAUTH_TOKEN=None)

    # Force FailureContext construction to fail by patching it with
    # a stub that always raises ValidationError.
    class _BrokenFailureContext:
        def __init__(self, **kwargs: Any) -> None:
            raise ValueError("synthetic")

    monkeypatch.setattr(main_mod, "FailureContext", _BrokenFailureContext)
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch):
        rc = main_mod.main()
    assert rc == 1


@pytest.mark.parametrize(
    "exc",
    [
        pytest.param(OSError("synthetic transport failure"), id="transport"),
        pytest.param(ValueError("synthetic validation failure"), id="construction"),
        pytest.param(Exception("synthetic future contract failure"), id="future-contract"),
    ],
)
def test_main_alerter_dispatch_exception_silenced(
    monkeypatch: pytest.MonkeyPatch,
    exc: Exception,
) -> None:
    """Alerter exceptions never mask the underlying boot failure."""
    _set_env(monkeypatch, CLAUDE_CODE_OAUTH_TOKEN=None)

    class _RaisingAlerter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def alert(self, ctx: FailureContext) -> SendResult:
            raise exc

    monkeypatch.setattr(main_mod, "OperatorAlerter", _RaisingAlerter)
    with _stub_pipeline(monkeypatch):
        assert main_mod.main() == 1


# ---------------------------------------------------------------------------
# Integration sanity — main() forwards correct args to run_pipeline
# ---------------------------------------------------------------------------


def test_main_forwards_publisher_alerter_and_site_url_base_to_pipeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the orchestrator sees the constructed publisher / alerter
    / site_url_base — these are critical for CLAUDE.md #5 + AC-007-2.
    """
    _set_env(monkeypatch)
    with (
        _stub_pipeline(monkeypatch) as calls,
        _capture_alerts(monkeypatch),
    ):
        assert main_mod.main() == 0
    assert len(calls) == 1
    kwargs = calls[0]
    assert "publisher" in kwargs
    assert "alerter" in kwargs
    assert "site_url_base" in kwargs


# ---------------------------------------------------------------------------
# INVESTO_TARGET_DATE override (u6 workflow_dispatch backfill input)
# ---------------------------------------------------------------------------


def test_main_target_date_override_absent_forwards_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Default cron path — env var unset → ``target_date=None``
    forwarded to ``run_pipeline`` so its
    ``resolve_target_date(now_utc)`` runs.
    """
    _set_env(monkeypatch)
    monkeypatch.delenv("INVESTO_TARGET_DATE", raising=False)
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert calls[0]["target_date"] is None


def test_main_target_date_override_empty_string_forwards_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the YAML ``workflow_dispatch`` input is left blank, GHA
    sets the env var to ``""``. Same semantics as absent.
    """
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", "")
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert calls[0]["target_date"] is None


def test_main_target_date_override_whitespace_only_forwards_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Operator paste leaves ``"  "`` in the input → treat as absent."""
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", "   ")
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert calls[0]["target_date"] is None


def test_main_target_date_override_valid_iso_forwards_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Valid ISO-8601 ``YYYY-MM-DD`` → forwarded as a ``date`` instance
    so ``run_pipeline`` skips the ``resolve_target_date`` call.
    """
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", "2026-04-25")
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert calls[0]["target_date"] == date(2026, 4, 25)


def test_main_target_date_override_strips_whitespace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Operator-pasted leading/trailing whitespace tolerated."""
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", "  2026-04-25 \n")
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == 0
    assert len(calls) == 1
    assert calls[0]["target_date"] == date(2026, 4, 25)


@pytest.mark.parametrize(
    "bad",
    [
        "2026/04/25",  # wrong separator
        "04-25-2026",  # MM-DD-YYYY (wrong order)
        "2026-13-01",  # invalid month
        "2026-04-31",  # invalid day for April
        "yesterday",  # natural language
        "2026-04",  # missing day
    ],
)
def test_main_target_date_override_malformed_exits_1(
    monkeypatch: pytest.MonkeyPatch,
    bad: str,
) -> None:
    """Malformed override → ConfigError → exit 1. Fail-fast: an
    operator's typo MUST NOT silently roll back to the cron-resolved
    date (which would publish for the wrong date entirely).
    """
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", bad)
    with _stub_pipeline(monkeypatch) as calls, _capture_alerts(monkeypatch):
        assert main_mod.main() == 1
    # Pipeline never invoked on the malformed-override fail-fast path.
    assert calls == []


def test_main_target_date_override_malformed_attempts_boot_alert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Malformed override is a ConfigError → AC-007-3 best-effort alert
    fires when alert prereqs (BOT_TOKEN + OPERATOR_CHAT_ID) are present.
    """
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", "not-a-date")
    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch) as alerts:
        assert main_mod.main() == 1
    assert len(alerts) == 1
    assert alerts[0].stage == "orchestrator"
    assert alerts[0].error_type == "ConfigError"


def test_boot_alert_redacts_config_error_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = "1234567890:AAFakeBotTokenThatLooksLikeARealOneXYZ"
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", token)

    with _stub_pipeline(monkeypatch), _capture_alerts(monkeypatch) as alerts:
        assert main_mod.main() == 1

    assert len(alerts) == 1
    assert token not in alerts[0].error_message
    assert "[REDACTED" in alerts[0].error_message


def test_boot_alert_dispatch_exception_logs_warning_and_does_not_record_ledger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _set_env(monkeypatch)
    monkeypatch.setenv("INVESTO_TARGET_DATE", "bad-date")

    class _RaisingAlerter:
        def __init__(self, **kwargs: Any) -> None:
            pass

        async def alert(self, ctx: FailureContext) -> SendResult:
            raise RuntimeError("telegram unavailable")

    monkeypatch.setattr(main_mod, "OperatorAlerter", _RaisingAlerter)

    with _stub_pipeline(monkeypatch), caplog.at_level("WARNING", logger="investo"):
        assert main_mod.main() == 1

    assert "[boot_alert] dispatch failed" in caplog.text
    assert not (tmp_path / "boot_alerts.json").exists()


def test_resolve_target_date_override_helper_returns_none_when_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct unit test of the helper without going through main()."""
    monkeypatch.delenv("INVESTO_TARGET_DATE", raising=False)
    assert main_mod._resolve_target_date_override() is None


def test_resolve_target_date_override_helper_returns_date_when_valid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("INVESTO_TARGET_DATE", "2026-04-25")
    assert main_mod._resolve_target_date_override() == date(2026, 4, 25)


def test_resolve_target_date_override_helper_raises_on_malformed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from investo.orchestrator.errors import ConfigError as _ConfigError

    monkeypatch.setenv("INVESTO_TARGET_DATE", "garbage")
    with pytest.raises(_ConfigError) as exc_info:
        main_mod._resolve_target_date_override()
    # Discriminator: bad_value_var carries the present-but-malformed
    # override name so absence and malformed values stay distinct.
    assert exc_info.value.missing_vars == ()
    assert exc_info.value.bad_value_var == "INVESTO_TARGET_DATE"
    assert "ISO-8601" in str(exc_info.value)


@pytest.mark.parametrize("bad", ["2023-12-31", "2206-04-25"])
def test_resolve_target_date_override_helper_raises_on_unsupported_date(
    monkeypatch: pytest.MonkeyPatch,
    bad: str,
) -> None:
    from investo.orchestrator.errors import ConfigError as _ConfigError

    monkeypatch.setenv("INVESTO_TARGET_DATE", bad)
    with pytest.raises(_ConfigError) as exc_info:
        main_mod._resolve_target_date_override()
    assert exc_info.value.missing_vars == ()
    assert exc_info.value.bad_value_var == "INVESTO_TARGET_DATE"
    assert "valid supported ISO-8601 date" in str(exc_info.value)
