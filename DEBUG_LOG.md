# DEBUG_LOG（第一轮）

## 结果概览

| 阶段 | 公开评测 |
|---|---|
| 修复前 | 7.00 / 22.00（31.8%） |
| 修复后 | 22.00 / 22.00（100%） |

初始失败分布：metrics 3/6，retrieval 5/15，health 0/1。
第一轮查出的问题彼此遮挡：只修清洗时检索分不动，只修分词时健康检查仍是错的。

服务口径以知识库 `KB-001`《指标口径手册 v3》为准。验证用的期望值用独立脚本按 KB-001 重算过一遍，未写进服务代码。

---

## 问题 1：重复行按 `order_id` 判重，合法多行订单被删

| 项 | 内容 |
|---|---|
| 现象 | 公开题 M01、M02、M03、M06 全部不对，`valid_sales_rows` 是 17839，期望 18168；`/api/data_quality` 里重复行被剔除 429 条。 |
| 假设 | 一开始怀疑是日期解析方向或金额清洗把行删多了。逐项核对剔除原因后，日期、空金额、脏外键的数量都与期望一致，只有重复行数量异常：429 条远大于数据里真正完全重复的行数。 |
| 验证 | 用独立脚本按七字段完整元组判重，得到重复行 100 条、保留 18168 行，正好等于期望。再抽同一 `order_id` 的多行样本，确认它们只是商品不同。 |
| 根因 | `starter/kbqa/cleaning.py` 第 142 行附近：`if order_id in seen` / `seen.add(order_id)`。代码算出了七字段的 `key`，却只用 `order_id` 判重，把“一张订单点多个商品”的合法行当成重复行删掉。与 KB-001 §3.6 相反。 |
| 修复 | commit `c5c05fb`：改为 `if key in seen` / `seen.add(key)`。 |
| 回归测试 | `tests/test_metrics_regression.py::test_cleaning_keeps_multiline_orders_and_drops_only_exact_duplicates`。修复前在原代码上跑：`assert 2 == 1`（重复行数被算成 2）。同一用例还覆盖 `¥` 金额、`DD-MM-YYYY` 日期、大小写/空格外键。 |

## 问题 2：汇总指标口径与 KB-001 §4 不一致

| 项 | 内容 |
|---|---|
| 现象 | 修完问题 1 之前 M01/M02/M03 仍为 0；`/api/metrics/summary` 的 `refund_amount` 永远是 0，`orders` 明显偏大，`net_revenue` 偏小。 |
| 假设 | 最初以为只影响月度汇总，日表是对的；验证后发现日表当前确实把退款算进了净额，日表失败主要来自上游清洗少行，但汇总的 SQL 本身另有一套错口径。 |
| 验证 | 直接调用 `DataTools.query_metrics` 对比：原实现 `WHERE is_refund = 0`，退款行整行排除；`refund_amount` 硬编码 `0`；`orders` 用 `COUNT(*)` 数明细行；`aov` 分母用的是行数。按 KB-001 改成“净额含退款、退款取绝对值、订单数 `COUNT(DISTINCT order_id)`、销量销售减退款”后，M01–M06 的数值全部对上。 |
| 根因 | `starter/kbqa/tools.py` 第 87–114 行 `query_metrics`：WHERE 条件排除退款行，第二列写死 0，订单数用 `COUNT(*)`。 |
| 修复 | commit `c5c05fb`：汇总 SQL 改为一次扫描算出销售+退款净额、退款绝对值、销售行不同订单数、销售减退款销量；客单价分母改为有效订单数。 |
| 回归测试 | `tests/test_metrics_regression.py::test_summary_uses_refunds_and_distinct_orders`、`test_summary_parses_day_first_dates`、`test_daily_keeps_every_day_and_nets_refunds`。修复前：`assert 40.0 == 45.0`、日表 `net_revenue 40.0 != 60.0`。 |

## 问题 3：只索引 `.md`，txt/html 文档全部丢失

