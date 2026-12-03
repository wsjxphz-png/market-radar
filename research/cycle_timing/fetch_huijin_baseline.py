#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取汇金在主要宽基 ETF 的底仓（基金年报/半年报前十名持有人）。

数据源：新浪基金 F10「持有人」页（转载基金年报/半年报的前十名持有人）。
只取“中央汇金投资有限责任公司 / 中央汇金资产管理有限责任公司”两家直接主体，
单列“汇金资管单一资产管理计划”，供中性口径使用。
底仓是半年/年度快照；日频推算由 huijin_tracker.py 用交易所每日份额滚动。

手动运行（半年报/年报披露后）：
    python fetch_huijin_baseline.py
"""
from __future__ import annotations

import re
from pathlib import Path

import pandas as pd
import requests

BASE = Path(__file__).parent
OUT = BASE / "data" / "huijin_baseline.csv"

FUNDS = [
    ("510300", "沪深300", "华泰柏瑞沪深300ETF"),
    ("510310", "沪深300", "易方达沪深300ETF"),
    ("510330", "沪深300", "华夏沪深300ETF"),
    ("159919", "沪深300", "嘉实沪深300ETF"),
    ("510050", "上证50", "华夏上证50ETF"),
    ("510500", "中证500", "南方中证500ETF"),
    ("159922", "中证500", "嘉实中证500ETF"),
    ("512500", "中证500", "华夏中证500ETF"),
    ("512100", "中证1000", "南方中证1000ETF"),
    ("159845", "中证1000", "华夏中证1000ETF"),
    ("159629", "中证1000", "富国中证1000ETF"),
    ("159915", "创业板", "易方达创业板ETF"),
    ("588000", "科创50", "华夏科创50ETF"),
    ("588080", "科创50", "易方达科创50ETF"),
    ("510180", "上证180", "华安上证180ETF"),
    ("159901", "深证100", "易方达深证100ETF"),
]

URL = "http://stock.finance.sina.com.cn/fundInfo/view/FundInfo_JJCYR.php?symbol={code}"


def parse_holders(html: str) -> tuple[str, float, float, list[tuple[str, float, str]]]:
    dates = re.findall(r'<option value="(\d{4}-\d{2}-\d{2})"', html)
    latest = dates[0] if dates else ""
    rows = re.findall(
        r"<td class='tl'>(.*?)</td>\s*<td class='tg'>(.*?)</td>\s*<td>(.*?)</td>",
        html, re.S)
    direct = 0.0
    plans = 0.0
    detail: list[tuple[str, float, str]] = []
    for name, shares, ratio in rows:
        name = re.sub(r"<[^>]+>", "", name).strip()
        try:
            sh = float(shares.replace(",", "").strip())
        except Exception:
            continue
        if "单一资产管理计划" in name:
            plans += sh
            detail.append((name, sh, ratio.strip()))
        elif "中央汇金投资" in name or "中央汇金资产管理" in name:
            direct += sh
            detail.append((name, sh, ratio.strip()))
    return latest, direct, plans, detail


def main() -> int:
    rows = []
    for code, index, name in FUNDS:
        try:
            r = requests.get(URL.format(code=code), timeout=20,
                             headers={"User-Agent": "Mozilla/5.0"})
            r.encoding = r.apparent_encoding
            anchor, direct, plans, detail = parse_holders(r.text)
        except Exception as exc:
            print(f"{code} {name}: FAILED {type(exc).__name__} {exc}")
            continue
        rows.append({
            "code": code,
            "index": index,
            "name": name,
            "anchor_date": anchor,
            "huijin_shares": int(round(direct)),
            "plan_shares": int(round(plans)),
            "source": "新浪基金F10/基金定期报告前十名持有人",
        })
        print(f"{code} {name}: anchor={anchor} 汇金={direct/1e8:.2f}亿份 "
              f"单一资管计划={plans/1e8:.2f}亿份 明细={len(detail)}条")
    out = pd.DataFrame(rows)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.to_csv(OUT, index=False, encoding="utf-8-sig")
    print(f"saved {OUT} ({len(out)} rows)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
