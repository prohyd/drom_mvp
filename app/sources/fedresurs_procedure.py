from __future__ import annotations

import re
from calendar import monthrange
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from xml.etree import ElementTree

from app.models import BankruptcyStatus, Finding
from app.sources.fedresurs import GUID_PATTERN


# ЕФРСБ REST, приложения 1–4. XML-реквизиты описаны в спецификации
# bServiceSOAP, разделы 5.1.10, 5.1.92–93 и 5.9.
OPENING_ACTS = {
    "DebtRestructuring": "реструктуризация долгов гражданина",
    "PropertySale": "реализация имущества гражданина",
    "Observation": "наблюдение",
    "FinancialRecovery": "финансовое оздоровление",
    "ExternalManagement": "внешнее управление",
    "Receivership": "конкурсное производство",
}
CLOSING_ACTS = {
    "DebtRestructuringComplete": "Реструктуризация долгов завершена",
    "PropertySaleComplete": "Реализация имущества завершена",
    "LegalCaseEnd": "Конкурсное производство завершено",
    "LegalCaseTermination": "Производство по делу прекращено",
    "BankruptcyRefusal": "Суд отказал в признании банкротом",
}
UNCERTAIN_ACTS = {
    "CancelArbitralDecree", "ChangeArbitralDecree", "ChangeCourtAct",
    "LegalCaseResume", "OtherAct", "OtherDefinition",
}
OTHER_ACTS = {
    "ArbitrManagerApproval", "ArbitrManagerRelease", "ThirdPartyPayoffRequestApproval",
    "DebtRestructuringPlan", "ArbitrManagerActionsIllegal", "ArbitrManagerLossesRecovery",
    "ObligationsDischargeRefusal", "DeveloperBankruptcy", "CaseTransfer", "ExtensionProcedure",
}
EXTRAJUDICIAL_CLOSE = {
    "CompletionOfExtrajudicialBankruptcy": "Внесудебное банкротство завершено",
    "TerminationOfExtrajudicialBankruptcy": "Внесудебное банкротство прекращено",
}
MOSCOW_TIME = timezone(timedelta(hours=3))
CASE_PATTERN = re.compile(r"[АA]\d+[-–—]\d+/\d{2,4}", re.IGNORECASE)
UNKNOWN = BankruptcyStatus.UNKNOWN
ACTIVE = BankruptcyStatus.ACTIVE
CLOSED = BankruptcyStatus.CLOSED


class FedresursEvidenceError(RuntimeError):
    """The available publications cannot safely establish procedure status."""


@dataclass(frozen=True)
class ProcedureEvent:
    key: str
    case_number: str | None
    status: BankruptcyStatus
    label: str
    published_at: datetime
    effective_on: date
    code: str


def _xml(row: dict[str, Any], *required_elements: str) -> dict[str, set[str]]:
    content = row.get("content")
    if not isinstance(content, str) or not content or re.search(r"<!\s*(?:DOCTYPE|ENTITY)", content, re.I):
        raise FedresursEvidenceError("missing_content")
    try:
        root = ElementTree.fromstring(content)
    except ElementTree.ParseError as exc:
        raise FedresursEvidenceError("invalid_content") from exc
    fields: dict[str, set[str]] = defaultdict(set)
    elements: set[str] = set()
    for node in root.iter():
        name = node.tag.rsplit("}", 1)[-1].lower()
        elements.add(name)
        value = (node.text or "").strip()
        if value:
            fields[name].add(value)
    if required_elements and not elements.intersection(required_elements):
        raise FedresursEvidenceError("unknown_document_structure")
    return fields


def _values(fields: dict[str, set[str]], *names: str) -> set[str]:
    return set().union(*(fields.get(name, set()) for name in names))


def _case_number(fields: dict[str, set[str]]) -> str:
    values = {
        re.sub(r"\s+", "", value).upper().replace("A", "А").replace("–", "-").replace("—", "-")
        for value in _values(fields, "filenumber", "legalcasenumber", "casenumber")
    }
    if len(values) != 1 or not CASE_PATTERN.fullmatch(next(iter(values))):
        raise FedresursEvidenceError("ambiguous_case")
    return next(iter(values))


def _published_at(row: dict[str, Any]) -> datetime:
    try:
        published_at = datetime.fromisoformat(row["datePublish"])
    except (KeyError, TypeError, ValueError) as exc:
        raise FedresursEvidenceError("invalid_publication_date") from exc
    if published_at.tzinfo is None:
        published_at = published_at.replace(tzinfo=MOSCOW_TIME)
    else:
        published_at = published_at.astimezone(MOSCOW_TIME)
    if published_at > datetime.now(MOSCOW_TIME) + timedelta(minutes=5):
        raise FedresursEvidenceError("future_publication")
    return published_at


