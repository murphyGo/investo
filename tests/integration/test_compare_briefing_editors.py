"""Use the ordinary generator and seal, including paired failures and zero-event days."""

import json
import subprocess
from contextlib import nullcontext
from datetime import date

import pytest
from scripts import compare_briefing_editors as pairing

from investo.briefing.event_context import prepare_context_documents
from investo.models.event_article import ArticleCompositionBatch, ArticleReviewBatch
from investo.models.event_context import ContextClassificationResult
from tests._helpers.event_article_v2 import article_case
from tests._helpers.event_context_v3 import NOW


@pytest.fixture
def repository(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text(".tmp/\n")
    return tmp_path


def snapshot(path, items):
    data = {
        "target_date": NOW.date().isoformat(),
        "clock": NOW.isoformat(),
        "segment": "us-equity",
        "items": [item.model_dump(mode="json") for item in items],
    }
    capture = {
        **data,
        "schema_version": 1,
        "input_manifest_hash": pairing._sha(pairing._json(data)),
        "contexts": [
            d.model_dump(mode="json")
            for d in prepare_context_documents(items, received_at=NOW, article_passages=True)
        ],
        "source_outcomes": [
            {
                "source_name": "redacted-skip",
                "category": "news",
                "status": "skipped",
                "item_count": 0,
            }
        ],
    }
    path.write_bytes(pairing._json(capture))
    return pairing.FrozenInput.read(path)


def test_snapshot_preserves_date_only_source_precision(tmp_path):
    path = tmp_path / "source-evidence.json"
    snapshot(path, [article_case()[0]])
    capture = json.loads(path.read_bytes())
    capture["contexts"][0]["time"]["published_at"] = {
        "precision": "date",
        "value": "2026-11-26",
        "source_refs": [],
    }
    path.write_bytes(pairing._json(capture))
    point = pairing.FrozenInput.read(path).contexts[0].time.published_at
    assert point.precision == "date" and type(point.value) is date


def test_tampered_capture_and_timezone_are_rejected(tmp_path):
    path = tmp_path / "source-evidence.json"
    snapshot(path, [article_case()[0]])
    capture = json.loads(path.read_bytes())
    capture["items"][0]["title"] = "corrupted"
    path.write_bytes(pairing._json(capture))
    with pytest.raises(ValueError, match="frozen input"):
        pairing.FrozenInput.read(path)
    capture["clock"] = "2026-11-29T10:01:00"
    capture["input_manifest_hash"] = pairing._sha(
        pairing._json({k: capture[k] for k in ("segment", "target_date", "clock", "items")})
    )
    path.write_bytes(pairing._json(capture))
    with pytest.raises(ValueError, match="frozen input"):
        pairing.FrozenInput.read(path)


def test_large_chief_snapshot_is_plain_json_and_replays_all_inputs(tmp_path):
    preview = pairing.private_preview
    path = tmp_path / "source-evidence.json"
    original = snapshot(path, [article_case()[0]])
    obj = json.loads(path.read_bytes())
    repetitions = 300_000 // len(json.dumps(obj["contexts"]).encode()) + 1
    obj["contexts"] *= repetitions
    path.unlink()
    with pytest.raises(preview.SourceSnapshotTooLargeError) as failure:
        preview._write_source_snapshot(tmp_path, obj, chief_recording=False)
    manifest = preview._failure_manifest(failure.value)
    assert manifest["failure_code"] == "preview.source_snapshot_too_large"
    assert manifest["byte_count"] > 256 * 1024 and manifest["byte_limit"] == 256 * 1024
    assert not path.exists()
    preview._write_source_snapshot(tmp_path, obj, chief_recording=True)
    assert json.loads(path.read_bytes()) == obj
    frozen = pairing.FrozenInput.read(path)
    assert frozen.items == original.items and frozen.contexts == original.contexts * repetitions
    assert frozen.items_sha256 == original.items_sha256
    assert frozen.snapshot_sha256 == pairing._sha(path.read_bytes())


def test_large_chief_snapshot_checks_credentials_and_replay_limit_before_writing(
    tmp_path, monkeypatch
):
    preview = pairing.private_preview
    monkeypatch.setenv("OPENDART_API_KEY", "SECRET_KEY")
    with pytest.raises(preview.PreviewInputError):
        preview._write_source_snapshot(
            tmp_path, {"input": "x" * (256 * 1024), "token": "SECRET_KEY"}, chief_recording=True
        )
    oversized = {"input": "x" * preview.MAX_FROZEN_SOURCE_BYTES}
    with pytest.raises(preview.SourceSnapshotTooLargeError) as caught:
        preview._write_source_snapshot(tmp_path, oversized, chief_recording=True)
    assert caught.value.limit == preview.MAX_FROZEN_SOURCE_BYTES
    assert not (tmp_path / "source-evidence.json").exists()


@pytest.mark.parametrize("chief_outcome", ["article", "zero", "malformed", "bad_composition"])
@pytest.mark.asyncio
async def test_shared_material_and_seals_blinded_with_failures_counted(
    repository, chief_outcome, monkeypatch
):
    item, draft, comp, review = article_case()
    frozen = snapshot(repository / "source-evidence.json", [item])
    source = draft.editorial_plan.events[0].source_event
    baseline_first = ContextClassificationResult(schema_version=3, events=(source,)).model_dump(
        mode="json"
    )
    chief_first = {
        **baseline_first,
        "selection_reasons": ["material_change"],
        "omitted_items": [],
    }
    if chief_outcome == "zero":
        chief_first = {
            "schema_version": 3,
            "events": [],
            "selection_reasons": [],
            "omitted_items": [{"item_id": 1, "reason": "lower_priority"}],
        }
    if chief_outcome == "malformed":
        chief_first = {"schema_version": 99, "events": []}
    families = {}
    for policy in pairing.POLICIES:
        review_body = ArticleReviewBatch(articles=(review,)).model_dump(mode="json")
        if policy == "chief_editor":
            review_body.update(edition_issues=[])
        families[policy] = iter(
            [
                json.dumps(chief_first if policy == "chief_editor" else baseline_first),
                "{}"
                if policy == "chief_editor" and chief_outcome == "bad_composition"
                else ArticleCompositionBatch(articles=(comp,)).model_dump_json(),
                json.dumps(review_body),
            ]
        )

    def canned(policy):
        def run(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, next(families[policy]), "")

        return nullcontext(run)

    def forbid_io(*_args, **_kwargs):
        pytest.fail("comparison invoked external I/O")

    for stage in ("CollectStage", "GenerateStage", "PublishStage", "NotifyStage"):
        monkeypatch.setattr(f"investo.orchestrator.pipeline.{stage}.execute", forbid_io)
    out = repository / ".tmp" / "study"
    report = await pairing.compare(
        frozen, model="fixture", runner_for_arm=canned, output_dir=out, repository_root=repository
    )
    assert report["basis"] == "offline_fixture"
    assert report["material_matched"] is True
    assert report["human_review"] == "pending"
    assert report["publication"] is report["notification"] is report["ledger_write"] is False
    a, b = sorted(report["arms"], key=lambda r: r["policy"])
    assert a["policy"] == "article_v2" and a["status"] == "sealed" and a["model_calls"] == 3
    assert a["terminal_event_count"] == 1 and a["chief_agenda"] is None
    assert b["policy"] == "chief_editor"
    assert a["blind_label"] != b["blind_label"]
    assert not report["reader_preference_eligible"]
    assert report["paired_articles_available"] is (chief_outcome == "article")
    if chief_outcome == "article":
        assert b["status"] == "sealed" and b["terminal_event_count"] == 1
        assert b["chief_agenda"]["selected"][0]["reason"] == "material_change"
        for arm in (a, b):
            md = (out / "blind" / (arm["blind_label"] + ".md")).read_bytes()
            assert pairing._sha(md) == arm["markdown_sha256"]
            assert comp.narrative.sentences[0].text.encode() in md
            assert b"material_change" not in md and b"chief_editor" not in md
    elif chief_outcome == "zero":
        assert b["status"] == "sealed" and b["terminal_event_count"] == 0
        assert b["model_calls"] == 1
    else:
        assert b["status"] == "failed" and b["terminal_event_count"] is None
        if chief_outcome == "bad_composition":
            assert b["planned_events"] == [{"event_id": comp.event_id, "placement": "article"}]
            assert b["chief_agenda"]["selected"][0]["reason"] == "material_change"
        else:
            assert b["planned_events"] is None
    assert set(f.name for f in (out / "blind").iterdir()) == {"A.md", "B.md", "review.md"}
    assert json.loads((out / "comparison.json").read_bytes()) == json.loads(pairing._json(report))


@pytest.mark.asyncio
async def test_quiet_date_without_source_material_needs_no_model(repository):
    frozen = snapshot(repository / "source-evidence.json", [])

    def unused(*args, **kwargs):
        pytest.fail("empty input called the model")

    report = await pairing.compare(
        frozen,
        model="fixture",
        runner_for_arm=lambda policy: nullcontext(unused),
        output_dir=repository / ".tmp" / "quiet",
        repository_root=repository,
    )
    assert report["material_matched"] and not report["reader_preference_eligible"]
    assert all(row["model_calls"] == row["terminal_event_count"] == 0 for row in report["arms"])


@pytest.mark.asyncio
async def test_selective_ignore_cannot_expose_blind_material(repository):
    (repository / ".gitignore").write_text("preview.md\nmanifest.json\n")
    frozen = snapshot(repository / "source-evidence.json", [])
    out = repository / ".tmp" / "case"
    with pytest.raises(pairing.private_preview.PreviewInputError):
        await pairing.compare(
            frozen,
            model="fixture",
            runner_for_arm=lambda _: pytest.fail("unsafe output invoked runner"),
            output_dir=out,
            repository_root=repository,
        )
    assert not out.exists()


@pytest.fixture
def history_case(repository):
    from investo.briefing.event_story import attach_story_follow_ups
    from investo.models.event_identity import CanonicalEventLedger
    from investo.models.event_story import StoryLedger
    from investo.orchestrator.event_receipts import event_identity_v3_path
    from investo.orchestrator.event_story import STORY_LEDGER_PATH
    from investo.publisher.public_document import finalize_public_bundle
    from tests._helpers.event_document_v3 import native_case, native_context

    item, draft = native_case()
    draft = attach_story_follow_ups(draft, (), observed_at=NOW)
    document = finalize_public_bundle(
        {draft.segment: draft}, context=native_context((item, draft))
    ).documents[0]
    identity_path = repository / event_identity_v3_path(draft.segment)
    identity_path.parent.mkdir(parents=True)
    identities = document.canonical_event_receipts
    stories = tuple(change.next_record for change in document.story_publication_deltas)
    identity_path.write_text(
        CanonicalEventLedger(segment=draft.segment, records=identities).model_dump_json()
    )
    (repository / STORY_LEDGER_PATH).write_text(StoryLedger(records=stories).model_dump_json())
    subprocess.run(["git", "add", "archive"], cwd=repository, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=test",
            "-c",
            "user.email=test@example.com",
            "-c",
            "commit.gpgSign=false",
            "commit",
            "-qm",
            "fixture history",
        ],
        cwd=repository,
        check=True,
    )
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repository, text=True).strip()
    # A dirty working file must not supply history to either arm.
    identity_path.write_text("corrupt working history")
    path = repository / "source-evidence.json"
    plain = snapshot(path, [item])
    manifest = {
        "document_schema": 3,
        "mode": "preview",
        "event_baseline_available": True,
        "event_baseline_sha": sha,
        "target_date": plain.target_date.isoformat(),
        "observed_at": plain.clock.isoformat(),
        "segment": plain.segment,
        "input_manifest_hash": plain.items_sha256,
        "input_manifest_basis": "routed_source_items",
    }
    path.with_name("manifest.json").write_bytes(pairing._json(manifest))
    return path, manifest, identities, stories


