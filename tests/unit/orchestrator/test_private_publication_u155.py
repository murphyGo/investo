from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
HELPER = ROOT / "ops/private-runtime/git-credential-investo.sh"
PRODUCTION = ROOT / "ops/private-runtime/production-briefing.yml"


@pytest.mark.parametrize(
    ("page_state", "should_dispatch"),
    [
        ("queued", False),
        ("in_progress", False),
        ("waiting", False),
        ("pending", False),
        ("requested", False),
        ("success", False),
        ("failure", True),
        ("cancelled", True),
        ("timed_out", True),
        ("skipped", True),
        ("missing", True),
    ],
)
def test_pages_retries_failed_deployment_without_duplicate_active_run(
    page_state: str, should_dispatch: bool, tmp_path: Path
) -> None:
    workflow = yaml.load(PRODUCTION.read_text(), Loader=yaml.BaseLoader)
    pages = next(
        step
        for step in workflow["jobs"]["briefing"]["steps"]
        if step["name"] == "Ensure Pages deployment"
    )
    gh = tmp_path / "gh"
    gh.write_text(
        '#!/bin/sh\ncase "$1 $2" in\n'
        '  "run list") printf "%s\\n" "$TEST_PAGE_STATE" ;;\n'
        '  "workflow run") printf "%s\\n" "$*" > "$TEST_DISPATCH" ;;\n'
        "  *) exit 1 ;;\nesac\n"
    )
    gh.chmod(0o700)
    dispatch = tmp_path / "dispatch"
    result = subprocess.run(
        ["bash", "-c", pages["run"]],
        text=True,
        capture_output=True,
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "TEST_PAGE_STATE": page_state,
            "TEST_DISPATCH": str(dispatch),
            "PUBLISHED_SHA": "a" * 40,
            "PIPELINE_STARTED_AT": str(int(time.time())),
        },
    )
    assert result.returncode == 0, result.stderr
    assert dispatch.exists() == should_dispatch
    if should_dispatch:
        assert dispatch.read_text().strip() == (
            "workflow run pages.yml --repo murphyGo/investo --ref main"
        )


@pytest.mark.parametrize("path", ["murphyGo/investo", "murphyGo/investo.git"])
def test_git_gets_publisher_token_only_for_public_destination(path: str, tmp_path: Path) -> None:
    result = subprocess.run(
        [
            "git",
            "-c",
            f"credential.helper=!sh {HELPER}",
            "-c",
            "credential.useHttpPath=true",
            "credential",
            "fill",
        ],
        input=f"protocol=https\nhost=github.com\npath={path}\n\n",
        text=True,
        capture_output=True,
        cwd=tmp_path,
        env={
            "PATH": os.defpath,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "INVESTO_PUBLIC_PUBLISH_TOKEN": "synthetic-publish",
        },
    )
    assert result.returncode == 0
    assert "password=synthetic-publish" in result.stdout
    assert "synthetic-publish" not in result.stderr


@pytest.mark.parametrize(
    "credential_request",
    [
        "protocol=https\nhost=evil.invalid\npath=murphyGo/investo\n\n",
        "protocol=http\nhost=github.com\npath=murphyGo/investo\n\n",
        "protocol=https\nhost=github.com\npath=murphyGo/investo-runtime\n\n",
        "protocol=https\nhost=github.com\n\n",
    ],
)
def test_helper_rejects_other_destinations(credential_request: str) -> None:
    result = subprocess.run(
        ["sh", str(HELPER), "get"],
        input=credential_request,
        text=True,
        capture_output=True,
        env={"PATH": os.defpath, "INVESTO_PUBLIC_PUBLISH_TOKEN": "synthetic-publish"},
    )
    assert result.stdout == "" and result.stderr == ""