| 项 | 内容 |
|---|---|
| 现象 | `make rebuild` 输出“索引完成：25 篇文档”，但知识库有 35 份带编号的文档；R03（KB-062，.txt）、R05（KB-061，.html）、R04（KB-022，.txt）全错。交接文档却写着三种格式都支持。 |
| 假设 | 先怀疑 txt/html 读取失败或编码问题（KB-062 是旧系统导出）。查 `load_knowledge_base` 的过滤条件后发现文件在进入解析器之前就被后缀白名单挡掉了。 |
| 验证 | 统计知识库各后缀：`.md` 25 个、`.txt` 4 个、`.html` 1 个，合计 35。把白名单补上 `.txt/.html/.htm` 后，重建输出 35 篇文档；KB-062 的 GB18030 解码分支本来就没问题。 |
| 根因 | `starter/kbqa/loader.py` 第 13 行：`SUPPORTED_SUFFIXES = {".md", ".markdown"}`，与 `knowledge_base/README.md` 的格式说明和交接文档矛盾。 |
| 修复 | commit `b6fa237`：加入 `.txt`、`.html`、`.htm`。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_loader_reads_md_txt_and_html`。修复前：`{'KB-100'} == {'KB-100', 'KB-101', 'KB-102'}` 失败，txt/html 一份都没加载。 |

## 问题 4：建索引按 `doc_id` 去重，每篇文档只剩最后一块

| 项 | 内容 |
|---|---|
| 现象 | 重建日志显示“35 篇文档，25 个片段”——文档数增长后片段数几乎没变；有些明明存在的段落就是搜不到。交接文档说命中率 95%，但评测里大量题目的第一条不是正确文档。 |
| 假设 | 先以为是切块器把长文吞了。直接打印 `chunk_document()` 的返回，单篇能切出多块；再看 `build_index`，发现切完以后又被按 `doc_id` 建字典 `{chunk.doc_id: chunk}`，每篇只剩最后一块。 |
| 验证 | 原代码：一篇含 4 个章节的文档 `len(index.chunks_of(doc_id)) == 1`；改为直接使用 `chunk_documents()` 后为 4，全库片段数从 25 变成 186。 |
| 根因 | `starter/kbqa/index.py` 第 161 行：`chunks = list({chunk.doc_id: chunk for chunk in chunk_documents(documents)}.values())`。 |
| 修复 | commit `b6fa237`：`chunks = chunk_documents(documents)`，并升级 `INDEX_VERSION`。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_index_keeps_all_chunks_of_a_document`。修复前：`assert 1 == 3`（文档数）且单篇只有一块。 |

## 问题 5：中文按空白分词，整句变成一个 token

| 项 | 内容 |
|---|---|
| 现象 | 修完格式和切块后，中文题仍然大面积不中；`/api/retrieve` 返回的 `text` 看起来相关，但分数为 0，只是被“凑满 top_k”补进来的。 |
| 假设 | 起初怀疑 BM25 参数或过滤规则过严，甚至怀疑是别名表把答案压掉了。打印查询词后确认：`tokenize("外卖订单多久内可以退款")` 返回一个完整字符串，因为实现是 `text.split()`，中文没有空格，索引里同样每句一个 token，永远不可能匹配。 |
| 验证 | 单测直接断言 `tokenize()` 的结果：原实现输出 `['外卖订单多久内可以退款']`，覆盖率 0；改为中文二元组后输出 `外卖/卖订/订单/单多/…/退款`。同时确认英文数字仍按词切，`S03`、`P21`、`Salmon` 不受影响。 |
| 根因 | `starter/kbqa/tokenizer.py` 第 20–22 行：`return normalise(text).split()`。 |
| 修复 | commit `b6fa237`：英文数字按词切，连续中文按二元组切（单字保留单字），并升级 `TOKENIZER_VERSION`。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_chinese_is_tokenized_into_bigrams`、`test_retrieve_ranks_the_right_document`。修复前：`'外卖' not in ['外卖订单多久内可以退款']`，检索结果只有 1 条（索引也只有 1 块）且分数 0。 |

## 问题 6：`/api/health` 的 `kb_docs` 数的是文件数

| 项 | 内容 |
|---|---|
| 现象 | N01 失败。健康检查返回 36（含 `knowledge_base/README.md`），契约要求 35；修复前因为只索引 md，这个值又是 25 左右，和片段数一起误导了对检索范围的判断。 |
| 假设 | 先怀疑是副本或隐藏文件。列出目录后确认只有 `README.md` 一个无编号说明文件；契约 §1 明确说“实际进入索引的文档数，不数没有编号的目录说明文件”。 |
| 验证 | `load_knowledge_base` 返回 35 篇；`len(index.docs_meta)` 为 35；原实现 `rglob("*")` 数文件为 36。 |
| 根因 | `starter/kbqa/service.py` 第 70 行：`sum(1 for path in self.settings.kb_dir.rglob("*") if path.is_file())`。 |
| 修复 | commit `b6fa237`：改为 `len(self.index.docs_meta)`。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_health_counts_indexed_documents_only`。修复前：`assert 4 == 3`（把 README 也数进去了）。 |

## 问题 7：索引缓存感知不到知识库变化

