"""Closed source-assertion frames for native nonnumeric facts.

These frames prove an explicit assertion; absence of a modal or negation is
never sufficient. Unhandled grammar stays unsupported rather than acquiring
an inferred actual status. No source names or generated prose are inputs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# A period inside a source name, version or decimal is not a clause boundary.
SOURCE_STATEMENT_BREAK = re.compile(r"[;!?。\n]|\.(?=\s|$)")
# Prose may wrap attribution/conditions across lines or semicolons.
SOURCE_SENTENCE_BREAK = re.compile(r"[!?。]|\.(?=\s|$)")


@dataclass(frozen=True, slots=True)
class TextFactFrame:
    predicate: str
    status: str
    subject: str
    action: str
    value: str
    assertion: str


_ACTIONS = {
    "launch": (
        "launched",
        "launches",
        "introduced",
        "introduces",
        "unveiled",
        "unveils",
        "released",
        "releases",
        "출시했다",
        "출시했습니다",
        "공개했다",
        "공개했습니다",
        "선보였다",
        "선보였습니다",
    ),
    "agreement": (
        "signed",
        "signs",
        "agreed",
        "reached",
        "finalized",
        "entered into",
        "체결했다",
        "체결했습니다",
        "합의했다",
        "합의했습니다",
    ),
    "decision": (
        "approved",
        "approves",
        "adopted",
        "adopts",
        "decided",
        "decides",
        "승인했다",
        "승인했습니다",
        "의결했다",
        "의결했습니다",
        "결정했다",
        "결정했습니다",
    ),
    "statement": (
        "released",
        "releases",
        "announced",
        "announces",
        "reported",
        "reports",
        "stated",
        "states",
        "said",
        "says",
        "confirmed",
        "confirms",
        "published",
        "publishes",
        "issued",
        "issues",
        "발표했다",
        "발표했습니다",
        "밝혔다",
        "밝혔습니다",
        "공표했다",
        "공표했습니다",
    ),
    "status_change": (
        "gained",
        "gains",
        "received",
        "receives",
        "completed",
        "completes",
        "cancelled",
        "canceled",
        "terminated",
        "terminates",
        "resumed",
        "resumes",
        "완료했다",
        "완료했습니다",
        "취소했다",
        "취소했습니다",
        "재개했다",
        "재개했습니다",
    ),
    "result": (
        "reported",
        "reports",
        "rose",
        "fell",
        "increased",
        "decreased",
        "기록했다",
        "기록했습니다",
        "증가했다",
        "증가했습니다",
        "감소했다",
        "감소했습니다",
    ),
}
_BASE_ACTIONS = {
    "launch": ("launch", "introduce", "unveil", "release"),
    "agreement": ("sign", "agree", "finalize"),
    "decision": ("approve", "adopt", "decide"),
    "statement": ("announce", "report", "state", "publish", "issue"),
    "status_change": ("complete", "cancel", "terminate", "resume", "gain", "receive"),
    "result": ("report", "rise", "fall", "increase", "decrease"),
}
_EASING_DECISIONS = ("완화하기로 했다", "완화하기로 했습니다")
_ACTION_EQUIVALENTS = (
    _EASING_DECISIONS,
    ("launched", "launches", "출시했다", "출시했습니다"),
    ("introduced", "introduces", "선보였다", "선보였습니다"),
    ("unveiled", "unveils", "공개했다", "공개했습니다"),
    ("released", "releases"),
    ("signed", "signs", "entered into", "체결했다", "체결했습니다"),
    ("agreed", "합의했다", "합의했습니다"),
    ("approved", "approves", "승인했다", "승인했습니다"),
    ("adopted", "adopts", "의결했다", "의결했습니다"),
    ("decided", "decides", "결정했다", "결정했습니다"),
    ("announced", "announces", "발표했다", "발표했습니다"),
    ("reported", "reports"),
    ("stated", "states", "said", "says", "밝혔다", "밝혔습니다"),
    ("published", "publishes", "공표했다", "공표했습니다"),
    ("confirmed", "confirms"),
    ("issued", "issues"),
    ("gained", "gains"),
    ("received", "receives"),
    ("completed", "completes", "완료했다", "완료했습니다"),
    ("cancelled", "canceled", "취소했다", "취소했습니다"),
    ("terminated", "terminates"),
    ("resumed", "resumes", "재개했다", "재개했습니다"),
    ("rose", "increased", "증가했다", "증가했습니다"),
    ("fell", "decreased", "감소했다", "감소했습니다"),
    ("기록했다", "기록했습니다"),
)
_MARKERS = {
    "actual": ("actual", "reported", "실제", "실적", "발표치", "확정"),
    "forecast": ("forecast", "estimate", "estimated", "예상", "전망"),
    "scheduled": ("scheduled", "schedule", "예정"),
    "quoted_opinion": ("quoted_opinion", "opinion", "의견"),
}
_NEGATIVE = re.compile(
    r"\b(?:not|never|no|without|cannot|can't|isn't|hasn't|didn't|won't)\b"
    r"|않|못했|못하|아니|미완료|미취소|취소하지|완료하지",
    re.I,
)
_FUTURE = re.compile(
    r"\b(?:if|may|might|could|would|will|unless|conditional|pending|expected|expects|"
    r"forecast|estimated|plans?|planned|intends?|proposed|proposal)\b"
    r"|예정|계획|추진|조건|경우|전망|예상|검토|가능성",
    re.I,
)
_NESTED = re.compile(
    r"[\"'\u201c\u201d\u2018\u2019]|\b(?:that|according|reportedly|although|while|because|but)\b",
    re.I,
)
_NAMED_YEAR = re.compile(
    r"(?:19|20)\d{2}\s+"
    r"(?:(?:annual|examination|enforcement|regulatory|policy|investor|advisory|small|business|research)\s+){0,4}"
    r"(?:agenda|priorities|conference|forum|roundtable|meeting|symposium|workshop|edition)[.!。]?",
    re.I,
)
# Only a news dateline, never an arbitrary reporting/conditional prefix.
_KOREAN_DATELINE = re.compile(
    r"\([가-힣A-Za-z· -]{1,40}=[가-힣A-Za-z· -]{1,40}\)\s+[가-힣]{2,10}\s+기자\s*=\s*"
)
_KOREAN_REPORT_DAY = r"(?:[1-9]|[12][0-9]|3[01])일"


# A threshold attached to a listing rule describes that rule. A condition
# on the decision itself cannot occupy this slot or disappear from its proof.
_LISTING_DECISION = re.compile(
    rf"(?:{_KOREAN_DATELINE.pattern})?(?P<body>"
    r"(?P<subject>[가-힣]{0,24}(?:거래소|위원회|이사회))(?:이|가|은|는) "
    r"(?P<value>(?:(?:시가총액(?:\(시총\))?|매출액) 미달 시 "
    r"(?:증시|시장)에서 퇴출하는 )?상장(?:폐지|유지)? 요건)을 "
    rf"(?P<action>{'|'.join(_EASING_DECISIONS)})[.。]?)"
)


_QUOTE_PAIRS = {'"': '"', "'": "'", "“": "”", "\u2018": "\u2019", "「": "」", "『": "』"}
_QUOTE_MARK = re.compile(
    "[" + re.escape("".join(_QUOTE_PAIRS) + "".join(_QUOTE_PAIRS.values())) + "]"
)


def decision_outside_quotes(text: str, start: int, end: int) -> bool:
    """Check the entire source chunk, including quotations across sentences."""
    opened: list[tuple[str, int]] = []
    for mark in _QUOTE_MARK.finditer(text):
        char, pos = mark.group(), mark.start()
        if (
            char in ("'", "\u2019")
            and pos > 0
            and pos + 1 < len(text)
            and text[pos - 1].isascii()
            and text[pos - 1].isalnum()
            and text[pos + 1].isascii()
            and text[pos + 1].isalnum()
        ):
            continue
        if opened and char == opened[-1][0]:
            _, begin = opened.pop()
            if begin < end and start < pos:
                return False
        elif char in _QUOTE_PAIRS:
            opened.append((_QUOTE_PAIRS[char], pos))
        elif opened or pos >= end:
            # A missing opening delimiter can fall outside a clipped source.
            return False
    # An unmatched straight quote might close a quote from a clipped prefix.
    return all(begin >= end and close not in ('"', "'") for close, begin in opened)


def listing_decision_spans(assertion: str) -> dict[str, tuple[int, int]]:
    match = _LISTING_DECISION.fullmatch(assertion)
    if match is None:
        return {}
    return {field: match.span(field) for field in ("subject", "action", "value", "body")}


def literal_action_examples(predicate: str, status: str) -> tuple[str, ...]:
    """Show accepted source verbs for a correction; words alone do not prove the assertion."""
    if status == "actual":
        verbs = _ACTIONS.get(predicate, ())
        if predicate == "decision":
            return (*verbs, *_EASING_DECISIONS)
        return verbs
    return _BASE_ACTIONS.get(predicate, ()) if status == "forecast" else ()


def action_equivalents(action: str) -> tuple[str, ...]:
    return next((group for group in _ACTION_EQUIVALENTS if action.casefold() in group), (action,))


def canonical_text_action(value: str) -> str:
    encoded = re.fullmatch(r"text-action:([^:]+):[0-9a-f]{64}", value)
    return (
        encoded.group(1)
        if encoded and encoded.group(1) in {group[0] for group in _ACTION_EQUIVALENTS}
        else action_equivalents(value.casefold())[0]
    )


def performed_actions(text: str) -> tuple[str, ...]:
    """Finite completed/performed verbs, excluding future/conditional clauses."""
    actions = {
        action for group in (*_ACTIONS.values(), *_BASE_ACTIONS.values()) for action in group
    }
    actions.update(_EASING_DECISIONS)
    found: list[str] = []
    for clause in SOURCE_STATEMENT_BREAK.split(text):
        for action in sorted(actions):
            pattern = re.escape(action)
            if action.isascii():
                pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
            for _match in re.finditer(pattern, clause, re.I):
                found.append(action)
    return tuple(found)


def assertion_span_hints(text: str) -> tuple[dict[str, object], ...]:
    """Locate closed source frames already accepted by the existing prover.

    These are source coordinates, not inferred facts or permission to ignore
    modality. Unsupported grammar still has no hint and no new proof path.
    """
    hints: list[dict[str, object]] = []
    start = 0
    ends = [m.end() for m in SOURCE_SENTENCE_BREAK.finditer(text)]
    for end in (*ends, len(text)):
        raw = text[start:end]
        left = start + len(raw) - len(raw.lstrip())
        right = end - (len(raw) - len(raw.rstrip()))
        start = end
        assertion = text[left:right]
        if not assertion or len(assertion) > 240 or assertion.endswith(("?", "\uff1f")):
            continue
        spans = listing_decision_spans(assertion)
        if spans:
            if not decision_outside_quotes(text, left, right):
                continue
            decision_hint: dict[str, object] = {
                "predicate": "decision",
                "status": "actual",
                **{
                    ("assertion" if field == "body" else field): [left + begin, left + finish]
                    for field, (begin, finish) in spans.items()
                },
            }
            hints.append(decision_hint)
            if len(hints) == 6:
                return tuple(hints)
            continue
        for action in sorted(set(performed_actions(assertion))):
            pattern = re.escape(action)
            if action.isascii():
                pattern = r"(?<![A-Za-z])" + pattern + r"(?![A-Za-z])"
            for match in re.finditer(pattern, assertion, re.I):
                status = "actual"
                if action.isascii():
                    prefix = assertion[: match.start()].rstrip()
                    modal = re.search(r"\s+(?:will|plans\s+to|expects\s+to)$", prefix, re.I)
                    if modal is not None:
                        status = "forecast"
                        prefix = prefix[: modal.start()]
                    else:
                        prefix = re.sub(
                            r"\s+(?:(?:today|yesterday)\s+)?(?:has|have)$|\s+(?:today|yesterday)$",
                            "",
                            prefix,
                            flags=re.I,
                        )
                    subject_start, subject_end = (
                        4 if prefix.startswith("The ") else 0,
                        len(prefix),
                    )
                    tail = assertion[match.end() :]
                    value_start = match.end() + len(tail) - len(tail.lstrip())
                    value_end = len(assertion.rstrip(".!。"))
                else:
                    reporting = action in _ACTIONS["statement"]
                    dateline = _KOREAN_DATELINE.match(assertion) if reporting else None
                    subject_start = dateline.end() if dateline else 0
                    boundaries = tuple(
                        m
                        for m in re.finditer(r"(?:이|가|은|는)\s+", assertion[: match.start()])
                        if m.start() > subject_start
                    )
                    # A name ending in 이 before a space can look like a
                    # particle (가람페이 증권이). Never propose a truncated actor.
                    if len(boundaries) != 1:
                        continue
                    subject_end = boundaries[0].start()
                    value_start = boundaries[0].end()
                    value_end = len(assertion[: match.start()].rstrip())
                    day = (
                        re.search(rf"\s+{_KOREAN_REPORT_DAY}$", assertion[:value_end])
                        if reporting
                        else None
                    )
                    if day is not None:
                        value_end = day.start()
                    if value_end > value_start and assertion[value_end - 1] in "을를에":
                        value_end -= 1
                subject = assertion[subject_start:subject_end]
                value = assertion[value_start:value_end]
                action_sets = _ACTIONS if status == "actual" else _BASE_ACTIONS
                for predicate, actions in action_sets.items():
                    if (
                        action.casefold() not in actions
                        or prove_text_assertion(
                            predicate=predicate,
                            status=status,
                            subject=subject,
                            action=assertion[match.start() : match.end()],
                            object_label="",
                            value=value,
                            assertion=assertion,
                            status_proofs=(assertion,),
                        )
                        is None
                    ):
                        continue
                    hint: dict[str, object] = {
                        "predicate": predicate,
                        "status": status,
                        "subject": [left + subject_start, left + subject_end],
                        "action": [left + match.start(), left + match.end()],
                        "value": [left + value_start, left + value_end],
                        "assertion": [left, right],
                    }
                    if hint not in hints:
                        hints.append(hint)
                    if len(hints) == 6:
                        return tuple(hints)
    return tuple(hints)


def _approval_purpose(value: str) -> bool:
    """Coordinated infinitives describe permission, never performed launches."""
    purpose = re.fullmatch(r"(?:final\s+)?(?:[A-Z]{2,10}\s+)?approval\s+to\s+(.+)", value)
    if purpose is None:
        return False
    verbs = {"launch", "introduce", "unveil", "release", "bring", "operate", "provide"}
    parts = re.split(r"\s+and\s+", purpose.group(1), flags=re.I)
    return (
        all(
            (first := part.split(maxsplit=1)) and len(first) == 2 and first[0].casefold() in verbs
            for part in parts
        )
        and set(performed_actions(value)) <= verbs
    )


def prove_text_assertion(
    *,
    predicate: str,
    status: str,
    subject: str,
    action: str,
    object_label: str,
    value: str,
    assertion: str,
    status_proofs: tuple[str, ...],
) -> TextFactFrame | None:
    """Accept only complete, literal source frames with their own status proof."""
    if not subject or not value or not assertion or len(assertion) > 240:
        return None
    if action in _EASING_DECISIONS:
        decision = _LISTING_DECISION.fullmatch(assertion)
        if (
            decision is None
            or (predicate, status) != ("decision", "actual")
            or (subject, value, action) != decision.group("subject", "value", "action")
            or object_label not in ("", value)
        ):
            return None
        proofs = {assertion, decision["body"], decision["body"].rstrip(".。")}
        if not status_proofs or not all(proof in proofs for proof in status_proofs):
            return None
        return TextFactFrame(predicate, status, subject, action, value, assertion)
    numbers = list(re.finditer(r"(?<![\w.])[+-]?\d+(?:,\d{3})*(?:\.\d+)?%?", value))
    if numbers and (
        not any(char.isalpha() for char in value)
        or any(_NAMED_YEAR.fullmatch(value, number.start()) is None for number in numbers)
        or re.search(
            r"[$€£₩%]|\b(?:USD|EUR|KRW|dollars?|million|billion|percent)\b|원|달러|퍼센트",
            value,
            re.I,
        )
    ):
        return None  # Named event years are not financial numeric facts.
    # A subject cannot absorb a reporting clause to impersonate its actor.
    name = r"(?:[A-Z][A-Za-z0-9_.&-]*|[a-z][A-Z][A-Za-z0-9_.&-]*|[가-힣][가-힣0-9·]*)"
    if not re.fullmatch(rf"{name}(?:\s+(?:and|of|the|for|{name}))*", subject):
        return None
    verbs = {
        word.casefold()
        for actions in (*_ACTIONS.values(), *_BASE_ACTIONS.values())
        for word in actions
    }
    if any(word.casefold() in verbs for word in subject.split()):
        return None
    nested = re.sub(
        r"(?<=\w)['\u2019](?=\w)|(?<=[sS])['\u2019](?=\s|$)",
        "",
        assertion.replace(subject, "", 1),
    )
    if _NEGATIVE.search(assertion) or _NESTED.search(nested):
        return None
    if (
        re.search(r"\band\b", value, re.I)
        and performed_actions(value)
        and not (
            predicate == "status_change"
            and action.casefold() in {"gained", "gains", "received", "receives", "gain", "receive"}
            and _approval_purpose(value)
        )
    ):
        return None  # Coordinated nouns do not license another action clause.
    if status == "actual" and _FUTURE.search(assertion):
        return None
    subject_re, value_re = re.escape(subject), re.escape(value)
    marker = "|".join(map(re.escape, _MARKERS[status]))
    # Explicit source rows remain supported, including the existing status
    # fixtures. Repeating `reported` elsewhere never matches this declaration.
    labels = [subject_re]
    if object_label and object_label not in value:
        labels.append(re.escape(object_label))
    if action and action.casefold() not in _ACTIONS.get(predicate, ()):
        labels.append(re.escape(action))
    declaration = r"\s+".join(labels) + rf"\s+(?:{marker})\s+(?:status\s+)?{value_re}[.!。]?"
    if (
        predicate == "status_change"
        and status == "actual"
        and value.casefold() in _ACTIONS["status_change"]
        and action.casefold() in {"", "status"}
        and re.fullmatch(declaration, assertion, re.I)
        and all(
            proof.casefold() in _MARKERS[status] or proof.strip() == assertion
            for proof in status_proofs
        )
    ):
        return TextFactFrame(predicate, status, subject, value, value, assertion)
    if not action:
        return None
    if status == "actual":
        allowed = _ACTIONS.get(predicate, ())
        modal = r"(?:(?:today|yesterday)\s+)?(?:(?:has|have)\s+)?"
    elif status == "forecast":
        allowed = _BASE_ACTIONS.get(predicate, ())
        modal = r"(?:will|plans\s+to|expects\s+to)\s+"
    else:
        return None  # Other states need their explicit source declaration.
    if action.casefold() not in allowed:
        return None
    complement = value
    if value.casefold() == action.casefold():
        complement = object_label
    tails = [re.escape(complement)]
    if object_label and object_label not in complement:
        tails = [rf"{re.escape(complement)}\s+with\s+{re.escape(object_label)}"]
    for tail in tails:
        ending = (r"\s+" + tail) if tail else ""
        english = rf"(?:The\s+)?{subject_re}\s+{modal}{re.escape(action)}{ending}[.!。]?"
        korean_body = rf"{subject_re}(?:이|가|은|는)\s+{tail}(?:을|를|에)?\s+"
        reporting = predicate == "statement" and status == "actual" and not action.isascii()
        if reporting:
            korean_body += rf"(?:{_KOREAN_REPORT_DAY}\s+)?"
        korean_body += rf"{re.escape(action)}[.!。]?"
        dateline = rf"(?:{_KOREAN_DATELINE.pattern})?" if reporting else ""
        korean = re.fullmatch(rf"{dateline}(?P<body>{korean_body})", assertion)
        if not (re.fullmatch(english, assertion, re.I) or korean):
            continue
        valid_proofs = (
            {assertion, assertion.rstrip(".!。"), action}
            if status == "actual"
            else {
                assertion,
                "will",
                "plans to",
                "expects to",
            }
        )
        if reporting and korean is not None:
            valid_proofs.update((korean["body"], korean["body"].rstrip(".!。")))
        if not status_proofs or not all(proof in valid_proofs for proof in status_proofs):
            return None
        return TextFactFrame(predicate, status, subject, action, value, assertion)
    return None


def display_matches_frame(text: str, frame: TextFactFrame) -> bool:
    """Display assertions retain source actors, values, action and modality.

    Translation of the closed predicate is allowed; free paraphrases of the
    actor/value cannot manufacture a differently attributed assertion.
    """
    if text.rstrip(".!。") == frame.assertion.rstrip(".!。"):
        return True
    equivalents = action_equivalents(frame.action)
    for action in equivalents:
        if frame.status != "actual":
            continue
        if prove_text_assertion(
            predicate=frame.predicate,
            status=frame.status,
            subject=frame.subject,
            action=action,
            object_label="",
            value=frame.value,
            assertion=text,
            status_proofs=(text,),
        ):
            return True
    return False
