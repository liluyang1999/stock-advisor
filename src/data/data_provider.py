from __future__ import annotations

import http.client
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation

from domain import money
from domain.history import EXCHANGE_TIMEZONE, calendar_day, chronological_history
from domain.models import DailyBar, FundFlow, MarketSnapshot, Quote, StockSymbol
from domain.numeric import finite_float

# 浏览器 UA：含 "Python" 的 UA 会被东方财富 clist 接口拒绝（连接被直接关闭）。
BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# 单次响应字节上限：read(MAX+1) 后若超限即拒。socket 超时只挡"无数据"，挡不住慢速/巨大响应，
# 少了这道字节墙，一个被中间人替换或行为异常的源可以把任意大的响应整包读进内存。真实行情响应
# 远小于此，此值仅作 DoS / 内存上界。
MAX_RESPONSE_BYTES = 16 * 1024 * 1024  # 16 MiB

# 全市场快照：一次分页调用即可覆盖全 A 股；fs 选取沪深主板/创业板/科创板/北交所。
CLIST_FS = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23,m:0+t:81+s:2048"
CLIST_FIELDS = "f12,f13,f14,f2,f3,f4,f5,f6,f7,f8,f9,f10,f20,f21,f22,f23,f24,f25"
# 多个对等主机做回退；按代码稳定排序，避免涨跌幅变动让跨页条目跳过或重复。
# 服务端可能把每页限制为100条，因此默认最多100页；全部页面共用一次操作预算。
CLIST_HOSTS = ("push2.eastmoney.com", "push2delay.eastmoney.com")
CLIST_URL = (
    "https://{host}/api/qt/clist/get"
    "?pn={pn}&pz={pz}&po=1&np=1&fltt=2&invt=2&fid=f12"
    f"&fs={CLIST_FS}&fields={CLIST_FIELDS}"
)


QUOTE_URL = (
    "https://push2.eastmoney.com/api/qt/stock/get"
    "?secid={secid}"
    "&fields=f43,f44,f45,f46,f47,f48,f57,f58,f60,f86,f168,f170"
)
SINA_QUOTE_URL = "https://hq.sinajs.cn/list={symbol}"
HISTORY_URL = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get"
    "?secid={secid}&fields1=f1,f2,f3,f4,f5,f6"
    "&fields2=f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61"
    "&klt=101&fqt=1&end=20500101&lmt={limit}"
)
SINA_HISTORY_URL = (
    "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData"
    "?symbol={symbol}&scale=240&ma=no&datalen={limit}"
)
TENCENT_FQ_HISTORY_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{limit},qfq"
)
TENCENT_HISTORY_URL = (
    "https://web.ifzq.gtimg.cn/appstock/app/kline/kline?param={symbol},day,,,{limit}"
)
# 个股资金流（主力净流入日线）。该接口偶发被限流/拒连，调用方需降级处理、不得阻塞主流程。
# push2 的实时端即使指定 lmt 也可能只有当天一行。五日汇总优先查询历史主机。
FUND_FLOW_HOSTS = ("push2his.eastmoney.com", "push2.eastmoney.com")
FUND_FLOW_URL = (
    "https://{host}/api/qt/stock/fflow/kline/get"
    "?lmt={limit}&klt=101&secid={secid}"
    "&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56,f57"
)


class MarketDataError(RuntimeError):
    pass


