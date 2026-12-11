"""时间表达式解析，一切“现在/最近/上个月”都相对今天 2026-09-01。"""

from __future__ import annotations

import re
from calendar import monthrange
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

_CN_DIGITS = {"零": 0, "〇": 0, "一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}

_NUM = r"\d{1,2}|[一二两三四五六七八九十]{1,3}"
_MONTH = re.compile(r"(%s)\s*月(?:份)?" % _NUM)
_YEAR = re.compile(r"(20\d{2})\s*年")
#: 中文数字年份（二〇二五年/二零二五年）与点分日期（2025.5.5）先规整成常规写法。
_CN_YEAR = re.compile(r"([〇零一二三四五六七八九]{4})\s*年")
_DOT_DATE = re.compile(r"(?<![\d.])(20\d{2})\.(\d{1,2})(?:\.(\d{1,2}))?(?![\d.])")
_FULL_DATE = re.compile(r"(20\d{2})[-/年]\s*(\d{1,2})[-/月]\s*(\d{1,2})\s*[日号]?")
_DASH_MONTH = re.compile(r"(20\d{2})\s*[-/]\s*(\d{1,2})(?!\s*[-/]\s*\d)")
_HALF_YEAR = re.compile(r"(上|下|前|后)半年")
#: “2025年H1/H2”“今年H2”：英文记法的上/下半年。
_HALF_YEAR_EN = re.compile(r"(?:(20\d{2})\s*年?|(今年|去年|前年))?\s*[Hh]\s*([12])")
#: “H1到H2”“2025年H1到2026年H2”：半年区间。
_HALF_YEAR_RANGE = re.compile(
    r"(?:(20\d{2})\s*年?|(今年|去年|前年))?\s*[Hh]\s*([12])\s*(?:到|至|~|～|-|—|–)\s*"
    r"(?:(20\d{2})\s*年?|(今年|去年|前年))?\s*[Hh]\s*([12])"
)
#: “2026年第2周”：从 1 月 1 日起每 7 天一块。
_YEAR_WEEK = re.compile(r"(?:(20\d{2})\s*年|(今年|去年|前年))\s*第\s*(%s)\s*周" % _NUM)
_DAY = re.compile(r"(%s)\s*[日号]" % _NUM)
_WEEK = re.compile(r"第\s*(%s)\s*周" % _NUM)
_RANGE = r"(?:到|至|~|～|-|—|–)"

#: 成段的说法。先匹配这些，匹配到的片段从文本里抠掉，避免被当成两个孤立日期。
_DATE_RANGE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月\s*(%s)\s*[日号]?\s*%s\s*(?:(20\d{2})\s*年)?\s*(?:(%s)\s*月)?\s*(%s)\s*[日号]"
    % (_NUM, _NUM, _RANGE, _NUM, _NUM)
)
#: “2026年5月31日到2026年6月”：终点只写到月份，取该月最后一天。
_DATE_TO_MONTH = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月\s*(%s)\s*[日号]\s*%s\s*(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?(?!\s*\d)"
    % (_NUM, _NUM, _RANGE, _NUM)
)
#: “5-6月”“1至3月”：起始月份省略了“月”，年份可写可不写。
_MONTH_RANGE_BARE = re.compile(
    r"(?<![A-Za-z\d])(?:(20\d{2})\s*年)?\s*(%s)\s*[-~～—–至到]\s*(%s)\s*月(?:份)?"
    % (_NUM, _NUM)
)
_MONTH_RANGE = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(%s)\s*月(?:份)?\s*%s\s*(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(%s)\s*月(?:份)?(?:\s*(%s)\s*[日号])?" % (_NUM, _RANGE, _NUM, _NUM)
)
_DAY_RANGE = re.compile(r"(%s)\s*[日号]\s*%s\s*(%s)\s*[日号]" % (_NUM, _RANGE, _NUM))
#: “2025年1至3月”“2025年1-3月”省略了起始月份后面的“月”。
_MONTH_RANGE_SHORT = re.compile(
    r"(20\d{2})\s*年\s*(%s)\s*(?:月)?\s*%s\s*(%s)\s*月(?:份)?(?:\s*(%s)\s*[日号])?" % (_NUM, _RANGE, _NUM, _NUM)
)
#: “2025-05-01到2025-06-01”这种两端都是完整日期的区间。
_DATE_RANGE_ISO = re.compile(
    r"(20\d{2})[-/](\d{1,2})[-/](\d{1,2})\s*%s\s*(?:(20\d{2})[-/])?(\d{1,2})[-/](\d{1,2})(?!\d)"
    % _RANGE
)
#: “5/31”“05-31”这种省略年份的短日期；后面跟着“月/日/号”时不算。
_SHORT_DATE = re.compile(r"(?<![\d/-])(\d{1,2})[-/](\d{1,2})(?![\d/\-月日号])")
#: “2025年底到2026年初”“2025年初到2026年3月”这类年度节点区间。
_YEAR_EDGE_RANGE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*年?(初|底|末|中)\s*%s\s*"
    r"(?:(20\d{2})\s*年)?\s*年?(?:(%s)\s*月(?:份)?|(初|底|末|中))"
    % (_RANGE, _NUM)
)
#: 区间端点带“初/中/底/旬”：“5月到6月底”“5月初到6月中旬”。
_EDGE_WORD = r"(?:上旬|中旬|下旬|初|中|底|末)"
_MONTH_RANGE_EDGE_END = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(%s)\s*月(?:份)?\s*(%s)?\s*%s\s*"
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(%s)\s*月(?:份)?\s*(%s)"
    % (_NUM, _EDGE_WORD, _RANGE, _NUM, _EDGE_WORD)
)
_MONTH_RANGE_EDGE_START = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(%s)\s*月(?:份)?\s*(%s)\s*%s\s*"
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(%s)\s*月(?:份)?"
    % (_NUM, _EDGE_WORD, _RANGE, _NUM)
)
_QUARTER = re.compile(r"(?:(20\d{2})\s*年?)?\s*(?:第?([1-4一二三四])\s*个?\s*季度|[Qq]([1-4]))")
_QUARTER_RANGE = re.compile(
    r"(?:(20\d{2})\s*年?)?\s*(?:第?([1-4一二三四])\s*个?\s*季度|[Qq]([1-4]))\s*%s\s*"
    r"(?:(20\d{2})\s*年?)?\s*(?:第?([1-4一二三四])\s*个?\s*季度|[Qq]([1-4]))" % _RANGE
)
#: “去年下半年到今年上半年”“2025年上半年到下半年”：中文半年区间，合成一条连续窗口。
_HALF_YEAR_CN_RANGE = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(上|下|前|后)半年\s*%s\s*"
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(上|下|前|后)半年" % _RANGE
)
#: “三四季度”“2026年一二季度”：两个相邻季度合成一条区间。
_QUARTER_PAIR = re.compile(
    r"(?:(20\d{2})\s*年?)?\s*([1-4一二三四])\s*([1-4一二三四])\s*个?\s*季度"
)
#: “2026年最后一个季度”指第四季度。
_QUARTER_FINAL = re.compile(r"(?:(20\d{2})\s*年?)?\s*最后\s*(?:一)?\s*个?\s*季度")
#: “2026年前两个季度”是 1–6 月，不是“2025 年以前”。
_YEAR_FIRST_QUARTERS = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))\s*前\s*(%s)\s*个?\s*季度" % _NUM
)
#: “5、6月”：枚举月份，补成“5月、6月”后交给月份解析。
_MONTH_ENUM = re.compile(r"(?<!\d)(%s)\s*[、,，]\s*(?=(%s)\s*月)" % (_NUM, _NUM))
_YEAR_EDGE = re.compile(r"(?:(20\d{2})\s*年)?\s*(年初|年底|年末|年中)")
_YEAR_EDGE_BEFORE = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(年初|年底|年末|年中)\s*(?:以前|之前)"
)
_MONTH_EDGE_BEFORE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?\s*(%s)\s*(?:以前|之前|前(?!半年|\d))"
    % (_NUM, _EDGE_WORD)
)
_DIRECTIONAL = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?\s*(?:以后|之后|起|开始|以来|到现在|至今|到今天|后(?!半年|\d))" % _NUM
)
_MONTH_BEFORE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?\s*(?:以前|之前|前(?!半年|\d))" % _NUM
)
_YEAR_AFTER = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))\s*"
    r"(?:以后|之后|起|开始|以来|至今|到现在为止|到现在|后(?!半年|\d))"
)
_YEAR_BEFORE = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))\s*(?:以前|之前|前(?!半年|\d|[一二三四两]\s*个?\s*季度))"
)
_YEAR_FIRST_MONTHS = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))\s*前\s*(\d{1,2}|[一二两三四五六七八九十]+)\s*个?月"
)
#: “25年5月”“25年Q2”“25年底”：两位年份补成 20xx；只有后面紧跟日期粒度时才补，
#: 避免把“5年内”这类时长说法误当成 2005 年。
_SHORT_YEAR = re.compile(
    r"(?<![\d年/\-])(\d{2})\s*年(?=\s*(?:(?:\d{1,2}|[一二两三四五六七八九十]{1,3})\s*月"
    r"|[Qq][1-4]|[Hh][12]|年初|年底|年末|年中|初|底|末|中))"
)
#: “5月1日以后”“5月1日以前”：精确到日之后的方向性区间。
_MONTH_DAY_AFTER = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月\s*(%s)\s*[日号]\s*(?:以后|之后|起|开始|以来|至今|到今天|后(?!\d))" % (_NUM, _NUM)
)
_MONTH_DAY_BEFORE = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月\s*(%s)\s*[日号]\s*(?:以前|之前|前(?!\d))" % (_NUM, _NUM)
)
#: “5月初以后”“5月底至今”：从该月月初/月中/月底到今天。
_MONTH_EDGE_AFTER = re.compile(
    r"(?:(20\d{2})\s*年)?\s*(%s)\s*月(?:份)?\s*(%s)\s*"
    r"(?:以后|之后|起|开始|以来|至今|到现在|到今天)" % (_NUM, _EDGE_WORD)
)
#: “2025年底至今”“年初以来”：从该年度节点到今天。
_YEAR_EDGE_AFTER = re.compile(
    r"(?:(20\d{2})\s*年|(今年|去年|前年))?\s*(年初|年底|年末|年中)\s*"
    r"(?:以后|之后|起|开始|以来|至今|到现在|到今天)"
)
#: “最近3个月”“过去30天”“近两年”：以今天为终点往回数。
_RECENT = re.compile(
    r"(?:最近|近期|近|过去)\s*(%s)\s*个?\s*(月|天|日|周|星期|年)" % _NUM
)
_RECENT_HALF = re.compile(r"(?:最近|近期|近|过去)\s*半年")
#: “两年前”“三个季度前”“30天前”：从今天往回数，取对应粒度的一整段。
#: 月份必须带“个”（“5月前”是“5 月以前”，不是 5 个月前）。
_N_UNITS_AGO = re.compile(r"(?<!\d)(%s)\s*个?\s*(年|季度|周|星期|天|日)前" % _NUM)
_N_MONTHS_AGO = re.compile(r"(?<!\d)(%s)\s*个\s*月前" % _NUM)
#: “昨天以前”“昨天以后”：相对日带方向词。
_RELATIVE_DAY_DIRECTION = re.compile(
    r"(大前天|前天|昨天|昨日|今天|今日)\s*(以前|之前|以后|之后|起|开始|以来|至今)"
)

