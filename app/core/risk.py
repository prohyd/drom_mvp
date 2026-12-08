from __future__ import annotations

from collections.abc import Iterable

from app.models import (
    BankruptcyStatus,
    CheckStatus,
    Finding,
    FindingKind,
    MatchConfidence,
    Recommendation,
    RecommendationBasis,
    RiskLevel,
    RiskSummary,
    SourceName,
    SourceState,
    SourceStatus,
)

SOURCE_LABELS = {
    SourceName.FEDRESURS: "Федресурс",
    SourceName.SUDRF: "Судебные дела",
    SourceName.FSSP: "ФССП",
}
USABLE_STATUSES = {SourceStatus.OK, SourceStatus.NOT_FOUND}
STATUS_REASONS = {
    SourceStatus.PENDING: "запрос ещё выполняется",
    SourceStatus.CAPTCHA_REQUIRED: "нужно ввести код с картинки",
    SourceStatus.MANUAL_REQUIRED: "нужно завершить поиск вручную",
    SourceStatus.AUTH_REQUIRED: "источник требует авторизацию",
    SourceStatus.INSUFFICIENT_INPUT: "для поиска недостаточно введённых данных",
    SourceStatus.UNAVAILABLE: "источник недоступен",
    SourceStatus.ERROR: "ответ не удалось обработать",
}


def evaluate_risk(states: Iterable[SourceState]) -> RiskSummary:
    states_by_name = {state.source: state for state in states}
    gaps: list[str] = []
    for source, label in SOURCE_LABELS.items():
        state = states_by_name.get(source)
        if state is None:
            gaps.append(f"{label} — ответ не получен")
        elif state.demo:
            gaps.append(f"{label} — демонстрационные данные")
        elif state.status not in USABLE_STATUSES:
            gaps.append(f"{label} — {STATUS_REASONS[state.status]}")
        elif state.incomplete:
            gaps.append(f"{label} — получена только часть пригодных данных")

    incomplete_reason = "Проверка неполна: " + "; ".join(gaps) + "." if gaps else None

    def summary(
        recommendation: Recommendation,
        label: str,
        reason: str,
        *,
        level: RiskLevel = RiskLevel.YELLOW,
        basis: RecommendationBasis | None = None,
        report_gaps: bool = True,
    ) -> RiskSummary:
        triggers = [reason]
        if incomplete_reason and report_gaps and reason != incomplete_reason:
            triggers.append(incomplete_reason)
        return RiskSummary(
            recommendation=recommendation,
            level=level,
            label=label,
            reason=reason,
            basis=basis,
            triggers=triggers,
            complete=not gaps,
            incomplete_reason=incomplete_reason if report_gaps else None,
        )

    fedresurs = states_by_name.get(SourceName.FEDRESURS)
    if fedresurs and not fedresurs.demo and fedresurs.status is SourceStatus.OK:
        for index, finding in enumerate(fedresurs.findings):
            if (
                finding.kind is FindingKind.BANKRUPTCY_NOTICE
                and finding.bankruptcy_status is BankruptcyStatus.ACTIVE
                and finding.bankruptcy_status_verified
                and finding.match_confidence is MatchConfidence.HIGH
            ):
                procedure = finding.status or "Подтверждена действующая процедура банкротства."
                match = finding.match_basis or "Личность продавца надёжно сопоставлена с записью."
                return summary(
                    Recommendation.AVOID,
                    "Не рекомендуем к покупке у этого продавца",
                    f"{procedure.rstrip('. ')}. {match.rstrip('. ')}.",
                    level=RiskLevel.RED,
                    basis=RecommendationBasis(source=SourceName.FEDRESURS, finding_index=index),
                )

    if states_by_name and all(state.demo for state in states_by_name.values()):
        return summary(
            Recommendation.DEMO,
            "Демонстрация без рекомендации по продавцу",
            "В отчёте показаны примеры сведений из источников.",
            report_gaps=False,
        )

    status = overall_status(states_by_name.values())
    if status is not CheckStatus.DONE:
        reasons = {
            CheckStatus.RUNNING: "Ждём ответы источников. Результат обновится автоматически.",
            CheckStatus.WAITING_CAPTCHA: "Введите код с картинки в карточке источника, чтобы продолжить.",
            CheckStatus.WAITING_MANUAL: "Завершите ручной поиск по инструкции в карточке источника.",
        }
        return summary(Recommendation.PENDING, "Проверка ещё идёт", reasons[status], report_gaps=False)

    if incomplete_reason:
        return summary(Recommendation.INSUFFICIENT, "Данных пока недостаточно для рекомендации", incomplete_reason)

    for source in (SourceName.FEDRESURS, SourceName.FSSP, SourceName.SUDRF):
        for index, finding in enumerate(states_by_name[source].findings):
            reason = _clarification(finding)
            if reason:
                return summary(
                    Recommendation.CLARIFY,
                    "Рекомендуем сначала уточнить сведения",
                    reason,
                    basis=RecommendationBasis(source=source, finding_index=index),
                )

    return summary(
        Recommendation.PROCEED,
        "Рекомендуем перейти к проверке автомобиля",
        "По доступным данным существенных рисков по продавцу не выявлено.",
        level=RiskLevel.GREEN,
    )


def _clarification(finding: Finding) -> str | None:
    if finding.kind is FindingKind.BANKRUPTCY_NOTICE:
        if finding.bankruptcy_status is BankruptcyStatus.CLOSED and finding.bankruptcy_status_verified:
            return None
        if finding.match_confidence is not MatchConfidence.HIGH:
            return "В Федресурсе есть возможное совпадение. Сверьте данные продавца с карточкой ЕФРСБ."
        return "Федресурс нашёл запись о банкротстве. Уточните актуальный статус процедуры по публикациям ЕФРСБ."
    if finding.kind is FindingKind.ENFORCEMENT_PROCEEDING:
        if finding.enforcement_ended and finding.debt_paid:
            return None
        return "ФССП нашла исполнительное производство. Уточните у продавца его статус и осталась ли задолженность."
    if finding.kind in {FindingKind.COURT_CASE_GENERAL, FindingKind.COURT_CASE_ARBITRATION}:
        return "Найдено судебное дело с возможным совпадением. Сверьте участника и предмет спора с карточкой дела."
    return "Есть сведения, требующие уточнения. Сверьте запись с данными продавца в источнике."


def overall_status(states: Iterable[SourceState]) -> CheckStatus:
    states = list(states)
    if any(s.status is SourceStatus.PENDING for s in states):
        return CheckStatus.RUNNING
    if any(s.status is SourceStatus.CAPTCHA_REQUIRED for s in states):
        return CheckStatus.WAITING_CAPTCHA
    if any(s.status is SourceStatus.MANUAL_REQUIRED for s in states):
        return CheckStatus.WAITING_MANUAL
    return CheckStatus.DONE
