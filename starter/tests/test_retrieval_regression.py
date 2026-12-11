"""检索回归测试：知识库格式、切块、中文分词、缓存与健康检查。

这些用例在修复前是红的：
- 只收 `.md`，txt/html 文档根本没进索引；
- 建索引时按 doc_id 去重，每篇文档只剩最后一块；
- 分词按空白切，整句中文变成一个词，BM25 无法命中；
- 缓存键不含知识库内容，换库后仍读旧缓存；
- `kb_docs` 数的是目录里的文件数，不是进索引的文档数。
"""

from __future__ import annotations

from datetime import date

from kbqa.index import build_index, content_key, load_index
from kbqa.loader import load_knowledge_base
from kbqa.retriever import Retriever
from kbqa.service import Service
from kbqa.timeparse import parse_time
from kbqa.tokenizer import tokenize

from _pos_fixture import make_pos_db

KB_100 = """---
doc_id: KB-100
title: 退款政策
type: 政策
status: 现行
effective_from: 2025-01-01
---

# 退款政策

## 一、受理窗口

外卖订单在送达后 24 小时内可以申请退款，超过 24 小时不再受理。

## 二、审批

单笔退款金额不超过 200 元的，当班店员核实后即可操作。超过 200 元需店长审批。

## 三、记录

退款在 POS 中以负金额行记录，并沿用原订单号。
"""

KB_101 = "S01 门店营业时间通知\n周五营业到 22:00，周六营业到 23:00。\n"

KB_102 = """<!DOCTYPE html>
<html><head><title>常见问题 - 门店</title><style>.x{color:red}</style></head>
<body><h1>发票</h1><p>发票请在小程序里申请，门店不现场开票。</p></body></html>
"""


def make_kb(root):
    root.mkdir(parents=True, exist_ok=True)
    (root / "KB-100_退款政策.md").write_text(KB_100, encoding="utf-8")
    (root / "KB-101_营业时间通知.txt").write_text(KB_101, encoding="utf-8")
    (root / "KB-102_常见问题.html").write_text(KB_102, encoding="utf-8")
    # 没有 KB 编号的目录说明，不算文档。
    (root / "README.md").write_text("目录说明，不是知识库文档。", encoding="utf-8")
    return root


def test_chinese_is_tokenized_into_bigrams():
    tokens = tokenize("外卖订单多久内可以退款")

    assert "外卖" in tokens
    assert "退款" in tokens
    # 中文不应被当成一个整句 token。
    assert "外卖订单多久内可以退款" not in tokens


def test_loader_reads_md_txt_and_html(tmp_path):
    documents, _ = load_knowledge_base(make_kb(tmp_path / "kb"))

    assert {document.doc_id for document in documents} == {"KB-100", "KB-101", "KB-102"}
    formats = {document.doc_id: document.fmt for document in documents}
    assert formats["KB-101"] == "txt"
    assert formats["KB-102"] == "html"


def test_index_keeps_all_chunks_of_a_document(tmp_path):
    index = build_index(make_kb(tmp_path / "kb"))

    assert len(index.docs_meta) == 3
    assert len(index.chunks) >= 5
    assert sum(1 for chunk in index.chunks if chunk.doc_id == "KB-100") >= 3


def test_retrieve_ranks_the_right_document(tmp_path):
    index = build_index(make_kb(tmp_path / "kb"))
    result = Retriever(index, date(2026, 9, 1)).search("外卖订单多久内可以退款", top_k=3)

    assert len(result.hits) == 3
    assert result.hits[0].doc_id == "KB-100"


def test_content_key_changes_when_knowledge_base_changes(tmp_path):
    kb = make_kb(tmp_path / "kb")
    before = content_key(kb)

    (kb / "KB-100_退款政策.md").write_text(KB_100 + "\n新增条款。\n", encoding="utf-8")

    assert content_key(kb) != before


def test_cached_index_is_invalidated_by_content_change(tmp_path):
    kb = make_kb(tmp_path / "kb")
    cache = tmp_path / "cache" / "index.json"
    load_index(kb, cache, rebuild=True)

    (kb / "KB-100_退款政策.md").write_text(KB_100 + "\n新增退货条款。\n", encoding="utf-8")
    index = load_index(kb, cache, rebuild=False)

    assert any("新增退货条款" in chunk.text for chunk in index.chunks)