| 项 | 内容 |
|---|---|
| 现象 | 仓库里提交了 `starter/.cache/index.json`；交接文档说 clone 下来直接读缓存。但契约要求换知识库后重建必须生效。检查 `content_key()` 发现它只哈希三个版本号，不含任何文档内容；`rebuild.py` 也只是 `load_index()`，缓存键一致就直接复用。 |
| 假设 | 先以为 `make rebuild` 会强制重建。读 `rebuild.py` 后确认它没有传 `rebuild=True`；再读 `load_index` 的命中条件，确认即使强制重建，旧缓存键也不会因文档变化而失效，下一次启动仍可能读回旧索引。 |
| 验证 | 回归用例先建缓存，再修改一篇文档，调用 `load_index(rebuild=False)`：原实现仍返回旧内容；把文件路径与内容加入缓存键后，键值变化并触发重建。 |
| 根因 | `starter/kbqa/index.py` 第 23–27 行 `content_key` 只拼版本号；`starter/kbqa/rebuild.py` 第 22 行没有强制重建；`.cache/index.json` 还被提交进仓库。 |
| 修复 | commit `b6fa237`：`content_key` 哈希知识库文件相对路径与字节内容，`rebuild` 传 `rebuild=True`；commit `c5c05fb` 停止跟踪旧的 `.cache/index.json`；commit `a65943e` 把 `.cache/` 加入 `.gitignore`。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_content_key_changes_when_knowledge_base_changes`、`test_cached_index_is_invalidated_by_content_change`。修复前：两个用例分别因键值相同、读回旧内容而失败。 |

---

## 附加检查：元数据过滤后凑不满 `top_k`

| 项 | 内容 |
|---|---|
| 现象 | 提交后自查四接口时，`POST /api/retrieve` 用 `top_k=500` 只返回 167 条，而索引共有 186 个片段。契约允许少给的条件只有“索引片段总数不足 top_k”，这里总数 186 < 500 虽然成立，但同一问题在 `top_k=180`（小于 186）时也会少给，属于实现漏洞。 |
| 假设 | 不是打分或排序问题，而是补足逻辑只在“未被元数据过滤”的片段里找；已废止版本、未来版本被 `_eligible` 排除后，可用池比索引总数小。 |
| 验证 | 构造“旧版被新版取代”的两篇文档，索引共 6 块、过滤后可用的只有 3 块，请求 `top_k=6` 时修复前只返回 3 条；把被过滤的片段也作为最后兜底后返回 6 条。 |
| 根因 | `starter/kbqa/retriever.py` 补足 `top_k` 时只遍历 `allowed` 集合，没有覆盖被元数据过滤掉的片段。 |
| 修复 | commit `fa73e6f`：补足阶段先用在场的片段，仍不够时再按原顺序用被过滤的片段垫底，保证索引总数足够时恰好返回 `top_k` 条。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_retrieve_still_returns_top_k_when_metadata_filter_excludes_docs`。修复前返回 3 条，期望 6 条。 |

## 首条命中率优化

| 项 | 内容 |
|---|---|
| 现象 | 公开检索题的首条命中率只有 12/15（80%）：R01 正确文档排第 2、R03 排第 2、R04 排第 5。总分仍是 22/22，但回答链路拿到的第一段经常不是答案。 |
| 假设 | 分别看分数：R01 是长政策段落靠零散二元组堆分，压过了标题和连续短语都更精确的 KB-013；R03 的 KB-062 标题被读成“合味餐饮…OA 公文系统 导出文件”，标题信号完全丢失；R04 的英文邮件只靠别名命中，真正写 `CNY 8,600` 的段落没有中文词，而写着“详见供应商邮件 KB-022”的通知反而分更高。 |
| 验证 | 用独立脚本复算每个候选文档的 BM25、文档先验、标题重合、4 字片段命中和金额证据，逐项开关后对比排名；确认单一信号只能修好一到两题，三个信号叠加后 15 题全部第一。 |
| 根因 | `starter/kbqa/retriever.py` 只有 BM25 + 文档级先验，没有字段权重和答案形态信号；`starter/kbqa/loader.py` 的 `_title_from_body` 在遇到“标题：”之前就先返回了第一行，旧 OA 导出的系统抬头被当成标题。 |
| 修复 | commit `7e75ed5`：标题命中的查询词按 IDF 加分（`TITLE_FIELD_WEIGHT=1.0`）；查询里连续 4 字的片段原样出现时加分（`PHRASE_FIELD_WEIGHT=0.2`）；问金额时，含有明确金额的文档乘 `2.5`；标题提取改为先找“标题：”，再找 `Subject:`，最后才用第一行。`INDEX_VERSION` 升到 `bm25-5`，避免旧缓存复用旧标题。 |
| 回归测试 | `test_legacy_oa_export_uses_title_line`、`test_money_question_prefers_document_with_amount` 在上一提交 `fa73e6f` 上都是红的；`test_precise_phrase_and_title_outrank_long_decoy` 作为组合信号的守卫。 |
| 结果 | TOP1 从 12/15 提升到 15/15，TOP3/TOP5 均为 100%；公开评测仍为 22/22。 |

## 第二轮：文档编号与历史版本

### 问题 1：文件头 doc_id 覆盖了文件名编号