_QUARTER_THIS = ("本季度", "这个季度", "本季")
_QUARTER_LAST = ("上个季度", "上季度", "上一季度", "上季")
#: 相对年份 -> 距今天几年。
_RELATIVE_YEAR = {"今年": 0, "去年": 1, "前年": 2}

RELATIVE_WHOLE = ("最近", "近期", "这段时间", "整体", "总体", "目前为止", "至今", "累计", "全部时间")
#: 指向未来的说法：数据区间之外，只能如实说没有数据。
RELATIVE_FUTURE = {
    "明天": 1, "后天": 2, "下周": 7, "下个星期": 7, "下星期": 7, "未来": 7,
    "接下来": 7, "下个月": 30, "下月": 30, "明年": 365, "以后": 30, "之后": 7,
}


def cn_number(text: str) -> Optional[int]:
    text = (text or "").strip()
    if text.isdigit():
        return int(text)
    if not text or any(char not in _CN_DIGITS for char in text):
        return None
    if text == "十":
        return 10
    if text.startswith("十"):
        return 10 + _CN_DIGITS[text[1]]
    if text.endswith("十"):
        return _CN_DIGITS[text[0]] * 10
    if "十" in text:
        head, _, tail = text.partition("十")
        return _CN_DIGITS[head] * 10 + (_CN_DIGITS[tail] if tail else 0)
    return _CN_DIGITS.get(text)


def month_window(year: int, month: int) -> tuple[str, str]:
    last = monthrange(year, month)[1]
    return date(year, month, 1).isoformat(), date(year, month, last).isoformat()


@dataclass
class TimeSpec:
    windows: list[tuple[str, str]] = field(default_factory=list)
    as_of: Optional[date] = None
    year: Optional[int] = None
    explicit: bool = False
    whole_period: bool = False
    first_month: bool = False
    future: bool = False
    relative_now: bool = False
    """问的是“今天/现在/目前”。它只决定按哪天判生效，不产生数据区间。"""
    current_only: bool = False
    """“最近3个月”“本季度”这类说法问的是当下的规定，不按区间内的旧版本判定。"""
    labels: list[str] = field(default_factory=list)

    @property
    def window(self) -> Optional[tuple[str, str]]:
        return self.windows[0] if self.windows else None

    @property
    def compare(self) -> Optional[tuple[str, str]]:
        return self.windows[1] if len(self.windows) > 1 else None


def _clamp_day(year: int, month: int, day: int) -> date:
    month = min(max(month, 1), 12)
    last = monthrange(year, month)[1]
    return date(year, month, min(max(day, 1), last))


def _year_edge_node(year: int, word: str) -> date:
    """“年初/年中/年底”对应的一个日期。"""
    if word in ("年底", "年末"):
        return date(year, 12, 31)
    if word == "年中":
        return date(year, 7, 1)
    return date(year, 1, 1)


def _shift_months(anchor: date, months: int) -> date:
    """从某天往回数 N 个月；月底对不齐时取目标月的最后一天。"""
    year, month = anchor.year, anchor.month - months
    while month <= 0:
        month += 12
        year -= 1
    return date(year, month, min(anchor.day, monthrange(year, month)[1]))


def _normalise_dates(text: str) -> str:
    """把中文数字年份与点分日期换成常规写法，后续解析器只认一种格式。"""
    def cn_year(match):
        digits = "".join(str(_CN_DIGITS[char]) for char in match.group(1))
        return "%s年" % digits

    def dotted(match):
        parts = [match.group(1), match.group(2)]
        if match.group(3):
            parts.append(match.group(3))
        return "-".join(parts)

    return _DOT_DATE.sub(dotted, _CN_YEAR.sub(cn_year, text))


def _expand_short_years(text: str) -> str:
    """“25年5月”补成“2025年5月”；只补后面跟着日期粒度的两位年份。"""
    return _SHORT_YEAR.sub(lambda match: "20%s年" % match.group(1), text)


def _expand_month_enum(text: str) -> str:
    """“5、6月”补成“5月、6月”，这样两个月份都能被单独解析出来。"""
    return _MONTH_ENUM.sub(lambda match: "%s月、" % match.group(1), text)


#: 明确写出的“X月Y日/号”，用来在解析前拦掉不存在的日期（如 2 月 30 日）。
_EXPLICIT_YMD = re.compile(r"(?:(20\d{2})\s*年)?\s*(%s)\s*月\s*(%s)\s*[日号]" % (_NUM, _NUM))


def _invalid_explicit_date(text: str, today: date) -> Optional[str]:
    """返回第一个不存在的“X月Y日”原文；都合法时返回 None。

    不存在的日期没有唯一对应的判定时点，和非法月份（13 月）一样按“解析不出时间”处理，
    不再夹到月末——否则同一个错误输入会出现两套口径。
    没写年份的日期按今年判断，所以“2月29日”在平年是空窗口、在闰年才成窗。
    """
    for match in _EXPLICIT_YMD.finditer(text):
        month, day = cn_number(match.group(2)), cn_number(match.group(3))
        if month is None or day is None:
            continue
        if not 1 <= month <= 12 or not 1 <= day <= 31:
            return match.group(0)
        year = int(match.group(1)) if match.group(1) else today.year
        if day > monthrange(year, month)[1]:
            return match.group(0)
    return None


