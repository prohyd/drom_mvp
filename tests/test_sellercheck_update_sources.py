import asyncio
from datetime import date

import httpx
import pytest

from app.core.risk import evaluate_risk
from app.models import (
    BankruptcyStatus,
    Finding,
    FindingKind,
    MatchConfidence,
    Recommendation,
    SellerQuery,
    SourceName,
    SourceState,
    SourceStatus,
)
from app.sources.fedresurs_rest import FedresursRestAdapter
from app.sources.fssp import parse_fssp_findings
from app.sources.sudrf import parse_reputation_findings, parse_sudrf_findings

DEBTOR = "201b7423-7ee6-5c19-6694-ac3a45e85f15"
CASE = "А40-123/2024"
INN = "123456789012"


def query(*, inn: str | None = INN) -> SellerQuery:
    return SellerQuery(
        last_name="Иванов",
        first_name="Иван",
        patronymic="Иванович",
        birth_date=date(1990, 1, 1),
        regions=["77"],
        inn=inn,
        consent=True,
    )


def source(name: SourceName, **changes) -> SourceState:
    values = {
        "source": name,
        "demo": False,
        "status": SourceStatus.NOT_FOUND,
        "message": "",
        "manual_url": "https://example.invalid",
        "coverage": "Текущая страница ответа",
        "partial_coverage": True,
    }
    return SourceState(**(values | changes))


def document(index: int, code: str, *, case: str = CASE, day: int = 1, **changes) -> dict:
    values = {
        "guid": f"118311e8-bcdb-4fd6-b156-{index:012d}",
        "bankruptGuid": DEBTOR,
        "number": str(index),
        "datePublish": f"2024-06-{day:02d}T12:31:28.613",
        "type": "ArbitralDecree",
        "courtDecisionType": code,
        "content": (
            "<Message><ArbitralDecree><CourtDecree>"
            f"<FileNumber>{case}</FileNumber><DecisionDate>2024-06-{day:02d}</DecisionDate>"
            "</CourtDecree></ArbitralDecree></Message>"
        ),
    }
    return values | changes


def check_fedresurs(
    monkeypatch,
    messages: list[dict],
    reports: list[dict] | None = None,
    *,
    environment: str = "prod",
    inn: str | None = INN,
    record_birthdate: str = "1990-01-01",
    publication_total: int | None = None,
    report_status: int = 200,
) -> SourceState:
    monkeypatch.setattr("app.sources.fedresurs_rest.MIN_REQUEST_INTERVAL", 0)

    def wrap(rows, total=None):
        return {"total": len(rows) if total is None else total, "pageData": rows}

    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append(path)
        if path == "/v1/auth":
            return httpx.Response(200, json={"jwt": "synthetic-token"})
        assert request.headers["Authorization"] == "Bearer synthetic-token"
        if path == "/v1/bankrupts":
            return httpx.Response(200, json=wrap([{
                "guid": DEBTOR,
                "type": "Person",
                "data": {
                    "lastName": "Иванов", "firstName": "Иван", "middleName": "Иванович",
                    "birthdate": record_birthdate,
                    **({"inn": INN} if inn else {}),
                },
            }]))
        assert request.url.params["bankruptGUID"] == DEBTOR
        assert request.url.params["includeContent"] == "true"
        assert request.url.params["limit"] == "100"
        assert request.url.params["offset"] == "0"
        if path == "/v1/messages":
            return httpx.Response(200, json=wrap(messages, publication_total))
        assert path == "/v1/reports"
        return httpx.Response(report_status, json=wrap(reports or []))

    async def run():
        adapter = FedresursRestAdapter(
            "test-user",
            "test-password",
            environment=environment,
            client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(respond)),
        )
        try:
            return await adapter.start(query(inn=inn))
        finally:
            await adapter.close()

    state = asyncio.run(run())
    assert calls[:2] == ["/v1/auth", "/v1/bankrupts"]
    if environment == "prod":
        assert "/v1/messages" in calls
    return state


def risk_with(fedresurs: SourceState, *, fssp: SourceState | None = None, court: SourceState | None = None):
    return evaluate_risk([
        fedresurs,
        fssp or source(SourceName.FSSP),
        court or source(SourceName.SUDRF),
    ])


def test_confirmed_active_case_survives_other_source_pending(monkeypatch) -> None:
    fedresurs = check_fedresurs(monkeypatch, [document(1, "PropertySale")])
    result = risk_with(fedresurs, court=source(SourceName.SUDRF, status=SourceStatus.PENDING))
    assert result.recommendation is Recommendation.AVOID
    assert result.complete is False
    assert "Судебные дела" in result.incomplete_reason
    selected = fedresurs.findings[result.basis.finding_index]
    assert selected.case_number == CASE
    assert selected.bankruptcy_status is BankruptcyStatus.ACTIVE
    assert selected.bankruptcy_status_verified
    assert selected.url == f"https://fedresurs.ru/persons/{DEBTOR}"
    assert "Совпал ИНН" in result.reason