def _extrajudicial_term_elapsed(published: date) -> bool:
    # Article 223.6 sets a six-calendar-month term from publication.
    year_offset, month = divmod(published.month - 1 + 6, 12)
    year, month = published.year + year_offset, month + 1
    deadline = date(year, month, min(published.day, monthrange(year, month)[1]))
    return datetime.now(MOSCOW_TIME).date() >= deadline


def _act_date(fields: dict[str, set[str]], published_at: datetime, *, required: bool = False) -> date:
    field = _values(fields, "decisiondate")
    if not field and not required:
        return published_at.date()
    if len(field) != 1:
        raise FedresursEvidenceError("ambiguous_decision_date")
    try:
        result = date.fromisoformat(next(iter(field))[:10])
    except ValueError as exc:
        raise FedresursEvidenceError("invalid_decision_date") from exc
    if result > published_at.date():
        raise FedresursEvidenceError("decision_after_publication")
    return result


def _validate_rows(rows: list[dict[str, Any]], debtor_guid: str) -> set[str]:
    guids: set[str] = set()
    for row in rows:
        guid = row.get("guid")
        owner = row.get("bankruptGuid")
        kind = row.get("type")
        number = row.get("number")
        if (
            not isinstance(guid, str)
            or not GUID_PATTERN.fullmatch(guid)
            or guid.lower() in guids
            or not isinstance(owner, str)
            or owner.lower() != debtor_guid.lower()
            or not isinstance(kind, str)
            or not kind
            or not isinstance(number, str)
            or not number
        ):
            raise FedresursEvidenceError("unusable_document")
        guids.add(guid.lower())
    return guids


def _message_event(row: dict[str, Any], annulment_guids: set[str]) -> ProcedureEvent | None:
    kind = row["type"]
    annulment = row.get("annulmentMessageGuid")
    if kind == "Annul":
        if row["guid"].lower() not in annulment_guids:
            raise FedresursEvidenceError("unlinked_annulment")
        return None

    if kind == "ArbitralDecree":
        code = row.get("courtDecisionType")
        if not isinstance(code, str) or not code:
            raise FedresursEvidenceError("missing_decision_type")
        if code in OTHER_ACTS:
            return None
        fields = _xml(row, "courtdecree", "arbitraldecree")
        case = _case_number(fields)
        status, label = UNKNOWN, "Судебный акт требует уточнения статуса процедуры"
        if code in OPENING_ACTS:
            status, label = ACTIVE, f"Действующая процедура: {OPENING_ACTS[code]}"
        elif code in CLOSING_ACTS:
            status, label = CLOSED, CLOSING_ACTS[code]
        elif code not in UNCERTAIN_ACTS:
            label = "Тип судебного акта не распознан"
        published = _published_at(row)
        effective = _act_date(fields, published, required=True)
        key = case
    elif kind == "StartOfExtrajudicialBankruptcy" or kind in EXTRAJUDICIAL_CLOSE:
        code = kind
        published = _published_at(row)
        effective = published.date()
        case = None
        status, label = ACTIVE, "Действующая процедура внесудебного банкротства"
        content = _xml(row, kind.lower())
        if kind in EXTRAJUDICIAL_CLOSE:
            fields = _values(content, "startofextrajudicialbankruptcymessagenumber")
            if len(fields) != 1:
                raise FedresursEvidenceError("unlinked_extrajudicial_completion")
            number = next(iter(fields))
            status, label = CLOSED, EXTRAJUDICIAL_CLOSE[kind]
        else:
            number = row["number"]
            if _extrajudicial_term_elapsed(effective):
                status, label = UNKNOWN, "Срок внесудебной процедуры требует уточнения по публикациям"
        if not number.isdigit():
            raise FedresursEvidenceError("invalid_extrajudicial_number")
        key = f"МФЦ-{int(number)}"
    elif kind == "Other":
        # Судебный акт иногда публикуют как «Иное». Такой документ может
        # уточнять состояние, но свободный текст не подтверждает процедуру.
        if annulment:
            return None
        fields = _xml(row)
        texts = " ".join(_values(fields, "text")).lower()
        if not re.search(r"банкрот|реструктуризац|реализаци[яию] имуществ|арбитражн", texts):
            return None
        case = _case_number(fields)
        key = case
        code = kind
        status, label = UNKNOWN, "Опубликованные сведения требуют уточнения статуса процедуры"
        published = _published_at(row)
        effective = _act_date(fields, published)
    else:
        return None

    if row.get("lockReason"):
        raise FedresursEvidenceError("locked_document")
    if annulment:
        status, label = UNKNOWN, "Публикация о процедуре аннулирована"
    return ProcedureEvent(key, case, status, label, published, effective, code)