def parse_time(text: str, today: date) -> TimeSpec:
    """把问句里的时间说法解析成闭区间。找不到时间就返回空的 TimeSpec。"""
    spec = TimeSpec()
    # 查询里的空格可能是半角、全角或制表符；先统一去掉，避免“前 年 5 月”被拆开。
    cleaned = _normalise_dates(_expand_short_years(re.sub(r"\s+", "", text)))
    cleaned = _expand_month_enum(cleaned)
    invalid_date = _invalid_explicit_date(cleaned, today)
    if invalid_date:
        # “2月30日”这种不存在的日期没有对应时点，与“13月”一样返回空窗口。
        spec.labels.append(invalid_date)
        return spec
    year_match = _YEAR.search(cleaned)
    year = int(year_match.group(1)) if year_match else None
    if "去年" in cleaned:
        year = today.year - 1
    elif "今年" in cleaned or "本年" in cleaned:
        year = today.year
    elif "前年" in cleaned:
        year = today.year - 2
    spec.year = year or (today.year if _has_relative_now(cleaned) else None)
    base_year = year or today.year

    windows: list[tuple[str, str]] = []
    rest = cleaned

    # “2025年和2026年”这种多个纯年份，各自展开成整年；有月份/范围时交给后面的解析器。
    years = sorted({int(match.group(1)) for match in _YEAR.finditer(cleaned)})
    relative_years = sorted(
        {today.year - offset for word, offset in _RELATIVE_YEAR.items() if word in cleaned}
    )
    all_years = sorted(set(years) | set(relative_years))
    has_month_expression = any(
        pattern.search(cleaned)
        for pattern in (
            _MONTH,
            _DASH_MONTH,
            _HALF_YEAR,
            _HALF_YEAR_EN,
            _HALF_YEAR_RANGE,
            _YEAR_WEEK,
            _FULL_DATE,
            _DATE_RANGE,
            _MONTH_RANGE,
            _DAY_RANGE,
            _QUARTER,
            _QUARTER_RANGE,
            _YEAR_EDGE,
            _DIRECTIONAL,
            _MONTH_BEFORE,
            _YEAR_AFTER,
            _YEAR_BEFORE,
            _YEAR_FIRST_MONTHS,
            _YEAR_FIRST_QUARTERS,
            _QUARTER_PAIR,
            _QUARTER_FINAL,
            _HALF_YEAR_CN_RANGE,
        )
    )
    first_months_match = _YEAR_FIRST_MONTHS.search(cleaned)
    first_quarters_match = _YEAR_FIRST_QUARTERS.search(cleaned)
    quarter_final = _QUARTER_FINAL.search(cleaned)
    quarter_pair = None if quarter_final else _QUARTER_PAIR.search(cleaned)
    # “2025年前3个月/前两个季度”是年内前几段，不是“2024 年以前”。
    year_before_match = None if (first_months_match or first_quarters_match) else _YEAR_BEFORE.search(cleaned)
    year_after_match = _YEAR_AFTER.search(cleaned)
    if len(all_years) > 1 and not has_month_expression:
        for item in all_years:
            windows.append((date(item, 1, 1).isoformat(), date(item, 12, 31).isoformat()))
            spec.labels.append("%d年" % item)
    elif len(all_years) == 1 and not has_month_expression:
        # 单个年份也展开成整年，这样年中换版时两版都能进入候选。
        item = all_years[0]
        windows.append((date(item, 1, 1).isoformat(), date(item, 12, 31).isoformat()))
        spec.labels.append("%d年" % item)

    # “2025年底到2026年初”“2025年初到2026年3月”：年度节点构成的区间。
    # 起止年都省略时（“年底到年初”）不在这里处理，避免和“5月底到…”混淆。
    edge_range = _YEAR_EDGE_RANGE.search(cleaned) if re.search(r"20\d{2}\s*年\s*年?[初底末中]", cleaned) else None
    if edge_range:
        start_year = int(edge_range.group(1))
        start_node = _year_edge_node(start_year, "年" + edge_range.group(2))
        end_year = int(edge_range.group(3)) if edge_range.group(3) else start_year
        end_month = cn_number(edge_range.group(4)) if edge_range.group(4) else None
        end: Optional[date] = None
        if end_month and 1 <= end_month <= 12:
            end = date(end_year, end_month, monthrange(end_year, end_month)[1])
            if edge_range.group(3) is None and end < start_node:
                end = date(end_year + 1, end_month, monthrange(end_year + 1, end_month)[1])
        elif edge_range.group(5):
            end_word = "年" + edge_range.group(5)
            end = _year_edge_node(end_year, end_word)
            if edge_range.group(3) is None and end < start_node:
                end = _year_edge_node(end_year + 1, end_word)
        if end is not None:
            windows.append((min(start_node, end).isoformat(), max(start_node, end).isoformat()))
            spec.labels.append(edge_range.group(0))

    # “2025年初/年底”“2025年第一季度”这类粒度单独成窗，不再退化成整年。
    # “三个季度前”里的“个季度”不是季度说法，交给相对时间处理。
    units_ago_match = _N_UNITS_AGO.search(cleaned) or _N_MONTHS_AGO.search(cleaned)
    quarter_done = False
    if quarter_final:
        final_year = int(quarter_final.group(1)) if quarter_final.group(1) else (year or today.year)
        windows.append((date(final_year, 10, 1).isoformat(), month_window(final_year, 12)[1]))
        spec.labels.append(quarter_final.group(0))
        quarter_done = True
    elif quarter_pair:
        pair_year = int(quarter_pair.group(1)) if quarter_pair.group(1) else (year or today.year)
        pair_first = cn_number(quarter_pair.group(2))
        pair_last = cn_number(quarter_pair.group(3))
        if pair_first and pair_last and 1 <= pair_first <= 4 and 1 <= pair_last <= 4:
            # “三四季度”是从第三季度到第四季度，两个数字本身是起止季度。
            first_month = (min(pair_first, pair_last) - 1) * 3 + 1
            last_month = max(pair_first, pair_last) * 3
            windows.append(
                (
                    date(pair_year, first_month, 1).isoformat(),
                    month_window(pair_year, last_month)[1],
                )
            )
            spec.labels.append(quarter_pair.group(0))
            quarter_done = True
    quarter_range = None if (units_ago_match or quarter_done) else _QUARTER_RANGE.search(cleaned)
    quarter_match = (
        None if (quarter_range or units_ago_match or quarter_done) else _QUARTER.search(cleaned)
    )
    edge_match = None if edge_range else _YEAR_EDGE.search(cleaned)
    if quarter_range:
        start_year = int(quarter_range.group(1)) if quarter_range.group(1) else (year or today.year)
        start_quarter = cn_number(quarter_range.group(2) or quarter_range.group(3))
        end_year = int(quarter_range.group(4)) if quarter_range.group(4) else start_year
        end_quarter = cn_number(quarter_range.group(5) or quarter_range.group(6))
        if (
            start_quarter and end_quarter
            and 1 <= start_quarter <= 4 and 1 <= end_quarter <= 4
        ):
            first_month = (start_quarter - 1) * 3 + 1
            last_month = end_quarter * 3
            if quarter_range.group(4) is None and end_quarter < start_quarter:
                end_year = start_year + 1
            start = date(start_year, first_month, 1)
            end = date(end_year, last_month, monthrange(end_year, last_month)[1])
            windows.append((min(start, end).isoformat(), max(start, end).isoformat()))
            spec.labels.append(quarter_range.group(0))
    elif quarter_match or edge_match:
        granularity_year = year or today.year
        if quarter_match:
            raw = quarter_match.group(2) or quarter_match.group(3)
            quarter = cn_number(raw)
            if quarter and 1 <= quarter <= 4:
                first = (quarter - 1) * 3 + 1
                # “第2季度第2个月”：季度后面还点了月份时，只取那一个月。
                month_in_quarter = re.match(
                    r"\s*第\s*(%s)\s*个?月" % _NUM, cleaned[quarter_match.end():]
                )
                index = cn_number(month_in_quarter.group(1)) if month_in_quarter else None
                if index and 1 <= index <= 3:
                    windows.append(month_window(granularity_year, first + index - 1))
                    spec.labels.append(quarter_match.group(0) + month_in_quarter.group(0))
                else:
                    windows.append((date(granularity_year, first, 1).isoformat(), month_window(granularity_year, first + 2)[1]))
                    spec.labels.append(quarter_match.group(0))
        else:
            word = edge_match.group(2)
            if word == "年初":
                point = date(granularity_year, 1, 1)
                windows.append((point.isoformat(), point.isoformat()))
            elif word in ("年底", "年末"):
                point = date(granularity_year, 12, 31)
                windows.append((point.isoformat(), point.isoformat()))
            else:
                point = date(granularity_year, 7, 1)
                windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append(edge_match.group(0))

    # “2026年第2周”按 1 月 1 日起每 7 天一块切。
    year_week = _YEAR_WEEK.search(cleaned)
    if year_week:
        week_year = (
            int(year_week.group(1))
            if year_week.group(1)
            else today.year - _RELATIVE_YEAR[year_week.group(2)]
        )
        week = cn_number(year_week.group(3))
        if week and 1 <= week <= 53:
            start = date(week_year, 1, 1) + timedelta(days=(week - 1) * 7)
            if start.year == week_year:
                end = min(start + timedelta(days=6), date(week_year, 12, 31))
                windows.append((start.isoformat(), end.isoformat()))
                spec.labels.append(year_week.group(0))
                if start > today:
                    # “2026年第53周”落在数据区间之后，按未来处理。
                    spec.future = True

    # “2025年H1/H2”“今年H2”按上/下半年；“H1到H2”则合成半年区间。
    half_cn_range = _HALF_YEAR_CN_RANGE.search(cleaned)
    if half_cn_range:
        # “去年下半年到今年上半年”：两端的年份各自解析，合成一条连续窗口。
        def _half_start(token: str) -> int:
            return 1 if token in ("上", "前") else 7

        cn_start_year = (
            int(half_cn_range.group(1))
            if half_cn_range.group(1)
            else (
                today.year - _RELATIVE_YEAR[half_cn_range.group(2)]
                if half_cn_range.group(2)
                else (year or today.year)
            )
        )
        cn_end_year = (
            int(half_cn_range.group(4))
            if half_cn_range.group(4)
            else (
                today.year - _RELATIVE_YEAR[half_cn_range.group(5)]
                if half_cn_range.group(5)
                else cn_start_year
            )
        )
        cn_start_month = _half_start(half_cn_range.group(3))
        cn_end_month = _half_start(half_cn_range.group(6)) + 5
        cn_start = date(cn_start_year, cn_start_month, 1)
        cn_end = date(cn_end_year, cn_end_month, monthrange(cn_end_year, cn_end_month)[1])
        if cn_end < cn_start:
            # 终点没写年份又早于起点时，顺延一年，例如“2025年下半年到上半年”。
            cn_end = date(cn_end_year + 1, cn_end_month, monthrange(cn_end_year + 1, cn_end_month)[1])
        windows.append((min(cn_start, cn_end).isoformat(), max(cn_start, cn_end).isoformat()))
        spec.labels.append(half_cn_range.group(0))

    half_range = None if half_cn_range else _HALF_YEAR_RANGE.search(cleaned)
    half_en = None if (half_range or half_cn_range) else _HALF_YEAR_EN.search(cleaned)
    if half_range:
        start_year = (
            int(half_range.group(1))
            if half_range.group(1)
            else (
                today.year - _RELATIVE_YEAR[half_range.group(2)]
                if half_range.group(2)
                else today.year
            )
        )
        end_year = (
            int(half_range.group(4))
            if half_range.group(4)
            else (
                today.year - _RELATIVE_YEAR[half_range.group(5)]
                if half_range.group(5)
                else start_year
            )
        )
        start_month = 1 if half_range.group(3) == "1" else 7
        end_month = 6 if half_range.group(6) == "1" else 12
        start = date(start_year, start_month, 1)
        end = date(end_year, end_month, monthrange(end_year, end_month)[1])
        if start > end:
            # “H2到H1”这类反向半年：终点取本年已结束的那半年，起点回退一年；
            # 若起点写了年份、终点没写，则终点顺延一年。
            if half_range.group(1) is None and half_range.group(2) is None:
                start_year -= 1
            elif half_range.group(4) is None and half_range.group(5) is None:
                end_year += 1
            start = date(start_year, start_month, 1)
            end = date(end_year, end_month, monthrange(end_year, end_month)[1])
        windows.append((min(start, end).isoformat(), max(start, end).isoformat()))
        spec.labels.append(half_range.group(0))
    elif half_en:
        half_year = (
            int(half_en.group(1))
            if half_en.group(1)
            else (
                today.year - _RELATIVE_YEAR[half_en.group(2)]
                if half_en.group(2)
                else today.year
            )
        )
        first_month = 1 if half_en.group(3) == "1" else 7
        windows.append(
            (date(half_year, first_month, 1).isoformat(), month_window(half_year, first_month + 5)[1])
        )
        spec.labels.append(half_en.group(0))

    # “2025年前3个月”是 1 月到 3 月，不是“2024 年以前”。
    if first_months_match:
        first_year = (
            int(first_months_match.group(1))
            if first_months_match.group(1)
            else today.year - _RELATIVE_YEAR[first_months_match.group(2)]
        )
        count = cn_number(first_months_match.group(3))
        if count and 1 <= count <= 12:
            windows.append((date(first_year, 1, 1).isoformat(), month_window(first_year, count)[1]))
            spec.labels.append(first_months_match.group(0))

    # “2026年前两个季度”是 1–6 月。
    if first_quarters_match:
        first_quarter_year = (
            int(first_quarters_match.group(1))
            if first_quarters_match.group(1)
            else today.year - _RELATIVE_YEAR[first_quarters_match.group(2)]
        )
        count = cn_number(first_quarters_match.group(3))
        if count and 1 <= count <= 4:
            windows.append(
                (
                    date(first_quarter_year, 1, 1).isoformat(),
                    month_window(first_quarter_year, count * 3)[1],
                )
            )
            spec.labels.append(first_quarters_match.group(0))

    # “2025年和2026年5月”里，2025 后面没有月份，单独展开成整年。
    if len(years) > 1 and has_month_expression and not (year_before_match or year_after_match):
        for match in _YEAR.finditer(cleaned):
            tail = cleaned[match.end():]
            if re.match(r"\s*(?:的)?\s*(?:%s)\s*月" % _NUM, tail) or re.match(r"\s*[-/]\s*\d{1,2}", tail) or re.match(r"\s*(?:第?[1-4一二三四]\s*个?\s*季度|[Qq][1-4])", tail) or re.match(r"\s*[Hh][12]", tail) or re.match(r"\s*(?:上|下|前|后)半年", tail) or re.match(r"\s*前\s*(?:%s)\s*个?\s*(?:月|季度)" % _NUM, tail) or re.match(r"\s*(?:的)?\s*(?:年初|年底|年末|年中|底|初|末|中)(?!旬)", tail):
                continue
            item = int(match.group(1))
            window = (date(item, 1, 1).isoformat(), date(item, 12, 31).isoformat())
            if window not in windows:
                windows.append(window)
                spec.labels.append("%d年" % item)

    # 先吃“6月18日至20日”这类范围，再处理孤立日期；
    # 否则 6月18日 会先被当成单日抠掉，后面的“至20日”就丢了。
    rest, ranged = _ranges(rest, base_year, today, spec)
    windows.extend(ranged)
    for match in _FULL_DATE.finditer(rest):
        y, m, d = (int(part) for part in match.groups())
        try:
            day = date(y, m, d)
        except ValueError:
            continue
        windows.append((day.isoformat(), day.isoformat()))
        spec.labels.append(match.group(0))
        rest = rest.replace(match.group(0), "")

    windows.extend(_half_year_windows(rest, base_year, today, spec))
    windows.extend(
        _month_and_day_windows(
            rest,
            base_year,
            today,
            spec,
            allow_month_only=not windows,
            covered_months=_covered_months(windows),
        )
    )

    # “2025年底至今”“年初以来”按该年度节点到今天。
    year_edge_after = _YEAR_EDGE_AFTER.search(cleaned)
    if year_edge_after:
        node_year = (
            int(year_edge_after.group(1))
            if year_edge_after.group(1)
            else (
                today.year - _RELATIVE_YEAR[year_edge_after.group(2)]
                if year_edge_after.group(2)
                else (year or today.year)
            )
        )
        node_day = {"年初": (1, 1), "年底": (12, 31), "年末": (12, 31), "年中": (7, 1)}[
            year_edge_after.group(3)
        ]
        point = date(node_year, node_day[0], node_day[1])
        exact = (point.isoformat(), point.isoformat())
        if point <= today:
            windows = [window for window in windows if window != exact]
            windows.append((point.isoformat(), today.isoformat()))
            spec.labels.append(year_edge_after.group(0))
            spec.current_only = True

    # “5月初以后”“5月底至今”按该月月初/月中/月底到今天。
    edge_after_match = _MONTH_EDGE_AFTER.search(cleaned)
    if edge_after_match:
        edge_year = int(edge_after_match.group(1)) if edge_after_match.group(1) else (year or today.year)
        edge_month = cn_number(edge_after_match.group(2))
        if edge_month and 1 <= edge_month <= 12:
            edge_day = {"初": 1, "中": 15, "底": 31, "末": 31,
                        "上旬": 1, "中旬": 11, "下旬": 21}[edge_after_match.group(3)]
            point = _clamp_day(edge_year, edge_month, edge_day)
            if point <= today:
                # 同一月份里已经解析出的旬/整月窗口都并进这个开区间。
                windows = [
                    window
                    for window in windows
                    if (date.fromisoformat(window[0]).year, date.fromisoformat(window[0]).month)
                    != (point.year, point.month)
                ]
                windows.append((point.isoformat(), today.isoformat()))
                spec.labels.append(edge_after_match.group(0))
                spec.current_only = True

    # “去年年底以前”“年初以前”按反向节点收口。
    year_edge_before = _YEAR_EDGE_BEFORE.search(cleaned)
    if year_edge_before:
        node_year = (
            int(year_edge_before.group(1))
            if year_edge_before.group(1)
            else (
                today.year - _RELATIVE_YEAR[year_edge_before.group(2)]
                if year_edge_before.group(2)
                else (year or today.year)
            )
        )
        word = year_edge_before.group(3)
        if word == "年初":
            point = date(node_year, 1, 1)
            start, end = date(node_year - 1, 1, 1), date(node_year - 1, 12, 31)
        else:
            point = date(node_year, 12, 31) if word in ("年底", "年末") else date(node_year, 7, 1)
            start, end = date(node_year, 1, 1), point - timedelta(days=1)
        if start <= end:
            point_window = (point.isoformat(), point.isoformat())
            windows = [window for window in windows if window != point_window]
            windows.append((start.isoformat(), min(end, today).isoformat()))
            spec.labels.append(year_edge_before.group(0))

    # “5月底以前”“5月中旬以前”按本月年初到节点前一天。
    month_edge_before = _MONTH_EDGE_BEFORE.search(cleaned)
    if month_edge_before:
        edge_year = int(month_edge_before.group(1)) if month_edge_before.group(1) else (year or today.year)
        edge_month = cn_number(month_edge_before.group(2))
        if edge_month and 1 <= edge_month <= 12:
            edge = month_edge_before.group(3)
            if edge in ("底", "末"):
                point = date(edge_year, edge_month, monthrange(edge_year, edge_month)[1])
            else:
                edge_day = {"初": 1, "中": 15, "上旬": 1, "中旬": 11, "下旬": 21}[edge]
                point = _clamp_day(edge_year, edge_month, edge_day)
            start, end = date(edge_year, 1, 1), point - timedelta(days=1)
            if start <= end:
                windows = [
                    window
                    for window in windows
                    if (date.fromisoformat(window[0]).year, date.fromisoformat(window[0]).month)
                    != (edge_year, edge_month)
                ]
                windows.append((start.isoformat(), min(end, today).isoformat()))
                spec.labels.append(month_edge_before.group(0))

    # “5月1日以后”是从那天到今天，“5月1日以前”是本年年初到前一天。
    date_after_match = _MONTH_DAY_AFTER.search(cleaned)
    date_before_match = _MONTH_DAY_BEFORE.search(cleaned)
    if date_after_match or date_before_match:
        match = date_after_match or date_before_match
        point_year = int(match.group(1)) if match.group(1) else (year or today.year)
        point_month = cn_number(match.group(2))
        point_day = cn_number(match.group(3))
        if point_month and point_day and 1 <= point_month <= 12:
            point = _clamp_day(point_year, point_month, point_day)
            exact = (point.isoformat(), point.isoformat())
            if date_after_match:
                if point <= today:
                    windows = [window for window in windows if window != exact]
                    windows.append((point.isoformat(), today.isoformat()))
                    spec.labels.append(date_after_match.group(0))
                    spec.current_only = True
            else:
                start = date(point_year, 1, 1)
                end = point - timedelta(days=1)
                if start <= end:
                    windows = [window for window in windows if window != exact]
                    windows.append((start.isoformat(), end.isoformat()))
                    spec.labels.append(date_before_match.group(0))

    # “2025年5月以后”“5月到现在”按从该月到今天的区间处理。
    direction_match = _DIRECTIONAL.search(cleaned)
    if direction_match:
        direction_year = int(direction_match.group(1)) if direction_match.group(1) else (year or today.year)
        direction_month = cn_number(direction_match.group(2))
        if direction_month and 1 <= direction_month <= 12:
            start = date(direction_year, direction_month, 1)
            if start <= today:
                exact_month = month_window(direction_year, direction_month)
                windows = [window for window in windows if window != exact_month]
                windows.append((start.isoformat(), today.isoformat()))
                spec.labels.append(direction_match.group(0))
                spec.current_only = True

    # “2025年5月以前”是本年 1 月 1 日到 4 月 30 日。
    before_match = _MONTH_BEFORE.search(cleaned)
    if before_match and not first_months_match:
        before_year = int(before_match.group(1)) if before_match.group(1) else (year or today.year)
        before_month = cn_number(before_match.group(2))
        if before_month and 1 <= before_month <= 12:
            start = date(before_year, 1, 1)
            end = date(before_year, before_month, 1) - timedelta(days=1)
            end = min(end, today)
            if start <= end:
                exact_month = month_window(before_year, before_month)
                windows = [window for window in windows if window != exact_month]
                windows.append((start.isoformat(), end.isoformat()))
                spec.labels.append(before_match.group(0))

    # “2025年以后”是从 2025 年 1 月 1 日到今天。
    year_after_match = _YEAR_AFTER.search(cleaned)
    if year_after_match:
        after_year = (
            int(year_after_match.group(1))
            if year_after_match.group(1)
            else today.year - _RELATIVE_YEAR[year_after_match.group(2)]
        )
        start = date(after_year, 1, 1)
        if start <= today:
            full_year = (start.isoformat(), date(after_year, 12, 31).isoformat())
            windows = [window for window in windows if window != full_year]
            windows.append((start.isoformat(), today.isoformat()))
            spec.labels.append(year_after_match.group(0))
            spec.current_only = True

    # “2025年以前”按 2024 年整年判定，as_of 落在 2024-12-31。
    year_before_match = _YEAR_BEFORE.search(cleaned)
    if year_before_match and not first_months_match:
        before_year = (
            int(year_before_match.group(1))
            if year_before_match.group(1)
            else today.year - _RELATIVE_YEAR[year_before_match.group(2)]
        )
        start = date(before_year - 1, 1, 1)
        end = min(date(before_year - 1, 12, 31), today)
        if start <= end:
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append(year_before_match.group(0))

    windows.extend(_relative_windows(cleaned, today, spec, bool(windows)))

    spec.relative_now = any(word in cleaned for word in ("今天", "现在", "目前", "当前", "此刻"))
    if any(word in cleaned for word in RELATIVE_WHOLE) and not windows:
        spec.whole_period = True
    if "首月" in cleaned or "第一个月" in cleaned or "上市第一个月" in cleaned:
        spec.first_month = True

    unique: list[tuple[str, str]] = []
    for window in windows:
        if window not in unique:
            unique.append(window)
    unique.sort()
    spec.windows = unique
    if spec.year is None:
        # 没写年份时按契约的“今天”定年：问“618”指的是今年的 618，不是去年的。
        spec.year = int(unique[0][0][:4]) if unique else today.year
    spec.explicit = bool(unique) or spec.whole_period or spec.first_month
    spec.as_of = _as_of(spec, today)
    return spec