def test_production_is_gated_and_preserves_publication_boundaries() -> None:
    raw = PRODUCTION.read_text()
    workflow = yaml.load(raw, Loader=yaml.BaseLoader)
    job = workflow["jobs"]["briefing"]
    assert "vars.CODEX_PRODUCTION_ENABLED == '1'" in job["if"]
    assert "github.event.repository.private == true" in job["if"]
    assert workflow["concurrency"]["group"] == "investo-codex-auth-v1"
    assert workflow["concurrency"]["cancel-in-progress"] == "false"
    assert job["environment"] == "codex-runtime"
    assert job["env"]["INVESTO_LLM_PROVIDER"] == "codex"
    assert job["env"]["INVESTO_CODEX_MODEL"] == "gpt-6-astra"
    assert job["env"]["INVESTO_DRY_RUN"] == "0"
    public_workflow = yaml.load(
        (ROOT / ".github/workflows/daily-briefing.yml").read_text(), Loader=yaml.BaseLoader
    )
    public_pipeline = next(
        step
        for public_job in public_workflow["jobs"].values()
        for step in public_job["steps"]
        if step.get("id") == "pipeline"
    )
    for name in (
        "INVESTO_EVENT_BRIEFING_MODE",
        "INVESTO_NEWS_WINDOW_MODE",
        "INVESTO_EVENT_ENRICHMENT_MODE",
    ):
        assert job["env"][name] == public_pipeline["env"][name]
    assert "CODEX_AUTH_JSON" not in job["env"]
    steps = job["steps"]
    pipeline = next(step for step in steps if step.get("id") == "pipeline")
    assert pipeline["working-directory"] == "public-data"
    assert 'python" -I -m investo.orchestrator.codex_runtime' in pipeline["run"]
    assert (
        pipeline["env"]["INVESTO_PUBLIC_PUBLISH_TOKEN"]
        == "${{ secrets.INVESTO_PUBLIC_PUBLISH_TOKEN }}"
    )
    assert all(
        step["with"]["persist-credentials"] == "false"
        for step in steps
        if step.get("uses", "").startswith("actions/checkout@")
    )
    pages = next(step for step in steps if step["name"] == "Ensure Pages deployment")
    assert pages["if"] == (
        "steps.pipeline.outputs.publication_committed == 'true' || "
        "steps.pipeline.outputs.insights_publication_committed == 'true'"
    )
    assert "--repo murphyGo/investo" in pages["run"]
    assert "--commit" in pages["run"]
    assert steps[-1]["if"] == "always()"
    uploads = [
        step for step in steps if step.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert len(uploads) == 1
    assert uploads[0]["name"] == "Retain public insights observation metadata"
    assert uploads[0]["with"]["path"] == "${{ steps.insights_observation.outputs.artifact_path }}"
    assert uploads[0]["with"]["include-hidden-files"] == "false"
    assert uploads[0]["with"]["retention-days"] == "7"
    for step in steps:
        if "run" in step:
            result = subprocess.run(
                ["bash", "-n"], input=step["run"], text=True, capture_output=True
            )
            assert result.returncode == 0, result.stderr
            assert "${{ inputs." not in step["run"]


@pytest.mark.parametrize(
    ("event", "chief", "article", "manual", "mode", "expected", "profile"),
    [
        ("schedule", "c", "b", "", "active", "c", "chief_editor"),
        ("schedule", "", "b", "", "active", "b", ""),
        ("schedule", "", "", "", "active", "a", ""),
        ("schedule", "c", "b", "", "shadow", "a", ""),
        ("workflow_dispatch", "c", "b", "false", "active", "a", ""),
        ("workflow_dispatch", "c", "b", "true", "active", "c", "chief_editor"),
        ("workflow_dispatch", "", "b", "true", "active", None, ""),
        ("workflow_dispatch", "c", "b", "true", "shadow", None, ""),
        ("schedule", "x", "b", "", "active", None, ""),
    ],
)
def test_reviewed_trial_pin_selection(
    tmp_path, event, chief, article, manual, mode, expected, profile
):
    workflow = yaml.load(PRODUCTION.read_text(), Loader=yaml.BaseLoader)
    steps = workflow["jobs"]["briefing"]["steps"]
    step = next(s for s in steps if s.get("id") == "start")
    assert workflow["on"]["workflow_dispatch"]["inputs"]["chief_editor"]["default"] == "false"
    assert step["env"]["REVIEWED_CHIEF_EDITOR_SHA"] == "${{ vars.REVIEWED_CHIEF_EDITOR_SHA }}"
    assert steps[1]["with"]["ref"] == "${{ steps.start.outputs.code_sha }}"
    fake_date = tmp_path / "date"
    fake_date.write_text("#!/bin/sh\necho 2026-12-02\n")
    fake_date.chmod(0o700)
    environment_file = tmp_path / "env"
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        env={
            "PATH": f"{tmp_path}:{os.defpath}",
            "GITHUB_OUTPUT": str(tmp_path / "output"),
            "GITHUB_ENV": str(environment_file),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_EVENT_NAME": event,
            "REVIEWED_CODE_SHA": "a" * 40,
            "REVIEWED_CHIEF_EDITOR_SHA": chief * 40,
            "REVIEWED_ARTICLE_TRIAL_SHA": article * 40,
            "MANUAL_CHIEF": manual,
            "INVESTO_TARGET_DATE": "2026-12-01",
            "INVESTO_LLM_PROVIDER": "codex",
            "INVESTO_CODEX_MODEL": "gpt-6-astra",
            "INVESTO_EVENT_BRIEFING_MODE": mode,
        },
    )
    if expected is None:
        assert result.returncode != 0
        return
    assert result.returncode == 0
    values = dict(line.split("=", 1) for line in environment_file.read_text().splitlines())
    assert values["REVIEWED_CODE_SHA"] == expected * 40
    assert values["INVESTO_EVENT_ARTICLE_TRIAL"] == ("0" if expected == "a" else "1")
    assert values.get("INVESTO_EVENT_GENERATION_PROFILE", "") == profile


