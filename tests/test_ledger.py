import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from ledger.main import MAX_BALANCE, create_app


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path / "ledger.sqlite3")) as api:
        yield api


def open_account(client, balance=0):
    response = client.post("/accounts", json={"opening_balance_cents": balance})
    assert response.status_code == 201
    return response.json()["id"]


def send(client, source, destination, amount, key="transfer-1"):
    return client.post("/transfers", headers={"Idempotency-Key": key}, json={
        "source_account_id": source,
        "destination_account_id": destination,
        "amount_cents": amount,
    })


def balance(client, account_id):
    return client.get(f"/accounts/{account_id}").json()["balance_cents"]


def entries(client, account_id):
    return client.get(f"/accounts/{account_id}/entries").json()["entries"]


def test_transfer_posts_equal_and_opposite_entries_and_replay_is_safe(client):
    alice, bob = open_account(client, 10000), open_account(client, 2000)
    first = send(client, alice, bob, 3000)
    second = send(client, alice, bob, 3000)
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json() == first.json()
    assert (balance(client, alice), balance(client, bob)) == (7000, 5000)
    _, debit = entries(client, alice)
    _, credit = entries(client, bob)
    assert debit["transfer_id"] == credit["transfer_id"] == first.json()["id"]
    assert (debit["kind"], debit["delta_cents"], debit["balance_after_cents"]) == ("debit", -3000, 7000)
    assert (credit["kind"], credit["delta_cents"], credit["balance_after_cents"]) == ("credit", 3000, 5000)


def test_reusing_key_with_different_amount_returns_conflict(client):
    source, destination = open_account(client, 500), open_account(client)
    assert send(client, source, destination, 100).status_code == 201
    assert send(client, source, destination, 101).status_code == 409
    assert (balance(client, source), balance(client, destination)) == (400, 100)


def test_insufficient_funds_can_be_retried_after_funding(client):
    source, destination, funder = open_account(client), open_account(client), open_account(client, 100)
    assert send(client, source, destination, 100).status_code == 409
    assert len(entries(client, source)) == len(entries(client, destination)) == 1
    assert send(client, funder, source, 100, "fund").status_code == 201
    assert send(client, source, destination, 100).status_code == 201


@pytest.mark.parametrize("bad_amount", [0, -1, "500", 0.5, True])
def test_only_positive_integer_cents_are_accepted(client, bad_amount):
    source, destination = open_account(client, 500), open_account(client)
    assert send(client, source, destination, bad_amount).status_code == 422


def test_missing_self_and_overflow_transfers_are_rejected(client):
    source, destination = open_account(client, 100), open_account(client, MAX_BALANCE)
    assert send(client, source, str(uuid4()), 1).status_code == 404
    assert send(client, source, source, 1).status_code == 422
    assert send(client, source, destination, 1).status_code == 409
    assert balance(client, source) == 100


def test_history_cursor_returns_each_entry_once(client):
    source, destination = open_account(client, 200), open_account(client)
    assert send(client, source, destination, 100).status_code == 201
    first = client.get(f"/accounts/{source}/entries", params={"limit": 1}).json()
    second = client.get(f"/accounts/{source}/entries", params={"limit": 1, "after": first["next_after"]}).json()
    assert [first["entries"][0]["kind"], second["entries"][0]["kind"]] == ["opening", "debit"]
    assert second["next_after"] is None


@pytest.mark.parametrize("same_key, expected", [(False, [201, 409]), (True, [200, 201])])
def test_concurrent_requests_post_one_transfer(client, same_key, expected):
    source, destination = open_account(client, 100), open_account(client)
    ready = Barrier(2)

    def request(key):
        ready.wait(timeout=5)
        return send(client, source, destination, 100, key).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(request, "one")
        second = pool.submit(request, "one" if same_key else "two")
        assert sorted([first.result(timeout=10), second.result(timeout=10)]) == expected
    assert (balance(client, source), balance(client, destination)) == (0, 100)
    assert len(entries(client, source)) == len(entries(client, destination)) == 2


def test_failed_credit_rolls_back_debit_balances_and_retry_key(tmp_path):
    database = tmp_path / "rollback.sqlite3"
    with TestClient(create_app(database), raise_server_exceptions=False) as api:
        source, destination = open_account(api, 100), open_account(api)
        with sqlite3.connect(database) as connection:
            connection.execute("""
                CREATE TRIGGER fail_credit BEFORE INSERT ON entries
                WHEN NEW.kind = 'credit'
                BEGIN SELECT RAISE(ABORT, 'Simulated write failure'); END
                """)
        assert send(api, source, destination, 100).status_code == 500
        assert (balance(api, source), balance(api, destination)) == (100, 0)
        assert len(entries(api, source)) == len(entries(api, destination)) == 1
        with sqlite3.connect(database) as connection:
            connection.execute("DROP TRIGGER fail_credit")

    with TestClient(create_app(database)) as restarted:
        assert send(restarted, source, destination, 100).status_code == 201
        assert (balance(restarted, source), balance(restarted, destination)) == (0, 100)
