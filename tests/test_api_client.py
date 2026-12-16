"""CoinGecko: живые курсы, кэш и лимит 60 секунд, запасной режим при 429 и без сети."""
import pytest

from api_client import DEMO_PRICES, SOURCE_CACHE, SOURCE_DEMO, SOURCE_LIVE
from tests.conftest import FAKE_PRICES, FakeResponse, offline


def test_live_prices_are_parsed_and_cached(db, make_client):
    client, session = make_client(db)
    result = client.get_prices()
    assert result.source == SOURCE_LIVE
    assert result.quotes["BTC"].price == FAKE_PRICES["BTC"]
    assert result.quotes["BTC"].change_24h == 1.5
    assert len(session.calls) == 1
    assert db.get_cached_prices()["BTC"]["price"] == FAKE_PRICES["BTC"]


def test_no_second_request_within_60_seconds(db, make_client):
    client, session = make_client(db)
    client.get_prices()
    again = client.get_prices(force=True)  # даже кнопка «Обновить» не обходит лимит
    assert len(session.calls) == 1
    assert again.source == SOURCE_CACHE
    assert "через" in again.message
    assert 0 < client.seconds_until_next_request() <= 60


def test_rate_limit_429_falls_back_to_saved_prices(db, make_client):
    client, _ = make_client(db, min_interval=0)
    client.get_prices()  # курсы сохранились в базе
    client._session.handler = lambda url, params: FakeResponse(429, headers={"Retry-After": "30"})
    result = client.get_prices(force=True)
    assert result.source == SOURCE_CACHE
    assert result.quotes["BTC"].price == FAKE_PRICES["BTC"]
    assert client.seconds_until_next_request() > 0  # пауза, которую попросил сервер


def test_no_internet_and_no_cache_gives_demo_prices(db, make_client):
    client, _ = make_client(db, handler=offline)
    result = client.get_prices()
    assert result.source == SOURCE_DEMO
    assert result.quotes["BTC"].price == DEMO_PRICES["BTC"]
    assert result.message  # пояснение для строки состояния


def test_empty_answer_is_treated_as_error(db, make_client):
    client, _ = make_client(db, handler=lambda url, params: FakeResponse(200, {}))
    assert client.get_prices().source == SOURCE_DEMO


def test_cached_prices_without_network(db, make_client):
    client, session = make_client(db)
    client.get_prices()
    calls = len(session.calls)
    assert client.get_cached_prices().source == SOURCE_CACHE
    assert len(session.calls) == calls


def test_history_is_cached(db, make_client):
    client, session = make_client(db)
    first = client.get_price_history("BTC", 30)
    assert first.source == SOURCE_LIVE and len(first.points) == 31
    second = client.get_price_history("BTC", 30)
    assert second.source == SOURCE_CACHE
    assert len(session.calls) == 1


def test_history_period_is_validated(db, make_client):
    client, _ = make_client(db)
    with pytest.raises(ValueError):
        client.get_price_history("BTC", 400)
