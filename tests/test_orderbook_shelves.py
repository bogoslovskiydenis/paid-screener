"""Тесты поиска полок в стакане."""
from src.analytics.orderbook_shelves import book_size_near, find_shelves


def _book(mid=100.0, levels=200, step=0.01, qty=1.0):
    bids = [[mid - step * (i + 1), qty] for i in range(levels)]
    asks = [[mid + step * (i + 1), qty] for i in range(levels)]
    return bids, asks


def test_empty_book_returns_none():
    assert find_shelves([], []) is None
    assert find_shelves([[100, 1]], []) is None


def test_flat_book_has_no_shelves():
    bids, asks = _book()
    res = find_shelves(bids, asks)
    assert res["sellers"]["shelves"] == []
    assert res["buyers"]["shelves"] == []


def test_big_ask_is_seller_shelf_only():
    bids, asks = _book()
    asks[120][1] = 500.0  # крупная заявка на продажу на 101.21
    res = find_shelves(bids, asks)
    shelves = res["sellers"]["shelves"]
    assert len(shelves) == 1
    assert abs(shelves[0]["price"] - 101.21) < 1e-9
    assert shelves[0]["ratio"] > 50
    assert res["buyers"]["shelves"] == []


def test_big_bid_is_buyer_shelf_and_sorted_nearest_first():
    bids, asks = _book()
    bids[150][1] = 300.0
    bids[30][1] = 400.0
    res = find_shelves(bids, asks)
    prices = [s["price"] for s in res["buyers"]["shelves"]]
    assert len(prices) == 2
    assert prices[0] > prices[1]  # ближняя к цене — первая
    assert res["sellers"]["shelves"] == []


def test_range_is_clamped_to_book_coverage():
    bids, asks = _book()  # стакан покрывает ±2%
    res = find_shelves(bids, asks, range_pct=10.0)
    assert res["range_pct"] < 2.1
    assert abs(res["bin_pct"] - res["range_pct"] / 50) < 1e-12


def test_orders_outside_range_are_ignored():
    bids, asks = _book()
    asks[190][1] = 1000.0  # на ~1.9% от цены
    res = find_shelves(bids, asks, range_pct=1.0)
    assert res["sellers"]["shelves"] == []


def test_top_n_keeps_largest():
    bids, asks = _book()
    for i, idx in enumerate(range(10, 200, 20)):
        asks[idx][1] = 100.0 + i * 10
    res = find_shelves(bids, asks, top_n=3)
    sizes = sorted(s["size"] for s in res["sellers"]["shelves"])
    assert len(sizes) == 3
    assert sizes[0] > 170 * 100  # остались три самые крупные


def test_book_size_near():
    _, asks = _book()
    # ±0.05% от 101 → цены 100.95..101.05 → 11 уровней по ~101
    size = book_size_near(asks, 101.0, 0.05)
    assert 10 * 100 < size < 12 * 102