def _has_relative_now(text: str) -> bool:
    return any(word in text for word in ("现在", "目前", "当前", "今天", "最近", "今年"))


def _ranges(cleaned: str, year: int, today: date, spec: TimeSpec) -> tuple[str, list[tuple[str, str]]]:
    """先吃掉成段的说法，返回（剩余文本，区间）。"""
    windows: list[tuple[str, str]] = []

    def take(pattern, handler) -> None:
        nonlocal cleaned
        for match in list(pattern.finditer(cleaned)):
            window = handler(match)
            if window is None:
                continue
            windows.append(window)
            spec.labels.append(match.group(0))
            cleaned = cleaned.replace(match.group(0), "", 1)

    def date_range(match):
        y = int(match.group(1)) if match.group(1) else year
        month = cn_number(match.group(2))
        day = cn_number(match.group(3))
        end_y = int(match.group(4)) if match.group(4) else y
        end_month = cn_number(match.group(5)) if match.group(5) else month
        end_day = cn_number(match.group(6))
        if not (month and day and end_month and end_day):
            return None
        if not (1 <= month <= 12 and 1 <= end_month <= 12):
            return None
        if match.group(5) is None and end_day < day:
            end_month += 1
            if end_month > 12:
                end_month, end_y = 1, end_y + 1
        if match.group(4) is None and end_month < month:
            end_y = y + 1
        start = _clamp_day(y, month, day)
        end = _clamp_day(end_y, end_month, end_day)
        if (
            match.group(1) is None
            and match.group(4) is None
            and (end_month, end_day) < (month, day)
            and end > today
        ):
            # 无年份的跨年区间取最近一次，避免落到“今年 12 月到明年 1 月”。
            start = _clamp_day(start.year - 1, start.month, start.day)
            end = _clamp_day(end.year - 1, end.month, end.day)
        return (min(start, end).isoformat(), max(start, end).isoformat())

    def date_to_month(match):
        # 终点只写月份时，取该月最后一天；“5月31日到6月”是连续区间。
        y = int(match.group(1)) if match.group(1) else year
        month, day = cn_number(match.group(2)), cn_number(match.group(3))
        end_month = cn_number(match.group(5))
        if not (month and day and end_month):
            return None
        if not (1 <= month <= 12 and 1 <= day <= 31 and 1 <= end_month <= 12):
            return None
        end_year = int(match.group(4)) if match.group(4) else y
        if match.group(4) is None and end_month < month:
            end_year += 1
        start = _clamp_day(y, month, day)
        return (start.isoformat(), month_window(end_year, end_month)[1])

    def bare_month_range(match):
        # “5-6月”“1至3月”：起始月份省略了“月”；跨月时终点顺延一年。
        y = int(match.group(1)) if match.group(1) else year
        first, last = cn_number(match.group(2)), cn_number(match.group(3))
        if not (first and last and 1 <= first <= 12 and 1 <= last <= 12):
            return None
        end_year = y + 1 if last < first else y
        if match.group(1) is None and month_window(y, first)[0] > today.isoformat():
            # 没写年份又整体落在未来时，取最近一次，例如九月问“12-1月”。
            y, end_year = y - 1, end_year - 1
        return (month_window(y, first)[0], month_window(end_year, last)[1])

    def month_range(match):
        start_token = match.group(1) or match.group(2)
        if match.group(2):
            y = today.year - {"今年": 0, "去年": 1, "前年": 2}[match.group(2)]
        elif start_token:
            y = int(start_token)
        else:
            y = year
        first = cn_number(match.group(3))
        end_token = match.group(4) or match.group(5)
        if match.group(5):
            end_y = today.year - {"今年": 0, "去年": 1, "前年": 2}[match.group(5)]
        else:
            end_y = int(end_token) if end_token else y
        last = cn_number(match.group(6))
        if not (first and last and 1 <= first <= 12 and 1 <= last <= 12):
            return None
        if match.group(4) is None and match.group(5) is None and last < first:
            end_y = y + 1
        if (
            match.group(1) is None and match.group(2) is None
            and match.group(4) is None and match.group(5) is None
            and month_window(y, first)[0] > today.isoformat()
        ):
            # 没写年份又整体落在未来时，取最近一次。
            y, end_y = y - 1, end_y - 1
        end_day = cn_number(match.group(7)) if match.group(7) else None
        end = month_window(end_y, last)[1]
        if end_day:
            end = _clamp_day(end_y, last, end_day).isoformat()
        return (month_window(y, first)[0], end)

    def day_range(match):
        # 月份从同一句里最近的“X 月”取；“S03 6 月”这种前面粘着编号的写法不能连着数字一起吃。
        month = None
        for candidate in _MONTH.finditer(cleaned):
            number = cn_number(candidate.group(1))
            if number and 1 <= number <= 12:
                month = number
        if not month:
            return None
        first, last = cn_number(match.group(1)), cn_number(match.group(2))
        if not (first and last):
            return None
        start = _clamp_day(year, month, first)
        end_month, end_year = month, year
        if last < first:
            end_month += 1
            if end_month > 12:
                end_month, end_year = 1, year + 1
        end = _clamp_day(end_year, end_month, last)
        return (min(start, end).isoformat(), max(start, end).isoformat())

    def short_month_range(match):
        # “2025年1至3月”：起始月份后面省略了“月”，结束年份跟着起始年份。
        start_year = int(match.group(1))
        first, last = cn_number(match.group(2)), cn_number(match.group(3))
        if not (first and last and 1 <= first <= 12 and 1 <= last <= 12):
            return None
        end_year = start_year + 1 if last < first else start_year
        end_day = cn_number(match.group(4)) if match.group(4) else None
        end = month_window(end_year, last)[1]
        if end_day:
            end = _clamp_day(end_year, last, end_day).isoformat()
        return (month_window(start_year, first)[0], end)

    def iso_date_range(match):
        start = _clamp_day(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        end_year = int(match.group(4)) if match.group(4) else start.year
        end = _clamp_day(end_year, int(match.group(5)), int(match.group(6)))
        if match.group(4) is None and end < start:
            end = _clamp_day(end_year + 1, int(match.group(5)), int(match.group(6)))
        return (min(start, end).isoformat(), max(start, end).isoformat())

    def short_date(match):
        month, day = cn_number(match.group(1)), cn_number(match.group(2))
        if not (month and day and 1 <= month <= 12 and 1 <= day <= 31):
            return None
        point = _clamp_day(year, month, day)
        return (point.isoformat(), point.isoformat())

    def _edge_year(explicit, relative) -> int:
        if relative:
            return today.year - {"今年": 0, "去年": 1, "前年": 2}[relative]
        return int(explicit) if explicit else year

    def _edge_start(year_value: int, month: int, edge: str) -> date:
        if edge in ("底", "末"):
            return date(year_value, month, monthrange(year_value, month)[1])
        day = {"初": 1, "中": 15, "上旬": 1, "中旬": 11, "下旬": 21}.get(edge, 1)
        return _clamp_day(year_value, month, day)

    def _edge_end(year_value: int, month: int, edge: str) -> date:
        if edge in ("底", "末", "下旬"):
            return date(year_value, month, monthrange(year_value, month)[1])
        day = {"初": 1, "中": 15, "上旬": 10, "中旬": 20}.get(edge, 1)
        return _clamp_day(year_value, month, day)

    def _month_edge_range(match, has_start_edge: bool):
        start_year = _edge_year(match.group(1), match.group(2))
        first = cn_number(match.group(3))
        start_edge = match.group(4) if has_start_edge else None
        end_year = _edge_year(match.group(5), match.group(6))
        end_month = cn_number(match.group(7))
        end_edge = match.group(8) if has_start_edge else None
        if not (first and end_month and 1 <= first <= 12 and 1 <= end_month <= 12):
            return None
        if match.group(5) is None and match.group(6) is None and end_month < first:
            end_year += 1
        start = _edge_start(start_year, first, start_edge or "")
        end = _edge_end(end_year, end_month, end_edge or "")
        return (min(start, end).isoformat(), max(start, end).isoformat())

    take(_DATE_RANGE, date_range)
    take(_DATE_TO_MONTH, date_to_month)
    take(_DATE_RANGE_ISO, iso_date_range)
    take(_SHORT_DATE, short_date)
    take(_MONTH_RANGE_EDGE_END, lambda match: _month_edge_range(match, True))
    take(_MONTH_RANGE_EDGE_START, lambda match: _month_edge_range(match, False))
    take(_MONTH_RANGE_SHORT, short_month_range)
    take(_MONTH_RANGE_BARE, bare_month_range)
    take(_MONTH_RANGE, month_range)
    take(_DAY_RANGE, day_range)
    return cleaned, windows


def _narrow_window(window: tuple[str, str], tail: str) -> tuple[str, str]:
    """把“上个月”“本季度”这类整段区间按后面的上/中/下旬或初/中/底收窄。"""
    start = date.fromisoformat(window[0])
    end = date.fromisoformat(window[1])
    last = end.day
    if "季度末" in tail or "季末" in tail:
        return (end.isoformat(), end.isoformat())
    if "季度初" in tail or "季初" in tail:
        return (start.isoformat(), start.isoformat())
    # “本月第2周”“上个月第3周”：按自然周切分该区间。
    week = _WEEK.search(tail)
    if week:
        number = cn_number(week.group(1))
        if number and 1 <= number <= 5:
            first = start + timedelta(days=(number - 1) * 7)
            if first <= end:
                return (first.isoformat(), min(first + timedelta(days=6), end).isoformat())
    if "上旬" in tail:
        return (start.isoformat(), start.replace(day=min(10, last)).isoformat())
    if "上半月" in tail:
        return (start.isoformat(), start.replace(day=min(15, last)).isoformat())
    if "下半月" in tail:
        return (start.replace(day=min(16, last)).isoformat(), end.isoformat())
    if "中旬" in tail:
        return (start.replace(day=11).isoformat(), start.replace(day=min(20, last)).isoformat())
    if "下旬" in tail:
        return (start.replace(day=21).isoformat(), end.isoformat())
    if "月初" in tail:
        return (start.isoformat(), start.isoformat())
    if "月中" in tail:
        point = start.replace(day=min(15, last)).isoformat()
        return (point, point)
    if "月底" in tail or "月末" in tail:
        return (end.isoformat(), end.isoformat())
    return window


def _week_window(monday: date) -> tuple[str, str]:
    return (monday.isoformat(), (monday + timedelta(days=6)).isoformat())


def _relative_windows(cleaned: str, today: date, spec: TimeSpec, has_windows: bool) -> list[tuple[str, str]]:
    windows: list[tuple[str, str]] = []
    # “昨天之前”“昨天以后”带方向词时，不再是单日窗口。
    day_direction = _RELATIVE_DAY_DIRECTION.search(cleaned)
    if day_direction:
        offset = {"大前天": 3, "前天": 2, "昨天": 1, "昨日": 1, "今天": 0, "今日": 0}[
            day_direction.group(1)
        ]
        point = today - timedelta(days=offset)
        spec.labels.append(day_direction.group(0))
        if day_direction.group(2) in ("以前", "之前"):
            # 口径与“5月底以前”一致：本年年初到该日的前一天。
            start, end = date(today.year, 1, 1), point - timedelta(days=1)
            if start <= end:
                return [(start.isoformat(), end.isoformat())]
            return []
        return [(point.isoformat(), today.isoformat())]
    # “昨天/前天/大前天/今天”按天成窗；否则规划层会把它们当成整个数据区间。
    days: list[date] = []
    for word, offset in (("大前天", 3), ("前天", 2), ("昨天", 1), ("昨日", 1), ("今天", 0), ("今日", 0)):
        if word == "前天" and "大前天" in cleaned:
            # “大前天”里包含“前天”，不能重复计入。
            continue
        if word in cleaned:
            days.append(today - timedelta(days=offset))
            spec.labels.append(word)
            if offset == 0:
                spec.relative_now = True
    if days:
        if len(days) == 1 and days[0] == today and has_windows:
            # “5月31日到今天”已经由方向性区间处理，不再补一个今天。
            return []
        # “今天和昨天”这类并列取最小到最大的一天，而不是只留第一个。
        return [(min(days).isoformat(), max(days).isoformat())]
    # “下下周”比“下周”再往后一周，必须先于“下周”判断。
    if "下下周" in cleaned or "下下个星期" in cleaned:
        start = today + timedelta(days=1)
        windows.append((start.isoformat(), (today + timedelta(days=14)).isoformat()))
        spec.labels.append("下下周")
        spec.future = True
        return windows
    # “下个季度”在数据区间之外，按未来处理。
    for word in ("下个季度", "下季度", "下一季度"):
        if word in cleaned:
            first = (today.month - 1) // 3 * 3 + 1
            next_first, next_year = first + 3, today.year
            if next_first > 12:
                next_first, next_year = next_first - 12, next_year + 1
            end_month = next_first + 2
            end_year = next_year
            if end_month > 12:
                end_month, end_year = end_month - 12, end_year + 1
            start = today + timedelta(days=1)
            windows.append((start.isoformat(), month_window(end_year, end_month)[1]))
            spec.labels.append(word)
            spec.future = True
            return windows
    for word, offset in RELATIVE_FUTURE.items():
        if word in cleaned:
            if word in ("以后", "之后") and (
                _MONTH.search(cleaned)
                or _YEAR.search(cleaned)
                or _YEAR_AFTER.search(cleaned)
                or _DIRECTIONAL.search(cleaned)
                or _MONTH_DAY_AFTER.search(cleaned)
                or _MONTH_EDGE_AFTER.search(cleaned)
                or _YEAR_EDGE_AFTER.search(cleaned)
            ):
                # “5月以后”不是“从明天起”，交给方向性区间处理。
                continue
            # 未来的问题落在数据区间之外，交给上层如实拒答。
            start = today + timedelta(days=1)
            windows.append((start.isoformat(), (today + timedelta(days=offset)).isoformat()))
            spec.labels.append(word)
            spec.future = True
            return windows
    # “本季度”“上季度”“上上季度”：按自然季度切，而不是退化成整年。
    # 并列写“本季度和上个季度”时两个都要保留，所以这里不再用 elif 串起来。
    rest_quarters = cleaned.replace("上上季度", "").replace("上上季", "")
    if "上上季度" in cleaned or "上上季" in cleaned:
        first = (today.month - 1) // 3 * 3 + 1
        end_month, end_year = first - 4, today.year
        while end_month <= 0:
            end_month += 12
            end_year -= 1
        start_month, start_year = end_month - 2, end_year
        if start_month <= 0:
            start_month, start_year = start_month + 12, start_year - 1
        window = (date(start_year, start_month, 1).isoformat(), month_window(end_year, end_month)[1])
        windows.append(_narrow_window(window, cleaned[cleaned.find("上上季"):]))
        spec.labels.append("上上季度")
    elif any(word in rest_quarters for word in _QUARTER_THIS):
        first = (today.month - 1) // 3 * 3 + 1
        window = (date(today.year, first, 1).isoformat(), month_window(today.year, first + 2)[1])
        windows.append(_narrow_window(window, cleaned[cleaned.find("本季"):]))
        spec.labels.append("本季度")
        # 同时问了“上个季度”时，判定时点要覆盖两个季度，不能只看今天。
        if not any(word in rest_quarters for word in _QUARTER_LAST):
            spec.current_only = True
    if any(word in rest_quarters for word in _QUARTER_LAST):
        first = (today.month - 1) // 3 * 3 + 1
        end_month, end_year = first - 1, today.year
        if end_month == 0:
            end_month, end_year = 12, today.year - 1
        start_month, start_year = end_month - 2, end_year
        if start_month <= 0:
            start_month, start_year = start_month + 12, start_year - 1
        window = (date(start_year, start_month, 1).isoformat(), month_window(end_year, end_month)[1])
        windows.append(_narrow_window(window, cleaned[cleaned.find("上季"):]))
        spec.labels.append("上季度")
    # 周粒度：“本周/上周/上上周/上上上周”按周一到周日切。
    week_monday = today - timedelta(days=today.weekday())
    if "上上上周" in cleaned or "上上上个星期" in cleaned:
        windows.append(_week_window(week_monday - timedelta(days=21)))
        spec.labels.append("上上上周")
    elif "上上周" in cleaned or "上上个星期" in cleaned:
        windows.append(_week_window(week_monday - timedelta(days=14)))
        spec.labels.append("上上周")
    elif "上周" in cleaned or "上个星期" in cleaned:
        windows.append(_week_window(week_monday - timedelta(days=7)))
        spec.labels.append("上周")
    elif "本周" in cleaned or "这周" in cleaned or "这个星期" in cleaned:
        windows.append(_week_window(week_monday))
        spec.labels.append("本周")
    # “本年度/本年”按整年处理。
    if "本年度" in cleaned or "本年" in cleaned:
        windows.append((date(today.year, 1, 1).isoformat(), date(today.year, 12, 31).isoformat()))
        spec.labels.append("本年度")
    # “最近3个月”“过去30天”“近半年”：从今天往回数，终点始终是今天。
    recent = _RECENT.search(cleaned)
    if recent and not has_windows:
        amount = cn_number(recent.group(1))
        unit = recent.group(2)
        if amount and amount > 0:
            if unit == "月":
                start = _shift_months(today, amount)
            elif unit == "年":
                start = _shift_months(today, amount * 12)
            elif unit in ("周", "星期"):
                start = today - timedelta(days=amount * 7 - 1)
            else:
                start = today - timedelta(days=amount - 1)
            windows.append((start.isoformat(), today.isoformat()))
            spec.labels.append(recent.group(0))
            if not recent.group(0).startswith("过去"):
                spec.current_only = True
    elif _RECENT_HALF.search(cleaned) and not has_windows:
        windows.append((_shift_months(today, 6).isoformat(), today.isoformat()))
        spec.labels.append("近半年")
    # “两年前”“三个季度前”“两个月前”“30天前”：取对应粒度的一整段。
    units_ago = _N_UNITS_AGO.search(cleaned) or _N_MONTHS_AGO.search(cleaned)
    if units_ago:
        amount = cn_number(units_ago.group(1))
        unit = units_ago.group(2) if _N_UNITS_AGO.search(cleaned) else "月"
        if amount and amount > 0:
            if unit in ("年",):
                target = today.year - amount
                windows.append((date(target, 1, 1).isoformat(), date(target, 12, 31).isoformat()))
            elif unit == "季度":
                anchor = _shift_months(today.replace(day=1), amount * 3)
                first = (anchor.month - 1) // 3 * 3 + 1
                windows.append((date(anchor.year, first, 1).isoformat(), month_window(anchor.year, first + 2)[1]))
            elif unit == "月":
                anchor = _shift_months(today.replace(day=1), amount)
                windows.append(month_window(anchor.year, anchor.month))
            elif unit in ("周", "星期"):
                windows.append(_week_window(week_monday - timedelta(days=7 * amount)))
            else:
                point = today - timedelta(days=amount)
                windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append(units_ago.group(0))
    if "上上个月" in cleaned or "上上月" in cleaned:
        marker = "上上个月" if "上上个月" in cleaned else "上上月"
        last_month_end = today.replace(day=1) - timedelta(days=1)
        anchor = last_month_end.replace(day=1) - timedelta(days=1)
        window = month_window(anchor.year, anchor.month)
        windows.append(_narrow_window(window, cleaned[cleaned.find(marker):]))
        spec.labels.append(marker)
    elif "上个月" in cleaned or "上月" in cleaned:
        marker = "上个月" if "上个月" in cleaned else "上月"
        anchor = today.replace(day=1) - timedelta(days=1)
        window = month_window(anchor.year, anchor.month)
        windows.append(_narrow_window(window, cleaned[cleaned.find(marker):]))
        spec.labels.append(marker)
    if "本月" in cleaned or "这个月" in cleaned:
        marker = "本月" if "本月" in cleaned else "这个月"
        window = month_window(today.year, today.month)
        windows.append(_narrow_window(window, cleaned[cleaned.find(marker):]))
        spec.labels.append(marker)
        spec.current_only = True
    if not has_windows and not windows:
        # “第0周/第9周”不是合法周次；和非法日期一样，按解析不出时间处理。
        bad_week = _WEEK.search(cleaned)
        if bad_week and not 1 <= (cn_number(bad_week.group(1)) or 0) <= 5:
            return []
        if (
            "月初" in cleaned
            or "月底" in cleaned
            or "月末" in cleaned
            or "月中" in cleaned
            or _WEEK.search(cleaned)
        ):
            # 没有月份时，“月底/月初/第2周”默认指本月。
            windows.append(_narrow_window(month_window(today.year, today.month), cleaned))
            spec.labels.append("本月")
        elif "今年" in cleaned:
            windows.append((date(today.year, 1, 1).isoformat(), date(today.year, 12, 31).isoformat()))
            spec.labels.append("今年")
        elif "去年" in cleaned:
            last_year = today.year - 1
            windows.append((date(last_year, 1, 1).isoformat(), date(last_year, 12, 31).isoformat()))
            spec.labels.append("去年")
        elif "前年" in cleaned:
            earlier = today.year - 2
            windows.append((date(earlier, 1, 1).isoformat(), date(earlier, 12, 31).isoformat()))
            spec.labels.append("前年")
    return windows


def _year_marker_before(text: str, position: int, today: date, fallback: int) -> int:
    """取某段文字之前最近的年份标记；没有就用兜底年份。"""
    prefix = text[:position]
    markers = [(match.start(), int(match.group(1))) for match in _YEAR.finditer(prefix)]
    for word, offset in (("前年", 2), ("去年", 1), ("今年", 0), ("本年", 0)):
        index = prefix.rfind(word)
        if index >= 0:
            markers.append((index, today.year - offset))
    return max(markers)[1] if markers else fallback


def _half_year_windows(cleaned: str, year: int, today: date, spec: TimeSpec) -> list[tuple[str, str]]:
    if _HALF_YEAR_CN_RANGE.search(cleaned):
        # 区间已经在上层合成一条连续窗口，这里不再拆成两段。
        return []
    windows: list[tuple[str, str]] = []
    for match in _HALF_YEAR.finditer(cleaned):
        # “去年上半年和今年下半年”：每个半年用它前面最近的年份，而不是整句第一个年份。
        item_year = _year_marker_before(cleaned, match.start(), today, year)
        if match.group(1) in ("上", "前"):
            start, end = date(item_year, 1, 1), date(item_year, 6, 30)
        else:
            start, end = date(item_year, 7, 1), date(item_year, 12, 31)
        windows.append((start.isoformat(), end.isoformat()))
        spec.labels.append(match.group(0))
    return windows


def _covered_months(windows: list[tuple[str, str]]) -> set[tuple[int, int]]:
    covered: set[tuple[int, int]] = set()
    for start, end in windows:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        year, month = first.year, first.month
        while (year, month) <= (last.year, last.month):
            covered.add((year, month))
            month += 1
            if month > 12:
                year, month = year + 1, 1
    return covered


def _month_and_day_windows(
    cleaned: str,
    year: int,
    today: date,
    spec: TimeSpec,
    allow_month_only: bool = True,
    covered_months: Optional[set[tuple[int, int]]] = None,
) -> list[tuple[str, str]]:
    """处理“6 月”“6 月 18 日”“六月第二周”“618”这类零散写法。"""
    windows: list[tuple[str, str]] = []

    def year_at(position: int, fallback: int) -> int:
        """每个“X月”优先用它前面最近的一个年份标记，而不是整句第一个年份。"""
        prefix = cleaned[:position]
        markers = [(match.start(), int(match.group(1))) for match in _YEAR.finditer(prefix)]
        for word, offset in (("前年", 2), ("去年", 1), ("今年", 0), ("本年", 0)):
            index = prefix.rfind(word)
            if index >= 0:
                markers.append((index, today.year - offset))
        return max(markers)[1] if markers else fallback

    active_year = year
    for match in _DASH_MONTH.finditer(cleaned):
        number = int(match.group(2))
        if 1 <= number <= 12:
            windows.append(month_window(int(match.group(1)), number))
            spec.labels.append(match.group(0))
    months = [
        (match.start(), cn_number(match.group(1)))
        for match in _MONTH.finditer(cleaned)
        if cn_number(match.group(1)) and 1 <= (cn_number(match.group(1)) or 0) <= 12
    ]
    if not months:
        if "618" in cleaned:
            day = date(year, 6, 18)
            spec.labels.append("618")
            return [(day.isoformat(), day.isoformat())]
        # 写了“13月”这类非法月份时，不要再把后面的“5日”补成本月 5 日。
        invalid_month = any(
            number is not None and not 1 <= number <= 12
            for number in (cn_number(match.group(1)) for match in _MONTH.finditer(cleaned))
        )
        if not windows and not invalid_month:
            # 只写“5号”时，直接检索没有上一轮月份可继承，按当前月份补全。
            for match in _DAY.finditer(cleaned):
                day_number = cn_number(match.group(1))
                if day_number and 1 <= day_number <= 31:
                    point = _clamp_day(year, today.month, day_number)
                    windows.append((point.isoformat(), point.isoformat()))
                    spec.labels.append(match.group(0))
        return windows

    for position, month in months:
        active_year = year_at(position, active_year)
        month_year = active_year
        next_month = next((p for p, _ in months if p > position), len(cleaned))
        segment = cleaned[position:next_month]
        week = _WEEK.search(segment)
        if week:
            number = cn_number(week.group(1)) or 1
            start = _clamp_day(month_year, month, (number - 1) * 7 + 1)
            end = _clamp_day(month_year, month, number * 7)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月第%d周" % (month, number))
            continue
        if "上旬" in segment:
            start = _clamp_day(month_year, month, 1)
            end = _clamp_day(month_year, month, 10)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月上旬" % month)
            continue
        if "上半月" in segment:
            start = _clamp_day(month_year, month, 1)
            end = _clamp_day(month_year, month, 15)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月上半月" % month)
            continue
        if "下半月" in segment:
            start = _clamp_day(month_year, month, 16)
            end = _clamp_day(month_year, month, 31)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月下半月" % month)
            continue
        if "中旬" in segment:
            start = _clamp_day(month_year, month, 11)
            end = _clamp_day(month_year, month, 20)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月中旬" % month)
            continue
        if "下旬" in segment:
            start = _clamp_day(month_year, month, 21)
            end = _clamp_day(month_year, month, 31)
            windows.append((start.isoformat(), end.isoformat()))
            spec.labels.append("%d月下旬" % month)
            continue
        if "月初" in segment:
            point = _clamp_day(month_year, month, 1)
            windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append("%d月初" % month)
            continue
        if "月中" in segment:
            point = _clamp_day(month_year, month, 15)
            windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append("%d月中" % month)
            continue
        if "月底" in segment or "月末" in segment:
            point = _clamp_day(month_year, month, 31)
            windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append("%d月底" % month)
            continue
        days = [cn_number(match.group(1)) for match in _DAY.finditer(segment)]
        days = [day for day in days if day and 1 <= day <= 31]
        if not days:
            if not allow_month_only and (month_year, month) in (covered_months or set()):
                # 这个“6月”是“6月18日至20日”被吃掉范围后残留的月份，不能再扩成整月。
                continue
            windows.append(month_window(month_year, month))
            spec.labels.append("%d月" % month)
            continue
        for day in days:
            point = _clamp_day(month_year, month, day)
            windows.append((point.isoformat(), point.isoformat()))
            spec.labels.append("%d月%d日" % (month, day))
    return windows


def loose_days(text: str) -> list[int]:
    """只说了“8 号”没说月份时，把日号拿出来，交给追问用上一轮的月份补全。"""
    cleaned = text.replace(" ", "")
    if _MONTH.search(cleaned):
        return []
    days = [cn_number(match.group(1)) for match in _DAY.finditer(cleaned)]
    return [day for day in days if day and 1 <= day <= 31]


def _as_of(spec: TimeSpec, today: date) -> date:
    """“当时有效”的判定时点：问的是过去，就用那段时间的最后一天。"""
    if not spec.windows:
        return today
    latest = max(window[1] for window in spec.windows)
    asked = date.fromisoformat(latest)
    return min(asked, today)