def _report_event(row: dict[str, Any], annulment_guids: set[str]) -> ProcedureEvent | None:
    kind = row["type"]
    if kind in {"Annulment", "Annulment2"}:
        if row["guid"].lower() not in annulment_guids:
            raise FedresursEvidenceError("unlinked_report_annulment")
        return None
    if kind in {"Periodic", "SignificantEvent"}:
        return None
    if kind not in {"Final", "Final2"} or row.get("lockReason"):
        raise FedresursEvidenceError("unusable_report")

    fields = _xml(row, "finalreport", "finalaureport")
    case = _case_number(fields)
    published = _published_at(row)
    markers = {value.lower() for value in _values(fields, "islegalcaseclosed")}
    states = {value.lower() for value in _values(fields, "legalcasestate")}
    closed = bool(markers & {"true", "1"} or states & {"completed", "terminated"})
    unclosed = bool(markers & {"false", "0"} or "unclosed" in states)
    malformed = bool(markers - {"true", "false", "1", "0"} or states - {"completed", "terminated", "unclosed"})
    if unclosed and not closed and not malformed:
        status, label, code = UNKNOWN, "Финальный отчёт указывает, что дело остаётся в производстве", "unclosed_report"
    elif closed and not unclosed and not malformed and not row.get("annulmentReportGuid"):
        status, label, code = CLOSED, "Производство по делу завершено или прекращено по отчёту ЕФРСБ", "report"
    else:
        status, label, code = UNKNOWN, "Статус производства по отчёту ЕФРСБ требует уточнения", "ambiguous_report"
    return ProcedureEvent(case, case, status, label, published, published.date(), code)


def _annulments(rows: list[dict[str, Any]], field: str, guids: set[str]) -> set[str]:
    targets: set[str] = set()
    for row in rows:
        reference = row.get(field)
        if reference is None or reference == "":
            continue
        if not isinstance(reference, str) or reference.lower() not in guids or reference.lower() == row["guid"].lower():
            raise FedresursEvidenceError("incomplete_annulment")
        targets.add(reference.lower())
    return targets


def establish_procedures(
    debtor_guid: str,
    base_finding: Finding,
    messages: list[dict[str, Any]],
    reports: list[dict[str, Any]],
) -> list[Finding]:
    message_annulments = _annulments(messages, "annulmentMessageGuid", _validate_rows(messages, debtor_guid))
    report_annulments = _annulments(reports, "annulmentReportGuid", _validate_rows(reports, debtor_guid))
    grouped: dict[str, list[ProcedureEvent]] = defaultdict(list)
    for row in messages:
        event = _message_event(row, message_annulments)
        if event:
            grouped[event.key].append(event)
    for row in reports:
        event = _report_event(row, report_annulments)
        if event:
            grouped[event.key].append(event)

    findings: list[Finding] = []
    for events in grouped.values():
        latest = _resolve_case(events)
        findings.append(base_finding.model_copy(update={
            "case_number": latest.case_number,
            "date": latest.effective_on,
            "status": latest.label,
            "bankruptcy_status": latest.status,
            "bankruptcy_status_verified": latest.status is not UNKNOWN,
        }))
    return findings or [base_finding]


def _resolve_case(events: list[ProcedureEvent]) -> ProcedureEvent:
    events.sort(key=lambda event: (event.effective_on, event.published_at))
    primary = [event for event in events if event.code != "unclosed_report"]
    latest = primary[-1] if primary else events[-1]
    contradictory = (
        any(event.effective_on == latest.effective_on and event.status is not latest.status for event in primary)
        or (
            latest.status is ACTIVE
            and any(event.status is CLOSED and event.code != "DebtRestructuringComplete" for event in primary)
        )
        or (
            latest.status is CLOSED
            and any(event.code == "unclosed_report" and event.published_at >= latest.published_at for event in events)
        )
    )
    if contradictory:
        return ProcedureEvent(
            latest.key, latest.case_number, UNKNOWN, "Публикации содержат противоречивые сведения о процедуре",
            latest.published_at, latest.effective_on, latest.code,
        )
    return latest
