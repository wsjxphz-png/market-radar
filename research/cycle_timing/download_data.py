#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""下载并缓存周期择时回测所需数据。仅研究目录，不碰生产代码。"""
import re
import time
import traceback
from pathlib import Path
from urllib.parse import urljoin

import akshare as ak
import numpy as np
import pandas as pd
import requests

BASE = Path(__file__).parent
CACHE = BASE / "cache"
CACHE.mkdir(parents=True, exist_ok=True)
SECTOR_DIR = CACHE / "sectors"
SECTOR_DIR.mkdir(parents=True, exist_ok=True)
PBC_SOCIAL_INDEX = "https://www.pbc.gov.cn/diaochatongjisi/116219/116225/index.html"
SOCIAL_HISTORY = BASE / "data" / "social_financing_history.csv"
QVIX_HISTORY = BASE / "data" / "qvix_history.csv"

START = "20050101"
END = "20261231"


def save(df, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print(f"  saved {path.name}: {df.shape}")


def cached(path):
    if path.exists():
        df = pd.read_csv(path)
        if len(df) > 0:
            print(f"  cached {path.name}: {df.shape}")
            return df
    return None


def fetch_index(symbol, name):
    path = CACHE / f"index_{name}.csv"
    df = cached(path)
    if df is not None:
        return df
    print(f"fetch index {name} ({symbol})")
    df = ak.stock_zh_index_daily_em(symbol=symbol, start_date=START, end_date=END)
    df["date"] = pd.to_datetime(df["date"])
    df = df.sort_values("date").reset_index(drop=True)
    save(df, path)
    return df


def fetch_pe(symbol, name):
    path = CACHE / f"pe_{name}.csv"
    df = cached(path)
    if df is not None:
        return df
    print(f"fetch PE {name}")
    raw = ak.stock_index_pe_lg(symbol=symbol)
    out = pd.DataFrame({
        "date": pd.to_datetime(raw["日期"]),
        "pe_ttm": pd.to_numeric(raw["滚动市盈率"], errors="coerce"),
        "pe_median": pd.to_numeric(raw["滚动市盈率中位数"], errors="coerce"),
    }).dropna(subset=["pe_ttm"]).sort_values("date").reset_index(drop=True)
    save(out, path)
    return out


def fetch_bond():
    path = CACHE / "bond_10y.csv"
    df = cached(path)
    if df is not None:
        return df
    print("fetch 10Y bond")
    raw = ak.bond_zh_us_rate(start_date=START)
    out = pd.DataFrame({
        "date": pd.to_datetime(raw["日期"]),
        "cn_10y": pd.to_numeric(raw["中国国债收益率10年"], errors="coerce"),
    }).dropna(subset=["cn_10y"]).sort_values("date").reset_index(drop=True)
    save(out, path)
    return out


def parse_cn_month(s):
    s = str(s).strip()
    m = re.match(r"(\d{4})年(\d{1,2})月", s)
    if m:
        return pd.Timestamp(int(m.group(1)), int(m.group(2)), 1) + pd.offsets.MonthEnd(0)
    m = re.match(r"(\d{4})(\d{2})", s)
    if m:
        return pd.Timestamp(int(m.group(1)), int(m.group(2)), 1) + pd.offsets.MonthEnd(0)
    return pd.NaT


def fetch_money():
    path = CACHE / "money_supply.csv"
    df = cached(path)
    if df is not None:
        return df
    print("fetch M1/M2")
    raw = ak.macro_china_money_supply()
    out = pd.DataFrame({
        "month": raw["月份"].map(parse_cn_month),
        "m1_yoy": pd.to_numeric(raw["货币(M1)-同比增长"], errors="coerce"),
        "m2_yoy": pd.to_numeric(raw["货币和准货币(M2)-同比增长"], errors="coerce"),
    }).dropna(subset=["month"]).sort_values("month").reset_index(drop=True)
    save(out, path)
    return out


def _cn_num(s: str) -> int:
    s = str(s).strip()
    if s.isdigit():
        return int(s)
    digits = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5,
              "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
    if s == "十":
        return 10
    if "十" in s:
        a, b = s.split("十", 1)
        return (digits.get(a, 1) if a else 1) * 10 + (digits.get(b, 0) if b else 0)
    return digits.get(s, 0)


def _pbc_plain(html: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))


