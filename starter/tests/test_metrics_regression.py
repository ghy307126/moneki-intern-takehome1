"""口径回归测试：验证 KB-001 §3/§4 的清洗与指标定义。

这些用例在修复前是红的：
- 只按 order_id 判重会把合法多行订单削掉；
- 汇总把退款行整体排除，退款金额写死为 0，订单数按明细行数统计。
"""

from __future__ import annotations

from kbqa.cleaning import build_clean_db
from kbqa.tools import DataTools

from _pos_fixture import make_pos_db


def _tools(tmp_path):
    source = make_pos_db(tmp_path / "pos.db")
    clean = tmp_path / "clean.db"
    build_clean_db(source, clean)
    return DataTools(clean)


def test_cleaning_keeps_multiline_orders_and_drops_only_exact_duplicates(tmp_path):
    tools = _tools(tmp_path)
    report = tools.cleaning_report()

    assert report["raw_rows"] == 11
    assert report["removed"]["1_unparseable_date"] == 1
    assert report["removed"]["2_empty_amount"] == 1
    assert report["removed"]["3_qty_le_zero"] == 1
    assert report["removed"]["4_store_not_in_stores"] == 1
    assert report["removed"]["5_product_not_in_products"] == 1
    # 只有第一行与第三行完全相同，重复行应当是 1 条，而不是同一 order_id 的全部后续行。
    assert report["removed"]["6_duplicate_row"] == 1
    assert report["kept_rows"] == 5
    assert report["kept_sales_rows"] == 3
    assert report["kept_refund_rows"] == 1
    assert tools.valid_sales_rows() == 4


def test_summary_uses_refunds_and_distinct_orders(tmp_path):
    tools = _tools(tmp_path)
    metrics = tools.query_metrics("2026-06-01", "2026-06-30")

    # 销售 40 + 20 = 60，退款 -15，净营业额 45。
    assert metrics["net_revenue"] == 45.0
    assert metrics["refund_amount"] == 15.0
    # 多行订单 O1 只算 1 单。
    assert metrics["orders"] == 1
    # 销量 = 销售行 2 + 1 - 退款行 1。
    assert metrics["qty"] == 2
    assert metrics["aov"] == 45.0

    # amount = 0 的行保留，但不计入销售行、订单数和销量。
    zero = tools.query_metrics("2026-06-04", "2026-06-04")
    assert zero["net_revenue"] == 0.0
    assert zero["refund_amount"] == 0.0
    assert zero["orders"] == 0
    assert zero["qty"] == 0
    assert zero["aov"] is None


def test_summary_parses_day_first_dates(tmp_path):
    metrics = _tools(tmp_path).query_metrics("2026-07-01", "2026-07-31")

    assert metrics["net_revenue"] == 30.0
    assert metrics["orders"] == 1
    assert metrics["qty"] == 1
    assert metrics["aov"] == 30.0


def test_daily_keeps_every_day_and_nets_refunds(tmp_path):
    days = _tools(tmp_path).daily_metrics("2026-06-01", "2026-06-04")["days"]

    assert [day["date"] for day in days] == ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"]
    assert days[0] == {"date": "2026-06-01", "net_revenue": 60.0, "orders": 1, "aov": 60.0}
    assert days[1] == {"date": "2026-06-02", "net_revenue": -15.0, "orders": 0, "aov": None}
    assert days[2] == {"date": "2026-06-03", "net_revenue": 0.0, "orders": 0, "aov": None}
    # 只有零金额行的一天：净营业额 0，订单 0，aov null。
    assert days[3] == {"date": "2026-06-04", "net_revenue": 0.0, "orders": 0, "aov": None}
