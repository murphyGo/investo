"""Reviewed DART form selections shared by the private preview entry points."""

from typing import Final

DART_PREVIEW_PROFILES: Final = {
    "v1": (
        "event_dart_preview_qualification.json",
        "event_source_slot_qualification.json",
        "dart-cb-correction-6.4-v1",
    ),
    "v2": (
        "event_dart_v2_preview_qualification.json",
        "event_dart_v2_slot_qualification.json",
        "dart-cb-terms-correction-6.4-v2",
    ),
    "schedule": (
        "event_dart_schedule_preview_qualification.json",
        "event_dart_schedule_slot_qualification.json",
        "dart-cb-schedule-6.4-v1",
    ),
    "trust-termination-notes": (
        "event_dart_trust_notes_preview_qualification.json",
        "event_dart_trust_notes_slot_qualification.json",
        "dart-trust-termination-notes-6.2-v2",
    ),
    "trust-termination": (
        "event_dart_trust_preview_qualification.json",
        "event_dart_trust_slot_qualification.json",
        "dart-trust-termination-6.2-v1",
    ),
}