@pytest.mark.parametrize(
    "count,state", [(0, "new"), (1, "partial"), (2, "partial"), (3, "complete")]
)
def test_preflight_reads_each_real_archive_path(tmp_path, monkeypatch, count, state):
    import datetime

    from investo._internal.archive_layout import ArchiveLayout
    from investo.orchestrator.date_resolution import resolve_target_date

    script = _edition_script()
    fixed = datetime.datetime(2026, 12, 3, 0, tzinfo=datetime.UTC)
    _freeze_edition_clock(monkeypatch, fixed)
    output = tmp_path / "output"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "env"))
    target = resolve_target_date(fixed)
    monkeypatch.setenv("INVESTO_TARGET_DATE", target.isoformat())
    monkeypatch.setenv("INVESTO_EVENT_GENERATION_PROFILE", "chief_editor")
    for market in ("domestic-equity", "us-equity", "crypto")[:count]:
        path = ArchiveLayout().briefing_path(target, market)
        path.parent.mkdir(parents=True)
        path.touch()
    exec(script, {})
    assert output.read_text() == f"state={state}\n"
    monkeypatch.setenv("INVESTO_TARGET_DATE", "2024-01-01")
    with pytest.raises(SystemExit, match="current live edition"):
        exec(script, {})


def _edition_script():
    workflow = yaml.load(PRODUCTION.read_text(), Loader=yaml.BaseLoader)
    step = next(s for s in workflow["jobs"]["briefing"]["steps"] if s.get("id") == "edition")
    return step["run"].split("<<'PYEDITION'\n")[1].split("\nPYEDITION")[0]


def _freeze_edition_clock(monkeypatch, fixed):
    import datetime

    class Clock(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed.astimezone(tz)

    monkeypatch.setattr(datetime, "datetime", Clock)


@pytest.mark.parametrize(
    "instant,expected",
    [
        ("2026-12-02T17:17:00+00:00", "before_slot"),  # Dec 3 02:17 KST, US market open
        ("2026-12-02T22:00:00+00:00", "new"),  # Dec 3 07:00 KST
        ("2026-12-04T23:59:00+00:00", "before_slot"),  # Saturday 08:59 KST
        ("2026-12-05T00:00:00+00:00", "new"),  # Saturday 09:00 KST
        ("2026-12-06T17:17:00+00:00", "new"),  # Monday before 07:00, Friday already closed
    ],
)
def test_premature_cron_never_publishes_an_open_session(tmp_path, monkeypatch, instant, expected):
    from datetime import datetime

    _freeze_edition_clock(monkeypatch, datetime.fromisoformat(instant))
    output = tmp_path / "out"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "env"))
    monkeypatch.delenv("INVESTO_TARGET_DATE", raising=False)
    exec(_edition_script(), {})
    assert output.read_text() == f"state={expected}\n"