def test_completion_is_matched_to_case_and_does_not_close_another(monkeypatch) -> None:
    start = document(1, "PropertySale")
    unrelated_completion = document(2, "PropertySaleComplete", case="А40-999/2024", day=3)
    fedresurs = check_fedresurs(monkeypatch, [unrelated_completion, start])
    result = risk_with(fedresurs)
    assert result.recommendation is Recommendation.AVOID
    assert fedresurs.findings[result.basis.finding_index].case_number == CASE

    completion = document(3, "PropertySaleComplete", day=4)
    fedresurs = check_fedresurs(monkeypatch, [completion, start], inn=None)
    assert risk_with(fedresurs).recommendation is Recommendation.PROCEED
    assert fedresurs.findings[0].bankruptcy_status is BankruptcyStatus.CLOSED


def test_final_report_closes_matching_case(monkeypatch) -> None:
    report = document(
        2, "unused", day=4, type="Final2",
        content=(
            f"<FinalReport><LegalCaseNumber>{CASE}</LegalCaseNumber>"
            "<Body><IsLegalCaseClosed>true</IsLegalCaseClosed>"
            "<LegalCaseState>Completed</LegalCaseState></Body></FinalReport>"
        ),
    )
    fedresurs = check_fedresurs(monkeypatch, [document(1, "PropertySale")], [report])
    assert fedresurs.findings[0].bankruptcy_status is BankruptcyStatus.CLOSED
    assert risk_with(fedresurs).recommendation is Recommendation.PROCEED


@pytest.mark.parametrize("reason", ["cancelled", "annulled", "undated", "partial", "report_error", "wrong_xml"])
def test_unresolved_documents_cannot_establish_red(monkeypatch, reason: str) -> None:
    start = document(1, "PropertySale")
    messages = [start]
    kwargs = {}
    if reason == "cancelled":
        messages.append(document(2, "CancelArbitralDecree", day=2))
    elif reason == "annulled":
        annulment = document(2, "unused", day=2, type="Annul")
        messages.append(annulment)
        start["annulmentMessageGuid"] = annulment["guid"]
    elif reason == "undated":
        start["content"] = f"<ArbitralDecree><FileNumber>{CASE}</FileNumber></ArbitralDecree>"
    elif reason == "partial":
        kwargs["publication_total"] = 2
    elif reason == "report_error":
        kwargs["report_status"] = 403
    else:
        start["content"] = (
            f"<unknown><FileNumber>{CASE}</FileNumber><DecisionDate>2024-06-01</DecisionDate></unknown>"
        )
    fedresurs = check_fedresurs(monkeypatch, messages, **kwargs)
    assert fedresurs.findings[0].bankruptcy_status is BankruptcyStatus.UNKNOWN
    expected = Recommendation.CLARIFY if reason in {"cancelled", "annulled"} else Recommendation.INSUFFICIENT
    assert risk_with(fedresurs).recommendation is expected


def test_name_match_and_contradictory_inn_match_only_clarify(monkeypatch) -> None:
    messages = [document(1, "DebtRestructuring")]
    weak = check_fedresurs(monkeypatch, messages, inn=None)
    conflicting = check_fedresurs(monkeypatch, messages, record_birthdate="1999-01-01")
    for result in (weak, conflicting):
        assert risk_with(result).recommendation is Recommendation.CLARIFY


def test_real_empty_sources_proceed_but_demo_or_partial_failure_does_not(monkeypatch) -> None:
    fedresurs = source(SourceName.FEDRESURS)
    assert risk_with(fedresurs).recommendation is Recommendation.PROCEED
    assert risk_with(fedresurs, court=source(SourceName.SUDRF, incomplete=True)).recommendation is Recommendation.INSUFFICIENT
    assert risk_with(fedresurs, court=source(SourceName.SUDRF, status=SourceStatus.AUTH_REQUIRED)).recommendation is Recommendation.INSUFFICIENT
    pending = source(SourceName.SUDRF, status=SourceStatus.MANUAL_REQUIRED)
    assert risk_with(fedresurs, court=pending).recommendation is Recommendation.PENDING

    rest_demo = check_fedresurs(monkeypatch, [], environment="demo")
    assert rest_demo.demo
    assert risk_with(rest_demo).recommendation is Recommendation.INSUFFICIENT
    assert evaluate_risk([
        rest_demo, source(SourceName.FSSP, demo=True), source(SourceName.SUDRF, demo=True),
    ]).recommendation is Recommendation.DEMO