def test_exact_capture_history_supplies_both_private_requests(repository, history_case):
    path, manifest, identities, stories = history_case
    history = pairing.FrozenInput.read(path, history_checkout=repository)

    def no_model(*_args, **_kwargs):
        pytest.fail("history reconstruction invoked model")

    assert identities and stories
    for policy in pairing.POLICIES:
        request = history.request(policy, no_model, no_model)
        assert request.event_baseline_available
        assert request.canonical_event_baseline == identities and request.story_baseline == stories
    assert history.describe()["history_sha"] == manifest["event_baseline_sha"]
    assert history.describe()["history_basis"] == "verified_capture_checkout"
    plain = pairing.FrozenInput.read(path)
    assert not plain.request("article_v2", no_model, no_model).event_baseline_available
    assert plain.describe()["history_sha"] is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("event_baseline_sha", "c" * 40),
        ("event_baseline_available", False),
        ("input_manifest_hash", "a" * 64),
        ("target_date", "2021-01-01"),
        ("segment", "crypto"),
        ("observed_at", "2022-10-01T02:00:01Z"),
    ],
)
def test_requested_history_requires_same_capture_and_exact_checkout(
    repository, history_case, field, value
):
    path, manifest, *_ = history_case
    manifest[field] = value
    path.with_name("manifest.json").write_bytes(pairing._json(manifest))
    assert (
        pairing.main(
            ["--snapshot", str(path), "--history-checkout", str(repository), "--check-input"]
        )
        == 2
    )
