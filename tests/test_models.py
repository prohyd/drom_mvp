from datetime import date

import pytest
from pydantic import ValidationError

from app.models import SellerQuery


def test_query_is_normalized(query_payload: dict) -> None:
    query_payload.update({
        "last_name": "  иВАНОВ  ",
        "first_name": "иВАН",
        "patronymic": "петрОвич",
        "regions": ["77", "77", "50"],
        "inn": "1234 5678 9012",
        "vehicle_id": "а 123 аа77",
    })
    query = SellerQuery.model_validate(query_payload)
    assert query.last_name == "Иванов"
    assert query.first_name == "Иван"
    assert query.patronymic == "Петрович"
    assert query.birth_date == date(1990, 1, 1)
    assert query.regions == ["77", "50"]
    assert query.inn == "123456789012"
    assert query.vehicle_id == "А123АА77"


def test_yo_is_normalized(query_payload: dict) -> None:
    query_payload["last_name"] = "Ёлкин"
    query_payload["first_name"] = "Ёгор"
    query = SellerQuery.model_validate(query_payload)
    assert query.last_name == "Елкин"
    assert query.first_name == "Егор"


@pytest.mark.parametrize("birth_date", ["1990", "1990-01-01", "32.01.1990", "01.01.2099"])
def test_invalid_birth_date_is_rejected(query_payload: dict, birth_date: str) -> None:
    query_payload["birth_date"] = birth_date
    with pytest.raises(ValidationError):
        SellerQuery.model_validate(query_payload)


def test_consent_is_required(query_payload: dict) -> None:
    query_payload["consent"] = False
    with pytest.raises(ValidationError, match="Подтвердите"):
        SellerQuery.model_validate(query_payload)


def test_all_regions_cannot_be_combined(query_payload: dict) -> None:
    query_payload["regions"] = ["-1", "77"]
    with pytest.raises(ValidationError, match="Все регионы"):
        SellerQuery.model_validate(query_payload)


def test_empty_optional_values_become_none(query_payload: dict) -> None:
    query_payload.update({"patronymic": "", "inn": "", "vehicle_id": "", "city": ""})
    query = SellerQuery.model_validate(query_payload)
    assert query.patronymic is None
    assert query.inn is None
    assert query.vehicle_id is None
    assert query.city is None
