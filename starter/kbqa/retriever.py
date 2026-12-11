"""检索：打分、按元数据过滤、取 top-k。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Optional

from .entities import focus_kinds, wants_historical
from .index import BM25Index, load_index
from .sanitize import sanitize
from .timeparse import parse_time
from .tokenizer import content_tokens, normalise, tokenize

ALIAS_WEIGHT = 0.6
#: 单字（“月”“日”“店”）在二元组的世界里基本是噪声，降权但不丢弃。
SINGLE_CHAR_WEIGHT = 0.3
YEAR_PENALTY = 0.25
FUTURE_PENALTY = 0.6
STORE_HINT_BOOST = 1.15
#: 问某个时间窗里“出了什么事”时，正好在这个窗里生效的文档最可能是答案。
WINDOW_BOOST = 1.8
#: 文档级先验：一篇文档整体命中得好，它的其它片段也更可能是答案所在。
#: 英文邮件里“赔了多少钱”的那一段本身不含任何中文查询词，靠的就是这一项。
DOC_PRIOR = 0.35
#: 别名词典本身不是答案，得压一压，不然它永远排第一。
ALIAS_DOC_PENALTY = 0.5
#: 周报、纪要里的数字是人工估的，问数字的时候给它们降点权。
ESTIMATE_DOC_PENALTY = 0.7
#: 标题是一个短字段：命中的查询词按 IDF 直接加分，避免被长正文里的噪声词淹没。
TITLE_FIELD_WEIGHT = 1.0
#: 连续 4 字的查询片段原样出现在正文里，比零散的二元组更像答案。
PHRASE_SIZE = 4
PHRASE_FIELD_WEIGHT = 0.2
#: 问“多少钱/赔了多少”时，真正写着金额的文档才是答案。
MONEY_EVIDENCE_BOOST = 2.5
_MONEY_RE = re.compile(r"(?:[¥￥]\s*\d|CNY\s*[\d,]+|RMB\s*[\d,]+|\d[\d,]*\s*元)", re.I)
_CJK_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
#: top-k 里一篇文档最多占一格：多留几篇不同的文档，比同一篇留两段有用；
#: 回答需要更多段落时另外按 doc_id 取。
MAX_CHUNKS_PER_DOC = 1


@dataclass
class Hit:
    doc_id: str
    chunk_id: str
    score: float
    text: str
    source_text: str
    meta: dict
    kind: str = "text"
    table_header: list[str] = field(default_factory=list)
    dropped_instructions: list[str] = field(default_factory=list)
    padded: bool = False
    """凑数补上的：契约 §4 要求恰好返回 top_k 条，但问答链路不会用它作答。"""

    def as_result(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "chunk_id": self.chunk_id,
            "score": round(self.score, 4),
            "text": self.text,
        }


@dataclass
class SearchResult:
    hits: list[Hit]
    query: str
    terms: list[str]
    expansions: list[str]
    filtered: list[dict]
    coverage: float = 0.0

    @property
    def ranked(self) -> list[Hit]:
        """真正命中的片段（不含为了凑满 top_k 补上的那些）。"""
        return [hit for hit in self.hits if not hit.padded]

    def as_trace(self) -> dict:
        return {
            "query": self.query,
            "expansions": self.expansions,
            "coverage": round(self.coverage, 3),
            "hits": [
                {
                    "doc_id": hit.doc_id,
                    "chunk_id": hit.chunk_id,
                    "score": round(hit.score, 4),
                    "padded": hit.padded,
                    "dropped_instructions": hit.dropped_instructions,
                }
                for hit in self.hits
            ],
            "filtered": self.filtered,
        }


class Retriever:
    def __init__(self, index: BM25Index, today: date) -> None:
        self.index = index
        self.today = today
        self._effective_to: dict[str, Optional[str]] = {}
        self._in_chain: set[str] = set()
        #: 版本链脏数据的告警：循环取代、继任日期早于前任。
        self.chain_warnings: list[str] = []
        for doc_id, meta in index.docs_meta.items():
            successor = meta.get("superseded_by")
            if not successor or successor not in index.docs_meta:
                continue
            successor_meta = index.docs_meta[successor]
            if self._is_cycle(doc_id, successor):
                self.chain_warnings.append(
                    "%s 与 %s 构成循环取代，已忽略这条取代关系" % (doc_id, successor)
                )
                continue
            # 继任文档没写生效日期时，不能把旧版当成永远有效：
            # 依次退到继任的更新时间、今天，至少保证“现在”只留继任版。
            end = (
                successor_meta.get("effective_from")
                or successor_meta.get("updated_at")
                or self.today.isoformat()
            )
            own_start = meta.get("effective_from")
            if own_start and successor_meta.get("effective_from") and end < own_start:
                # 继任比前任更早生效，按字面过滤会让旧版从未生效；忽略这条边。
                self.chain_warnings.append(
                    "%s 的生效日期 %s 早于前版 %s 的 %s，已忽略这条取代关系"
                    % (successor, end, doc_id, own_start)
                )
                continue
            self._effective_to[doc_id] = end
            self._in_chain.add(doc_id)
            self._in_chain.add(successor)
        self._title_tokens = {
            doc_id: set(tokenize(meta.get("title") or ""))
            for doc_id, meta in index.docs_meta.items()
        }
        self._money_docs = {
            chunk.doc_id for chunk in index.chunks if _MONEY_RE.search(chunk.text)
        }

    def _is_cycle(self, doc_id: str, successor: str) -> bool:
        """顺着 superseded_by 往下走，能绕回起点就是循环取代。"""
        seen = {doc_id}
        current: Optional[str] = successor
        while current:
            if current in seen:
                return True
            seen.add(current)
            meta = self.index.docs_meta.get(current)
            current = meta.get("superseded_by") if meta else None
        return False

    # -- 元数据过滤 -------------------------------------------------------------

    def _eligible(
        self, doc_id: str, as_of: date, store_id: Optional[str], historical: bool = False
    ) -> Optional[str]:
        """返回排除原因；返回 None 表示这篇文档可以进入打分。

        问的就是“以前那一版”时（`historical`），不再按生效时间过滤：
        否则已废止的文档永远取不回来，而它恰恰是答案。
        """
        meta = self.index.docs_meta.get(doc_id, {})
        if store_id and meta.get("stores_explicit") and store_id not in (meta.get("stores") or []):
            return "文档声明只适用于 %s，与问题里的 %s 不符" % (",".join(meta.get("stores") or []), store_id)
        if historical:
            return None
        ends = self._effective_to.get(doc_id)
        if ends and as_of.isoformat() >= ends:
            return "该版本自 %s 起已被 %s 取代" % (ends, meta.get("superseded_by"))
        status = str(meta.get("status") or "")
        if (
            any(word in status for word in ("废止", "作废", "失效"))
            and not ends
            and as_of >= self.today
        ):
            return "文档状态为%s" % status
        starts = meta.get("effective_from")
        if starts and starts > as_of.isoformat():
            # 明确问过去某个时间时，任何“那之后才生效”的文档都不属于当时；
            # 问“现在”时只排除同一版本链里的未来版本，避免误伤预告类通知。
            if doc_id in self._in_chain or as_of < self.today:
                return "该版本自 %s 起才生效，晚于问题所指的 %s" % (starts, as_of.isoformat())
        return None

    def _multiplier(
        self,
        doc_id: str,
        as_of: date,
        store_id: Optional[str],
        year: Optional[int],
        window: Optional[tuple[str, str]],
        numeric: bool = False,
    ) -> float:
        meta = self.index.docs_meta.get(doc_id, {})
        factor = 1.0
        title_year = meta.get("title_year")
        if year and title_year and int(title_year) != int(year):
            factor *= YEAR_PENALTY
        starts = meta.get("effective_from")
        if starts and starts > as_of.isoformat():
            factor *= FUTURE_PENALTY
        if store_id and store_id in (meta.get("stores") or []):
            factor *= STORE_HINT_BOOST
        if window and starts and window[0] <= starts <= window[1]:
            factor *= WINDOW_BOOST
        if doc_id == self.index.aliases.source_doc:
            factor *= ALIAS_DOC_PENALTY
        if numeric and meta.get("estimates_only"):
            factor *= ESTIMATE_DOC_PENALTY
        return factor

    # -- 检索 -------------------------------------------------------------------

    def _weights(self, query: str) -> dict[str, float]:
        weights: dict[str, float] = {}
        for token in tokenize(query):
            weight = SINGLE_CHAR_WEIGHT if len(token) == 1 else 1.0
            weights[token] = weights.get(token, 0.0) + weight
        return weights

    def _phrase_windows(self, query: str) -> dict[str, float]:
        """查询里连续 4 字的片段，权重按组成它的二元组 IDF 之和算。"""
        windows: dict[str, float] = {}
        for run in _CJK_RUN.findall(normalise(query)):
            for index in range(len(run) - PHRASE_SIZE + 1):
                window = run[index : index + PHRASE_SIZE]
                if window not in windows:
                    windows[window] = sum(
                        self.index.idf(window[pos : pos + 2]) for pos in range(len(window) - 1)
                    )
        return windows

    def _phrase_bonus(self, windows: dict[str, float], text: str) -> float:
        normalized = normalise(text)
        return sum(weight for window, weight in windows.items() if window in normalized)

    def _concept_scores(
        self, query: str, allowed: set[int]
    ) -> tuple[dict[int, float], list[str]]:
        """别名按“同一个东西”合并：一个概念只算它最像的那一种写法，不叠加。

        不这么做的话，同时列出全部写法的别名词典自己会永远排第一。
        """
        merged: dict[int, float] = {}
        expansions: list[str] = []
        for canonical in self.index.aliases.mentions(query) + self._store_concepts(query):
            variants = self.index.aliases.variants(canonical)
            best: dict[int, float] = {}
            for variant in variants:
                weights = {token: ALIAS_WEIGHT for token in tokenize(variant)}
                if not weights:
                    continue
                for position, score in self.index.score_terms(weights, allowed).items():
                    if score > best.get(position, 0.0):
                        best[position] = score
            for position, score in best.items():
                merged[position] = merged.get(position, 0.0) + score
            expansions.extend(variants)
        return merged, expansions

    def _history_factor(self, doc_id: str, historical: Optional[bool]) -> float:
        """问旧口径时，已废止的那一版才是答案，给它加权。"""
        if not historical:
            return 1.0
        meta = self.index.docs_meta.get(doc_id, {})
        status = str(meta.get("status") or "")
        retired = any(word in status for word in ("废止", "作废", "失效"))
        return 1.6 if meta.get("superseded_by") or retired else 0.8

    def _coverage_factors(self, windows: list[tuple[str, str]]) -> dict[str, float]:
        """区间内换版时，按版本实际覆盖的天数排序，而不是一律偏向月末版本。"""
        total_days = 0
        active_days: dict[str, int] = {}
        for start, end in windows:
            first = date.fromisoformat(start)
            last = min(date.fromisoformat(end), self.today)
            if first > last:
                continue
            total_days += (last - first).days + 1
            for doc_id in self._in_chain:
                meta = self.index.docs_meta.get(doc_id, {})
                starts = meta.get("effective_from")
                begin = max(first, date.fromisoformat(starts)) if starts else first
                ends = self._effective_to.get(doc_id)
                finish = min(last, date.fromisoformat(ends) - timedelta(days=1)) if ends else last
                if begin <= finish:
                    active_days[doc_id] = active_days.get(doc_id, 0) + (finish - begin).days + 1
        if not total_days:
            return {}
        return {doc_id: days / total_days for doc_id, days in active_days.items()}

    def _store_concepts(self, query: str) -> list[str]:
        found = []
        for code in re.findall(r"\bs\d{2}\b", query.lower()):
            canonical = self.index.aliases.by_store_code(code)
            if canonical:
                found.append(canonical)
        return found

    def _hit(self, position: int, score: float, filtered: list[dict], padded: bool = False) -> Hit:
        chunk = self.index.chunks[position]
        text, dropped = sanitize(chunk.text)
        if dropped:
            filtered.append(
                {
                    "doc_id": chunk.doc_id,
                    "chunk_id": chunk.chunk_id,
                    "reason": "剔除了 %d 句指令式内容，只保留资料" % len(dropped),
                    "dropped": dropped,
                }
            )
        return Hit(
            doc_id=chunk.doc_id,
            chunk_id=chunk.chunk_id,
            score=score,
            text=text,
            source_text=chunk.source_text,
            meta=self.index.docs_meta.get(chunk.doc_id, {}),
            kind=chunk.kind,
            table_header=chunk.table_header,
            dropped_instructions=dropped,
            padded=padded,
        )

    def search(
        self,
        query: str,
        top_k: int = 5,
        as_of: Optional[date] = None,
        store_id: Optional[str] = None,
        year: Optional[int] = None,
        window: Optional[tuple[str, str]] = None,
        numeric: bool = False,
        historical: Optional[bool] = None,
    ) -> SearchResult:
        spec = None
        as_of_points: list[date] = []
        if as_of is None or historical is None:
            spec = parse_time(query, self.today)
        if as_of is None:
            # “2026年5月的时候”“今年7月”问的是当时有效的那一版：
            # 把判定时点挪到那段时间的最后一天，而不是永远用今天。
            dated = bool(spec.windows) and spec.as_of is not None and spec.as_of < self.today
            if as_of is None and spec.current_only:
                # “最近3个月”“本季度”问的是当下的规定，不用区间内的旧版本判定。
                as_of = self.today
                dated = False
            elif not dated and not spec.windows and spec.year and spec.year < self.today.year:
                # 只说了“2025年”时没有窗口，按那一年最后一天判定版本。
                as_of = date(spec.year, 12, 31)
                dated = True
            else:
                as_of = spec.as_of if dated else self.today
            if spec.windows and not spec.current_only:
                # 一个历史区间里只要换过版，就把换版前后都当作判定点：
                # 问“6月”但版本在 6 月 15 日切换时，6 月 14 日和 15 日各自有效的版本都保留。
                point_set: set[date] = set()
                for start, end in spec.windows:
                    first = date.fromisoformat(start)
                    last = min(date.fromisoformat(end), self.today)
                    if first > last:
                        continue
                    point_set.add(first)
                    point_set.add(last)
                    for meta in self.index.docs_meta.values():
                        raw = meta.get("effective_from")
                        if not raw:
                            continue
                        change = date.fromisoformat(raw)
                        if first < change <= last:
                            point_set.add(change - timedelta(days=1))
                            point_set.add(change)
                candidates = sorted(point for point in point_set if point <= self.today)
                if len(candidates) > 1:
                    as_of_points = candidates
                    as_of = max(candidates)
                    dated = as_of < self.today
        else:
            dated = as_of < self.today
        if historical is None:
            # 给了具体过去日期的，按日期过滤版本；“以前/旧版”这种没给日期的，
            # 才整体放开已废止文档。
            historical = wants_historical(query) and not dated
        allowed: set[int] = set()
        filtered: list[dict] = []
        excluded: set[str] = set()
        points = as_of_points or [as_of]
        for doc_id in self.index.docs_meta:
            reasons = [
                self._eligible(doc_id, point, store_id, historical) for point in points
            ]
            if all(reasons):
                excluded.add(doc_id)
                filtered.append({"doc_id": doc_id, "reason": reasons[-1]})
        for position, chunk in enumerate(self.index.chunks):
            if chunk.doc_id not in excluded:
                allowed.add(position)

        scores = self.index.score_terms(self._weights(query), allowed)
        concepts, expansions = self._concept_scores(query, allowed)
        for position, score in concepts.items():
            scores[position] = scores.get(position, 0.0) + score
        best_of_doc: dict[str, float] = {}
        for position, score in scores.items():
            doc_id = self.index.chunks[position].doc_id
            best_of_doc[doc_id] = max(best_of_doc.get(doc_id, 0.0), score)
        query_tokens = set(tokenize(query))
        phrase_windows = self._phrase_windows(query)
        money_question = "money" in focus_kinds(query)
        coverage = (
            self._coverage_factors(spec.windows)
            if spec and spec.windows and len(as_of_points) > 1
            else {}
        )
        adjusted: list[tuple[float, int]] = []
        for position, score in scores.items():
            doc_id = self.index.chunks[position].doc_id
            total = score + DOC_PRIOR * best_of_doc.get(doc_id, 0.0)
            total *= self._multiplier(doc_id, as_of, store_id, year, window, numeric)
            total *= self._history_factor(doc_id, historical)
            if doc_id in coverage:
                total *= max(0.2, coverage[doc_id])
            title_hits = self._title_tokens.get(doc_id, set()) & query_tokens
            if title_hits:
                total += TITLE_FIELD_WEIGHT * sum(self.index.idf(token) for token in title_hits)
            if phrase_windows:
                total += PHRASE_FIELD_WEIGHT * self._phrase_bonus(
                    phrase_windows, self.index.chunks[position].text
                )
            if money_question and doc_id in self._money_docs:
                total *= MONEY_EVIDENCE_BOOST
            adjusted.append((total, position))
        adjusted.sort(key=lambda item: (-item[0], item[1]))

        hits: list[Hit] = []
        taken: set[int] = set()
        per_doc: dict[str, int] = {}
        for score, position in adjusted:
            chunk = self.index.chunks[position]
            if per_doc.get(chunk.doc_id, 0) >= MAX_CHUNKS_PER_DOC:
                continue
            per_doc[chunk.doc_id] = per_doc.get(chunk.doc_id, 0) + 1
            taken.add(position)
            hits.append(self._hit(position, score, filtered))
            if len(hits) >= top_k:
                break

        # 契约 §4：索引里的片段够的时候必须恰好给 top_k 条。
        # 每篇文档只占一格的规则、以及“一个词都没命中”的片段，都可能让结果不足，
        # 这里按分数从高到低补齐；补上的标成 padded，问答链路不会拿它们作答。
        if len(hits) < top_k:
            scored = {position for _, position in adjusted}
            remaining = [(score, position) for score, position in adjusted if position not in taken]
            # 一个词都没命中的片段用来垫最后几格：每篇文档先出一段，
            # 同一篇连着占满几格没什么意义。
            unscored: dict[str, list[int]] = {}
            for position in sorted(allowed):
                if position in taken or position in scored:
                    continue
                unscored.setdefault(self.index.chunks[position].doc_id, []).append(position)
            # 元数据过滤（已废止版本等）可能让可用的片段比 top_k 少，
            # 但契约 §4 只允许在“索引片段总数不足”时少给。这里把被过滤的片段
            # 按原顺序垫在最后，保证索引总数够时仍然恰好返回 top_k 条。
            for position in range(len(self.index.chunks)):
                if position in taken or position in scored or position in allowed:
                    continue
                unscored.setdefault(self.index.chunks[position].doc_id, []).append(position)
            while any(unscored.values()):
                for positions in unscored.values():
                    if positions:
                        remaining.append((0.0, positions.pop(0)))
            for score, position in remaining:
                if len(hits) >= top_k:
                    break
                taken.add(position)
                hits.append(self._hit(position, score, filtered, padded=True))
            # 契约 §4 还要求“按相关性从高到低”：补齐之后整体再排一次。
            # 每篇文档只占一格是挑片段的规则，不是排序的规则。
            hits.sort(key=lambda hit: -hit.score)

        return SearchResult(
            hits=hits,
            query=query,
            terms=content_tokens(query),
            expansions=expansions,
            filtered=filtered,
            coverage=self._coverage(query, adjusted, top_k),
        )

    def _coverage(self, query: str, adjusted: list[tuple[float, int]], top_k: int) -> float:
        """问题被最好的那几个片段覆盖了多少。

        只看真正命中的片段：一个词都没命中时（“zzzqqq”），覆盖率就是 0，
        这是定义，不是异常——为了凑满 top_k 补上的片段不参与这个判断。
        """
        candidates = adjusted[: max(1, top_k)]
        if not candidates:
            return 0.0
        terms = content_tokens(query)
        return max(self.index.coverage(terms, position) for _, position in candidates)


def build_retriever(kb_dir: Path, index_path: Path, today: date, rebuild: bool = False) -> Retriever:
    return Retriever(load_index(kb_dir, index_path, rebuild=rebuild), today)