@pytest.mark.parametrize("state,rc", [("complete", 0), ("partial", 1), ("before_slot", 0)])
def test_existing_or_premature_edition_does_not_invoke_model_or_send_notifications(
    tmp_path, state, rc
):
    workflow = yaml.load(PRODUCTION.read_text(), Loader=yaml.BaseLoader)
    step = next(s for s in workflow["jobs"]["briefing"]["steps"] if s.get("id") == "pipeline")
    assert step["env"]["EDITION_STATE"] == "${{ steps.edition.outputs.state }}"
    output = tmp_path / "out"
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        cwd=ROOT,
        env={
            "PATH": os.defpath,
            "GITHUB_OUTPUT": str(output),
            "EDITION_STATE": state,
            "INVESTO_INSIGHTS_MODE": "off",
            "INVESTO_TARGET_DATE": "",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert f"process_exit_code={rc}" in output.read_text()


def test_held_briefing_can_still_execute_only_the_dashboard_collection(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import investo.__main__ as entrypoint
    from investo.models import PipelineStatus
    from investo.orchestrator import pipeline

    workflow = yaml.load(PRODUCTION.read_text(), Loader=yaml.BaseLoader)
    step = next(s for s in workflow["jobs"]["briefing"]["steps"] if s.get("id") == "pipeline")
    script = step["run"].split("<<'PYINSIGHTS' || pipeline_rc=1\n")[1].split("\nPYINSIGHTS")[0]
    results = []

    async def collect_only(*, stages, publisher, alerter, site_url_base):
        assert [s.name for s in stages] == ["collect"]
        assert publisher._dry_run and alerter._dry_run
        return SimpleNamespace(
            status=PipelineStatus.SUCCESS, insights=SimpleNamespace(status="shadow")
        )

    monkeypatch.setattr(pipeline, "run_pipeline", collect_only)
    monkeypatch.setenv("SITE_URL_BASE", "https://example.invalid")
    monkeypatch.setattr(entrypoint, "_write_github_outputs", results.append)
    with pytest.raises(SystemExit) as outcome:
        exec(script, {})
    assert outcome.value.code == 0
    assert len(results) == 1


@pytest.mark.parametrize(
    "event,manual,original,pin,expected",
    [
        ("workflow_dispatch", "true", "a" * 40, "d" * 40, "d"),
        ("workflow_dispatch", "true", "a" * 40, "", None),
        ("workflow_dispatch", "true", "invalid", "d" * 40, None),
        ("workflow_dispatch", "false", "a" * 40, "d" * 40, None),
        ("schedule", "", "a" * 40, "d" * 40, None),
        ("schedule", "", "", "d" * 40, "c"),
        ("workflow_dispatch", "true", "", "d" * 40, "c"),
    ],
)
def test_recovery_sha_is_selected_only_by_explicit_manual_request(
    tmp_path, event, manual, original, pin, expected
):
    workflow = yaml.load(PRODUCTION.read_text(), Loader=yaml.BaseLoader)
    step = next(s for s in workflow["jobs"]["briefing"]["steps"] if s.get("id") == "start")
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        env={
            "PATH": os.defpath,
            "GITHUB_ENV": str(tmp_path / "environment"),
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_EVENT_NAME": event,
            "MANUAL_CHIEF": manual,
            "INVESTO_EVENT_BRIEFING_MODE": "active",
            "INVESTO_TARGET_DATE": "2026-12-02",
            "INVESTO_RECOVER_EQUITIES_FROM": original,
            "REVIEWED_EQUITY_RECOVERY_SHA": pin,
            "REVIEWED_CODE_SHA": "a" * 40,
            "REVIEWED_ARTICLE_TRIAL_SHA": "b" * 40,
            "REVIEWED_CHIEF_EDITOR_SHA": "c" * 40,
            "INVESTO_LLM_PROVIDER": "codex",
            "INVESTO_CODEX_MODEL": "gpt-6-astra",
        },
        capture_output=True,
        text=True,
    )
    if expected is None:
        assert result.returncode and not output.exists()
    else:
        assert result.returncode == 0, result.stderr
        assert "code_sha=" + expected * 40 in output.read_text()
