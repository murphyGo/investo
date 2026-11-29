import hashlib
import re

import pytest

from investo._internal.event_context import resolve_context_ref
from investo.sources._dart_document import DartDocumentError
from investo.sources._dart_evidence import dart_runtime_evidence
from investo.sources._dart_trust_document import parse_dart_trust_notes_document
from tests.unit.sources.test_dart_document_u173 import archive_case
from tests.unit.sources.test_dart_schedule_u173 import check_bindings
from tests.unit.sources.test_dart_trust_document import FILING, FIXTURE, NOW, parse, trust_item


def note_case(note):
    text = re.sub(
        r"(>)([0-9]{4})년 ([0-9]{2})월 ([0-9]{2})일(</TU>)",
        r"\1\2.\3.\4\5",
        FIXTURE.read_text(),
    )
    return re.sub(r"<P>본 계약으로[^<]+</P>", lambda _: f"<P>{note}</P>", text)


def parse_notes(xml):
    data = archive_case(xml, name=FILING + ".xml")
    return parse_dart_trust_notes_document(
        trust_item(), data, response_sha256=hashlib.sha256(data).hexdigest(), received_at=NOW
    )


@pytest.mark.parametrize("size", [239, 240, 241, 328, 480])
def test_whole_note_is_bound_once_and_all_offsets_survive_native_context(size):
    note = "가" * (size - 7) + "실행 전 조건"
    xml = note_case(note)
    parsed = parse_notes(xml)
    check_bindings(xml, parsed)
    native = dart_runtime_evidence(parsed)
    for context, refs in ((parsed.context, parsed.field_refs), (native.context, native.field_refs)):
        parts = [resolve_context_ref(ref, (context,)) for ref in refs["action_status"]]
        assert parts[7] == note[:240]
        if size > 240:
            assert parts[8] == note[240:]
            assert refs["action_status"][7].end == refs["action_status"][8].start
        assert len(parts) == 14 + (size > 240)
    assert native.item.event_evidence.detail_excerpt.count(note) == 1
    assert native.context.time.occurred_at.precision == "unknown"
    with pytest.raises(DartDocumentError):
        parse(xml)


@pytest.mark.parametrize(
    "before,after",
    [
        ("2026.11.24", "2026.11.25"),
        ("2026.11.24", "2026.1.24"),
        ("2026.11.24", "2026/11/24"),
        ('AUNITVALUE="20261124"', 'AUNITVALUE="20261125"'),
        ('AUNITVALUE="20261124"', ""),
        ("주석원문", "가" * 481),
        ("주석원문", "주석<SPAN>추가</SPAN>"),
        ("주석원문</P>", "주석원문</P>후속 조건"),
        ("주석원문</P>", "주석원문</P><P>추가 조건</P>"),
        ("가상증권", "가" * 241),
    ],
)
def test_invalid_date_or_unbound_note_is_rejected(before, after):
    xml = note_case("주석원문")
    assert before in xml
    with pytest.raises(DartDocumentError):
        parse_notes(xml.replace(before, after))


def test_impossible_dotted_date_fails_even_with_matching_attribute():
    xml = note_case("주석").replace("2026.11.24", "2026.02.30").replace("20261124", "20260230")
    with pytest.raises(DartDocumentError):
        parse_notes(xml)
