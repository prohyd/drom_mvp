from app.core.risk import evaluate_risk
from app.models import (
    Finding,
    FindingKind,
    MatchConfidence,
    RiskLevel,
    SourceName,
    SourceState,
    SourceStatus,
)


def state(status: SourceStatus = SourceStatus.NOT_FOUND, findings: list[Finding] | None = None) -> SourceState:
    return SourceState(
        source=SourceName.FEDRESURS,
        status=status,
        message="test",
        findings=findings or [],
        manual_url="https://fedresurs.ru/",
        coverage="test",
    )


def finding(kind: FindingKind, confidence: MatchConfidence, amount: int | None = None, title: str = "Запись") -> Finding:
    return Finding(
        source=SourceName.FEDRESURS,
        kind=kind,
        title=title,
        amount=amount,
        url="https://fedresurs.ru/",
        match_confidence=confidence,
    )


def test_confident_bankruptcy_is_red() -> None:
    result = evaluate_risk([state(SourceStatus.OK, [finding(FindingKind.BANKRUPTCY_NOTICE, MatchConfidence.HIGH)])])
    assert result.level is RiskLevel.RED
    assert result.triggers


def test_low_confidence_bankruptcy_is_yellow() -> None:
    result = evaluate_risk([state(SourceStatus.OK, [finding(FindingKind.BANKRUPTCY_NOTICE, MatchConfidence.LOW)])])
    assert result.level is RiskLevel.YELLOW


def test_large_enforcement_is_red() -> None:
    result = evaluate_risk([state(SourceStatus.OK, [finding(FindingKind.ENFORCEMENT_PROCEEDING, MatchConfidence.MEDIUM, 100_000)])])
    assert result.level is RiskLevel.RED


def test_unavailable_source_prevents_green() -> None:
    result = evaluate_risk([state(SourceStatus.UNAVAILABLE)])
    assert result.level is RiskLevel.YELLOW
    assert result.complete is False
    assert "Проверка неполна" in result.triggers[0]


def test_successful_empty_sources_are_green() -> None:
    result = evaluate_risk([state(SourceStatus.NOT_FOUND), state(SourceStatus.OK)])
    assert result.level is RiskLevel.GREEN
    assert result.complete is True


def test_partial_coverage_does_not_invalidate_successful_empty_response() -> None:
    partial = state(SourceStatus.NOT_FOUND)
    partial.partial_coverage = True
    result = evaluate_risk([partial])
    assert result.level is RiskLevel.GREEN
    assert result.complete is True
    assert all("Проверка неполна" not in trigger for trigger in result.triggers)


def test_partial_coverage_does_not_hide_unavailable_source() -> None:
    partial = state(SourceStatus.UNAVAILABLE)
    partial.partial_coverage = True
    result = evaluate_risk([partial])
    assert result.level is RiskLevel.YELLOW
    assert result.complete is False
    assert "Проверка неполна" in result.triggers[0]
