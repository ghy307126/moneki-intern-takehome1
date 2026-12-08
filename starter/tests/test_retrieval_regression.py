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

