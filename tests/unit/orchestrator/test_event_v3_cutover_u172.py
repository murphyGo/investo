"""The cutover audit reads reviewed evidence and cannot enable capabilities."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from investo.models.event_config import EVENT_V3_ACTIVE_READY, EventExecutionConfig

ROOT = Path(__file__).resolve().parents[3]


def test_default_and_preview_cannot_activate_public_schema_three():
    assert EventExecutionConfig().document_schema == 2
    assert EventExecutionConfig().mode == "off"
    assert EVENT_V3_ACTIVE_READY is False
    with pytest.raises(ValueError):
        EventExecutionConfig(mode="active", document_schema=3).validate_publication()
    with pytest.raises(ValueError):
        EventExecutionConfig(mode="preview", document_schema=3).validate_publication()


@pytest.mark.parametrize("profile", ["article_v2", "chief_editor"])
def test_article_trial_routes_existing_active_markets_and_leaves_crypto_in_shadow(profile):
    trial = EventExecutionConfig.from_env(
        {
            "INVESTO_EVENT_BRIEFING_MODE": "active",
            "INVESTO_EVENT_ARTICLE_TRIAL": "1",
            "INVESTO_EVENT_GENERATION_PROFILE": profile,
        }
    )
    trial.validate_publication()
    assert trial.profile == profile and trial.document_schema == 3
    assert trial.v3_segments == ("domestic-equity", "us-equity")
    assert trial.v2_segments == ()
    assert trial.for_segment("crypto") == EventExecutionConfig(mode="shadow")

    rollback = EventExecutionConfig.from_env({"INVESTO_EVENT_BRIEFING_MODE": "active"})
    rollback.validate_publication()
    assert rollback.v2_segments == trial.v3_segments
    assert rollback.for_segment("crypto") == trial.for_segment("crypto")


@pytest.mark.parametrize(
    "override",
    [
        {"INVESTO_EVENT_ARTICLE_TRIAL": "true"},
        {"INVESTO_EVENT_BRIEFING_MODE": "preview"},
        {"INVESTO_EVENT_DOCUMENT_SCHEMA": "2"},
        {"INVESTO_EVENT_GENERATION_PROFILE": "role_v1"},
    ],
)
def test_article_trial_rejects_conflicting_configuration(override):
    with pytest.raises(ValueError):
        EventExecutionConfig.from_env(
            {
                "INVESTO_EVENT_BRIEFING_MODE": "active",
                "INVESTO_EVENT_ARTICLE_TRIAL": "1",
                **override,
            }
        )


def test_honest_blocked_audit_succeeds_but_require_ready_fails():
    args = [
        sys.executable,
        str(ROOT / "scripts/check_event_cutover.py"),
        "--evidence",
        str(ROOT / "ops/event_v3_acceptance.json"),
        "--reviewed-code-sha",
        json.loads((ROOT / "ops/event_v3_acceptance.json").read_text())["reviewed_code_sha"],
        "--policy",
        str(ROOT / "ops/event_v3_preview_policy.json"),
    ]
    result = subprocess.run(args, capture_output=True, text=True, check=False)
    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data["status"] == "blocked" and data["release_ready"] is False
    assert all(not ready for ready in data["human_ready"].values())
    assert data["accepted_scheduled_runs"] == 0 and not data["cleanup_ready"]
    pending = subprocess.run(
        [*args, "--require-ready"], capture_output=True, text=True, check=False
    )
    assert pending.returncode == 1
