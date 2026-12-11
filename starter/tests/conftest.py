"""测试夹具。

检索这块在测试里整个换成固定返回，这样测试就不用跟着知识库一起改，
跑起来也快。要看真实检索效果直接起服务问两句就行。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAKE_TEXT = "退款政策 v2 > 三、时限：外卖订单在订单送达后 24 小时内可以申请退款。"


@pytest.fixture(scope="session")
def var_dir(tmp_path_factory):
    """整个会话共用一个临时 var 目录。

    `server` 里的 Service 是单例，只有第一次建实例时的 VAR_DIR 生效；
    每个用例都换目录既没用，又会逼着每个用例重建一次索引。
    """
    return tmp_path_factory.mktemp("var")


@pytest.fixture()
def client(monkeypatch, var_dir):
    # 用 monkeypatch 设环境变量：用例结束后自动还原，
    # 不会把开发者本机的 LLM 配置在这个会话里永久摘掉。
    monkeypatch.setenv("VAR_DIR", str(var_dir))
    for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL"):
        monkeypatch.delenv(key, raising=False)

    from fastapi.testclient import TestClient

    from kbqa import retriever as retriever_module
    from kbqa import server

    def fake_search(self, query, top_k=5, **kwargs):
        hit = retriever_module.Hit(
            doc_id="KB-013",
            chunk_id="KB-013#1",
            score=42.0,
            text=FAKE_TEXT,
            source_text=FAKE_TEXT,
            meta={"title": "退款政策 v2", "status": "现行"},
        )
        return retriever_module.SearchResult(
            hits=[hit][:top_k],
            query=query,
            terms=[],
            expansions=[],
            filtered=[],
            coverage=1.0,
        )

    original = retriever_module.Retriever.search
    retriever_module.Retriever.search = fake_search
    try:
        yield TestClient(server.app)
    finally:
        # 只在本用例里替换检索；否则后续真实检索的回归测试会拿到假结果。
        retriever_module.Retriever.search = original