| 项 | 内容 |
|---|---|
| 现象 | 第二轮反馈：知识库里有一份文件名以 `KB-074` 开头的通知，文件头写的是 `doc_id: KB-047`；检索命中它时，服务返回的 `doc_id` 是 `KB-047`，按契约应为 `KB-074`。 |
| 假设 | 第一轮所有样本的文件名编号和 YAML 头都一致，所以没暴露。先怀疑是索引缓存复用了旧编号；用最小知识库重建后仍然返回 `KB-047`，排除缓存，问题在加载阶段。 |
| 验证 | 构造 `KB-074_退款通知.md`，文件头故意写 `doc_id: KB-047`，正文写退款期限。修复前 `load_knowledge_base` 返回的文档编号是 `KB-047`，检索 top1 的 `doc_id` 也是 `KB-047`；回归测试报 `AssertionError: assert 'KB-047' == 'KB-074'`。 |
| 根因 | `starter/kbqa/loader.py` 的 `load_document` 写成 `doc_id = meta.get("doc_id") or 文件名编号`，YAML 头优先级更高；契约 §0 规定 `doc_id` 指文件名开头的编号。 |
| 修复 | commit `dc9458f`：文件名编号优先，只有文件名没有编号时才回退到 YAML 头；两者不一致时写入告警。`INDEX_VERSION` 升到 `bm25-6`，强制按新编号重建。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_filename_doc_id_wins_over_front_matter`。在上一提交 `968af6c` 上红，实际得到 `KB-047`；修复后文档编号和检索结果都是 `KB-074`。 |

### 问题 2：问过去某个时间的规定，没有返回当时有效的版本

| 项 | 内容 |
|---|---|
| 现象 | 第二轮反馈的三个例子：问 2026 年 5 月的退款期限，前 5 条应有 `KB-012`；问 2026 年 6 月的充值赠送，前 5 条应有 `KB-010`；如果退款政策再出新版、`KB-013` 改为已废止，问今年 7 月时前 5 条应有 `KB-013`。服务默认按“今天”过滤，旧版被当成已废止排除。 |
| 假设 | `/api/retrieve` 没有走规划器，`Retriever.search` 默认 `as_of = today`；`historical` 只认“以前/旧版”这类词，没有识别“2026年5月”“今年7月”这种明确日期。先造一条三版本链，排除是排序或别名问题。 |
| 验证 | 构造 `KB-500`（2025-01-01 生效，被 `KB-501` 取代）、`KB-501`（2026-06-15 生效，被 `KB-502` 取代）、`KB-502`（2026-08-01 生效）。问“2026年5月……”时修复前 top1 是 `KB-502`，回归测试报 `AssertionError: assert 'KB-502' == 'KB-500'`；修复后 5 月命中 `KB-500`、7 月命中 `KB-501`、“现在”命中 `KB-502`。在真实知识库上复核：5 月退款题 top1 为 `KB-012`，6 月充值题 `KB-010` 在前 5，7 月退款题 top1 为 `KB-013`。 |
| 根因 | `starter/kbqa/retriever.py` 的 `search` 在调用方没给 `as_of` 时直接使用 `self.today`，并且只在问句出现“以前/旧版”时才放开已废止文档；没有用已有的 `timeparse.parse_time` 把具体过去日期转成判定时点，导致 `_eligible` 按今天把当时有效的旧版过滤掉。 |
| 修复 | commit `dc9458f`：`/api/retrieve` 在 `as_of` 为空时调用 `parse_time(query, today)`；如果问句给了明确的过去时间窗，就把 `as_of` 设为该时间窗的最后一天，并按生效日期过滤版本（未来版本排除、当时有效的旧版放回）。只有“以前/旧版”这类没给日期的问法，才整体放开已废止文档。另补一条兜底：状态为已废止但找不到继任文档的，在当前时点排除，查历史日期时仍保留。`INDEX_VERSION` 同步升到 `bm25-6`。 |
| 回归测试 | `tests/test_retrieval_regression.py::test_explicit_past_month_picks_version_effective_then`。在上一提交 `968af6c` 上红（5 月查询 top1 是 `KB-502`）；修复后 5 月、7 月、现在分别命中对应版本。 |

### 边界补充：日期解析与版本切换（自查）

按“只写年份、精确到日、未来生效、已废止但无继任、多时段、更多日期写法、错误引用”几类边界各造了一个最小知识库，确认修复前的问题：

| 边界 | 修复前 | 修复后 | 回归测试 |
|---|---|---|---|
| 只写“2025年”没有月份 | `parse_time` 没有窗口，`as_of` 仍是今天，返回现行版 `KB-502` | 按 `2025-12-31` 判定，返回当时有效的 `KB-500` | `test_explicit_past_month_picks_version_effective_then` 中的 `year_only` |
| 过去日期 + 一篇很晚才生效的独立文档 | 未来文档进入 `ranked`，5 月查询 top1 是 `KB-503` | 过去时点排除所有 `effective_from > as_of` 的文档，top1 回到 `KB-500` | `test_future_document_is_excluded_when_asking_a_past_date` |
| 已废止但没有写继任文档 | 历史问法仍按 0.8 降权 | 状态为已废止也视为历史版本，按 1.6 加权 | `test_retired_document_without_successor_counts_as_history` |
| 换版当天（6 月 14 日 vs 6 月 15 日） | 边界判断本身正确 | 6 月 14 日命中旧版 `KB-500`，6 月 15 日命中新版 `KB-501` | 同上的 `before_switch` / `switch_day` |
| 一句话问两个历史时段（5 月和 7 月） | 只按最后一个窗口判定，`ranked` 只有 `KB-501` | 对每个历史窗口分别判断，两个时点有效的版本都保留 | 同上的 `both` |
| 短横线月份 `2026-05` | 没有解析，`as_of` 仍是今天 | 识别为 2026 年 5 月，按 5 月 31 日判定 | `test_additional_date_formats_resolve_as_of` |
| 斜杠月份 `2026/05` | 没有解析 | 同样识别为 2026 年 5 月 | 同上 |
| 月内换版（6 月 15 日切版，问“6 月”） | 只保留月末生效的 `KB-501` | 6 月初和月末两个判定点都保留，`KB-500` 与 `KB-501` 都进候选 | `test_explicit_past_month_picks_version_effective_then` 中的 `mid_june` |
| 多个纯年份（`2025年和2026年`） | 只取第一个年份 | 每个年份展开成整年，跨年版本都进入候选 | 同上的 `multi_year` |
| 单个年份内换版（`2025年`，7 月 1 日切版） | 只保留年末生效的 `KB-601` | 整年展开后，年初和年末两个判定点都保留，`KB-600` 与 `KB-601` 都进候选 | `test_single_past_year_keeps_versions_changed_during_year` |
| 同句不同年份的月份（`2025年5月和2026年7月`） | 两个月份都按第一个年份解析成 2025 | 每个“X月”用它前面最近的年份，分别得到 2025-05 和 2026-07 | `test_each_month_uses_its_own_year` |
| 跨年范围（`2025年12月31日到2026年1月1日`、`2025年5月到2026年6月`） | 开始和结束都按第一个年份，范围会缩成同一年 | 结束年份单独解析，跨年范围保持正确；`12月到1月` 自动跨到下一年 | `test_cross_year_ranges_use_the_end_year` |
| 年度粒度（`2025年初/年底/年中`、`2025年第一季度`、`2025年Q4`） | 都退化成整年，`as_of` 落在 12 月 31 日 | 分别落到 1 月 1 日、12 月 31 日、7 月 1 日和季度末 | `test_year_edges_and_quarters_are_not_whole_years` |
| `2025年前半年/后半年` | 只认“上半年/下半年”，“前/后半年”退化成整年 | 前半年落 1–6 月，后半年落 7–12 月 | 同上 |
| `2024年和2025年以前` | 多年份展开把 2025 也加进来，`as_of` 落在 2025-12-31 | 方向性年份优先，2025 以前只保留 2024 | `test_multi_year_before_and_after_use_the_years_correctly` |
| `2024年和2025年以后` | 额外展开 2024 整年 | 只保留 2025-01-01 到今天 | 同上 |
| `2025年前3个月` | 被“年以前”规则截成 2024 整年 | 识别为 2025 年 1–3 月 | `test_year_edges_and_quarters_are_not_whole_years` |
| `6月28日至2日` | 结束日被夹到 6 月 2 日，范围倒置 | 自动跨到下个月，得到 6 月 28 日到 7 月 2 日 | `test_cross_month_day_range_wraps_to_next_month` |
| `2025年5月到今年6月` | 拆成两个独立月份，中间区间丢失 | 识别为连续区间 2025-05-01 到 2026-06-30 | `test_cross_year_month_range_with_relative_end_year` |
| 只写“5号”不写月份 | 解析不出任何窗口 | 按当前月份补全为 `2026-09-05` | `test_day_only_uses_current_month` |
| `2025年5月以后`、`5月到现在` | `以后` 被当成未来，返回明天起的一个月 | 从该月 1 日到今天的区间，不再标记为未来 | `test_directional_month_runs_until_today` |
| `2025年5月以前`、`5月以前` | 仍按整个 5 月处理，`as_of` 落在 5 月 31 日 | 按本年 1 月 1 日到 4 月 30 日处理，`as_of` 落在 4 月 30 日 | `test_backward_month_and_forward_year_direction` |
| `2025年以后` | 仍按整个 2025 年处理，`as_of` 落在 12 月 31 日 | 从 2025 年 1 月 1 日到今天 | 同上 |
| `2025年以前` | 仍按整个 2025 年处理 | 按上一年 2024 整年判定，`as_of` 落在 2024-12-31 | 同上 |
| `5月份以后`、`5月份以前` | 只识别“5月”，带“份”时退化成整月 | 月份后的“份”可选，方向性区间仍然生效 | `test_backward_month_and_forward_year_direction` |
| 月内换版的排序 | 两个版本都保留，但排序偏向月末生效的那一版 | 按版本在区间内实际有效的天数排序，覆盖更长的版本优先 | `test_month_switch_coverage_prefers_the_longer_active_version` |
| 错误头编号与真实编号撞号 | 静默保留真实编号，`superseded_by` 的歧义没有提示 | 文件名编号优先；冲突写入 warning，引用保留真实文档并明确标注歧义 | `test_doc_id_collision_is_reported_and_keeps_real_reference` |
| `2025年和2026年5月` | 只保留 2026 年 5 月，2025 整年丢失 | 2025 展开成整年，2026 年 5 月单独保留 | `test_standalone_year_with_month_is_kept` |
| 完整日期加整月（`2026年5月1日和6月`） | 第二个整月被跳过 | 两个月份都保留 | `test_full_date_and_whole_month_in_same_sentence_are_both_kept` |
| 日期范围 `6月18日至20日` | 先按单日抠掉 `6月18日`，范围丢失或扩成整月 | 先解析范围，得到 6 月 18 日至 20 日，按 20 日判定 | `test_day_range_is_not_expanded_to_whole_month` |
| 同句 `2026年6月18日和6月20日` | 只保留第一个完整日期 | 两个日期都保留，按 20 日判定 | `test_full_date_and_day_date_in_same_sentence_are_both_kept` |
| `2025年上半年` / `2025年下半年` | 没有解析 | 分别按 6 月 30 日、12 月 31 日判定 | 同上 |
| `5月初` / `5月中` / `5月底` | 当成整月，统一按月末 | 分别按 5 月 1 日、15 日、31 日判定 | 同上 |
| 其他文档的 `superseded_by` 写错成文件头编号 `KB-047` | 版本链断裂，旧版仍会出现在“现在”的候选里 | 错编号没有对应真实文档时，映射回文件名编号 `KB-074` | `test_superseded_by_wrong_header_id_is_remapped` |
| 相对起始年份的范围（`去年5月到今年6月`） | 起始年份被后面的“今年”覆盖，区间起点落到 2026-05-01，起始年份丢失 | 起止年份各自解析，区间为 2025-05-01 到 2026-06-30 | `test_cross_year_month_range_with_relative_end_year` 中的相对年份断言 |
| 相对年份的整年与季度（`前年`、`本季度`、`上个季度`、`上上个月`） | `前年` 没有窗口；`本季度/上个季度` 没有解析，退化成今天；`上上个月` 被当成“上个月” | `前年` 展开整年；`本季度/上季度` 按自然季度切；`上上个月` 取上上月整月 | `test_relative_year_quarter_and_previous_month` |
| 最近/过去 N 个时间单位（`最近3个月`、`过去30天`、`近两周`、`近半年`） | 只认“最近”整体时段，`whole_period=True`，没有具体区间 | 从今天往回数，终点固定为今天；中文“两”也识别 | `test_recent_duration_windows_end_today` |
| 旬（`2025年5月上旬`、`5月下旬`） | 只认月初/月中/月底，旬退化成整月 | 上旬 1–10 日、中旬 11–20 日、下旬 21 日到月末 | `test_xun_and_short_month_range` |
| 省略起始“月”的月份范围（`2025年1至3月`、`2025年1-3月`） | 只识别结束月份的“3月”，起始的 1–2 月丢失 | 识别为 2025-01-01 到 2025-03-31；`12月到1月` 跨到下一年 | `test_xun_and_short_month_range` |
| 点分日期与中文数字年份（`2025.5.5`、`2025.5`、`二〇二五年5月`） | 点分日期与“二〇二五”都不识别，读成今天 | 先规整成 `2025-5-5`、`2025-5`、`2025年5月`，再走原有解析 | `test_dotted_and_chinese_numeral_dates` |
| 年份/月/日之后的方向性区间（`2025年至今`、`2025年5月1日以后/以前`、`2025年5月底至今`、`2025年底至今`） | “至今”不被 `2025年` 的“年以后”规则识别；`5月1日以后` 只取当天；`月底/年底+至今` 只取节点当天 | `2025年至今` 到 2025-01-01 至今天；`5月1日以后` 从当天到今天；`以前` 为本年年初到前一天；月底/年底节点同样延伸到今天 | `test_year_to_now_and_month_day_direction` |
| “上上个月”的版本判定 | `上上个月` 与“上个月”共用窗口，查历史版本时落到上月版本 | 上上个月单独成窗；在三版本链上问“上上个月”，top1 为当时有效的 `KB-501` | `test_previous_previous_month_picks_version_then` |

修复 commit：`8dfb7fd`（年份、未来文档、无继任文档）、`74dbbdc`（多时段、日期写法、错误引用映射）、`0537dfb`（日期范围优先）、`eb738f2`（同句多个日期）、`63b8f41`（月内换版、多年份、斜杠月份、完整日期加整月）、`51b155c`（单年内换版）、`1db166a`（每个月份使用最近年份）、`77bd39c`（跨年范围）、`05507a7`（年度粒度、方向性区间、纯日号）、`48410ae`（月以前、年以后）、`8356140`（月份后缀）、`fe894eb`（年以前）、`e478be0`（月内换版排序、编号冲突）、`24cb70a`（前半年/后半年）、`3ecb158`（多年份方向、前 N 个月、跨月跨年区间）、`cdc75c0`（相对起始年份的跨年月份范围）、`616d1a1`（相对季度、最近区间、旬、点分日期与方向性节点）、`a434363`（前年粒度、上上季度、ISO 区间、端点旬、裸前后、当前版本判定）、`ef1672b`（相对年份的至今/前 N 个月/多年度组合）、`b2d4874`（统一清理查询空白字符）、`42f239f`（季度区间、周粒度、反向节点、区间结束日）、`330884b`（按年第 N 周、H1/H2）、`0a3d2d5`（H1 到 H2 半年区间）、`1f114ea`（反向半年区间跨年）。本轮把此前“未枚举”的口语化时间写法补齐；仍未枚举的新写法不在保证范围内。

### 第三轮：系统化边界审计（自查）

用一个临时目录里的独立脚本（不进仓库）把 91 条时间写法和 25 条版本切换问法逐条对照期望值，查出并修复了下列问题。修复后这 116 条全部一致。

| 边界 | 修复前 | 修复后 | 回归测试 |
|---|---|---|---|
| `前年上半年`、`前年年底`、`前年年初` | 只识别“今年/去年”的年份，`前年` 没进全局年份，退化成 2026 年 | 全局年份识别补上 `前年`，得到 2024 年对应区间/节点 | `test_relative_pre_year_quarter_and_narrowing` |
| `上上季度` | `上上季度` 里含有“上季”子串，被当成 `上个季度`，返回 Q2 | 先匹配“上上季度”，返回 Q1（跨年时正确回退到上一年 Q3） | 同上 |
| `下个季度` | 没有解析，落到今天，可能拿现行文档回答未来问题 | 标记为未来区间（明天到下一季度末），`spec.future=True` | 同上 |
| `2025-05-01到2025-06-01` | 两端完整日期没有合成区间，只有两个单日判定点 | 识别为 2025-05-01 到 2025-06-01 的连续区间 | `test_iso_and_edge_month_ranges` |
| `5月到6月底`、`5月初到6月底`、`5月上旬到6月中旬` | 只识别两端都是整月的范围，带旬/初/中/底的端点会漏掉起始段 | 区间端点支持初/中/底/末/上旬/中旬/下旬，并自动跨年 | 同上 |
| `本月上旬`、`上个月下旬`、`上个月底`、`本季度末` | 只取整月/整季，旬和月底信息被丢掉 | 相对月份/季度按后面的旬、初、中、底收窄 | `test_relative_pre_year_quarter_and_narrowing` |
| `5月前`、`5月后`、`2025年后`、`5月1日后`、`5月1日前`、`5月中旬至今` | 只认“以前/以后”，裸“前/后”退化成整月或整年 | 裸“前/后”按方向性区间处理；“5月中旬至今”按中旬起点到今天 | `test_bare_after_and_before_are_directional` |
| 区间问法的当前版本（`最近3个月`、`本季度`、`2025年5月以后`、`2025年至今`） | 把区间内所有换版点都当判定点，已废止的上一版可能排第一 | 这类“开放到今天”的问法只按今天判定生效版本，上一版不再占首条 | `test_previous_previous_month_picks_version_then` 中的 `recent` 断言 |
| `前年年底` 问版本 | 误判成 2026 年，返回今天有效的 `KB-502` | 按 2024-12-31 判定，版本链尚未建立时 `ranked` 为空 | `test_previous_previous_month_picks_version_then` 中的 `before_chain` 断言 |
| `前年至今`、`前年以后`、`去年至今`、`今年至今` | 年份方向规则只认四位年份；“前年以后”还被当成未来窗口 | 相对年份也支持 至今/以后，得到该年 1 月 1 日到今天 | `test_relative_year_scoped_ranges_and_multi_year` |
| `前年前3个月`、`今年前3个月` | “年前 N 个月”只认四位年份，退化成整年 | 相对年份同样得到该年 1–3 月 | 同上 |
| `去年和前年`、`前年和去年` | 只展开一个相对年份，另一个丢失 | 多个相对年份各自展开整年，重复年份去重 | 同上 |
| `前年年底至今` | 年度节点方向只认四位年份，只取 2024-12-31 当天 | 相对年份的年初/年底节点延伸到今天 | 同上 |
| 带空格的 `前年 5 月`（半角/全角/制表符/“前 年 5 月”） | 只清理半角空格，全角空格或把“前年”拆开时会漏解析 | 解析前统一去掉所有空白字符（含 U+3000、制表符），`前年 5 月` 稳定得到 2024-05-01 至 2024-05-31，判定日为 2024-05-31 | `test_relative_year_with_spaces_and_fullwidth` |
| `2025年5月到6月30日` | 区间只吃到“6月”，残留的“30日”被当成今天月份的单日，多出 2025-09-30 窗口 | 月份区间识别可选的结束日，得到 2025-05-01 至 2025-06-30 | `test_edge_before_and_short_range_end_day` |
| `5月中旬以前`、`5月底以前`、`去年年底以前` | 只取节点当天（如 2025-05-31），没有“以前”的收口语义 | 按本年年初到节点前一天：`5月中旬以前` → 01-01 至 05-10，`5月底以前` → 01-01 至 05-30 | 同上 |
| `上周`、`本周`、`上上周`、`本年度` | 没有窗口，规划层会把它们当成整个数据区间 | 周粒度按周一至周日切；`本年度` 展开整年 | `test_quarter_ranges_and_week_windows` |
| `2025Q1`（省略“年”）与 `2025Q1到Q3`、`2025年第四季度到2026年第一季度` | 年份丢失退化成 2026；季度区间只取第一个季度，还多出两个整年窗口 | 季度支持省略“年”，季度区间按起止季度成窗并跨年 | 同上 |
| `下下周` | 与“下周”共用 +7 天窗口 | 单独识别为 +14 天 | 同上 |
| `2026年第2周`、`今年第1周` | 没有“年+周”解析，退化成整年 | 从 1 月 1 日起每 7 天一块，`2026年第2周` → 01-08 至 01-14 | `test_year_week_and_english_half_year` |
| `2025年H1`、`2025H2`、`去年H2` | 只认“上半年/下半年”，英文记法退化成整年 | H1/H2 按 1–6 月、7–12 月成窗，支持省略“年”和相对年份 | 同上 |
| `H1到H2`、`2025年H1到2026年H2`、`去年H1到今年H2` | 只取第一个半年，年份还会被展开成整年窗口 | 识别半年区间并合成连续窗口；`2025年H1到2026年H2` → 2025-01-01 至 2026-12-31，无年份时 `H1到H2` 按今年整年 | 同上 |
| `H2到H1`（无年份）、`2025H2到H1` | 反向半年被顺延成“本年 H2 到次年 H1”，落到未来 | 终点取本年已结束的 H1、起点回退一年：`H2到H1` → 2025-07-01 至 2026-06-30；起点写了年份、终点没写时终点顺延一年 | 同上 |

## 附注：测试夹具会污染后续用例（不是产品 bug）

新增检索回归测试时，`test_retrieve_ranks_the_right_document` 一度只返回 1 条假结果。排查发现 `tests/conftest.py` 的 `client` fixture 直接把 `Retriever.search` 替换成假函数且不恢复，session 结束后仍生效，导致真实检索用例拿到 `KB-013` 的固定结果。把 fixture 改成函数级并在 `finally` 中恢复原方法后，28 个用例全部通过。这条只影响测试隔离，不影响服务。

## AI 用法

- 使用的工具：TraeCode（本会话的 AI 编程助手）、终端里的 `python -m pytest`、`python -m kbqa.rebuild`、`eval/run_eval.py`、Git（分次提交），以及一个放在临时目录、不进仓库的独立核对脚本。
- AI 给过、后来被排除的错误诊断：
  1. 一开始把 M01–M06 的失败都归到“日表/汇总 SQL 口径”上。实际日表已经把退款算进净额，日表失败的直接原因是上游少保留了 329 行；如果只改汇总 SQL，日表仍然红。是逐题对比“日表 vs 汇总”的输出后才分开的。
  2. 检索失败时先怀疑别名表权重和 BM25 参数。打印 `tokenize()` 的返回后才发现根本问题在分词；如果先去调权重，会一直无效。
  3. 新增检索测试时，AI 写的用例在本地只返回 1 条，我最初以为是 `Retriever` 的 `top_k` 逻辑又坏了，准备去改产品代码。核对返回的 `chunk_id` 是假数据 `KB-013#1` 后才意识到是 conftest 的全局替换泄漏到了后续用例，产品代码没有问题。
- 自己的判断：所有“期望值”都用独立脚本按 KB-001 重算并与公开题对照后才改代码；没有把公开题的数字写进服务。每处修复都先让回归测试在原代码上红，再在修复后绿。
