"""Transaction emulation, locking and driver conversions inside a real Python Worker."""

from concurrent.futures import ThreadPoolExecutor

import pytest
import requests


def get(server, path):
    response = requests.get(f"{server.base_url}/{path}", timeout=60)
    assert response.status_code == 200, response.text
    return response.json()


def overlapping_counters(server, query):
    get(server, "__counter_reset__/")
    with ThreadPoolExecutor(5) as pool:
        return list(pool.map(lambda _: get(server, f"__counter__/{query}"), range(5)))


def test_atomic_commit_rollback_and_savepoints(r2_web_server):
    result = get(r2_web_server, "__atomic_test__/")
    assert result["descriptions"] == ["committed", "kept"]
    assert "UNIQUE constraint failed" in result["integrity_error"]
    assert result["logged_in_transaction"] == 3
    assert result["undo_rows"] == 0


@pytest.mark.parametrize("query", ["", "?mode=select_for_update"])
def test_overlapping_transactions_lose_no_updates(r2_web_server, query):
    results = overlapping_counters(r2_web_server, query)
    assert max(result["balance"] for result in results) == 6


def test_overlapping_rollbacks_do_not_disturb_each_other(r2_web_server):
    overlapping_counters(r2_web_server, "?fail=1")
    assert get(r2_web_server, "__counter__/?fail=1")["balance"] == 1


def test_an_abandoned_transaction_is_rolled_back_by_the_next_writer(r2_web_server):
    get(r2_web_server, "__counter_reset__/")
    assert get(r2_web_server, "__abandon__/")["uncommitted_balance"] == 99
    assert get(r2_web_server, "__counter__/")["balance"] == 2


def test_overlapping_requests_do_not_share_a_connection(r2_web_server):
    results = overlapping_counters(r2_web_server, "")
    assert all(len(result["connection_ids"]) == 1 for result in results)
    assert len({result["connection_ids"][0] for result in results}) == len(results)


def test_parameter_and_result_conversion(r2_web_server):
    result = get(r2_web_server, "__orm_types_test__/")
    assert result["types"] == ["NoneType", "int", "int", "float", "str", "bytes", "str"]
    assert result["blob_ok"] is True
    assert result["values"] == [None, 1, 2**40, 1.5, "text", "a%b"]
    assert result["column_count"] == 7
    assert result["big_integer"] == str(2**63 - 1)