def parse_pbc_social(title: str, html: str) -> dict | None:
    """从央行《金融统计数据报告》解析社融增量。

    返回 {"year","month","kind","value"}：kind=monthly 是当月增量，
    cumulative 是年初至今累计；单位万亿元。解析不到返回 None。
    """
    plain = _pbc_plain(html)
    patterns = [
        (r"(\d{4})年(\d{1,2})月份社会融资规模增量为([\d.]+)万亿元", "monthly", None),
        (r"(\d{4})年前([一二三四五六七八九十]+|\d+)个月社会融资规模增量累计为([\d.]+)万亿元", "cumulative", "cn"),
        (r"(\d{4})年一季度社会融资规模增量累计为([\d.]+)万亿元", "cumulative", 3),
        (r"(\d{4})年上半年社会融资规模增量累计为([\d.]+)万亿元", "cumulative", 6),
        (r"(\d{4})年前三季度社会融资规模增量累计为([\d.]+)万亿元", "cumulative", 9),
        (r"(\d{4})年全年社会融资规模增量累计为([\d.]+)万亿元", "cumulative", 12),
    ]
    for pat, kind, month in patterns:
        m = re.search(pat, plain)
        if not m:
            continue
        if month == "cn":
            return {"year": int(m.group(1)), "month": _cn_num(m.group(2)),
                    "kind": kind, "value": float(m.group(3))}
        if month is None:
            return {"year": int(m.group(1)), "month": int(m.group(2)),
                    "kind": kind, "value": float(m.group(3))}
        return {"year": int(m.group(1)), "month": month,
                "kind": kind, "value": float(m.group(2))}
    return None


def pbc_monthly_increments(rows: list[dict]) -> pd.DataFrame:
    """把央行报告的累计值还原成单月增量（亿元）。"""
    by_year: dict[int, dict[int, dict]] = {}
    for r in rows:
        if not r.get("year") or not r.get("month"):
            continue
        by_year.setdefault(int(r["year"]), {})[int(r["month"])] = r
    out: list[dict] = []
    for year, months in by_year.items():
        prev_cum = None
        for m in sorted(months):
            r = months[m]
            if r["kind"] == "monthly":
                inc = r["value"]
            elif m == 1 or prev_cum is None:
                inc = r["value"] if m == 1 else None
            else:
                inc = r["value"] - prev_cum
            prev_cum = r["value"]
            if inc is None:
                continue
            out.append({"month": pd.Timestamp(year, m, 1) + pd.offsets.MonthEnd(0),
                        "sz_inc": round(inc * 10000)})
    if not out:
        return pd.DataFrame(columns=["month", "sz_inc"])
    return pd.DataFrame(out).sort_values("month").reset_index(drop=True)


def pbc_title_period(title: str) -> tuple[int, int] | None:
    """从报告标题判断覆盖到哪个月：2026年10月/前三季度/上半年/一季度/全年。"""
    m = re.search(r"(\d{4})年(\d{1,2})月", title)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = re.search(r"(\d{4})年", title)
    if not m:
        return None
    year = int(m.group(1))
    for key, month in (("前三季度", 9), ("上半年", 6), ("一季度", 3)):
        if key in title:
            return year, month
    return year, 12


