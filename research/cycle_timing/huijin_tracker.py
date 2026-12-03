#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""国家队 ETF 持仓日频推算（保守口径）。

底仓：基金年报/半年报前十名持有人里“中央汇金投资 + 中央汇金资管”的份额，
     由 fetch_huijin_baseline.py 抓取并写入 data/huijin_baseline.csv。
日频：交易所每日 ETF 总份额滚动；模型假设大额一级申赎主要来自汇金。
估值：ETF 收盘价（净值近似）；把每日变化拆成“份额效应”和“价格效应”。

边界（必须同时展示）：
- 看不到汇金在二级市场直接买卖 ETF（只换手，不改变总份额）。
- 同一天份额变动也可能来自保险、私募等其他机构，所以这是估算，不是官方披露。
- ETF 拆分/合并会机械改变份额；异常跳变要查公告。
- 底仓是半年/年度快照，之后靠份额滚动；底仓日期会展示。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

BASE = Path(__file__).parent
CACHE = BASE / "cache"
BASELINE = BASE / "data" / "huijin_baseline.csv"
SINCE_JULY = pd.Timestamp("2026-07-01")


@dataclass
class HuijinFund:
    code: str
    name: str
    index: str
    baseline: float
    anchor_shares: float
    latest_shares: float
    est_shares: float
    est_value: float
    day_change: float
    share_effect: float
    price_effect: float
    floor_hit: bool


@dataclass
class HuijinPanel:
    date: pd.Timestamp
    anchor_date: str
    n_funds: int
    n_with_baseline: int
    n_floor: int
    est_value: float
    prev_value: float
    day_change: float
    share_effect: float
    price_effect: float
    est_shares_total: float
    share_effect_pct: float
    total_scale: float
    nt_share: float
    flow_today: float
    flow_5d: float
    flow_20d: float
    flow_since_july: float
    flow_since_july_by_index: list[tuple[str, float]]
    flow_since_july_broad: float
    flow_since_july_growth: float
    flow_sh_today: float
    flow_sz_today: float
    n_sh: int
    n_sz: int
    by_index_5d: list[tuple[str, float]]
    rank_105: int | None
    avg_net_105: float
    avg_abs_105: float
    ratio_today_avg: float | None
    days_over_100: int
    funds: list[HuijinFund] = field(default_factory=list)
    quality: str = "保守"
    notes: list[str] = field(default_factory=list)


def _value_at(wide: pd.DataFrame, code: str, day: pd.Timestamp) -> float:
    """取某代码在 day 的份额；当天没有就用之前最近一天。"""
    if code not in wide.columns:
        return float("nan")
    sub = wide[code].dropna()
    if sub.empty:
        return float("nan")
    if day in sub.index:
        return float(sub.loc[day])
    prior = sub[sub.index <= day]
    return float(prior.iloc[-1]) if len(prior) else float("nan")


def _exchange(code: str) -> str:
    return "沪市" if str(code).startswith(("5", "6")) else "深市"


