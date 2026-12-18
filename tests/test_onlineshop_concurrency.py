"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""The online shop under concurrent requests.

The server runs sync handlers in a threadpool, and an episode is never one
request at a time: the agent's browser loads a page while the harness polls
``/onlineshop_all`` for the reward, and a double-clicked "Place Order" posts
twice. Every handler used to share one SQLite connection with no lock, so
concurrent requests failed with APSW's ``ThreadingViolationError`` (a 500 on
whichever page or state probe lost), and the checkout's several writes
interleaved: a state probe could read an order before its lines, and two
checkouts could both buy the same cart lines.

These tests hammer the shop from threads and assert both halves: no server
errors, and every state snapshot is one a sequential shopper could have
produced.
"""

import threading
from collections import Counter

import pytest
from starlette.testclient import TestClient

from open_apps.apps.onlineshop_app import main as shop
from tests.test_onlineshop import build_client

PAGES = (
    "/onlineshop",
    "/onlineshop/cart",
    "/onlineshop/orders",
    "/onlineshop/checkout",
    "/onlineshop/search/coffee/1",
    "/onlineshop_all",
)


@pytest.fixture
def client(tmp_path):
    # The card check is off: the bank's credit limit would otherwise start
    # declining partway through, which is a different test. Server errors come
    # back as 500s rather than raising, so a failure in a worker thread is
    # counted instead of killing that thread unnoticed.
    seeded = build_client(tmp_path, ["apps.onlineshop.enable_credit_card_check=false"])
    return TestClient(seeded.app, raise_server_exceptions=False)


def quantities(snapshot) -> int:
    """Every unit in the cart or in an order: a checkout moves units, never
    makes or loses them."""
    return sum(line["quantity"] for line in snapshot["cart"]) + sum(
        item["quantity"] for order in snapshot["orders"] for item in order["items"]
    )


def inconsistencies(snapshot, seeded_orders) -> list[str]:
    found = []
    for order in snapshot["orders"]:
        if order["order_id"] in seeded_orders:
            continue  # a fixture may pin a historical total
        lines_total = round(sum(i["quantity"] * i["unit_price"] for i in order["items"]), 2)
        if not order["items"] or lines_total != order["total"]:
            found.append(f"order {order['order_id']}: total {order['total']}, "
                         f"{len(order['items'])} lines summing to {lines_total}")
    lines = Counter((line["sku"], repr(sorted(line["options"].items())))
                    for line in snapshot["cart"])
    found += [f"cart line {key} appears {n} times" for key, n in lines.items() if n > 1]
    return found


def test_concurrent_browsing_shopping_and_state_reads(client):
    initial = client.get("/onlineshop_all").json()
    seeded_orders = {order["order_id"] for order in initial["orders"]}
    skus = [product.sku for product in shop.products()][:4]

    server_errors, bad_snapshots = [], []
    added, placed = Counter(), Counter()
    writers_done = threading.Event()

    def record(label, response):
        if response.status_code >= 500:
            server_errors.append(f"{label}: {response.status_code}")

    def browse():
        n = 0
        while not writers_done.is_set():
            path = PAGES[n % len(PAGES)]
            n += 1
            response = client.get(path)
            record(path, response)
            if path == "/onlineshop_all" and response.status_code == 200:
                bad_snapshots.extend(inconsistencies(response.json(), seeded_orders))

    def shopper(me):
        for n in range(24):
            response = client.post(f"/onlineshop/cart/add/{skus[n % len(skus)]}",
                                   data={"quantity": 1}, follow_redirects=False)
            record("add to cart", response)
            if response.status_code == 303:
                added[me] += 1
            if n % 3 == 2:
                response = client.post("/onlineshop/checkout",
                                       data={"name": "Dana Reed", "address": "9 Mill Lane"},
                                       follow_redirects=False)
                record("checkout", response)
                if response.headers.get("location") == "/onlineshop/orders":
                    placed[me] += 1

    browsers = [threading.Thread(target=browse) for _ in range(4)]
    shoppers = [threading.Thread(target=shopper, args=(i,)) for i in range(3)]
    for thread in browsers + shoppers:
        thread.start()
    for thread in shoppers:
        thread.join()
    writers_done.set()
    for thread in browsers:
        thread.join()

    assert server_errors == []
    assert bad_snapshots == []
    final = client.get("/onlineshop_all").json()
    assert inconsistencies(final, seeded_orders) == []
    assert quantities(final) == quantities(initial) + sum(added.values())
    # A checkout that found nothing selected (another one bought it first)
    # goes back to the cart and writes no order; every other one wrote one.
    assert len(final["orders"]) == len(initial["orders"]) + sum(placed.values())


def test_a_double_submitted_checkout_buys_the_cart_once(client):
    """Two "Place Order" posts at once: one order, not the cart bought twice."""
    initial = client.get("/onlineshop_all").json()
    selected = [line for line in initial["cart"] if line["selected"]]
    assert selected, "the fixture seeds a cart to buy"
    start = threading.Barrier(4)
    responses = []

    def place_order():
        start.wait()
        responses.append(client.post(
            "/onlineshop/checkout", data={"name": "Dana Reed", "address": "9 Mill Lane"},
            follow_redirects=False,
        ))

    for _ in range(5):  # the window is narrow; give it a few chances
        threads = [threading.Thread(target=place_order) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        final = client.get("/onlineshop_all").json()
        assert [r.status_code for r in responses if r.status_code >= 500] == []
        new_orders = final["orders"][len(initial["orders"]):]
        assert len(new_orders) == 1, new_orders
        assert quantities(final) == quantities(initial)
        # Put the cart back for the next round.
        client.post("/onlineshop/cart/add/" + selected[0]["sku"], data={"quantity": 1})
        initial = client.get("/onlineshop_all").json()
        responses.clear()
