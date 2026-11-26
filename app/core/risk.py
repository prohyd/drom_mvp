from __future__ import annotations

from collections.abc import Iterable

from app.models import (
    CheckStatus,
    Finding,
    FindingKind,
    MatchConfidence,
    RiskLevel,
    RiskSummary,
    SourceState,
    SourceStatus,
)

SOURCE_LABELS = {
    "fedresurs": "Федресурс",
    "sudrf": "Судебные дела",
    "fssp": "ФССП",
}
_PROPERTY_WORDS = ("имуществ", "автомоб", "взыскан", "залог", "изъят")
_RESTRICTION_WORDS = ("ограничен", "запрет")


def _confidence(findings: Iterable[Finding]) -> bool:
    return any(f.match_confidence in {MatchConfidence.HIGH, MatchConfidence.MEDIUM} for f in findings)


def evaluate_risk(states: Iterable[SourceState]) -> RiskSummary:
    """Apply deliberately small, explainable rules.

    Low-confidence matches never produce a red result on their own. Missing,
    blocked or failed sources make the report incomplete and prevent green.
    Limited source coverage remains visible in the source card, but does not
    turn a successfully received empty response into a failed check.
    """
    states = list(states)
    red: list[str] = []
    yellow: list[str] = []

    for state in states:
        label = SOURCE_LABELS[state.source.value]
        for finding in state.findings:
            confident = _confidence([finding])
            title = finding.title
            if finding.kind is FindingKind.BANKRUPTCY_NOTICE:
                (red if confident else yellow).append(f"{label}: сообщение о банкротстве")
            elif finding.kind is FindingKind.ENFORCEMENT_PROCEEDING:
                text = f"{title} {finding.status or ''}".lower()
                if confident and any(word in text for word in _RESTRICTION_WORDS):
                    red.append(f"{label}: возможны ограничения или запреты")
                elif confident and (finding.amount or 0) >= 100_000:
                    red.append(f"{label}: исполнительное производство от 100 000 ₽")
                else:
                    yellow.append(f"{label}: исполнительное производство требует проверки")
            elif finding.kind is FindingKind.COURT_CASE_GENERAL:
                text = f"{title} {finding.raw_excerpt or ''}".lower()
                if confident and any(word in text for word in _PROPERTY_WORDS):
                    red.append(f"{label}: возможный имущественный спор")
                else:
                    yellow.append(f"{label}: судебное дело требует ручной проверки")
            else:
                yellow.append(f"{label}: есть сведения, требующие внимания")

    complete = all(s.status in {SourceStatus.OK, SourceStatus.NOT_FOUND} for s in states)
    incomplete = [
        SOURCE_LABELS[s.source.value]
        for s in states
        if s.status not in {SourceStatus.OK, SourceStatus.NOT_FOUND}
    ]
    if incomplete:
        yellow.append("Проверка неполна: " + ", ".join(incomplete))

    if red:
        return RiskSummary(level=RiskLevel.RED, label="Найдены серьёзные риски", triggers=red + yellow, complete=complete)
    if yellow:
        return RiskSummary(level=RiskLevel.YELLOW, label="Есть сведения, требующие внимания", triggers=yellow, complete=complete)
    return RiskSummary(level=RiskLevel.GREEN, label="Существенных рисков не найдено", triggers=["По всем успешно проверенным источникам находок нет"], complete=True)


def overall_status(states: Iterable[SourceState]) -> CheckStatus:
    states = list(states)
    if any(s.status is SourceStatus.PENDING for s in states):
        return CheckStatus.RUNNING
    if any(s.status is SourceStatus.CAPTCHA_REQUIRED for s in states):
        return CheckStatus.WAITING_CAPTCHA
    if any(s.status is SourceStatus.MANUAL_REQUIRED for s in states):
        return CheckStatus.WAITING_MANUAL
    return CheckStatus.DONE