def test_health_counts_indexed_documents_only(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    make_pos_db(data_dir / "pos.db")
    monkeypatch.setenv("DATA_DIR", str(data_dir))
    monkeypatch.setenv("KB_DIR", str(make_kb(tmp_path / "kb")))
    monkeypatch.setenv("VAR_DIR", str(tmp_path / "var"))

    body = Service().health()

    assert body["kb_docs"] == 3
    assert body["valid_sales_rows"] == 4


def test_retrieve_still_returns_top_k_when_metadata_filter_excludes_docs(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-200_旧版.md").write_text(
        "---\ndoc_id: KB-200\ntitle: 退款政策 v1\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-201\n---\n\n"
        "# 退款政策 v1\n\n## 一、受理\n\n旧版写的是 7 天。\n\n## 二、审批\n\n旧版不需要审批。\n",
        encoding="utf-8",
    )
    (kb / "KB-201_新版.md").write_text(
        "---\ndoc_id: KB-201\ntitle: 退款政策 v2\nstatus: 现行\n"
        "effective_from: 2026-06-01\n---\n\n"
        "# 退款政策 v2\n\n## 一、受理\n\n新版外卖 24 小时。\n\n## 二、审批\n\n超过 200 元需店长审批。\n",
        encoding="utf-8",
    )
    index = build_index(kb)
    total = len(index.chunks)
    assert total >= 4

    result = Retriever(index, date(2026, 9, 1)).search("退款", top_k=total)

    # 旧版被生效时间过滤掉，但索引片段总数足够时仍要凑满 top_k。
    assert len(result.hits) == total
    assert any(hit.doc_id == "KB-201" for hit in result.hits)


def test_legacy_oa_export_uses_title_line(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-300_旧OA导出.txt").write_text(
        "==========================================================\n"
        "  合味餐饮管理（上海）有限公司   OA 公文系统   导出文件\n"
        "  导出时间：2026-08-12 09:41:07\n"
        "==========================================================\n\n"
        "标题：关于 Super Souper 门店营业时间调整的通知\n\n"
        "正文：\n\n　　自 2026 年 8 月 15 日起，周五延长营业至 23:00。\n",
        encoding="utf-8",
    )

    documents, _ = load_knowledge_base(kb)

    assert documents[0].title == "关于 Super Souper 门店营业时间调整的通知"


def test_money_question_prefers_document_with_amount(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-310_停售通知.md").write_text(
        "---\ndoc_id: KB-310\ntitle: 三文鱼poke 临时停售通知\n---\n\n"
        "# 三文鱼poke 临时停售通知\n\n"
        "三文鱼断供，供应商赔付流程正在处理。三文鱼断供，供应商赔付流程正在处理。"
        "三文鱼断供，供应商赔付流程正在处理。\n",
        encoding="utf-8",
    )
    (kb / "KB-311_供应商邮件.md").write_text(
        "---\ndoc_id: KB-311\ntitle: 供应商邮件 Salmon 事件\n---\n\n"
        "# 供应商邮件 Salmon 事件\n\n"
        "供应商就本次三文鱼断供赔付 ¥8,600，已开具 credit note。\n",
        encoding="utf-8",
    )
    index = build_index(kb)

    result = Retriever(index, date(2026, 9, 1)).search("三文鱼断供供应商赔了多少钱", top_k=2)

    assert result.hits[0].doc_id == "KB-311"


def test_precise_phrase_and_title_outrank_long_decoy(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-320_门店日常问答.md").write_text(
        "---\ndoc_id: KB-320\ntitle: 门店日常问答\n---\n\n"
        "# 门店日常问答\n\n"
        "外卖平台上的订单退款申请需要审批，可以处理，具体多久以门店为准。"
        "外卖平台上的订单退款申请需要审批，可以处理，具体多久以门店为准。"
        "外卖平台上的订单退款申请需要审批，可以处理，具体多久以门店为准。\n",
        encoding="utf-8",
    )
    (kb / "KB-321_退款政策.md").write_text(
        "---\ndoc_id: KB-321\ntitle: 退款政策\n---\n\n"
        "# 退款政策\n\n"
        "外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    index = build_index(kb)

    result = Retriever(index, date(2026, 9, 1)).search("外卖订单多久内可以申请退款", top_k=2)

    assert result.hits[0].doc_id == "KB-321"


def test_filename_doc_id_wins_over_front_matter(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-074_退款通知.md").write_text(
        "---\ndoc_id: KB-047\ntitle: 退款通知\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2025-01-01\n---\n\n"
        "# 退款通知\n\n"
        "外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )

    documents, warnings = load_knowledge_base(kb)
    assert documents[0].doc_id == "KB-074"
    assert any("KB-047" in warning and "KB-074" in warning for warning in warnings)

    result = Retriever(build_index(kb), date(2026, 9, 1)).search("退款期限", top_k=3)
    assert result.hits[0].doc_id == "KB-074"


def test_explicit_past_month_picks_version_effective_then(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-500_退款政策v1.md").write_text(
        "---\ndoc_id: KB-500\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-501\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-501_退款政策v2.md").write_text(
        "---\ndoc_id: KB-501\ntitle: 退款政策 v2\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2026-06-15\nsuperseded_by: KB-502\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-502_退款政策v3.md").write_text(
        "---\ndoc_id: KB-502\ntitle: 退款政策 v3\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-08-01\n---\n\n"
        "# 退款政策 v3\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    may = retriever.search("2026年5月的时候外卖订单的退款期限是多久", top_k=5)
    assert may.hits[0].doc_id == "KB-500"

    before_switch = retriever.search("2026年6月14日的退款期限是多久", top_k=5)
    assert before_switch.hits[0].doc_id == "KB-500"

    switch_day = retriever.search("2026年6月15日的退款期限是多久", top_k=5)
    assert switch_day.hits[0].doc_id == "KB-501"

    july = retriever.search("今年7月的时候外卖订单多久内可以退款", top_k=5)
    assert july.hits[0].doc_id == "KB-501"

    year_only = retriever.search("2025年的时候外卖订单的退款期限是多久", top_k=5)
    assert year_only.hits[0].doc_id == "KB-500"

    both = retriever.search("2026年5月和7月的退款政策", top_k=5)
    assert {"KB-500", "KB-501"} <= {hit.doc_id for hit in both.ranked}

    mid_june = retriever.search("2026年6月的退款政策", top_k=5)
    assert {"KB-500", "KB-501"} <= {hit.doc_id for hit in mid_june.ranked}

    multi_year = retriever.search("2025年和2026年的退款政策", top_k=5)
    assert {"KB-500", "KB-501", "KB-502"} <= {hit.doc_id for hit in multi_year.ranked}

    now = retriever.search("现在外卖订单多久内可以退款", top_k=5)
    assert now.hits[0].doc_id == "KB-502"


def test_additional_date_formats_resolve_as_of():
    today = date(2026, 9, 1)

    assert parse_time("2026-05 的退款政策", today).as_of == date(2026, 5, 31)
    assert parse_time("2026/05 的退款政策", today).as_of == date(2026, 5, 31)
    assert parse_time("2025年上半年的退款政策", today).as_of == date(2025, 6, 30)
    assert parse_time("2025年下半年的退款政策", today).as_of == date(2025, 12, 31)
    assert parse_time("2026年5月初的退款政策", today).as_of == date(2026, 5, 1)
    assert parse_time("2026年5月中的退款政策", today).as_of == date(2026, 5, 15)
    assert parse_time("2026年5月底的退款政策", today).as_of == date(2026, 5, 31)


def test_day_range_is_not_expanded_to_whole_month():
    spec = parse_time("2026年6月18日至20日的退款政策", date(2026, 9, 1))

    assert spec.windows == [("2026-06-18", "2026-06-20")]
    assert spec.as_of == date(2026, 6, 20)


def test_year_edges_and_quarters_are_not_whole_years():
    today = date(2026, 9, 1)

    assert parse_time("2025年初的退款政策", today).as_of == date(2025, 1, 1)
    assert parse_time("2025年底的退款政策", today).as_of == date(2025, 12, 31)
    assert parse_time("2025年中的退款政策", today).as_of == date(2025, 7, 1)

    first_quarter = parse_time("2025年第一季度的退款政策", today)
    assert first_quarter.windows == [("2025-01-01", "2025-03-31")]

    fourth_quarter = parse_time("2025年Q4的退款政策", today)
    assert fourth_quarter.windows == [("2025-10-01", "2025-12-31")]

    assert parse_time("2025年前半年的退款政策", today).as_of == date(2025, 6, 30)
    assert parse_time("2025年后半年的退款政策", today).as_of == date(2025, 12, 31)
    assert parse_time("2025年前3个月的退款政策", today).windows == [("2025-01-01", "2025-03-31")]
    assert parse_time("2025年前三个月的退款政策", today).windows == [("2025-01-01", "2025-03-31")]


def test_day_only_uses_current_month():
    spec = parse_time("5号的退款政策", date(2026, 9, 10))

    assert spec.windows == [("2026-09-05", "2026-09-05")]
    assert spec.as_of == date(2026, 9, 5)


def test_directional_month_runs_until_today():
    today = date(2026, 9, 1)

    after = parse_time("2025年5月以后的退款政策", today)
    assert after.windows == [("2025-05-01", "2026-09-01")]
    assert after.as_of == today
    assert after.future is False

    since = parse_time("5月到现在的退款政策", today)
    assert since.windows == [("2026-05-01", "2026-09-01")]
    assert since.as_of == today


def test_standalone_year_with_month_is_kept():
    spec = parse_time("2025年和2026年5月的退款政策", date(2026, 9, 1))

    assert ("2025-01-01", "2025-12-31") in spec.windows
    assert ("2026-05-01", "2026-05-31") in spec.windows


def test_backward_month_and_forward_year_direction():
    today = date(2026, 9, 1)

    before = parse_time("2025年5月以前的退款政策", today)
    assert before.windows == [("2025-01-01", "2025-04-30")]
    assert before.as_of == date(2025, 4, 30)

    before_no_year = parse_time("5月以前的退款政策", today)
    assert before_no_year.windows == [("2026-01-01", "2026-04-30")]
    assert before_no_year.as_of == date(2026, 4, 30)

    with_suffix = parse_time("2025年5月份以前的退款政策", today)
    assert with_suffix.windows == [("2025-01-01", "2025-04-30")]

    after_suffix = parse_time("2025年5月份以后的退款政策", today)
    assert after_suffix.windows == [("2025-05-01", "2026-09-01")]

    after = parse_time("2025年以后的退款政策", today)
    assert after.windows == [("2025-01-01", "2026-09-01")]
    assert after.as_of == today
    assert after.future is False

    year_before = parse_time("2025年以前的退款政策", today)
    assert year_before.windows == [("2024-01-01", "2024-12-31")]
    assert year_before.as_of == date(2024, 12, 31)


def test_month_switch_prefers_version_effective_on_window_end(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-700_退款政策v1.md").write_text(
        "---\ndoc_id: KB-700\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-701\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-701_退款政策v2.md").write_text(
        "---\ndoc_id: KB-701\ntitle: 退款政策 v2\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-20\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))
    spec = parse_time("2026年6月的退款政策", date(2026, 9, 1))
    factors = retriever._window_end_factors(spec.windows)

    # 6 月 20 日换版：旧版覆盖天数更多，但 6 月 30 日生效的是新版。
    assert factors == {"KB-701": 1.3}
    result = retriever.search("2026年6月的退款政策", top_k=5)
    assert result.hits[0].doc_id == "KB-701"
    assert {"KB-700", "KB-701"} <= {hit.doc_id for hit in result.ranked}


def test_each_window_keeps_the_version_effective_on_its_own_end(tmp_path):
    """一句话问两个时段时，每个时段各自保留“窗口末日生效”的版本。"""
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-800_退款政策v1.md").write_text(
        "---\ndoc_id: KB-800\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-801\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在送达后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-801_退款政策v2.md").write_text(
        "---\ndoc_id: KB-801\ntitle: 退款政策 v2\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2026-05-10\nsuperseded_by: KB-802\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-802_退款政策v3.md").write_text(
        "---\ndoc_id: KB-802\ntitle: 退款政策 v3\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-20\n---\n\n"
        "# 退款政策 v3\n\n外卖订单在送达后 12 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))
    spec = parse_time("2026年5月和2026年6月的退款政策", date(2026, 9, 1))

    # 5 月末生效的是 KB-801，6 月末生效的是 KB-802；不能只给最晚那个窗口加权。
    factors = retriever._window_end_factors(spec.windows)
    assert factors == {"KB-801": 1.3, "KB-802": 1.3}


def test_invalid_explicit_dates_are_empty_windows():
    """不存在的日期和非法月份一样，解析不出窗口，不再夹到月末。"""
    today = date(2026, 9, 1)

    assert parse_time("2026年2月30日的退款政策", today).windows == []
    assert parse_time("2月30日的退款政策", today).windows == []
    assert parse_time("2026年4月31日的退款政策", today).windows == []
    assert parse_time("2025年2月29日的退款政策", today).windows == []
    assert parse_time("2026年13月5日的退款政策", today).windows == []

    # 合法日期不受影响，闰年 2 月 29 日照常成窗。
    assert parse_time("2024年2月29日的退款政策", today).windows == [
        ("2024-02-29", "2024-02-29")
    ]
    assert parse_time("2026年5月31日的退款政策", today).windows == [
        ("2026-05-31", "2026-05-31")
    ]


def test_doc_id_collision_is_reported_and_keeps_real_reference(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-047_真实通知.md").write_text(
        "---\ndoc_id: KB-047\ntitle: 真实通知\n---\n\n# 真实通知\n\n这是真实的 KB-047。\n",
        encoding="utf-8",
    )
    (kb / "KB-074_退款通知.md").write_text(
        "---\ndoc_id: KB-047\ntitle: 退款通知\n---\n\n# 退款通知\n\n这是文件名 KB-074、文件头写错的通知。\n",
        encoding="utf-8",
    )
    (kb / "KB-075_引用方.md").write_text(
        "---\ndoc_id: KB-075\ntitle: 引用方\nsuperseded_by: KB-047\n---\n\n# 引用方\n\n引用了 KB-047。\n",
        encoding="utf-8",
    )

    documents, warnings = load_knowledge_base(kb)
    by_id = {document.doc_id: document for document in documents}

    assert set(by_id) == {"KB-047", "KB-074", "KB-075"}
    assert by_id["KB-074"].declared_id == "KB-047"
    assert by_id["KB-075"].superseded_by == "KB-047"
    assert any("存在歧义" in warning for warning in warnings)


def test_cross_year_month_range_with_relative_end_year():
    spec = parse_time("2025年5月到今年6月的退款政策", date(2026, 9, 1))
    assert spec.windows == [("2025-05-01", "2026-06-30")]
    assert spec.as_of == date(2026, 6, 30)

    relative = parse_time("去年5月到今年6月的退款政策", date(2026, 9, 1))
    assert relative.windows == [("2025-05-01", "2026-06-30")]


def test_multi_year_before_and_after_use_the_years_correctly():
    today = date(2026, 9, 1)

    before = parse_time("2024年和2025年以前的退款政策", today)
    assert before.windows == [("2024-01-01", "2024-12-31")]

    after = parse_time("2024年和2025年以后的退款政策", today)
    assert after.windows == [("2025-01-01", "2026-09-01")]


def test_cross_month_day_range_wraps_to_next_month():
    spec = parse_time("2026年6月28日至2日的退款政策", date(2026, 9, 1))

    assert spec.windows == [("2026-06-28", "2026-07-02")]


def test_cross_year_ranges_use_the_end_year():
    today = date(2026, 9, 1)

    days = parse_time("2025年12月31日到2026年1月1日的退款政策", today)
    assert days.windows == [("2025-12-31", "2026-01-01")]

    months = parse_time("2025年5月到2026年6月的退款政策", today)
    assert months.windows == [("2025-05-01", "2026-06-30")]

    # 无年份的跨年区间取最近一次，避免落到“今年 12 月到明年 1 月”。
    wrapped = parse_time("12月到1月的退款政策", today)
    assert wrapped.windows == [("2025-12-01", "2026-01-31")]
    wrapped_days = parse_time("12月31日到1月1日的退款政策", today)
    assert wrapped_days.windows == [("2025-12-31", "2026-01-01")]


def test_each_month_uses_its_own_year():
    today = date(2026, 9, 1)

    explicit = parse_time("2025年5月和2026年7月的退款政策", today)
    assert explicit.windows == [("2025-05-01", "2025-05-31"), ("2026-07-01", "2026-07-31")]
    assert explicit.as_of == date(2026, 7, 31)

    relative = parse_time("去年5月和今年6月的退款政策", today)
    assert relative.windows == [("2025-05-01", "2025-05-31"), ("2026-06-01", "2026-06-30")]
    assert relative.as_of == date(2026, 6, 30)


def test_full_date_and_day_date_in_same_sentence_are_both_kept():
    spec = parse_time("2026年6月18日和6月20日的退款政策", date(2026, 9, 1))

    assert spec.windows == [("2026-06-18", "2026-06-18"), ("2026-06-20", "2026-06-20")]
    assert spec.as_of == date(2026, 6, 20)


def test_full_date_and_whole_month_in_same_sentence_are_both_kept():
    spec = parse_time("2026年5月1日和6月的退款政策", date(2026, 9, 1))

    assert spec.windows == [("2026-05-01", "2026-05-01"), ("2026-06-01", "2026-06-30")]
    assert spec.as_of == date(2026, 6, 30)


def test_superseded_by_wrong_header_id_is_remapped(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-073_退款政策旧版.md").write_text(
        "---\ndoc_id: KB-073\ntitle: 退款政策旧版\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-047\n---\n\n"
        "# 退款政策旧版\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-074_退款政策新版.md").write_text(
        "---\ndoc_id: KB-047\ntitle: 退款政策新版\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-15\n---\n\n"
        "# 退款政策新版\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )

    documents, _ = load_knowledge_base(kb)
    by_id = {document.doc_id: document for document in documents}
    assert by_id["KB-073"].superseded_by == "KB-074"

    retriever = Retriever(build_index(kb), date(2026, 9, 1))
    now = retriever.search("现在外卖订单退款期限", top_k=5)
    assert now.hits[0].doc_id == "KB-074"
    assert all(hit.doc_id != "KB-073" for hit in now.ranked)


def test_single_past_year_keeps_versions_changed_during_year(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-600_退款政策v1.md").write_text(
        "---\ndoc_id: KB-600\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-601\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-601_退款政策v2.md").write_text(
        "---\ndoc_id: KB-601\ntitle: 退款政策 v2\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-07-01\nsuperseded_by: KB-602\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-602_退款政策v3.md").write_text(
        "---\ndoc_id: KB-602\ntitle: 退款政策 v3\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-01\n---\n\n"
        "# 退款政策 v3\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    result = retriever.search("2025年的退款政策", top_k=5)

    assert {"KB-600", "KB-601"} <= {hit.doc_id for hit in result.ranked}


def test_future_document_is_excluded_when_asking_a_past_date(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-500_退款政策v1.md").write_text(
        "---\ndoc_id: KB-500\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-501\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-501_退款政策v2.md").write_text(
        "---\ndoc_id: KB-501\ntitle: 退款政策 v2\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-15\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-503_未来生效的说明.md").write_text(
        "---\ndoc_id: KB-503\ntitle: 退款期限补充说明\ntype: 通知\nstatus: 现行\n"
        "effective_from: 2026-08-01\n---\n\n"
        "# 退款期限补充说明\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    result = retriever.search("2026年5月外卖订单的退款期限是多久", top_k=5)

    assert result.hits[0].doc_id == "KB-500"
    assert all(hit.doc_id != "KB-503" for hit in result.ranked)


def test_retired_document_without_successor_counts_as_history(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-504_旧版说明.md").write_text(
        "---\ndoc_id: KB-504\ntitle: 旧版退款说明\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\n---\n\n"
        "# 旧版退款说明\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    # 没有继任文档的“已废止”，只在历史问法里算答案；问“现在”必须排除。
    now_ids = {hit.doc_id for hit in retriever.search("现在的退款政策", top_k=5).ranked}
    assert now_ids == set()
    past_ids = {hit.doc_id for hit in retriever.search("2025年6月的退款政策", top_k=5).ranked}
    assert "KB-504" in past_ids
    assert retriever._history_factor("KB-504", True) == 1.6


def test_relative_year_quarter_and_previous_month():
    today = date(2026, 9, 1)

    assert parse_time("前年的退款政策", today).windows == [("2024-01-01", "2024-12-31")]
    assert parse_time("去年年底的退款政策", today).as_of == date(2025, 12, 31)
    assert parse_time("本季度的退款政策", today).windows == [("2026-07-01", "2026-09-30")]
    assert parse_time("上个季度的退款政策", today).windows == [("2026-04-01", "2026-06-30")]
    assert parse_time("上上个月的退款政策", today).windows == [("2026-07-01", "2026-07-31")]


def test_recent_duration_windows_end_today():
    today = date(2026, 9, 1)

    assert parse_time("最近3个月的退款政策", today).windows == [("2026-06-01", "2026-09-01")]
    assert parse_time("过去30天的退款政策", today).windows == [("2026-08-03", "2026-09-01")]
    assert parse_time("近两周的退款政策", today).windows == [("2026-08-19", "2026-09-01")]
    assert parse_time("近半年的退款政策", today).windows == [("2026-03-01", "2026-09-01")]
    # “最近”不再被当成“整体”，而是有具体区间。
    assert parse_time("最近3个月的退款政策", today).whole_period is False


def test_xun_and_short_month_range():
    today = date(2026, 9, 1)

    assert parse_time("2025年5月上旬的退款政策", today).windows == [("2025-05-01", "2025-05-10")]
    assert parse_time("5月下旬的退款政策", today).windows == [("2026-05-21", "2026-05-31")]
    assert parse_time("2025年1至3月的退款政策", today).windows == [("2025-01-01", "2025-03-31")]
    assert parse_time("2025年1-3月的退款政策", today).windows == [("2025-01-01", "2025-03-31")]


def test_dotted_and_chinese_numeral_dates():
    today = date(2026, 9, 1)

    assert parse_time("2025.5.5的退款政策", today).windows == [("2025-05-05", "2025-05-05")]
    assert parse_time("2025.5的退款政策", today).windows == [("2025-05-01", "2025-05-31")]
    assert parse_time("二〇二五年5月的退款政策", today).windows == [("2025-05-01", "2025-05-31")]
    assert parse_time("二零二六年6月的退款政策", today).windows == [("2026-06-01", "2026-06-30")]


def test_year_to_now_and_month_day_direction():
    today = date(2026, 9, 1)

    assert parse_time("2025年至今的退款政策", today).windows == [("2025-01-01", "2026-09-01")]
    assert parse_time("2025年到现在的退款政策", today).windows == [("2025-01-01", "2026-09-01")]
    assert parse_time("2025年5月1日以后的退款政策", today).windows == [("2025-05-01", "2026-09-01")]
    assert parse_time("2025年5月1日以前的退款政策", today).windows == [("2025-01-01", "2025-04-30")]
    assert parse_time("2025年5月底至今的退款政策", today).windows == [("2025-05-31", "2026-09-01")]
    assert parse_time("5月初以后的退款政策", today).windows == [("2026-05-01", "2026-09-01")]
    assert parse_time("2025年底至今的退款政策", today).windows == [("2025-12-31", "2026-09-01")]
    assert parse_time("年初以来的退款政策", today).windows == [("2026-01-01", "2026-09-01")]


def test_relative_pre_year_quarter_and_narrowing():
    today = date(2026, 9, 1)

    assert parse_time("前年上半年的退款政策", today).windows == [("2024-01-01", "2024-06-30")]
    assert parse_time("前年下半年退款政策", today).windows == [("2024-07-01", "2024-12-31")]
    assert parse_time("前年年底的退款政策", today).windows == [("2024-12-31", "2024-12-31")]
    assert parse_time("上上季度的退款政策", today).windows == [("2026-01-01", "2026-03-31")]
    assert parse_time("下个季度的退款政策", today).future is True
    assert parse_time("本月上旬的退款政策", today).windows == [("2026-09-01", "2026-09-10")]
    assert parse_time("上个月下旬的退款政策", today).windows == [("2026-08-21", "2026-08-31")]
    assert parse_time("上个月底的退款政策", today).windows == [("2026-08-31", "2026-08-31")]
    assert parse_time("本季度末的退款政策", today).windows == [("2026-09-30", "2026-09-30")]


def test_relative_year_with_spaces_and_fullwidth():
    today = date(2026, 9, 1)

    for query in (
        "前年5月的退款政策",
        "前年 5 月的退款政策",
        "前 年 5 月 的退款政策",
        "前年\u30005\u3000月的退款政策",
        "前年\t5月的退款政策",
    ):
        assert parse_time(query, today).windows == [("2024-05-01", "2024-05-31")], query
    assert parse_time("前年 5 月的退款政策", today).as_of == date(2024, 5, 31)
    assert parse_time("前年 5 月到 6 月的退款政策", today).windows == [("2024-05-01", "2024-06-30")]
    assert parse_time("前年 5 月上旬的退款政策", today).windows == [("2024-05-01", "2024-05-10")]
    assert parse_time("前年 5 月 1 日的退款政策", today).windows == [("2024-05-01", "2024-05-01")]
    assert parse_time("前年 5 月以前的退款政策", today).windows == [("2024-01-01", "2024-04-30")]


def test_quarter_ranges_and_week_windows():
    today = date(2026, 9, 1)

    assert parse_time("2025Q1到Q3的退款政策", today).windows == [("2025-01-01", "2025-09-30")]
    assert parse_time(
        "2025年第四季度到2026年第一季度的退款政策", today
    ).windows == [("2025-10-01", "2026-03-31")]
    assert parse_time("上周的退款政策", today).windows == [("2026-08-24", "2026-08-30")]
    assert parse_time("上上周的退款政策", today).windows == [("2026-08-17", "2026-08-23")]
    assert parse_time("本周的退款政策", today).windows == [("2026-08-31", "2026-09-06")]
    assert parse_time("本年度退款政策", today).windows == [("2026-01-01", "2026-12-31")]
    assert parse_time("下下周退款政策", today).future is True


def test_edge_before_and_short_range_end_day():
    today = date(2026, 9, 1)

    assert parse_time("2025年5月中旬以前的退款政策", today).windows == [("2025-01-01", "2025-05-10")]
    assert parse_time("2025年5月底以前的退款政策", today).windows == [("2025-01-01", "2025-05-30")]
    assert parse_time("去年年底以前的退款政策", today).windows == [("2025-01-01", "2025-12-30")]
    assert parse_time("2025年5月到6月30日的退款政策", today).windows == [("2025-05-01", "2025-06-30")]
    assert parse_time("2025年5月到6月15日的退款政策", today).windows == [("2025-05-01", "2025-06-15")]


def test_short_dates_year_edge_ranges_and_bare_edges():
    today = date(2026, 9, 1)

    # 省略年份的短日期按今年算。
    assert parse_time("5/31的退款政策", today).windows == [("2026-05-31", "2026-05-31")]
    assert parse_time("05-31的退款政策", today).windows == [("2026-05-31", "2026-05-31")]

    # 年度节点区间不再被拆成整年 + 孤立节点。
    assert parse_time("2025年底到2026年初的退款政策", today).windows == [
        ("2025-12-31", "2026-01-01")
    ]
    assert parse_time("2025年初到2026年3月的退款政策", today).windows == [
        ("2025-01-01", "2026-03-31")
    ]

    # “到今天”与“至今”一样，是一个连续区间，不再补一个今天的点。
    assert parse_time("2026年5月31日到今天的退款政策", today).windows == [
        ("2026-05-31", "2026-09-01")
    ]

    # 没有月份时，“月底/月初/第2周”默认指本月。
    assert parse_time("月底的退款政策", today).windows == [("2026-09-30", "2026-09-30")]
    assert parse_time("月初的退款政策", today).windows == [("2026-09-01", "2026-09-01")]
    assert parse_time("本月第2周的退款政策", today).windows == [("2026-09-08", "2026-09-14")]
    assert parse_time("第2周的退款政策", today).windows == [("2026-09-08", "2026-09-14")]


def test_month_ranges_without_year_and_range_end_month():
    today = date(2026, 9, 1)

    # 终点只写月份时取该月最后一天，和起点合成连续区间。
    assert parse_time("2026年5月31日到2026年6月的退款政策", today).windows == [
        ("2026-05-31", "2026-06-30")
    ]
    assert parse_time("5月31日到6月的退款政策", today).windows == [("2026-05-31", "2026-06-30")]

    # 省略起始“月”的月份区间。
    assert parse_time("5-6月的退款政策", today).windows == [("2026-05-01", "2026-06-30")]
    assert parse_time("1至3月的退款政策", today).windows == [("2026-01-01", "2026-03-31")]
    assert parse_time("2025年5-6月的退款政策", today).windows == [("2025-05-01", "2025-06-30")]

    # 并列的“今天和昨天”合成一个区间，而不是只留第一个。
    assert parse_time("今天和昨天的退款政策", today).windows == [("2026-08-31", "2026-09-01")]
    assert parse_time("昨天到今天的退款政策", today).windows == [("2026-08-31", "2026-09-01")]

    # 非法月份不再把后面的“5日”补成本月 5 日。
    assert parse_time("2026年13月5日的退款政策", today).windows == []


def test_relative_units_ago_and_chinese_half_year_ranges():
    today = date(2026, 9, 1)

    # “N 个单位前”按对应粒度取一整段；不能因为“个季度”被当成今年第三季度。
    assert parse_time("两个月前的退款政策", today).windows == [("2026-07-01", "2026-07-31")]
    assert parse_time("三个季度前的退款政策", today).windows == [("2025-10-01", "2025-12-31")]
    assert parse_time("两年前的退款政策", today).windows == [("2024-01-01", "2024-12-31")]
    assert parse_time("30天前的退款政策", today).windows == [("2026-08-02", "2026-08-02")]
    # “5年以前”是方向，“5年前”才是往回数五年；同时不能把 2025 的尾数当成 25。
    assert parse_time("2025年前3个月的退款政策", today).windows == [("2025-01-01", "2025-03-31")]
    assert parse_time("5月以前的退款政策", today).windows == [("2026-01-01", "2026-04-30")]

    # 中文“上/下半年”区间合成一条连续窗口，两端年份各自解析。
    assert parse_time("2026年上半年到2027年上半年的退款政策", today).windows == [
        ("2026-01-01", "2027-06-30")
    ]
    assert parse_time("去年下半年到今年上半年的退款政策", today).windows == [
        ("2025-07-01", "2026-06-30")
    ]
    assert parse_time("2025年上半年到下半年的退款政策", today).windows == [
        ("2025-01-01", "2025-12-31")
    ]
    # 并列的两个半年不属于区间，各自成窗。
    assert parse_time("去年上半年和今年下半年的退款政策", today).windows == [
        ("2025-01-01", "2025-06-30"),
        ("2026-07-01", "2026-12-31"),
    ]


def test_quarter_and_week_phrasings():
    today = date(2026, 9, 1)

    # “第二个季度”中间的“个”不影响季度解析。
    assert parse_time("2026年第二个季度的退款政策", today).windows == [
        ("2026-04-01", "2026-06-30")
    ]
    assert parse_time("2026年第2个季度到第3个季度的退款政策", today).windows == [
        ("2026-04-01", "2026-09-30")
    ]

    # “上上上周”比“上上周”再往前一周。
    assert parse_time("上上上周的退款政策", today).windows == [("2026-08-10", "2026-08-16")]
    assert parse_time("上上周的退款政策", today).windows == [("2026-08-17", "2026-08-23")]

    # 没写年份的 2 月 29 日在平年是空窗口，和写了年份的口径一致。
    assert parse_time("2月29日的退款政策", today).windows == []
    assert parse_time("2024年2月29日的退款政策", today).windows == [
        ("2024-02-29", "2024-02-29")
    ]


def test_quarter_week_and_relative_day_directions():
    today = date(2026, 9, 1)

    # 并列季度：本季度和上个季度都要保留，不能只留一个。
    assert parse_time("本季度和上个季度的退款政策", today).windows == [
        ("2026-04-01", "2026-06-30"),
        ("2026-07-01", "2026-09-30"),
    ]

    # 季度后面点了月份，只取那一个月。
    assert parse_time("2026年第2季度第2个月的退款政策", today).windows == [
        ("2026-05-01", "2026-05-31")
    ]

    # 非法周次按“解析不出时间”处理，与非法日期一致。
    assert parse_time("第0周的退款政策", today).windows == []
    assert parse_time("第9周的退款政策", today).windows == []
    # 落在未来的周次标记为未来，不当作历史区间。
    later_week = parse_time("2026年第53周的退款政策", today)
    assert later_week.windows == [("2026-12-31", "2026-12-31")]
    assert later_week.future is True

    # 相对日带方向词时按方向展开，而不是单日。
    assert parse_time("昨天之前的退款政策", today).windows == [("2026-01-01", "2026-08-30")]
    assert parse_time("昨天以后的退款政策", today).windows == [("2026-08-31", "2026-09-01")]
    # 没有方向词时仍是单日。
    assert parse_time("昨天的退款政策", today).windows == [("2026-08-31", "2026-08-31")]


def test_quarter_shorthands_and_month_enumeration():
    today = date(2026, 9, 1)

    # 顿号枚举的两个月各自成窗，不能只留后一个。
    assert parse_time("2026年5、6月的退款政策", today).windows == [
        ("2026-05-01", "2026-05-31"),
        ("2026-06-01", "2026-06-30"),
    ]
    # “三四季度”是第三到第四季度。
    assert parse_time("2026年三四季度的退款政策", today).windows == [
        ("2026-07-01", "2026-12-31")
    ]
    # “前两个季度”是 1–6 月，不是“2025 年以前”。
    assert parse_time("2026年前两个季度的退款政策", today).windows == [
        ("2026-01-01", "2026-06-30")
    ]
    # “最后一个季度”是第四季度，不能把“一个季度”里的“一”当成第一季度。
    assert parse_time("2026年最后一个季度的退款政策", today).windows == [
        ("2026-10-01", "2026-12-31")
    ]
    # 上半月/下半月按 15 日切分。
    assert parse_time("2026年5月上半月的退款政策", today).windows == [
        ("2026-05-01", "2026-05-15")
    ]
    assert parse_time("2026年5月下半月的退款政策", today).windows == [
        ("2026-05-16", "2026-05-31")
    ]


def test_two_digit_years_expand_to_20xx():
    today = date(2026, 9, 1)

    assert parse_time("25年5月的退款政策", today).windows == [("2025-05-01", "2025-05-31")]
    assert parse_time("25年5月到26年6月的退款政策", today).windows == [
        ("2025-05-01", "2026-06-30")
    ]
    assert parse_time("25年Q2的退款政策", today).windows == [("2025-04-01", "2025-06-30")]
    assert parse_time("25年H1的退款政策", today).windows == [("2025-01-01", "2025-06-30")]
    assert parse_time("25年底的退款政策", today).windows == [("2025-12-31", "2025-12-31")]

    # “5年内”是时长，不是 2005 年；四位年份保持原样。
    assert parse_time("5年内的退款政策", today).windows == []
    assert parse_time("2026年5月的退款政策", today).windows == [("2026-05-01", "2026-05-31")]


def test_relative_days_are_single_day_windows():
    today = date(2026, 9, 1)

    assert parse_time("昨天的退款政策", today).windows == [("2026-08-31", "2026-08-31")]
    assert parse_time("昨日的退款政策", today).windows == [("2026-08-31", "2026-08-31")]
    assert parse_time("前天的退款政策", today).windows == [("2026-08-30", "2026-08-30")]
    assert parse_time("大前天的退款政策", today).windows == [("2026-08-29", "2026-08-29")]
    assert parse_time("今天的退款政策", today).windows == [("2026-09-01", "2026-09-01")]
    assert parse_time("昨天的退款政策", today).as_of == date(2026, 8, 31)


def test_year_week_and_english_half_year():
    today = date(2026, 9, 1)

    assert parse_time("2026年第2周的退款政策", today).windows == [("2026-01-08", "2026-01-14")]
    assert parse_time("今年第1周的退款政策", today).windows == [("2026-01-01", "2026-01-07")]
    assert parse_time("2025年第53周的退款政策", today).windows == [("2025-12-31", "2025-12-31")]
    assert parse_time("2025年H1的退款政策", today).windows == [("2025-01-01", "2025-06-30")]
    assert parse_time("2025H2的退款政策", today).windows == [("2025-07-01", "2025-12-31")]
    assert parse_time("H1的退款政策", today).windows == [("2026-01-01", "2026-06-30")]
    assert parse_time("去年H2的退款政策", today).windows == [("2025-07-01", "2025-12-31")]
    assert parse_time("H1到H2的退款政策", today).windows == [("2026-01-01", "2026-12-31")]
    assert parse_time("2025年H1到H2的退款政策", today).windows == [("2025-01-01", "2025-12-31")]
    assert parse_time("2025年H1到2026年H2的退款政策", today).windows == [("2025-01-01", "2026-12-31")]
    assert parse_time("去年H1到今年H2的退款政策", today).windows == [("2025-01-01", "2026-12-31")]
    assert parse_time("2025H2到2026H1的退款政策", today).windows == [("2025-07-01", "2026-06-30")]
    # 无年份的“H2到H1”取上一年 H2 到本年已结束的 H1，而不是落到明年。
    assert parse_time("H2到H1的退款政策", today).windows == [("2025-07-01", "2026-06-30")]
    assert parse_time("2025H2到H1的退款政策", today).windows == [("2025-07-01", "2026-06-30")]


def test_relative_year_scoped_ranges_and_multi_year():
    today = date(2026, 9, 1)

    assert parse_time("前年至今的退款政策", today).windows == [("2024-01-01", "2026-09-01")]
    assert parse_time("前年以后的退款政策", today).windows == [("2024-01-01", "2026-09-01")]
    assert parse_time("去年至今的退款政策", today).windows == [("2025-01-01", "2026-09-01")]
    assert parse_time("今年前3个月的退款政策", today).windows == [("2026-01-01", "2026-03-31")]
    assert parse_time("前年前3个月的退款政策", today).windows == [("2024-01-01", "2024-03-31")]
    assert parse_time("前年年底至今的退款政策", today).windows == [("2024-12-31", "2026-09-01")]
    assert parse_time("去年和前年的退款政策", today).windows == [
        ("2024-01-01", "2024-12-31"),
        ("2025-01-01", "2025-12-31"),
    ]


def test_iso_and_edge_month_ranges():
    today = date(2026, 9, 1)

    assert parse_time("2025-05-01到2025-06-01的退款政策", today).windows == [("2025-05-01", "2025-06-01")]
    assert parse_time("2025年5月到6月底的退款政策", today).windows == [("2025-05-01", "2025-06-30")]
    assert parse_time("2025年5月初到6月底的退款政策", today).windows == [("2025-05-01", "2025-06-30")]
    assert parse_time("2025年5月上旬到6月中旬的退款政策", today).windows == [("2025-05-01", "2025-06-20")]
    assert parse_time("2025年12月底到2026年1月初的退款政策", today).windows == [("2025-12-31", "2026-01-01")]


def test_bare_after_and_before_are_directional():
    today = date(2026, 9, 1)

    assert parse_time("5月以后的退款政策", today).windows == [("2026-05-01", "2026-09-01")]
    assert parse_time("5月后的退款政策", today).windows == [("2026-05-01", "2026-09-01")]
    assert parse_time("5月前的退款政策", today).windows == [("2026-01-01", "2026-04-30")]
    assert parse_time("2025年后的退款政策", today).windows == [("2025-01-01", "2026-09-01")]
    assert parse_time("2025年5月中旬至今的退款政策", today).windows == [("2025-05-11", "2026-09-01")]


def test_successor_without_effective_from_ends_predecessor(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    # 旧版故意写成“现行”：这样它能否在“现在”消失只取决于失效日期兜底，
    # 而不是被“状态为已废止”那条规则顺带排除。
    (kb / "KB-800_退款政策v1.md").write_text(
        "---\ndoc_id: KB-800\ntitle: 退款政策 v1\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-801\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-801_退款政策v2.md").write_text(
        "---\ndoc_id: KB-801\ntitle: 退款政策 v2\ntype: 政策\nstatus: 现行\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    # 继任文档没写生效日期：旧版最迟从今天起不再生效，不能和继任版并列。
    now_ids = {hit.doc_id for hit in retriever.search("现在的退款政策", top_k=5).ranked}
    assert now_ids == {"KB-801"}

    # 过去区间里旧版确实生效过，仍应可检索。
    past_ids = {hit.doc_id for hit in retriever.search("2025年6月的退款政策", top_k=5).ranked}
    assert "KB-800" in past_ids


def test_cyclic_superseded_chain_is_ignored(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-810_退款政策v1.md").write_text(
        "---\ndoc_id: KB-810\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-811\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-811_退款政策v2.md").write_text(
        "---\ndoc_id: KB-811\ntitle: 退款政策 v2\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-01\nsuperseded_by: KB-810\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    # 必须走“循环取代”这一条，而不是被另一条日期倒挂规则顺带救回来。
    assert any("循环取代" in warning for warning in retriever.chain_warnings)
    now_ids = {hit.doc_id for hit in retriever.search("现在的退款政策", top_k=5).ranked}
    assert now_ids == {"KB-811"}
    past_ids = {hit.doc_id for hit in retriever.search("2025年6月的退款政策", top_k=5).ranked}
    assert past_ids == {"KB-810"}


def test_successor_earlier_than_predecessor_is_ignored(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-820_退款政策v1.md").write_text(
        "---\ndoc_id: KB-820\ntitle: 退款政策 v1\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-06-01\nsuperseded_by: KB-821\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-821_退款政策v2.md").write_text(
        "---\ndoc_id: KB-821\ntitle: 退款政策 v2\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2025-01-01\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    assert retriever.chain_warnings
    # 日期倒挂的取代关系被忽略，旧版不会因为无效的失效日期而消失。
    now_ids = {hit.doc_id for hit in retriever.search("现在的退款政策", top_k=5).ranked}
    assert now_ids == {"KB-820", "KB-821"}


def test_previous_previous_month_picks_version_then(tmp_path):
    kb = tmp_path / "kb"
    kb.mkdir()
    (kb / "KB-500_退款政策v1.md").write_text(
        "---\ndoc_id: KB-500\ntitle: 退款政策 v1\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2025-01-01\nsuperseded_by: KB-501\n---\n\n"
        "# 退款政策 v1\n\n外卖订单在购买后 7 天内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-501_退款政策v2.md").write_text(
        "---\ndoc_id: KB-501\ntitle: 退款政策 v2\ntype: 政策\nstatus: 已废止\n"
        "effective_from: 2026-06-15\nsuperseded_by: KB-502\n---\n\n"
        "# 退款政策 v2\n\n外卖订单在送达后 24 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    (kb / "KB-502_退款政策v3.md").write_text(
        "---\ndoc_id: KB-502\ntitle: 退款政策 v3\ntype: 政策\nstatus: 现行\n"
        "effective_from: 2026-08-01\n---\n\n"
        "# 退款政策 v3\n\n外卖订单在送达后 48 小时内可以申请退款。\n",
        encoding="utf-8",
    )
    retriever = Retriever(build_index(kb), date(2026, 9, 1))

    result = retriever.search("上上个月外卖订单的退款期限是多久", top_k=5)

    assert result.hits[0].doc_id == "KB-501"

    # 前年年底时这套政策还不存在，不能返回今天有效的 KB-502。
    before_chain = retriever.search("前年年底的退款政策", top_k=5)
    assert before_chain.ranked == []

    # “最近3个月”问的是当下的规定，不能把已废止的 KB-501 排在第一。
    recent = retriever.search("最近3个月的退款政策", top_k=5)
    assert recent.hits[0].doc_id == "KB-502"
    # 不只是名次：区间内的旧版根本不该进候选。
    assert {hit.doc_id for hit in recent.ranked} == {"KB-502"}


