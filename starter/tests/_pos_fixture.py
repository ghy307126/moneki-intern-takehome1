"""测试用的小型 POS 库，结构与真实导出一致（字段全是 TEXT）。"""

from __future__ import annotations

import sqlite3
from pathlib import Path

STORES = [
    ("S01", "Super Souper", "拉面", "上海·徐汇"),
    ("S02", "Makai Poke", "轻食", "上海·静安"),
]

PRODUCTS = [
    ("P01", "豚骨拉面", "主食", 32.0),
    ("P02", "味增拉面", "主食", 30.0),
]

SALES = [
    ("O1", "2026-06-01", "S01", "P01", "2", "¥40.00", "微信"),
    # 同一张订单的第二个商品行：合法多行订单，必须保留。
    ("O1", "2026-06-01", "S01", "P02", "1", "20.00", "微信"),
    # 七个字段与第一行完全一致：重复行，只留一条。
    ("O1", "2026-06-01", "S01", "P01", "2", "¥40.00", "微信"),
    # 退款行：amount 为负数，计入净营业额与退款金额。
    ("O2", "2026-06-02", "S01", "P01", "1", "-15.00", "微信"),
    # 旧 POS 的 DD-MM-YYYY，日在前；编号大小写与空格都能恢复。
    ("O3", "25-07-2026", "s01 ", " P01", "1", "30", "现金"),
    # 零金额行：清洗后保留，但不属于销售行也不属于退款行。
    ("O9", "2026-06-04", "S01", "P01", "1", "¥0.00", "微信"),
    ("O4", "2026-06-03", "S01", "P01", "0", "10.00", "微信"),
    ("O5", "2026-06-03", "S01", "P01", "1", "", "微信"),
    ("O6", "2026-06-03", "S99", "P01", "1", "10.00", "微信"),
    ("O7", "2026-06-03", "S01", "P99", "1", "10.00", "微信"),
    ("O8", "不是日期", "S01", "P01", "1", "10.00", "微信"),
]


def make_pos_db(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE stores (store_id TEXT, store_name TEXT, category TEXT, district TEXT)")
        conn.execute(
            "CREATE TABLE products (product_id TEXT, product_name TEXT, product_category TEXT, unit_price REAL)"
        )
        conn.execute(
            "CREATE TABLE sales (order_id TEXT, date TEXT, store_id TEXT, product_id TEXT, qty TEXT, amount TEXT, payment TEXT)"
        )
        conn.executemany("INSERT INTO stores VALUES (?,?,?,?)", STORES)
        conn.executemany("INSERT INTO products VALUES (?,?,?,?)", PRODUCTS)
        conn.executemany("INSERT INTO sales VALUES (?,?,?,?,?,?,?)", SALES)
        conn.commit()
    finally:
        conn.close()
    return path