def build_huijin_panel() -> HuijinPanel | None:
    if not BASELINE.exists():
        return None
    try:
        base = pd.read_csv(BASELINE, dtype={"code": str})
        sh = pd.read_csv(CACHE / "etf_shares.csv", parse_dates=["date"], dtype={"code": str})
        px = pd.read_csv(CACHE / "etf_prices.csv", parse_dates=["date"], dtype={"code": str})
    except Exception:
        return None
    if base.empty or sh.empty or px.empty:
        return None
    wide = sh.pivot_table(index="date", columns="code", values="shares", aggfunc="last").sort_index()
    pwide = (px.pivot_table(index="date", columns="code", values="close", aggfunc="last")
             .sort_index().reindex(wide.index).ffill())
    latest = wide.index.max()
    prev = wide.index[-2] if len(wide.index) >= 2 else latest
    codes = [c for c in base["code"] if c in wide.columns and c in pwide.columns]
    if not codes:
        return None
    index_map = dict(zip(base["code"], base["index"]))

    funds: list[HuijinFund] = []
    for _, r in base.iterrows():
        code = r["code"]
        if code not in codes:
            continue
        anchor = pd.Timestamp(r["anchor_date"])
        a = _value_at(wide, code, anchor)
        l = _value_at(wide, code, latest)
        p0 = _value_at(wide, code, prev)
        price = float(pwide.at[latest, code]) if code in pwide.columns else float("nan")
        price0 = float(pwide.at[prev, code]) if code in pwide.columns else float("nan")
        if not all(pd.notna(x) for x in (a, l, p0, price, price0)):
            continue
        baseline = float(r["huijin_shares"])
        if baseline > 0:
            est_raw = baseline + (l - a)
            est = max(0.0, est_raw)
            prev_est = max(0.0, baseline + (p0 - a))
            value = est * price / 1e8
            prev_value = prev_est * price0 / 1e8
            share_effect = (est - prev_est) * price / 1e8
            price_effect = prev_est * (price - price0) / 1e8
            floor_hit = est_raw < 0
        else:
            # 前十名持有人里没有汇金，不能把“全部份额增长”都算成汇金
            est = prev_est = value = prev_value = share_effect = price_effect = 0.0
            floor_hit = False
        funds.append(HuijinFund(
            code=code, name=str(r["name"]), index=str(r["index"]),
            baseline=baseline, anchor_shares=a, latest_shares=l,
            est_shares=est, est_value=value, day_change=value - prev_value,
            share_effect=share_effect, price_effect=price_effect, floor_hit=floor_hit,
        ))
    if not funds:
        return None

    nt_value = sum(f.est_value for f in funds)
    prev_value = sum(f.est_value - f.day_change for f in funds)
    total_scale = sum(
        _value_at(wide, c, latest) * float(pwide.at[latest, c])
        for c in codes if pd.notna(_value_at(wide, c, latest)) and pd.notna(pwide.at[latest, c])
    ) / 1e8

    per_code = (wide[codes].diff() * pwide[codes]).fillna(0.0) / 1e8
    flow = per_code.sum(axis=1)
    flow_today = float(flow.iloc[-1])
    flow_5d = float(flow.tail(5).sum())
    flow_20d = float(flow.tail(20).sum())
    since = per_code[per_code.index >= SINCE_JULY].sum()
    flow_since = float(since.sum())
    since_by_index = since.groupby(index_map).sum().sort_values(ascending=False)
    growth_idx = {"创业板", "科创50"}
    flow_since_growth = float(since_by_index[since_by_index.index.isin(growth_idx)].sum())
    flow_since_broad = float(since_by_index[~since_by_index.index.isin(growth_idx)].sum())
    flow_since_by_index = [(str(k), float(v)) for k, v in since_by_index.items()]
    sh_codes = [c for c in codes if _exchange(c) == "沪市"]
    sz_codes = [c for c in codes if _exchange(c) == "深市"]
    flow_sh = float(per_code[sh_codes].iloc[-1].sum())
    flow_sz = float(per_code[sz_codes].iloc[-1].sum())

    by_index = per_code.tail(5).sum()
    idx_5d: dict[str, float] = {}
    for c in codes:
        idx = index_map.get(c, "其他")
        idx_5d[idx] = idx_5d.get(idx, 0.0) + float(by_index.get(c, 0.0))
    by_index_5d = sorted(idx_5d.items(), key=lambda x: x[1], reverse=True)

    s = flow.dropna().tail(105)
    rank = None
    if len(s) and flow_today < 0:
        rank = int((s < flow_today).sum() + 1)
    avg_net = float(s.mean()) if len(s) else float("nan")
    avg_abs = float(s.abs().mean()) if len(s) else float("nan")
    ratio_today_avg = (flow_today / avg_net) if len(s) and abs(avg_net) > 1e-9 else None
    days100 = int((s < -100).sum()) if len(s) else 0
    share_effect_total = sum(f.share_effect for f in funds)
    price_effect_total = sum(f.price_effect for f in funds)
    share_effect_pct = (share_effect_total / prev_value) if prev_value else 0.0
    est_shares_total = sum(f.est_shares for f in funds)

    anchors = base["anchor_date"].astype(str).unique().tolist()
    anchor_txt = anchors[0] if len(anchors) == 1 else f"{anchors[0]}~{anchors[-1]}"
    n_floor = sum(1 for f in funds if f.floor_hit)
    notes = [
        f"底仓锚 {anchor_txt}（基金年报/半年报前十名持有人：中央汇金投资+中央汇金资管）；"
        "日频用交易所 ETF 总份额滚动，按收盘价估算。",
        "假设：ETF 大额一级申赎主要来自汇金；份额变动也可能来自保险、私募等其他机构，"
        "所以这是估算，不是官方实时披露。",
        "看不到：汇金在二级市场直接买卖 ETF（只换手，不改变总份额）。"
        "ETF 拆分/合并会机械改变份额，异常跳变先查公告。",
        "口径：保守=只算汇金投资+汇金资管；中性=再加汇金资管单一资管计划；"
        "激进=再加国新/诚通（当前未纳入）。",
    ]
    missing_data = len(base) - len(funds)
    if missing_data:
        notes.append(f"{missing_data} 只ETF 日频份额/价格暂缺，未纳入估算"
                     "（数据源恢复后自动补）。")
    missing = sum(1 for f in funds if f.baseline <= 0)
    if missing:
        notes.append(f"{missing} 只未在前十名持有人中披露汇金底仓，底仓按 0 计，"
                     "不计入国家队估算。")
    if n_floor:
        notes.append(f"{n_floor} 只估算触及 0 下限（份额降幅超过底仓），已按 0 计，估算偏保守。")

    return HuijinPanel(
        date=latest, anchor_date=anchor_txt, n_funds=len(funds),
        n_with_baseline=sum(1 for f in funds if f.baseline > 0), n_floor=n_floor,
        est_value=nt_value, prev_value=prev_value, day_change=nt_value - prev_value,
        share_effect=share_effect_total, price_effect=price_effect_total,
        est_shares_total=est_shares_total, share_effect_pct=share_effect_pct,
        total_scale=total_scale, nt_share=(nt_value / total_scale if total_scale else float("nan")),
        flow_today=flow_today, flow_5d=flow_5d, flow_20d=flow_20d,
        flow_since_july=flow_since,
        flow_since_july_by_index=flow_since_by_index,
        flow_since_july_broad=flow_since_broad,
        flow_since_july_growth=flow_since_growth,
        flow_sh_today=flow_sh, flow_sz_today=flow_sz,
        n_sh=len(sh_codes), n_sz=len(sz_codes),
        by_index_5d=by_index_5d, rank_105=rank,
        avg_net_105=avg_net, avg_abs_105=avg_abs, ratio_today_avg=ratio_today_avg,
        days_over_100=days100, funds=funds, notes=notes,
    )
