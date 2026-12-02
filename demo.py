"""Exercise the local transfer API using two new mock accounts."""

import json
from urllib.request import Request, urlopen
from uuid import uuid4


BASE_URL = "http://127.0.0.1:8000"


def request(path, body=None, key=None):
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    data = json.dumps(body).encode() if body is not None else None
    with urlopen(Request(BASE_URL + path, data=data, headers=headers), timeout=10) as response:
        return response.status, json.load(response)


def main():
    _, source = request("/accounts", {"opening_balance_cents": 10000})
    _, destination = request("/accounts", {"opening_balance_cents": 2000})
    source_id, destination_id = source["id"], destination["id"]
    body = {
        "source_account_id": source_id,
        "destination_account_id": destination_id,
        "amount_cents": 3000,
    }
    key = str(uuid4())
    created, transfer = request("/transfers", body, key=key)
    replayed, replay = request("/transfers", body, key=key)
    assert (created, replayed, replay) == (201, 200, transfer)

    print(f"Transfer {transfer['id']} returned HTTP {created}; replay returned HTTP {replayed}.")
    for account_id, expected_balance, kind in [(source_id, 7000, "debit"), (destination_id, 5000, "credit")]:
        _, account = request(f"/accounts/{account_id}")
        _, history = request(f"/accounts/{account_id}/entries")
        opening, movement = history["entries"]
        assert opening["kind"] == "opening"
        assert account["balance_cents"] == expected_balance
        assert movement["kind"] == kind and movement["transfer_id"] == transfer["id"]
        print(f"{kind.capitalize()} {movement['delta_cents']:+,} cents, balance {expected_balance:,} cents.")


if __name__ == "__main__":
    main()
