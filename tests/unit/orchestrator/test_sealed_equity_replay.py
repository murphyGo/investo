"""The dated recovery can only consume an exact, complete real-model transcript."""

import hashlib
import json
from datetime import date

import pytest
from scripts.sealed_equity_replay import SealedReplayError, _RecordedCalls, replay_sealed_equity


def recording(*prompts):
    rows = []
    for i, prompt in enumerate(prompts, 1):
        output = f"synthetic response {i}"
        rows.append(
            {
                "call": i,
                "returncode": 0,
                "prompt": prompt,
                "stdout": output,
                "prompt_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
                "stdout_sha256": hashlib.sha256(output.encode()).hexdigest(),
            }
        )
    return {
        "basis": "private_model_io",
        "schema_version": 1,
        "status": "complete",
        "calls_started": len(rows),
        "calls_completed": len(rows),
        "records": rows,
    }


def call(replay, prompt):
    return replay([], capture_output=True, text=True, timeout=1, input=prompt)


def test_only_exact_ordered_prompts_receive_recorded_responses():
    data = recording("classify", "review")
    replay = _RecordedCalls(json.dumps(data).encode(), 2)
    for wrong in ("review", "classify ", "CLASSIFY"):
        with pytest.raises(SealedReplayError, match="prompt_mismatch"):
            call(replay, wrong)
    assert replay.consumed == 0
    assert call(replay, "classify").stdout == "synthetic response 1"
    assert call(replay, "review").stdout == "synthetic response 2"
    with pytest.raises(SealedReplayError, match="prompt_mismatch"):
        call(replay, "review")


@pytest.mark.parametrize(
    "field,value",
    [("prompt", "private sentence"), ("stdout", "wrong review"), ("call", 2), ("returncode", 1)],
)
def test_fails_without_disclosing_an_altered_call(field, value):
    data = recording("classify")
    data["records"][0][field] = value
    with pytest.raises(SealedReplayError, match=r"^sealed_replay\.record_invalid$"):
        _RecordedCalls(json.dumps(data).encode(), 1)


@pytest.mark.parametrize(
    "key,value",
    [
        ("calls_started", 3),
        ("calls_completed", 1),
        ("records", []),
        ("status", "incomplete"),
        ("basis", "other"),
    ],
)
def test_partial_model_recording_cannot_be_replayed(key, value):
    data = recording("classify", "write")
    data[key] = value
    with pytest.raises(SealedReplayError, match="call_manifest_invalid"):
        _RecordedCalls(json.dumps(data).encode(), 2)


@pytest.mark.parametrize("field", ["target_date", "segment", "event_baseline_sha", "status"])
async def test_manifest_must_bind_request_before_opening_private_material(tmp_path, field):
    manifest = {
        "schema_version": 1,
        "mode": "preview",
        "status": "sealed",
        "provider": "codex",
        "article_profile": "chief_editor",
        "document_schema": 3,
        "finalized_document_count": 1,
        "target_date": "2026-12-02",
        "segment": "us-equity",
        "event_baseline_sha": "a" * 40,
        "event_baseline_available": True,
    }
    folder = tmp_path / "us-equity"
    folder.mkdir()
    manifest[field] = "PRIVATE_MUST_NOT_APPEAR_IN_OPERATOR_ERRORS"
    (folder / "manifest.json").write_text(json.dumps(manifest))
    with pytest.raises(SealedReplayError, match=r"^sealed_replay\.manifest_mismatch$"):
        await replay_sealed_equity(
            tmp_path,
            segment="us-equity",
            target_date=date(2026, 12, 2),
            baseline_sha="a" * 40,
            history_checkout=tmp_path,
        )