class _RejectRedirects(urllib.request.HTTPRedirectHandler):
    """来源切换只走明确列出的备用源，避免跟随降级或在跳转时无界读取。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise MarketDataError("行情接口返回重定向，已拒绝跳转。")


_http = threading.local()


def open_market_request(request: urllib.request.Request, timeout: float):
    # 每个 worker 独享 opener，复用证书上下文，不改进程级 urllib 配置。
    if not hasattr(_http, "opener"):
        _http.opener = urllib.request.build_opener(_RejectRedirects())
    return _http.opener.open(request, timeout=timeout)


class EastmoneyProvider:
    def __init__(self, timeout: float = 8.0, max_retries: int = 3):
        self.timeout = timeout
        self.max_retries = max(1, max_retries)

    def fetch_quote(self, symbol: StockSymbol) -> Quote:
        try:
            payload = self._request(QUOTE_URL.format(secid=symbol.secid))
            return parse_quote_payload(symbol, payload)
        except MarketDataError as primary_error:
            try:
                payload = self._request(
                    SINA_QUOTE_URL.format(symbol=symbol.normalized),
                    headers={"Referer": "https://finance.sina.com.cn/"},
                    encoding="gb18030",
                )
                return parse_sina_quote_payload(symbol, payload)
            except MarketDataError as fallback_error:
                raise MarketDataError(
                    f"实时行情获取失败：{primary_error}；备用源也失败：{fallback_error}"
                ) from fallback_error

    def fetch_history(self, symbol: StockSymbol, limit: int = 120) -> list[DailyBar]:
        limit = _positive_int(limit, 120)
        errors: list[str] = []

        try:
            payload = self._request(HISTORY_URL.format(secid=symbol.secid, limit=limit))
            rows = parse_history_payload(payload, symbol=symbol)
            if rows:
                return rows
            errors.append("东方财富历史日线为空")
        except (MarketDataError, ValueError) as exc:
            errors.append(f"东方财富历史日线失败：{exc}")

        try:
            payload = self._request(
                SINA_HISTORY_URL.format(symbol=symbol.normalized, limit=limit),
                headers={"Referer": "https://finance.sina.com.cn/"},
                encoding="gb18030",
            )
            rows = parse_sina_history_payload(payload)
            if rows:
                return rows
            errors.append("新浪历史日线为空")
        except (MarketDataError, ValueError) as exc:
            errors.append(f"新浪历史日线失败：{exc}")

        for label, url in (
            (
                "腾讯前复权日线",
                TENCENT_FQ_HISTORY_URL.format(symbol=symbol.normalized, limit=limit),
            ),
            ("腾讯普通日线", TENCENT_HISTORY_URL.format(symbol=symbol.normalized, limit=limit)),
        ):
            try:
                payload = self._request(
                    url,
                    headers={"Referer": "https://gu.qq.com/"},
                )
                rows = parse_tencent_history_payload(symbol, payload)
                if rows:
                    return rows
                errors.append(f"{label}为空")
            except (MarketDataError, ValueError) as exc:
                errors.append(f"{label}失败：{exc}")

        raise MarketDataError("；".join(errors) or "历史日线获取失败")

    def fetch_market_snapshot(
        self, page_size: int = 100, max_pages: int = 100
    ) -> list[MarketSnapshot]:
        """分页拉取全 A 股实时快照，多个对等主机做回退。全部失败才报错。"""
        page_size = _positive_int(page_size, 100)
        max_pages = _positive_int(max_pages, 100)
        errors: list[str] = []
        for host in CLIST_HOSTS:
            try:
                rows = self._fetch_clist_all_pages(host, page_size, max_pages)
            except (MarketDataError, ValueError) as exc:
                errors.append(f"{host} 失败：{exc}")
                continue
            if rows:
                return rows
            errors.append(f"{host} 返回为空")
        raise MarketDataError("全市场行情获取失败：" + "；".join(errors))

    def fetch_fund_flow(self, symbol: StockSymbol, limit: int = 6) -> FundFlow:
        """个股主力资金流（日线）。多主机回退；全部失败才报错，由调用方降级处理。"""
        limit = _positive_int(limit, 6)
        errors: list[str] = []
        for host in FUND_FLOW_HOSTS:
            url = FUND_FLOW_URL.format(host=host, limit=max(5, limit), secid=symbol.secid)
            url += f"&_={int(time.time() * 1000)}"
            try:
                payload = self._request(url)
            except (MarketDataError, ValueError) as exc:
                errors.append(f"{host} 失败：{exc}")
                continue
            flow = parse_fund_flow_payload(payload, limit=limit, symbol=symbol)
            if flow is not None:
                return flow
            errors.append(f"{host} 资金流为空")
        raise MarketDataError("资金流获取失败：" + "；".join(errors))

    def _fetch_clist_all_pages(
        self, host: str, page_size: int, max_pages: int
    ) -> list[MarketSnapshot]:
        collected: list[MarketSnapshot] = []
        seen: set[str] = set()
        total: int | None = None
        for pn in range(1, max(1, int(max_pages)) + 1):
            try:
                # 追加时间戳缓存破坏参数，更接近浏览器请求，规避中间缓存/部分 WAF 拦截。
                url = (
                    CLIST_URL.format(host=host, pn=pn, pz=page_size)
                    + f"&_={int(time.time() * 1000)}"
                )
                payload = self._request(url)
            except MarketDataError, ValueError:
                if pn == 1:
                    raise
                break  # 已取到部分数据，后续页失败则返回已有部分
            if total is None:
                total = _clist_total(payload)
            rows = parse_clist_payload(payload)
            if not rows:
                break
            for row in rows:
                if row.code in seen:
                    continue
                seen.add(row.code)
                collected.append(row)
            if total is not None and len(collected) >= total:
                break
        return collected

    def _request(
        self, url: str, headers: dict[str, str] | None = None, encoding: str | None = None
    ) -> str:
        # 用干净的浏览器 UA：东方财富 clist 等接口会对含 "Python" 的 UA 直接断开连接
        # （Remote end closed connection without response）。不要带 Connection: close。
        merged_headers = {
            "User-Agent": BROWSER_USER_AGENT,
            "Referer": "https://quote.eastmoney.com/",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9",
        }
        if headers:
            merged_headers.update(headers)
        request = urllib.request.Request(
            url,
            headers=merged_headers,
        )
        last_error: BaseException | None = None
        for attempt in range(self.max_retries):
            try:
                with open_market_request(request, timeout=self.timeout) as response:
                    return read_market_response(response, encoding, MAX_RESPONSE_BYTES)
            except (
                urllib.error.URLError,
                TimeoutError,
                http.client.RemoteDisconnected,
                ConnectionError,
                OSError,
            ) as exc:
                last_error = exc
                if attempt < self.max_retries - 1:
                    time.sleep(0.35 * (attempt + 1))
                    continue
        raise MarketDataError(f"行情接口请求失败：{last_error}") from last_error


def read_market_response(response, encoding: str | None, limit: int) -> str:
    """两个 urllib 入口共用响应边界，避免部分响应或错误页面被解析成有效行情。"""
    if getattr(response, "status", 200) != 200:
        raise MarketDataError("行情接口未返回完整的 HTTP 200 响应。")
    headers = response.headers
    # 允许各来源实际使用的 JSON、纯文本和 JavaScript，兼容没有类型声明的旧响应。
    get_header = getattr(headers, "get", None)
    if get_header and get_header("Content-Type"):
        mime = headers.get_content_type()
        if mime not in {
            "application/json",
            "text/json",
            "text/plain",
            "application/javascript",
            "text/javascript",
            "application/x-javascript",
        }:
            raise MarketDataError("行情接口返回了不支持的内容类型。")
    size = get_header("Content-Length") if get_header else None
    raw = response.read(limit + 1)
    if len(raw) > limit:
        raise MarketDataError(f"行情响应超过 {limit} 字节上限")
    if size is not None and size.strip() != str(len(raw)):
        raise MarketDataError("行情接口响应长度与声明不一致。")
    try:
        return raw.decode(encoding or headers.get_content_charset() or "utf-8")
    except (LookupError, UnicodeError) as exc:
        raise MarketDataError("行情接口响应编码无效。") from exc


def parse_quote_payload(symbol: StockSymbol, payload: str) -> Quote:
    data = _json_object(payload).get("data")
    if not isinstance(data, dict):
        raise MarketDataError(f"{symbol.display} 未返回有效实时行情。")
    response_code = data.get("f57")
    if response_code not in (None, "", "-") and str(response_code).strip() != symbol.code:
        raise MarketDataError("实时行情响应证券代码与请求不一致。")

    last = _scaled_price(data.get("f43"), "最新价")
    open_price = _scaled_price(data.get("f46"), "开盘价")
    high = _scaled_price(data.get("f44"), "最高价")
    low = _scaled_price(data.get("f45"), "最低价")
    previous_close = _scaled_price(data.get("f60"), "昨收价")
    high, low = _ohlc_envelope(open_price, last, high, low)
    change_pct = _scaled_percent(data.get("f170"))
    if change_pct is None and previous_close:
        change_pct = float((last - previous_close) / previous_close * 100)
    raw_volume = _optional_decimal(data.get("f47")) or Decimal(0)
    volume = _scaled_volume(max(Decimal(0), raw_volume), 2)
    if volume is None:
        raise MarketDataError("实时行情成交量超出有效数值范围。")

    return Quote(
        symbol=symbol,
        name=str(data.get("f58") or symbol.display),
        last=last,
        open=open_price,
        high=high,
        low=low,
        previous_close=previous_close,
        volume=int(volume),
        amount=_nonnegative_float(data.get("f48")),
        turnover_rate=_scaled_nonnegative_percent(data.get("f168")),
        change_pct=change_pct or 0.0,
        timestamp=_quote_timestamp(data.get("f86")),
    )


def _quote_timestamp(value: object) -> str:
    # Supplier reference: quote.eastmoney.com/newstatic/build/vendor.js maps f86 to
    # transTradeTime, which constructs new Date(1000 * f86). It is not fetch time.
    seconds = finite_float(value)
    if seconds is None or seconds <= 0:
        return ""
    try:
        return datetime.fromtimestamp(seconds, EXCHANGE_TIMEZONE).isoformat(timespec="seconds")
    except ValueError, OverflowError, OSError:
        return ""


def parse_sina_quote_payload(symbol: StockSymbol, payload: str) -> Quote:
    match = re.fullmatch(
        r'(?:var\s+)?hq_str_([a-zA-Z]{2}[0-9]{6})\s*=\s*"([^"\r\n]*)"\s*;?',
        payload.strip(),
    )
    if not match:
        raise MarketDataError(f"{symbol.display} 备用实时行情结构无效。")
    if match[1].lower() != symbol.normalized:
        raise MarketDataError("备用实时行情响应证券代码与请求不一致。")
    parts = match[2].split(",")
    if len(parts) < 10 or not parts[0]:
        raise MarketDataError(f"{symbol.display} 备用实时行情为空。")

    name = parts[0]
    open_price = _positive_float(parts[1], "开盘价")
    previous_close = _positive_float(parts[2], "昨收价")
    last = _positive_float(parts[3], "最新价")
    high = _positive_float(parts[4], "最高价")
    low = _positive_float(parts[5], "最低价")
    high, low = _ohlc_envelope(open_price, last, high, low)
    volume = _nonnegative_int(parts[8])
    amount = _nonnegative_float(parts[9])
    change_pct = float((last - previous_close) / previous_close * 100) if previous_close else 0.0
    timestamp = ""
    if len(parts) > 31:
        timestamp = f"{parts[30]} {parts[31]}".strip()

    return Quote(
        symbol=symbol,
        name=name,
        last=last,
        open=open_price,
        high=high,
        low=low,
        previous_close=previous_close,
        volume=volume,
        amount=amount,
        turnover_rate=0.0,
        change_pct=change_pct,
        timestamp=timestamp,
    )


@dataclass(frozen=True)
class HistoryResponse:
    rows: list[DailyBar]
    notes: tuple[str, ...] = ()
    adjustment: str = ""


def _history_response(response: HistoryResponse, *, recompute: bool = False) -> HistoryResponse:
    rows = response.rows
    ordered = chronological_history(rows)
    notes = (
        (f"日线按日期排序并清理完全相同的重复记录：{len(rows)} 条 → {len(ordered)} 条。",)
        if rows != ordered
        else ()
    )
    return replace(
        response,
        rows=_ordered_fallback_history(ordered) if recompute else ordered,
        notes=response.notes + notes,
    )


def _history_cleaning_notes(dropped: int, corrected: int) -> tuple[str, ...]:
    if not dropped and not corrected:
        return ()
    return (f"日线数值校验：丢弃 {dropped} 条无效记录，修正 {corrected} 条高低价或成交量记录。",)


def parse_history_response(payload: str, *, symbol: StockSymbol | None = None) -> HistoryResponse:
    return _history_response(_eastmoney_history_rows(payload, symbol=symbol))


def parse_sina_history_response(payload: str) -> HistoryResponse:
    return _history_response(_sina_history_rows(payload), recompute=True)


def parse_tencent_history_response(symbol: StockSymbol, payload: str) -> HistoryResponse:
    return _history_response(_tencent_history_rows(symbol, payload), recompute=True)


# Existing callers keep the plain list contract; production transport also carries notes.
def parse_history_payload(payload: str, *, symbol: StockSymbol | None = None) -> list[DailyBar]:
    return parse_history_response(payload, symbol=symbol).rows


def parse_sina_history_payload(payload: str) -> list[DailyBar]:
    return parse_sina_history_response(payload).rows


def parse_tencent_history_payload(symbol: StockSymbol, payload: str) -> list[DailyBar]:
    return parse_tencent_history_response(symbol, payload).rows


def _eastmoney_history_rows(payload: str, *, symbol: StockSymbol | None = None) -> HistoryResponse:
    root = _json_object(payload)
    data = root.get("data")
    if not isinstance(data, dict):
        return HistoryResponse([])
    _check_identity(data, symbol, "历史日线")

    rows: list[DailyBar] = []
    raw_rows = data.get("klines") or []
    corrected = 0
    for line in raw_rows:
        parts = str(line).split(",")
        if len(parts) < 11:
            continue
        open_price = money.parse_money(parts[1])
        close = money.parse_money(parts[2])
        high = money.parse_money(parts[3])
        low = money.parse_money(parts[4])
        volume = _optional_decimal(parts[5])
        amount = _optional_float(parts[6])
        pct_change = _optional_float(parts[8])
        turnover_rate = _optional_float(parts[10])
        if (
            open_price is None
            or close is None
            or high is None
            or low is None
            or volume is None
            or amount is None
            or pct_change is None
            or turnover_rate is None
        ):
            continue
        if open_price <= 0 or close <= 0 or high <= 0 or low <= 0:
            continue
        if volume < 0 or amount < 0 or turnover_rate < 0:
            continue
        shares = _scaled_volume(volume, 2)
        if shares is None:
            continue
        corrected_high, corrected_low = _ohlc_envelope(open_price, close, high, low)
        corrected += (corrected_high, corrected_low) != (high, low) or int(shares) != shares
        high, low = corrected_high, corrected_low
        rows.append(
            DailyBar(
                date=parts[0],
                open=open_price,
                close=close,
                high=high,
                low=low,
                volume=int(shares),
                amount=amount,
                pct_change=pct_change,
                turnover_rate=turnover_rate,
            )
        )
    return HistoryResponse(
        rows,
        _history_cleaning_notes(len(raw_rows) - len(rows), corrected),
        adjustment="前复权请求",
    )


def _sina_history_rows(payload: str) -> HistoryResponse:
    items = _json_array(payload)
    rows: list[DailyBar] = []
    corrected = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        bar, repaired = _daily_bar_from_ohlcv(
            date=item.get("day"),
            open_value=item.get("open"),
            close_value=item.get("close"),
            high_value=item.get("high"),
            low_value=item.get("low"),
            volume_value=item.get("volume"),
            previous_close=None,
        )
        if bar is None:
            continue
        corrected += repaired
        rows.append(bar)
    return HistoryResponse(
        rows, _history_cleaning_notes(len(items) - len(rows), corrected), adjustment="不复权"
    )


def _tencent_history_rows(symbol: StockSymbol, payload: str) -> HistoryResponse:
    root = _json_object(payload)
    data = root.get("data")
    if not isinstance(data, dict):
        return HistoryResponse([])

    bucket = data.get(symbol.normalized) or data.get(symbol.normalized.upper())
    if not isinstance(bucket, dict):
        return HistoryResponse([])

    key = "qfqday" if bucket.get("qfqday") else "day"
    raw_rows = bucket.get(key) or []
    if not isinstance(raw_rows, list):
        return HistoryResponse([])

    rows: list[DailyBar] = []
    corrected = 0
    for item in raw_rows:
        if not isinstance(item, list | tuple) or len(item) < 6:
            continue
        bar, repaired = _daily_bar_from_ohlcv(
            date=item[0],
            open_value=item[1],
            close_value=item[2],
            high_value=item[3],
            low_value=item[4],
            volume_value=item[5],
            previous_close=None,
            volume_decimal_places=2,
        )
        if bar is None:
            continue
        corrected += repaired
        rows.append(bar)
    return HistoryResponse(
        rows,
        _history_cleaning_notes(len(raw_rows) - len(rows), corrected),
        adjustment="前复权" if key == "qfqday" else "不复权",
    )


def _ordered_fallback_history(rows: list[DailyBar]) -> list[DailyBar]:
    ordered = chronological_history(rows)
    return [
        replace(
            bar,
            pct_change=round(float((bar.close / ordered[i - 1].close - 1) * 100), 4) if i else 0.0,
        )
        for i, bar in enumerate(ordered)
    ]


@dataclass(frozen=True)
class SnapshotPage:
    rows: list[MarketSnapshot]
    raw_count: int
    dropped_count: int = 0
    total: int | None = None


def parse_clist_payload(payload: str) -> list[MarketSnapshot]:
    """兼容列表接口；生产分页使用严格页面信封区分空尾页和无效页面。"""
    return parse_clist_response(payload, strict=False).rows


def parse_clist_response(payload: str, *, strict: bool = True) -> SnapshotPage:
    """解析单页 clist，保留过滤前条数；同页同代码的有效行情冲突则拒绝。"""
    data = _json_object(payload).get("data")
    if not isinstance(data, dict):
        if strict:
            raise MarketDataError("全市场页面 data 结构无效。")
        return SnapshotPage([], 0)
    diff = data.get("diff")
    if not isinstance(diff, list):
        if strict:
            raise MarketDataError("全市场页面 diff 必须是列表，不能作为空尾页。")
        return SnapshotPage([], 0)

    rows: list[MarketSnapshot] = []
    for item in diff:
        if not isinstance(item, dict):
            continue
        price = money.parse_money(item.get("f2"))
        code = str(item.get("f12") or "").strip()
        if price is None or price <= 0 or not code:
            continue
        if strict and not re.fullmatch(r"[0-9]{6}", code):
            continue
        change_pct = _optional_float(item.get("f3"))
        change = money.parse_money(item.get("f4"))
        volume = _optional_decimal(item.get("f5"))
        amount = _optional_float(item.get("f6"))
        amplitude = _optional_float(item.get("f7"))
        turnover_rate = _optional_float(item.get("f8"))
        if (
            change_pct is None
            or change is None
            or volume is None
            or amount is None
            or amplitude is None
            or turnover_rate is None
        ):
            continue
        market_id = _market_id(item.get("f13"))
        if market_id is None:
            continue
        shares = _scaled_volume(max(Decimal(0), volume), 2)
        if shares is None:
            continue
        rows.append(
            MarketSnapshot(
                code=code,
                market_id=market_id,
                name=str(item.get("f14") or code),
                price=price,
                change_pct=change_pct,
                change=change,
                volume=int(shares),
                amount=max(0.0, amount),
                amplitude=max(0.0, amplitude),
                turnover_rate=max(0.0, turnover_rate),
                pe_ttm=_optional_float(item.get("f9")),
                volume_ratio=_optional_nonnegative_float(item.get("f10")),
                total_cap=_optional_nonnegative_float(item.get("f20")),
                float_cap=_optional_nonnegative_float(item.get("f21")),
                speed=_optional_float(item.get("f22")),
                pb=_optional_float(item.get("f23")),
                change_60d=_optional_float(item.get("f24")),
                change_ytd=_optional_float(item.get("f25")),
            )
        )
    unique: dict[str, MarketSnapshot] = {}
    for row in rows:
        previous = unique.get(row.code)
        if previous is not None and previous != row:
            raise MarketDataError("同页存在相同证券代码的冲突行情。")
        unique[row.code] = row
    return SnapshotPage(list(unique.values()), len(diff), len(diff) - len(rows), _total(data))


def _market_id(value: object) -> str | None:
    number = finite_float(value)
    if number is None or not number.is_integer():
        return None
    market = int(number)
    return str(market) if market in (0, 1) else None


def _check_identity(data: dict, symbol: StockSymbol | None, channel: str) -> None:
    if symbol is None:
        return
    code, market = data.get("code"), data.get("market")
    if code not in (None, "", "-") and str(code).strip() != symbol.code:
        raise MarketDataError(f"{channel}响应证券代码与请求不一致。")
    if market not in (None, "", "-") and _market_id(market) != symbol.secid.split(".", 1)[0]:
        raise MarketDataError(f"{channel}响应证券市场与请求不一致。")


def parse_fund_flow_payload(
    payload: str, limit: int = 5, *, symbol: StockSymbol | None = None
) -> FundFlow | None:
    """按至少五个唯一交易日期汇总；缺失净额不能被旧数据或零冒充。"""
    data = _json_object(payload).get("data")
    if not isinstance(data, dict):
        return None
    _check_identity(data, symbol, "资金流")
    raw_rows = data.get("klines") or []
    if not isinstance(raw_rows, list):
        raise MarketDataError("资金流日线结构无效。")
    by_day: dict[str, float | None] = {}
    for line in raw_rows:
        parts = str(line).split(",")
        if not parts[0]:
            continue
        try:
            day = calendar_day(parts[0]).isoformat()
        except ValueError as exc:
            if len(parts) < 2:
                continue  # A non-row such as "bad" has no dated amount to promote.
            raise MarketDataError(f"资金流{exc}") from exc
        value = _optional_float(parts[1]) if len(parts) > 1 else None
        if day in by_day and by_day[day] != value:
            raise MarketDataError(f"同一交易日存在冲突资金流：{day}")
        by_day[day] = value
    if not by_day:
        return None
    days = sorted(by_day)
    if any(by_day[day] is None for day in days[-5:]):
        raise MarketDataError("资金流最近交易日窗口存在缺失或无效净额，暂不能计算今日及近5日数据。")
    if len(days) < 5:
        raise MarketDataError("资金流有效交易日期不足5日，暂不能计算近5日累计，请稍后重试。")
    rows: list[tuple[str, float]] = []
    for day in days:
        value = by_day[day]
        if value is not None:
            rows.append((day, value))
    total = sum(value for _, value in rows[-5:])
    if not math.isfinite(total):
        raise MarketDataError("资金流近5日累计无效。")
    recent = rows[-_positive_int(limit, 5) :]
    return FundFlow(today_main=rows[-1][1], main_5d=total, recent=recent)


def _clist_total(payload: str) -> int | None:
    try:
        data = _json_object(payload).get("data")
    except MarketDataError:
        return None
    if not isinstance(data, dict):
        return None
    return _total(data)


def _total(data: dict) -> int | None:
    total = finite_float(data.get("total"))
    if total is None or total < 0 or not total.is_integer():
        return None
    return int(total)


def _optional_float(value: object) -> float | None:
    return finite_float(value)


def _optional_decimal(value: object) -> Decimal | None:
    """保留原始十进制数值；float 仅校验指标可接受范围，不回写数量。"""
    if isinstance(value, bool):
        return None
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation, ValueError:
        return None
    return number if finite_float(number) is not None else None


def _scaled_volume(volume: Decimal, decimal_places: int) -> Decimal | None:
    """十进制单位换算（股=0，手=2）；元组构造不受 Decimal 上下文精度舍入。"""
    if not volume:
        return Decimal(0)
    sign, digits, exponent = volume.as_tuple()
    if not isinstance(exponent, int):
        return None
    shares = Decimal((sign, digits, exponent + decimal_places))
    return shares if finite_float(shares) is not None else None


def _optional_nonnegative_float(value: object) -> float | None:
    number = _optional_float(value)
    if number is None or number < 0:
        return None
    return number


def _ohlc_envelope(
    open_price: Decimal, close_or_last: Decimal, high: Decimal, low: Decimal
) -> tuple[Decimal, Decimal]:
    return max(high, open_price, close_or_last), min(low, open_price, close_or_last)


def _positive_int(value: object, default: int) -> int:
    number = finite_float(value)
    if number is None:
        return max(1, int(default))
    return max(1, int(number))


def _decode_payload(payload: str) -> object:
    text = payload.strip().removeprefix("\ufeff")
    # 只剥离完整的 JSONP 回调，禁止从任意 HTML、错误提示或残缺数组中截取对象。
    if not text.startswith(("{", "[")):
        callback = re.fullmatch(r"[\w$.]+\s*\((.*)\)\s*;?", text, re.DOTALL)
        if callback:
            text = callback[1]
    try:
        return json.loads(text, parse_float=_optional_decimal)
    except (ValueError, RecursionError) as exc:
        raise MarketDataError("行情接口返回不是有效 JSON。") from exc


def _json_object(payload: str) -> dict:
    root = _decode_payload(payload)
    if not isinstance(root, dict):
        raise MarketDataError("行情接口返回结构无效。")
    return root


def _json_array(payload: str) -> list:
    root = _decode_payload(payload)
    if not isinstance(root, list):
        raise MarketDataError("行情接口返回结构无效。")
    return root


def _daily_bar_from_ohlcv(
    *,
    date: object,
    open_value: object,
    close_value: object,
    high_value: object,
    low_value: object,
    volume_value: object,
    previous_close: Decimal | None,
    volume_decimal_places: int = 0,
) -> tuple[DailyBar | None, bool]:
    """返回有效日线及是否修正过 OHLC/成交量，供调用方累计清洗说明。"""
    date_text = str(date or "").strip()
    open_price = money.parse_money(open_value)
    close = money.parse_money(close_value)
    high = money.parse_money(high_value)
    low = money.parse_money(low_value)
    if not date_text or open_price is None or open_price <= 0 or close is None or close <= 0:
        return None, False
    original_high, original_low = high, low
    if high is None or high <= 0:
        high = max(open_price, close)
    if low is None or low <= 0:
        low = min(open_price, close)
    high = max(high, open_price, close)
    low = min(low, open_price, close)

    raw_volume = _optional_decimal(volume_value)
    if raw_volume is None or raw_volume < 0:
        return None, False
    shares = _scaled_volume(raw_volume, volume_decimal_places)
    if shares is None:
        return None, False
    volume = int(shares)
    amount = finite_float(volume * close)
    if amount is None:
        return None, False
    pct_change = 0.0
    if previous_close and previous_close > 0:
        pct_change = float((close - previous_close) / previous_close * 100)
    bar = DailyBar(
        date=date_text,
        open=open_price,
        close=close,
        high=high,
        low=low,
        volume=volume,
        amount=amount,
        pct_change=round(pct_change, 4),
        turnover_rate=0.0,
    )
    repaired = (high, low) != (
        original_high,
        original_low,
    ) or volume != shares
    return bar, repaired


def _scaled_price(value: object, label: str) -> Decimal:
    price = money.scaled_price(value, 100)
    if price is None or price <= 0:
        raise MarketDataError(f"{label} 缺失或无效。")
    return price


def _positive_float(value: object, label: str) -> Decimal:
    price = money.positive_money(value)
    if price is None:
        raise MarketDataError(f"{label} 缺失或无效。")
    return price


def _scaled_percent(value: object) -> float | None:
    # 无效涨跌幅必须保留缺失语义，让报价入口按最新价/昨收价重算；零值是有效数据。
    number = finite_float(value)
    return None if number is None else round(number / 100, 4)


def _scaled_nonnegative_percent(value: object) -> float:
    number = _scaled_percent(value)
    if number is None or number < 0:
        return 0.0
    return number


def _safe_float(value: object) -> float:
    number = finite_float(value)
    return 0.0 if number is None else number


def _nonnegative_float(value: object) -> float:
    return max(0.0, _safe_float(value))


def _nonnegative_int(value: object) -> int:
    number = _optional_decimal(value)
    return 0 if number is None else int(max(Decimal(0), number))