@pytest.mark.parametrize(
    ("parties", "role"),
    [
        ("Истец: Петров П.П.<br>Ответчик: Иванов И.И.", "Возможное совпадение: ответчик"),
        ("Ответчики: Иванов Иван Иванович<br>Иванов И.И.", "Роль в деле не установлена"),
        ("Иванов И.И. — Петров П.П.", "Роль в деле не установлена"),
    ],
)
def test_moscow_roles_refer_to_matched_participant(parties: str, role: str) -> None:
    html = f"""
    <table><tr><th>Номер дела</th><th>Стороны</th><th>Стадия</th><th>Текущее состояние</th>
      <th>Дата и время судебного заседания</th><th>Решение первой инстанции</th>
      <th>Решение апелляционной инстанции</th></tr>
      <tr><td><a class="detailsLink" href="/mgs/services/cases/first-civil/details/e493a301-e740-11f1-b44f-7171ac021240">
      2-1234/2024</a></td><td>{parties}</td><td>Апелляция</td><td>Рассмотрено</td>
      <td>15.05.2024 в 12:20</td><td>Иск удовлетворён частично</td><td>Оставлено без изменения</td></tr>
    </table>
    """
    finding = parse_sudrf_findings(html, query())[0]
    assert finding.court_role == role
    assert finding.stage == "Апелляция"
    assert finding.status == "Рассмотрено"
    assert finding.date == date(2024, 5, 15)
    assert finding.court_hearing == "15.05.2024 в 12:20"
    assert finding.court_first_decision == "Иск удовлетворён частично"
    assert finding.court_appeal_decision == "Оставлено без изменения"


def test_reputation_role_references_actual_list() -> None:
    html = """
    <div class="srch-p-search__list"><article class="srch-card__affairs">
      <h3>2-5678/2024</h3>
      <ul class="srch-card__affairs-list">
        <li><span>Истцы</span><p>Петров Петрович</p></li>
        <li><span>Ответчики</span><p>Иванов Иван И******ч</p></li>
        <li><span>Категория</span><p>Имущественный спор</p></li>
        <li><span>Регистрация</span><p>20.04.2024</p></li>
        <li><span>Статус</span><p>Судебный приказ</p></li>
        <li><span>Предмет требования</span><p>Взыскание задолженности по договору</p></li>
        <li><span>Результат рассмотрения</span><p>Судебный приказ отменён</p></li>
      </ul><a href="/sudrf/411975466">Дело</a></article></div>
    """
    finding = parse_reputation_findings(html, query())[0]
    assert finding.participant_group == "Ответчики"
    assert finding.court_role == "Возможное совпадение: ответчик"
    assert finding.category == "Имущественный спор"
    assert finding.date == date(2024, 4, 20)
    assert finding.court_date_label == "Дата регистрации"
    assert finding.court_hearing is None
    assert finding.match_basis == "Совпали фамилия и имя"
    assert finding.court_subject == "Взыскание задолженности по договору"
    assert finding.status == "Судебный приказ"
    assert finding.court_outcome == "Судебный приказ отменён"
    assert "Сторонний" in finding.origin
    ambiguous = html.replace("Петров Петрович", "Иванов Иван Иванович")
    ambiguous_finding = parse_reputation_findings(ambiguous, query())[0]
    assert ambiguous_finding.court_role == "Роль в деле не установлена"
    assert ambiguous_finding.match_basis == "Найдено несколько похожих участников"


def test_large_fssp_amount_and_empty_end_date_are_not_active_bankruptcy() -> None:
    def parse(end: str, subject: str) -> Finding:
        html = f"""
        <table><tr><th>Должник</th><th>Исполнительное производство</th>
          <th>Дата, причина окончания</th><th>Предмет исполнения</th></tr>
          <tr><td>Иванов Иван Иванович 01.01.1990</td><td>12345/24/77/123-ИП от 15.03.2024</td>
          <td>{end}</td><td>{subject}</td></tr></table>
        """
        return parse_fssp_findings(html, query())[0]

    finding = parse("", "Взыскание 1 540 500,50 руб.")
    assert finding.kind is FindingKind.ENFORCEMENT_PROCEEDING
    assert finding.enforcement_ended is None
    assert finding.debt_paid is None
    assert finding.amount_text == "1 540 500,50 руб."
    assert finding.date == date(2024, 3, 15)
    fssp = source(SourceName.FSSP, status=SourceStatus.OK, findings=[finding])
    assert risk_with(source(SourceName.FEDRESURS), fssp=fssp).recommendation is Recommendation.CLARIFY

    closed = parse("25.06.2024, окончено", "Остаток задолженности 1 500,00 руб.")
    assert closed.enforcement_ended is True
    assert closed.debt_paid is False
    paid = parse("25.06.2024, окончено", "Задолженность полностью погашена")
    assert paid.enforcement_ended is True
    assert paid.debt_paid is True