def fetch_pbc_social(max_reports: int = 12, last_month=None) -> pd.DataFrame:
    """抓央行“数据解读”里的《金融统计数据报告》，补 MOFCOM 停更后的社融。

    MOFCOM 的 shrzgmQuery 停在 2026-04；央行官网按月发布，文本里有
    “前X个月累计为Y万亿元”，用累计差还原单月增量。
    last_month 已是官网最新报告覆盖的月份时只抓索引页（1 个请求），
    避免每次刷新都打 20+ 个报告页。抓取失败时返回空表，调用方保留旧缓存。
    """
    try:
        idx = requests.get(PBC_SOCIAL_INDEX, timeout=20,
                           headers={"User-Agent": "Mozilla/5.0"})
        idx.encoding = idx.apparent_encoding
        links: list[tuple[str, str]] = []
        for m in re.finditer(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', idx.text, re.S):
            href = m.group(1)
            text = re.sub(r"<[^>]+>", "", m.group(2)).strip()
            if "金融统计数据报告" in text and "地区" not in text:
                links.append((text, urljoin(PBC_SOCIAL_INDEX, href)))
        if links and last_month is not None:
            period = pbc_title_period(links[0][0])
            if period:
                latest = pd.Timestamp(period[0], period[1], 1) + pd.offsets.MonthEnd(0)
                if latest <= pd.Timestamp(last_month):
                    return pd.DataFrame(columns=["month", "sz_inc"])
        rows: list[dict] = []
        for title, url in links[:max_reports]:
            try:
                r = requests.get(url, timeout=20, headers={"User-Agent": "Mozilla/5.0"})
                r.encoding = r.apparent_encoding
                parsed = parse_pbc_social(title, r.text)
                if parsed:
                    rows.append(parsed)
            except Exception as exc:
                print(f"  PBC report failed: {title[:24]} {type(exc).__name__}")
        return pbc_monthly_increments(rows)
    except Exception as exc:
        print(f"  PBC social financing unavailable: {type(exc).__name__} {exc}")
        return pd.DataFrame(columns=["month", "sz_inc"])


def fetch_social():
    path = CACHE / "social_financing.csv"
    df = cached(path)
    if df is not None:
        return df
    print("fetch social financing")
    # 仓库里带一份 MOFCOM 历史种子（截止 2026-04），再用央行报告补最新。
    if SOCIAL_HISTORY.exists():
        seed = pd.read_csv(SOCIAL_HISTORY, parse_dates=["month"])
        save(seed, path)
        update_social()
        return pd.read_csv(path, parse_dates=["month"])
    raw = ak.macro_china_shrzgm()
    out = pd.DataFrame({
        "month": raw["月份"].map(parse_cn_month),
        "sz_inc": pd.to_numeric(raw["社会融资规模增量"], errors="coerce"),
    }).dropna(subset=["month"]).sort_values("month").reset_index(drop=True)
    save(out, path)
    update_social()
    return pd.read_csv(path, parse_dates=["month"])


def _sse_margin_range(start: str, end: str) -> pd.DataFrame:
    """上交所两融余额（元）。macro_china_market_margin_sh 停在 2026-11-05，
    但 stock_margin_sse(start_date, end_date) 仍能拿到最新交易日的数据。

    AKShare 在“当天数据还没发布/区间为空”时会拿空表去 set_axis 报
    Length mismatch；这里退一周重试，仍失败就按“没有新数据”返回空表，
    不能让一个还没发布的交易日把整次面板刷新搞失败。
    """
    raw = None
    for s in (start, (pd.Timestamp(start) - pd.Timedelta(days=7)).strftime("%Y%m%d")):
        try:
            raw = ak.stock_margin_sse(start_date=s, end_date=end)
            if raw is not None and len(raw) > 0:
                break
        except Exception:
            raw = None
    if raw is None or len(raw) == 0:
        return pd.DataFrame(columns=["date", "balance"])
    return pd.DataFrame({
        "date": pd.to_datetime(raw["信用交易日期"], format="%Y%m%d", errors="coerce"),
        "balance": pd.to_numeric(raw["融资融券余额"], errors="coerce"),
    }).dropna(subset=["date", "balance"]).sort_values("date").reset_index(drop=True)


def _szse_margin_yuan(day) -> float | None:
    """深交所两融余额（接口单位亿元，统一换成元）。单日失败返回 None。"""
    try:
        raw = ak.stock_margin_szse(date=pd.Timestamp(day).strftime("%Y%m%d"))
    except Exception:
        return None
    if raw is None or len(raw) == 0:
        return None
    v = pd.to_numeric(raw["融资融券余额"], errors="coerce").iloc[0]
    return float(v) * 1e8 if pd.notna(v) else None


def compose_margin(sse: pd.DataFrame, szse: dict[pd.Timestamp, float]) -> pd.DataFrame:
    """沪市余额（元）+ 深市余额（元），按日合并；缺深市数据的日期跳过。"""
    if sse is None or sse.empty:
        return pd.DataFrame(columns=["date", "balance"])
    df = sse.copy()
    df["date"] = pd.to_datetime(df["date"]).dt.normalize()
    df["sz"] = df["date"].map(szse)
    df = df.dropna(subset=["sz"])
    if df.empty:
        return pd.DataFrame(columns=["date", "balance"])
    df["balance"] = df["balance"].astype(float) + df["sz"].astype(float)
    return df[["date", "balance"]].sort_values("date").reset_index(drop=True)


def fetch_margin():
    path = CACHE / "margin.csv"
    df = cached(path)
    if df is not None:
        return df
    print("fetch margin SSE/SZSE")
    # 旧接口有完整历史（截止 2026-11-05）；先用它建底，再用交易所接口补最新。
    frames = []
    for fn, label in [(ak.macro_china_market_margin_sh, "sh"),
                      (ak.macro_china_market_margin_sz, "sz")]:
        raw = fn()
        tmp = pd.DataFrame({
            "date": pd.to_datetime(raw["日期"]),
            "balance": pd.to_numeric(raw["融资融券余额"], errors="coerce"),
        }).dropna(subset=["balance"])
        tmp["market"] = label
        frames.append(tmp)
    long = pd.concat(frames, ignore_index=True)
    out = (long.groupby("date", as_index=False)["balance"].sum()
           .sort_values("date").reset_index(drop=True))
    save(out, path)
    update_margin()
    return pd.read_csv(path, parse_dates=["date"])


def _contract_expiry(yymm: str) -> pd.Timestamp | None:
    """SSE 期权到期日：合约月份的第四个星期三。"""
    try:
        yy, mm = int(yymm[:2]), int(yymm[2:])
        first = pd.Timestamp(2000 + yy, mm, 1)
        first_wed = first + pd.Timedelta(days=(2 - first.weekday()) % 7)
        return first_wed + pd.Timedelta(days=21)
    except Exception:
        return None


def compute_iv_proxy(df: pd.DataFrame, trade_date) -> float | None:
    """用上交所 300ETF 期权风险指标算 30 天 ATM 隐含波动率（百分比）。

    取每个到期月 ATM call/put 的 IV 均值，再按到期日线性插值到 30 天。
    这不是官方 QVIX，是 QVIX 源停更后同标的的期权 IV 代理。
    """
    if df is None or df.empty:
        return None
    d = df.copy()
    d["iv"] = pd.to_numeric(d["IMPLC_VOLATLTY"], errors="coerce")
    d["delta"] = pd.to_numeric(d["DELTA_VALUE"], errors="coerce")
    ids = d["CONTRACT_ID"].astype(str)
    d = d[ids.str.startswith("510300") & d["iv"].gt(0) & d["delta"].notna()].copy()
    if d.empty:
        return None
    d["kind"] = d["CONTRACT_ID"].astype(str).str[6]
    d["yymm"] = d["CONTRACT_ID"].astype(str).str[7:11]
    d["expiry"] = d["yymm"].map(_contract_expiry)
    td = pd.Timestamp(trade_date)
    d = d[d["expiry"].notna() & (d["expiry"] > td)]
    rows: list[tuple[int, float]] = []
    for exp, g in d.groupby("expiry"):
        days = int((exp - td).days)
        ivs = []
        for kind in ("C", "P"):
            side = g[g["kind"] == kind].copy()
            if side.empty:
                continue
            side["dist"] = (side["delta"].abs() - 0.5).abs()
            ivs.append(float(side.sort_values("dist").iloc[0]["iv"]))
        if ivs:
            rows.append((days, sum(ivs) / len(ivs)))
    if not rows:
        return None
    rows.sort()
    below = [r for r in rows if r[0] <= 30]
    above = [r for r in rows if r[0] >= 30]
    if below and above:
        d1, iv1 = below[-1]
        d2, iv2 = above[0]
        if d2 == d1:
            iv = iv1
        else:
            w = (30 - d1) / (d2 - d1)
            iv = iv1 * (1 - w) + iv2 * w
    else:
        _, iv = min(rows, key=lambda r: abs(r[0] - 30))
    return round(iv * 100, 4)


def fetch_sse_iv_proxy(day) -> float | None:
    try:
        raw = ak.option_risk_indicator_sse(date=pd.Timestamp(day).strftime("%Y%m%d"))
        return compute_iv_proxy(raw, day)
    except Exception as exc:
        print(f"  SSE option IV proxy failed {pd.Timestamp(day).date()}: {type(exc).__name__}")
        return None


def fetch_qvix():
    path = CACHE / "qvix.csv"
    df = cached(path)
    if df is not None:
        return df
    print("fetch QVIX")
    if QVIX_HISTORY.exists():
        seed = pd.read_csv(QVIX_HISTORY, parse_dates=["date"])
        if "source" not in seed.columns:
            seed["source"] = "qvix"
        save(seed, path)
        update_qvix()
        return pd.read_csv(path, parse_dates=["date"])
    raw = ak.index_option_300etf_qvix()
    out = pd.DataFrame({
        "date": pd.to_datetime(raw["date"]),
        "qvix": pd.to_numeric(raw["close"], errors="coerce"),
    }).dropna(subset=["qvix"]).sort_values("date").reset_index(drop=True)
    out["source"] = "qvix"
    save(out, path)
    update_qvix()
    return pd.read_csv(path, parse_dates=["date"])


def fetch_new_funds():
    path = CACHE / "new_funds.csv"
    df = cached(path)
    if df is not None:
        return df
    print("fetch new funds")
    raw = ak.fund_new_found_em()
    raw["成立日期"] = pd.to_datetime(raw["成立日期"], errors="coerce")
    raw["募集份额"] = pd.to_numeric(raw["募集份额"], errors="coerce")
    raw["is_equity"] = raw["基金类型"].astype(str).str.contains("股票|混合", regex=True)
    raw = raw.dropna(subset=["成立日期"])
    raw["month"] = raw["成立日期"].dt.to_period("M").dt.to_timestamp("M")
    eq = raw[raw["is_equity"]]
    out = (eq.groupby("month")
           .agg(fund_count=("基金代码", "count"), fund_size=("募集份额", "sum"))
           .reset_index().sort_values("month").reset_index(drop=True))
    save(out, path)
    return out


def fetch_sectors():
    print("fetch sector list")
    raw = ak.stock_board_industry_name_ths()
    names = raw["name"].tolist()
    save(raw, CACHE / "sector_names.csv")
    for i, name in enumerate(names, 1):
        path = SECTOR_DIR / f"{name}.csv"
        if path.exists() and path.stat().st_size > 100:
            continue
        try:
            df = ak.stock_board_industry_index_ths(
                symbol=name, start_date="20100101", end_date=END)
            if df is None or len(df) < 60:
                print(f"  [{i}/{len(names)}] {name}: empty")
                continue
            out = pd.DataFrame({
                "date": pd.to_datetime(df["日期"]),
                "close": pd.to_numeric(df["收盘价"], errors="coerce"),
            }).dropna().sort_values("date").reset_index(drop=True)
            save(out, path)
        except Exception as e:
            print(f"  [{i}/{len(names)}] {name}: FAILED {type(e).__name__} {str(e)[:80]}")
        time.sleep(0.15)


# ──────────────────────────────────────────────────────────────
# 日频增量更新：面板用。main() 保留首次全量抓取。
# 指数 OHLC 走 Sina；成交额走 CSIndex（沪深300/中证500/中证1000）。
# 创业板指无 CSIndex 成交额，保留已有东财成交额，新日期留空。
# ──────────────────────────────────────────────────────────────

INDEX_SYMBOLS = [
    ("hs300", "sh000300", "000300"),
    ("zz500", "sh000905", "000905"),
    ("zz1000", "sh000852", "000852"),
    ("cyb", "sz399006", None),
    ("sse", "sh000001", None),
]


def _replace(path, df, cols=None):
    if cols is not None:
        df = df[cols]
    path.parent.mkdir(parents=True, exist_ok=True)
    df.to_csv(path, index=False, encoding="utf-8-sig")
    print(f"  updated {path.name}: {df.shape}")


def update_indexes():
    for name, symbol, cs in INDEX_SYMBOLS:
        path = CACHE / f"index_{name}.csv"
        old = pd.read_csv(path, parse_dates=["date"]) if path.exists() else pd.DataFrame()
        new = ak.stock_zh_index_daily(symbol=symbol)
        new["date"] = pd.to_datetime(new["date"])
        new = new.sort_values("date").drop_duplicates("date").set_index("date")
        new["amount"] = float("nan")
        if cs:
            try:
                c = ak.stock_zh_index_hist_csindex(
                    symbol=cs, start_date=START, end_date=END)
                c["date"] = pd.to_datetime(c["日期"])
                c["amount"] = pd.to_numeric(c["成交金额"], errors="coerce") * 1e8
                new["amount"] = (c.drop_duplicates("date").set_index("date")["amount"]
                                 .reindex(new.index))
            except Exception as e:
                print(f"  {name}: CSIndex amount failed {type(e).__name__}")
        if not old.empty:
            old = old.drop_duplicates("date").set_index("date")
            for col in ("open", "close", "high", "low", "volume"):
                if col in old.columns:
                    new[col] = new[col].combine_first(old[col].reindex(new.index))
            if "amount" in old.columns:
                new["amount"] = new["amount"].combine_first(old["amount"].reindex(new.index))
            extra = old[~old.index.isin(new.index)]
            if not extra.empty:
                new = pd.concat([extra, new]).sort_index()
        out = new.reset_index()
        _replace(path, out, ["date", "open", "close", "high", "low", "volume", "amount"])


PE_SYMBOLS = [("沪深300", "hs300"), ("中证500", "zz500"),
              ("中证1000", "zz1000"), ("创业板50", "cyb50")]


def _retry(fn, attempts=3, delay=2.0):
    """数据源偶发反爬/网络抖动：重试几次再放弃。"""
    for i in range(attempts):
        try:
            return fn()
        except Exception:
            if i == attempts - 1:
                raise
            time.sleep(delay * (i + 1))


def update_pe():
    """乐咕乐股偶发返回无 csrf 的页面（2026-12-25 GitHub runner 上真实发生过）：
    单只失败不拖累其余指数，全部试完仍失败才把异常抛给 update() 统一降级。"""
    failed = []
    for symbol, name in PE_SYMBOLS:
        try:
            raw = _retry(lambda: ak.stock_index_pe_lg(symbol=symbol))
            out = pd.DataFrame({
                "date": pd.to_datetime(raw["日期"]),
                "pe_ttm": pd.to_numeric(raw["滚动市盈率"], errors="coerce"),
                "pe_median": pd.to_numeric(raw["滚动市盈率中位数"], errors="coerce"),
            }).dropna(subset=["pe_ttm"]).sort_values("date").reset_index(drop=True)
            _replace(CACHE / f"pe_{name}.csv", out)
        except Exception as exc:
            failed.append(symbol)
            print(f"  PE {symbol} 失败: {type(exc).__name__}: {exc}")
    if failed:
        raise RuntimeError("PE 更新失败: " + "、".join(failed))


def update_bond():
    raw = ak.bond_zh_us_rate(start_date=START)
    out = pd.DataFrame({
        "date": pd.to_datetime(raw["日期"]),
        "cn_10y": pd.to_numeric(raw["中国国债收益率10年"], errors="coerce"),
    }).dropna(subset=["cn_10y"]).sort_values("date").reset_index(drop=True)
    _replace(CACHE / "bond_10y.csv", out)


def update_money():
    raw = ak.macro_china_money_supply()
    out = pd.DataFrame({
        "month": raw["月份"].map(parse_cn_month),
        "m1_yoy": pd.to_numeric(raw["货币(M1)-同比增长"], errors="coerce"),
        "m2_yoy": pd.to_numeric(raw["货币和准货币(M2)-同比增长"], errors="coerce"),
    }).dropna(subset=["month"]).sort_values("month").reset_index(drop=True)
    _replace(CACHE / "money_supply.csv", out)


def update_social():
    path = CACHE / "social_financing.csv"
    if path.exists():
        old = pd.read_csv(path, parse_dates=["month"])
    elif SOCIAL_HISTORY.exists():
        old = pd.read_csv(SOCIAL_HISTORY, parse_dates=["month"])
    else:
        old = pd.DataFrame(columns=["month", "sz_inc"])
    old = old.dropna(subset=["month"]).sort_values("month").reset_index(drop=True)
    last_month = pd.to_datetime(old["month"]).max() if len(old) else None
    new = fetch_pbc_social(last_month=last_month)
    if new.empty:
        if old.empty:
            # 央行抓不到、也没有种子：退回 MOFCOM 旧接口（虽然只到 2026-04）
            try:
                raw = ak.macro_china_shrzgm()
                old = pd.DataFrame({
                    "month": raw["月份"].map(parse_cn_month),
                    "sz_inc": pd.to_numeric(raw["社会融资规模增量"], errors="coerce"),
                }).dropna(subset=["month"]).sort_values("month").reset_index(drop=True)
            except Exception as exc:
                print(f"  social financing unavailable: {type(exc).__name__}")
                return
        if old.empty:
            return
        _replace(path, old)
        return
    # 重叠月份保留旧值（MOFCOM 的整数更精确），新月份用央行累计差补上。
    merged = (pd.concat([old, new]).drop_duplicates("month", keep="first")
              .sort_values("month").reset_index(drop=True))
    _replace(path, merged)


def update_credit_spread():
    """中债 AAA 中短期票据 10Y − 国债 10Y 信用利差（日频）。

    社融数据源 2026-04 起停更，信用维度改用它做逐日替代。
    中债接口单次查询跨度必须小于一年，按季度分片；首次拉 2021 起，
    之后只补最后 120 天，避免每天全量重抓。
    """
    path = CACHE / "credit_spread.csv"
    old = pd.read_csv(path, parse_dates=["date"]) if path.exists() else pd.DataFrame()
    start = pd.Timestamp("2021-01-01")
    if not old.empty:
        start = max(start, old["date"].max() - pd.Timedelta(days=120))
    end = pd.Timestamp.now().normalize()
    frames = []
    q = start.to_period("Q")
    while q.start_time <= end:
        s = max(q.start_time, start).strftime("%Y%m%d")
        e = min(q.end_time, end).strftime("%Y%m%d")
        try:
            d = ak.bond_china_yield(start_date=s, end_date=e)
            if len(d):
                frames.append(d)
        except Exception as exc:
            print(f"  credit spread {s}-{e}: {type(exc).__name__}")
        q += 1
    if not frames:
        print("  credit spread unavailable")
        return
    raw = pd.concat(frames, ignore_index=True)
    raw["日期"] = pd.to_datetime(raw["日期"])
    piv = raw.pivot_table(index="日期", columns="曲线名称", values="10年", aggfunc="last")
    aaa = "中债中短期票据收益率曲线(AAA)"
    gov = "中债国债收益率曲线"
    if aaa not in piv.columns or gov not in piv.columns:
        print("  credit spread: missing curves")
        return
    new = pd.DataFrame({"date": pd.to_datetime(piv.index),
                        "spread": piv[aaa] - piv[gov]}).dropna()
    out = (pd.concat([old, new]).drop_duplicates("date", keep="last")
           .sort_values("date").reset_index(drop=True))
    _replace(path, out)


def update_margin():
    path = CACHE / "margin.csv"
    if not path.exists():
        fetch_margin()
        return
    old = pd.read_csv(path, parse_dates=["date"]).sort_values("date").reset_index(drop=True)
    last = pd.to_datetime(old["date"]).max().normalize() if len(old) else None
    end = pd.Timestamp.today().normalize()
    start = (last + pd.Timedelta(days=1)) if last is not None else (end - pd.Timedelta(days=30))
    if start > end:
        print("  margin already current")
        return
    print(f"fetch margin {start.date()}..{end.date()}")
    sse = _sse_margin_range(start.strftime("%Y%m%d"), end.strftime("%Y%m%d"))
    if sse.empty:
        print("  no SSE margin rows")
        return
    szse: dict[pd.Timestamp, float] = {}
    for d in sse["date"]:
        d = pd.Timestamp(d).normalize()
        if last is not None and d <= last:
            continue
        v = _szse_margin_yuan(d)
        if v is not None:
            szse[d] = v
    missing = [d for d in sse["date"] if pd.Timestamp(d).normalize() not in szse]
    if missing:
        print(f"  深市两融缺失 {len(missing)} 天（跳过这些日期）")
    new = compose_margin(sse, szse)
    if new.empty:
        print("  no matching SH+SZ margin rows")
        return
    out = (pd.concat([old, new]).drop_duplicates("date", keep="last")
           .sort_values("date").reset_index(drop=True))
    _replace(path, out)


def realized_vol_proxy(day, window: int = 20) -> float | None:
    """SSE 期权接口不可达时的兜底：沪深300 20日已实现波动率（年化%）。

    和 QVIX 同一量级，但它是“已实现”不是“隐含”，只在源不可达时用，并在面板标注。
    """
    try:
        df = pd.read_csv(CACHE / "index_hs300.csv", parse_dates=["date"]).sort_values("date")
        s = df.set_index("date")["close"].astype(float)
        rv = np.log(s).diff().rolling(window).std() * np.sqrt(252) * 100
        sub = rv[rv.index <= pd.Timestamp(day)].dropna()
        return round(float(sub.iloc[-1]), 4) if len(sub) else None
    except Exception:
        return None


def update_qvix():
    path = CACHE / "qvix.csv"
    if not path.exists():
        fetch_qvix()
        return
    old = pd.read_csv(path, parse_dates=["date"])
    if "source" not in old.columns:
        old["source"] = "qvix"
    # 1) 真实 QVIX（源恢复后自动覆盖同一天的代理值）
    try:
        raw = ak.index_option_300etf_qvix()
        real = pd.DataFrame({
            "date": pd.to_datetime(raw["date"]),
            "qvix": pd.to_numeric(raw["close"], errors="coerce"),
        }).dropna(subset=["qvix"]).sort_values("date").reset_index(drop=True)
        real["source"] = "qvix"
        merged = pd.concat([old, real]).drop_duplicates("date", keep="last")
    except Exception as exc:
        print(f"  QVIX source unavailable: {type(exc).__name__}")
        merged = old
    # 2) 源停更时，用 300ETF 期权 ATM IV 代理补齐到最近行情日
    try:
        index_dates = pd.to_datetime(pd.read_csv(CACHE / "index_hs300.csv")["date"]).unique()
        target = pd.Timestamp(max(index_dates))
    except Exception:
        index_dates, target = None, None
    last = pd.to_datetime(merged["date"]).max() if len(merged) else None
    if target is not None and (last is None or target > last):
        missing = [pd.Timestamp(d) for d in sorted(index_dates)
                   if (last is None or pd.Timestamp(d) > last) and pd.Timestamp(d) <= target]
        rows = []
        for d in missing:
            v = fetch_sse_iv_proxy(d)
            source = "iv_proxy"
            if v is None:
                v = realized_vol_proxy(d)
                source = "rv_proxy"
            if v is not None:
                rows.append({"date": d, "qvix": v, "source": source})
        if rows:
            print(f"  QVIX proxy filled {len(rows)} days")
            merged = pd.concat([merged, pd.DataFrame(rows)]).drop_duplicates("date", keep="last")
    out = merged.sort_values("date").reset_index(drop=True)
    _replace(path, out[["date", "qvix", "source"]])


def update_sectors(days: int = 10):
    names_path = CACHE / "sector_names.csv"
    try:
        raw = ak.stock_board_industry_name_ths()
        names = raw["name"].tolist()
        save(raw, names_path)
    except Exception:
        names = pd.read_csv(names_path)["name"].tolist() if names_path.exists() else []
    for i, name in enumerate(names, 1):
        path = SECTOR_DIR / f"{name}.csv"
        old = pd.read_csv(path, parse_dates=["date"]) if path.exists() else pd.DataFrame()
        start = "20100101"
        if not old.empty:
            start = (old["date"].max() - pd.Timedelta(days=days)).strftime("%Y%m%d")
        try:
            df = ak.stock_board_industry_index_ths(
                symbol=name, start_date=start, end_date=END)
            if df is None or len(df) == 0:
                continue
            out = pd.DataFrame({
                "date": pd.to_datetime(df["日期"]),
                "close": pd.to_numeric(df["收盘价"], errors="coerce"),
            }).dropna().sort_values("date").reset_index(drop=True)
            if not old.empty:
                out = (pd.concat([old, out])
                       .drop_duplicates("date", keep="last").sort_values("date"))
            _replace(path, out)
        except Exception as e:
            print(f"  sector {name}: {type(e).__name__}")
        time.sleep(0.05)


def update():
    """逐个数据源刷新，单个失败只记下来沿用旧缓存，不拖垮其余数据源。

    返回失败的步骤名列表。指数没更新到最近交易日时，run_daily 的日期判断仍会
    拒绝推送旧面板；其余项滞后由面板“数据日期”健康检查逐项标注。
    """
    steps = [
        ("indexes", update_indexes),
        ("PE", update_pe),
        ("bond", update_bond),
        ("money", update_money),
        ("social", update_social),
        ("credit_spread", update_credit_spread),
        ("margin", update_margin),
        ("QVIX", update_qvix),
        ("sectors", update_sectors),
    ]
    failed = []
    for name, fn in steps:
        print(f"update {name}")
        try:
            fn()
        except Exception as exc:
            failed.append(name)
            print(f"  update {name} 失败（沿用旧缓存）: {type(exc).__name__}: {exc}")
            traceback.print_exc()
    if failed:
        print(f"部分数据源刷新失败: {', '.join(failed)}")
    return failed


def main():
    fetch_index("sh000300", "hs300")
    fetch_index("sh000905", "zz500")
    fetch_index("sh000852", "zz1000")
    fetch_index("sz399006", "cyb")
    fetch_index("sh000001", "sse")
    fetch_pe("沪深300", "hs300")
    fetch_pe("中证500", "zz500")
    fetch_pe("中证1000", "zz1000")
    fetch_pe("创业板50", "cyb50")
    fetch_bond()
    fetch_money()
    fetch_social()
    fetch_margin()
    fetch_qvix()
    # fetch_new_funds() 抓的新基金数据目前没有任何面板/信号读取，不再在初始化时抓。
    fetch_sectors()


if __name__ == "__main__":
    main()
