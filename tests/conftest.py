import pytest


@pytest.fixture
def query_payload() -> dict:
    return {
        "last_name": "Иванов",
        "first_name": "Иван",
        "patronymic": "Иванович",
        "birth_date": "01.01.1990",
        "regions": ["77", "50"],
        "inn": None,
        "vehicle_id": None,
        "city": None,
        "consent": True,
    }
