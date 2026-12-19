#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把日频面板摘要推送到飞书群。

设计原则：
- 日报走飞书 interactive 卡片（与美股状态卡片同款：彩色标题 + markdown 正文）；
  纯文本函数保留给 --dry-run 和排查用。
- 指标名可以专业，但每个冒号后面都要让股票新手看懂“这意味着什么”。
- 同一天同一份面板只推一次；失败不写标记，下次会重试。
- 凭据优先读环境变量，其次读 ~/.market-radar/feishu.env（ACL 仅当前用户）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import time
from datetime import date
from pathlib import Path

import pandas as pd
import requests

BASE = Path(__file__).parent
CACHE = BASE / "cache"
MARK = CACHE / "last_push.json"
CRED_PATH = Path.home() / ".market-radar" / "feishu.env"

TONE = {
    "risk": "要小心", "ok": "健康", "watch": "要观察", "bottom": "底部区域",
    "neutral": "中性", "down": "偏弱", "cheap": "偏便宜",
}

# 顶部风险的五个来源，翻成新手能看懂的话
TOP_LABELS = {
    "估值": "估值偏贵",
    "信用": "信用环境收紧",
    "广度": "指数涨但多数行业没跟上",
    "情绪": "借钱炒股/交易过热",
    "趋势": "涨得离200日线太远",
}


def _q(v) -> str:
    """分位：0.49 → 49%"""
    return "—" if pd.isna(v) else f"{v:.0%}"


def _flow(v: float) -> str:
    """把净申购说成人话：正数=净买入，负数=净卖出。"""
    if pd.isna(v):
        return "—"
    return f"净买入 {abs(v):,.0f} 亿元" if v >= 0 else f"净卖出 {abs(v):,.0f} 亿元"


def _date(d) -> str:
    return "—" if d is None or pd.isna(d) else str(pd.Timestamp(d).date())


def _amt(v) -> str:
    """金额格式化：避免把 -0.4 显示成“-0”。"""
    if v is None or pd.isna(v):
        return "—"
    return "0" if abs(v) < 0.5 else f"{v:+,.0f}"


def _uuid(text: str) -> str:
    """飞书消息去重键：同一条内容重试时 uuid 不变，服务端 1 小时内只发一次。"""
    return "cyclepanel-" + hashlib.sha1(text.encode("utf-8")).hexdigest()[:20]


def _plain_alert(a: str) -> str:
    """面板提示面向命令行用户；推送面向普通人，把黑话和“请运行某命令”换成人话。"""
    a = re.sub(
        r"数据日 (\d{4}-\d{2}-\d{2}) 落后于最近交易日 (\d{4}-\d{2}-\d{2})，可能未更新；",
        r"今天的数据只更新到 \1，比最近该有的交易日 \2 还晚，可能还没更新完；", a)
    a = re.sub(r"请运行 [^。]+。", "自动任务会继续重试，连续多日如此说明数据源延迟。", a)
    m = re.match(r"状态无变化（上次基线 (.+?)）。", a)
    if m:
        return f"和上次检查相比，各项状态没有变化（上次检查是 {m.group(1)}）。"
    if a.startswith("首次运行"):
        return "这是第一次运行，还没有上次记录；从下一次开始，这里会写“和上次比哪里变了”。"
    m = re.match(r"^(.+?)：(.+?) → (.+)$", a)
    if m:
        return f"{m.group(1)}：从“{m.group(2)}”变成“{m.group(3)}”（具体含义见下文）。"
    return a


def _note_plain(h) -> str:
    """把健康检查里的 T-5 / 停更 这类内部记号翻成人话。"""
    note = h.note or ""
    m = re.fullmatch(r"T-(\d+)", note)
    if m:
        return f"比行情晚 {m.group(1)} 个交易日"
    m = re.fullmatch(r"滞后 (\d+) 个交易日", note)
    if m:
        return f"比行情晚 {m.group(1)} 个交易日"
    if note == "当日":
        return "和行情同一天"
    if note == "无数据":
        return "没有数据"
    m = re.match(r"停更/过期 (\d+) 个交易日", note)
    if m:
        return f"已经 {m.group(1)} 个交易日没更新，这次判断不用它"
    if note.startswith("停更"):
        return "已经很久没更新，这次判断不用它"
    return note


def load_credentials() -> dict[str, str]:
    keys = ("FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_CHAT_ID")
    vals = {k: os.environ.get(k, "") for k in keys}
    if CRED_PATH.exists():
        for line in CRED_PATH.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in vals and not vals[k.strip()]:
                vals[k.strip()] = v.strip()
    missing = [k for k, v in vals.items() if not v]
    if missing:
        raise RuntimeError(f"飞书凭据缺失: {', '.join(missing)}")
    return vals


def _index_meaning(i) -> str:
    """一句话说清“这个状态对我意味着什么”，不出现 top<0.4 / MA20 / 分位。"""
    hit = sum(1 for v in getattr(i, "bottom_flags", {}).values() if v)
    thit = sum(1 for v in getattr(i, "top_flags", {}).values() if v)

    if pd.isna(i.ma200):
        trend = ""
    else:
        gap = i.close / i.ma200 - 1
        side = "低" if gap < 0 else "高"
        trend = f"现在价格比200日线（过去一年的平均成本）{side} {abs(gap) * 100:.1f}%，"
    dd = ("" if pd.isna(i.drawdown_252)
          else f"比一年内最高点低 {abs(i.drawdown_252) * 100:.1f}%。")

    if i.state.startswith("顶部"):
        return (f"顶部 5 项风险条件里有 {thit} 项亮了红灯。意思是涨得偏高、买的人偏拥挤，"
                "规则上要防守/减仓，不是加仓的时候。")
    if "强" in i.state:
        if pd.isna(i.ma200):
            trend_txt = "趋势数据不足。"
        elif i.close < i.ma200:
            trend_txt = "趋势还没修复，价格仍在200日线下方。"
        else:
            trend_txt = "价格已站上200日线，但还要连续5个交易日站稳才算确认。"
        return (f"“强观察”的意思是：5 项见底条件里满足了 {hit} 项，便宜和超跌基本都到位了。"
                f"{trend}{dd}{trend_txt}"
                "观察区只说明“跌得深、变便宜”，不是买点。")
    if "弱" in i.state:
        return (f"“弱观察”的意思是：5 项见底条件里只满足了 {hit} 项，便宜和超跌的条件还不齐。"
                f"{trend}{dd}趋势也没修复，确定性比“强观察”低，不是买点。")
    if i.state == "趋势正常":
        return "价格在200日线上方，趋势正常，按规则可以持有。"
    return "价格在200日线下方，属于中期下跌趋势，规则上以防守为主。"


def _etf_read(e) -> str:
    """按实际数值给结论，避免把某一天的读数写死成永久说明。"""
    out = []
    if pd.notna(e.total_d20_pct):
        if e.total_d20 > 0 and e.total_d20_pct >= 0.8:
            out.append("最近一个月大资金在持续大额买入，在历史上属于极高水平，像是在托底。")
        elif e.total_d20 < 0 and e.total_d20_pct <= 0.2:
            out.append("最近一个月大资金在持续卖出，在历史上属于极低水平，资金在撤。")
        else:
            out.append("最近一个月大资金有买有卖，没有明显的托底或撤退。")
    if pd.notna(e.total_d5):
        if e.total_d5 > 0:
            out.append("最近5个交易日仍是净买入，托底还在继续。")
        elif e.total_d5 < 0:
            out.append("最近5个交易日变成净卖出，这波托底暂停了。")
        else:
            out.append("最近5个交易日买卖基本持平。")
    return "".join(out)


def _plain_action(i) -> str:
    """把内部动作口径翻成人话，短卡里不能出现 top<0.4 这类记号。"""
    a = getattr(i, "action", "") or ""
    if a.startswith("退出/防守"):
        return "退出/防守：顶部风险条件已经亮到 3 项，规则上减仓。"
    if a.startswith("底部观察"):
        return ("底部观察：等连续5个交易日站上200日线，"
                "并且顶部风险降到 2 项以下，才考虑加仓。")
    if a.startswith("防守"):
        return "防守：跌破200日线，趋势没修复，先不买。"
    if a.startswith("持有"):
        return "持有：趋势向上，顶部风险没到 3 项。"
    return a


def _top_verdict(i, lit: int, total: int) -> str:
    if i.state.startswith("顶部"):
        return "已经进入顶部风险区，规则上减仓/防守。"
    if pd.notna(i.ma200) and i.close < i.ma200:
        return "趋势还没修复，先防守。"
    if total and lit / total >= 0.4:
        return "接近警戒线，不加仓。"
    return "还没到警戒线，按趋势规则持有。"


def _top_risk_lines(pan) -> list[str]:
    """每天把“顶部风险”摆出来：上涨阶段这才是主菜，不是等跌了才看。"""
    out = []
    for i in pan.indices:
        flags = getattr(i, "top_flags", {}) or {}
        lit = [k for k, v in flags.items() if v]
        names = "、".join(TOP_LABELS.get(k, k) for k in lit) or "无"
        if not flags:
            out.append(f"{i.name}：风险数据不足，这次不判断。")
            continue
        out.append(f"{i.name}：风险条件亮了 {len(lit)} 项（{names}）。"
                   f"{_top_verdict(i, len(lit), len(flags))}")
    return out


def _bottom_state_plain(b) -> str:
    """把“疑似 / 观察（未确认；强：X）”翻成一句人话。"""
    if b.name == "政策底":
        if b.status.startswith("不适用"):
            return "当前不适用（市场不在下跌周期）"
        if b.status.startswith("确认"):
            return "确认，量化三个迹象都出现了"
        if b.status.startswith("疑似"):
            return "疑似，政策在托底，量化条件还没全满足"
        return "还没出现，托底迹象不足"
    if b.name == "市场底":
        if b.status.startswith("确认"):
            if "顶部风险" in b.status:
                return "已确认，下跌趋势修复（但顶部风险升高，不宜追买）"
            return "已确认，下跌趋势修复"
        if b.status.startswith("观察"):
            m = re.search(r"强：(.+?)）", b.status)
            return f"观察区，还没确认（强观察：{m.group(1)}）" if m else "观察区，还没确认"
        return "还没出现，下跌可能没走完"
    if b.name == "盈利底":
        if b.status.startswith("确认"):
            return "已确认，盈利在改善"
        if b.status.startswith("疑似"):
            return "疑似，盈利跌得少了"
        return "还没出现，盈利还在变差"
    return b.status


def _plain_headline(pan) -> str:
    top = [i.name for i in pan.indices if i.state.startswith("顶部")]
    strong = [i.name for i in pan.indices if "强" in i.state]
    weak = [i.name for i in pan.indices if "弱" in i.state]
    below = [i.name for i in pan.indices if pd.isna(i.ma200) or i.close < i.ma200]
    if top:
        return f"现在不是买的时候：{'、'.join(top)} 已经进入“顶部风险区”，规则上要防守/减仓。"
    if strong:
        txt = (f"现在是“便宜但还没转强”的阶段：{'、'.join(strong)}已经跌到便宜、超跌的位置"
               "（强观察区），但趋势还没修复")
        if below:
            txt += f"（{'、'.join(below)}还在200日线下方）"
        return txt + "。规则上先观察，不急着买。"
    if weak:
        return (f"现在是下跌趋势里的“便宜区”阶段：{'、'.join(weak)}刚开始变便宜（弱观察），"
                "但趋势没修复，还不是买点。")
    warn = [i.name for i in pan.indices if getattr(i, "top_adj", 0.0) >= 0.4]
    if warn:
        return (f"趋势还没坏，但顶部风险开始累积：{'、'.join(warn)}的风险条件已经亮了 2 项以上。"
                "规则上不加仓，连续5个交易日跌破200日线就防守。")
    return "现在没有明显的顶部或底部信号，按趋势规则持有或防守。"


def _huijin_lines(h) -> list[str]:
    """长卡：国家队 ETF 持仓估算（保守口径）。"""
    L: list[str] = ["■ 国家队ETF持仓（估算，保守口径）"]
    if h is None:
        L.append("· 底仓数据未准备好（data/huijin_baseline.csv 缺失）")
        L.append("")
        return L
    L.append(f"估算持仓 {h.est_value:,.0f} 亿元（估算份额 {h.est_shares_total/1e8:,.1f} 亿份 × 收盘价；"
             f"占{h.n_funds}只宽基ETF规模 {h.nt_share:.1%}）；较前一日 {h.day_change:+,.0f} 亿元"
             f"（份额效应 {h.share_effect:+,.0f}，约占前一日 {h.share_effect_pct:.2%}；"
             f"价格效应 {h.price_effect:+,.0f}）。")
    L.append(f"{h.n_funds}只总规模 {h.total_scale:,.0f} 亿元；当日一级净申赎 {h.flow_today:+,.0f} 亿元"
             f"（沪市 {h.n_sh}只 {h.flow_sh_today:+,.0f} / 深市 {h.n_sz}只 {h.flow_sz_today:+,.0f}）；"
             f"份额已披露至 {h.date.date()}。")
    rank_txt = f"净赎回第{h.rank_105}" if h.rank_105 else "净申购"
    ratio_txt = f"，今日为日均的 {h.ratio_today_avg:+.2f} 倍" if h.ratio_today_avg is not None else ""
    L.append(f"近105个交易日：{rank_txt}；日均净额 {h.avg_net_105:.0f} 亿元{ratio_txt}；"
             f"日均绝对额 {h.avg_abs_105:.0f} 亿元；单日净赎回超100亿元 {h.days_over_100} 天。")
    L.append(f"7月以来净申购 {h.flow_since_july:+,.0f} 亿元"
             f"（宽基 {h.flow_since_july_broad:+,.0f}、成长 {h.flow_since_july_growth:+,.0f}）；"
             f"近20日 {h.flow_20d:+,.0f} 亿元。")
    since_dirs = "、".join(f"{name} {_amt(v)}" for name, v in h.flow_since_july_by_index)
    L.append(f"7月以来分指数：{since_dirs}。")
    dirs = "、".join(f"{name} {_amt(v)} 亿元" for name, v in h.by_index_5d)
    L.append(f"近5日加仓方向：{dirs}。")
    L.append("定性：保守（当前）｜中性（+汇金资管单一资管计划）｜激进（+国新/诚通，未纳入）。")
    L.append(f"口径：{h.quality}（{h.n_funds}只，{h.n_with_baseline}只有汇金底仓）；"
             f"底仓锚 {h.anchor_date}。")
    for note in h.notes[1:]:
        L.append(f"· {note}")
    L.append("")
    return L


def _huijin_short_lines(h) -> list[str]:
    """短卡：只留当日趋势和 5 日方向。"""
    if h is None:
        return []
    L = ["■ 国家队ETF（估算，保守）"]
    L.append(f"估算持仓 {h.est_value:,.0f} 亿元（占{h.n_funds}只规模 {h.nt_share:.1%}）；"
             f"今日 {h.day_change:+,.0f} 亿元（份额 {h.share_effect:+,.0f}，"
             f"价格 {h.price_effect:+,.0f}）；{h.n_funds}只合计 {h.flow_today:+,.0f} 亿元")
    dirs = "、".join(f"{name} {_amt(v)}" for name, v in h.by_index_5d[:5])
    L.append(f"近5日：{dirs}（亿元）")
    L.append("估算：底仓取汇金定期报告，按每日ETF份额滚动；假设大额申赎来自汇金，不是官方实时披露。")
    return L


def _long_body(pan) -> list[str]:
    """完整版内容（周报和人工查阅用）；日报走 build_compact_message。"""
    L: list[str] = []

    L.append("■ 今日变化（和上次比）")
    if not pan.alerts:
        L.append("· 无")
    for a in pan.alerts:
        L.append(f"· {_plain_alert(a)}")
    L.append("")

    L.append("■ 主要指数现在是什么状态")
    for i in pan.indices:
        move = "涨" if i.chg1 >= 0 else "跌"
        L.append(f"{i.name}：{i.close:,.2f} 点（{move} {abs(i.chg1) * 100:.2f}%）。")
        L.append(_index_meaning(i))
    L.append("")

    L.append("■ 顶部风险（涨上去以后，每天看这个）")
    L.extend(_top_risk_lines(pan))
    if any("信用" not in (getattr(i, "top_flags", {}) or {}) for i in pan.indices):
        L.append("说明：社融数据太旧，“信用”这一项不参与，亮灯数按剩下的条件算。")
    L.append("规则：风险条件亮到 2 项开始谨慎（不加仓）；亮到 3 项、并且价格在200日线上方，"
             "就是“顶部风险区”，规则上减仓/防守。最硬的防守线：价格连续5个交易日跌破200日线。")
    L.append("")

    L.append("■ 三个底：政策底 → 市场底 → 盈利底（历史上按这个顺序出现）")
    market_confirmed = pan.bottoms.market.status.startswith("确认")
    for b in (pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings):
        if b.name == "政策底" and market_confirmed:
            # 市场已修复后，政策底的三个条件自然回落，再说“未出现”会让人误以为还要等底
            L.append("政策底：当前不适用（市场已修复，政策底只在下跌/磨底阶段看）")
            L.append("政策底是“政策开始托底”的信号；现在市场已经修复，这一项不用每天盯。")
        else:
            L.append(f"{b.name}：{_bottom_state_plain(b)}")
            L.append(b.plain or b.meaning)
            if b.scope:
                L.append(f"口径：{b.scope}")
        L.append("")
    L.append(f"现在走到哪一步：{pan.bottoms.phase.replace('磨底', '磨底（在底部附近反复震荡、还没转强）')}")
    L.append("")

    e = pan.etf
    L.append("■ 大资金动向（用宽基ETF的份额变化当代理，数据比行情晚1天）")
    L.append(f"最新 {e.date.date()}：当天{_flow(e.total_today)}；"
             f"最近5个交易日{_flow(e.total_d5)}（历史排名 {_q(e.total_d5_pct)}）；"
             f"最近20个交易日{_flow(e.total_d20)}（历史排名 {_q(e.total_d20_pct)}）。")
    L.append("怎么理解：ETF的份额只有通过“申购”才会变多，所以份额大增，说明有大资金真金白银在买。"
             "但这是所有大资金加在一起（国家队、保险、外资、量化等），公开数据分不清具体是谁。")
    L.append(_etf_read(e))
    top_in = "、".join(f"{n} {v:,.0f} 亿元" for _, n, v in e.top_in) or "无"
    top_out = "、".join(f"{n} {abs(v):,.0f} 亿元" for _, n, v in e.top_out) or "无"
    L.append(f"最新一天买入最多：{top_in}；卖出最多：{top_out}。")
    L.append("提醒：历史排名只看最近20个交易日。如果某天的大额买入慢慢滚出这20天，"
             "即使没有新卖出，排名也会掉下来；所以要同时看最近5天的方向。")
    L.append("")
    L.extend(_huijin_lines(getattr(pan, "huijin", None)))
    L.append("■ 五维体检（从五个角度看市场）")
    for d in pan.dims:
        L.append(f"{d.name}：{TONE.get(d.tone, d.tone)}")
        L.append(d.plain or d.summary)
    L.append("")

    L.append("■ 接下来盯什么")
    L.extend(_watch_lines(pan))
    L.append("")

    L.append("■ 名词小抄（看不懂时对照）")
    for line in [
        "200日线：过去约一年（200个交易日）收盘价的平均值，常被当作中期牛熊分界线。"
        "价格在它上面=中期偏强，在下面=偏弱。",
        "市盈率（PE）：股价÷每股盈利，可以粗略理解为“按现在的赚钱速度，多少年能赚回买入价”。越高越贵。",
        "20日线：过去20个交易日（约一个月）收盘价的平均值，代表短期的平均成本。",
        "社融（社会融资规模）：企业从银行、债券等渠道借到的钱。同比转正=企业借钱扩张的意愿在回升。",
        "历史位置/历史排名：把现在的数值和过去几年比。"
        "90%=比过去90%的时间都高，10%=比过去90%的时间都低。",
        "净买入/净卖出：买ETF的金额减去看卖的金额。净买入为正，说明有大资金在往里进。",
        "宽基ETF：跟踪沪深300、中证500这类大盘指数的基金，常被国家队用来托底。",
        "每股盈利（EPS）：公司每一股股票赚的钱。同比=和去年同期比。",
    ]:
        L.append(f"· {line}")
    L.append("")

    L.append(_data_dates_line(pan))
    return L


def _watch_lines(pan) -> list[str]:
    """短卡、长卡、周报共用：接下来盯什么。"""
    out: list[str] = []
    below = [i.name for i in pan.indices if pd.isna(i.ma200) or i.close < i.ma200]
    strong = [i.name for i in pan.indices if "强" in i.state]
    e = pan.etf
    if pan.bottoms.market.status.startswith("确认"):
        out.append("1. 市场底已经确认：接下来重点是顶部风险（见上方“顶部风险”），"
                   "连续5个交易日跌破200日线就回到防守。")
    else:
        txt = (f"1. 市场底确认：{'、'.join(below) or '主要指数'}需要连续5个交易日站上200日线；"
               "顶部风险分数低于0.4（0到1，越低越安全）才适合加仓，分数高说明涨得太急，先别追。")
        if strong:
            txt += f"{'、'.join(strong)}已经进入强观察区，也在等这一项。"
        out.append(txt)
    if pd.notna(e.total_d5) and e.total_d5 > 0:
        out.append("2. 托底能不能持续：最近5个交易日是净买入，接下来看这个方向能不能延续。")
    else:
        out.append("2. 托底能不能恢复：看宽基ETF最近5个交易日能不能重新变成净买入。")
    out.append("3. 企业盈利：看沪深300成分股的整体盈利同比能不能止跌回升（这个数据每月更新一次）。")
    return out


def _index_compact_line(i) -> str:
    """指数一行：价格、状态、见底条件、趋势位置、动作。"""
    flags = getattr(i, "bottom_flags", {}) or {}
    hit = sum(1 for v in flags.values() if v)
    total = len(flags)
    hit_txt = f"{hit}/{total}" if total else "—"
    chg = "—" if pd.isna(i.chg1) else f"{'涨' if i.chg1 >= 0 else '跌'}{abs(i.chg1) * 100:.2f}%"
    if pd.isna(i.ma200):
        gap = "200日线—"
    elif i.close < i.ma200:
        gap = f"200日线下{abs(i.close / i.ma200 - 1) * 100:.1f}%"
    else:
        gap = f"200日线上{(i.close / i.ma200 - 1) * 100:.1f}%"
    dd = ("距高点—" if pd.isna(i.drawdown_252)
          else f"高点下方{abs(i.drawdown_252) * 100:.1f}%")
    action = getattr(i, "action", "") or ""
    if action.startswith("退出"):
        act = "防守/减仓"
    elif action.startswith("底部观察"):
        act = "等站上200日线5日+顶部风险<0.4"
    elif action.startswith("持有"):
        act = "持有"
    elif action.startswith("防守"):
        act = "防守"
    else:
        act = action or "—"
    state = (i.state.replace("底部观察区（弱）", "弱观察")
             .replace("底部观察区（强）", "强观察")
             .replace("底部观察区", "底部观察"))
    return (f"{i.name} {i.close:,.2f}（{chg}）｜{state}（见底{hit_txt}）"
            f"｜{gap}｜{dd}｜{act}")


def _top_compact_lines(pan) -> list[str]:
    """顶部风险按“亮灯数+触发项+结论”分组，避免同一句话重复四遍。"""
    groups: dict[tuple, list[str]] = {}
    for i in pan.indices:
        flags = getattr(i, "top_flags", {}) or {}
        if not flags:
            groups.setdefault(("数据不足",), []).append(i.name)
            continue
        lit = [k for k, v in flags.items() if v]
        key = (len(lit), len(flags), tuple(lit), _top_verdict(i, len(lit), len(flags)))
        groups.setdefault(key, []).append(i.name)
    out: list[str] = []
    for key, names in groups.items():
        if key[0] == "数据不足":
            out.append(f"{'、'.join(names)}：风险数据不足，这次不判断。")
            continue
        n, total, lit, verdict = key
        flags_txt = "、".join(TOP_LABELS.get(k, k) for k in lit) or "无"
        label = f"{len(names)}个指数" if len(names) == len(pan.indices) else "、".join(names)
        out.append(f"{label}：{n}/{total}（{flags_txt}）→{verdict}")
    return out


BOTTOM_MEANING = {
    "政策底": "政策托底≠价格低点，疑似=有高层级政策事件但量化条件不齐",
    "市场底": "观察区不是买点，确认需连续5日站上200日线，之后顶部风险<0.4才适合加仓",
    "盈利底": "盈利仍在变差=反弹缺基本面支撑，容易反复",
}


def _bottom_compact_line(b) -> str:
    d = dict(b.detail)
    if b.name == "政策底":
        if b.status.startswith("不适用"):
            return f"政策底｜不适用（当前不在下跌周期）｜{b.scope}"
        raw_event = d.get("政策事件", "")
        has_event = bool(raw_event) and "无已核实" not in raw_event
        if b.status.startswith("疑似"):
            state = ("疑似（量化条件不齐，但有高层级政策事件）" if has_event
                     else "疑似（量化条件不齐）")
        else:
            state = b.status
        cut = (d.get("最近降息", "—").replace("（1Y+5Y，", "（")
               .replace(" 个交易日前", "日前"))
        cut2 = d.get("最近降准", "—").replace(" 个交易日前", "日前")
        ev = b.evidence.replace("降准/降息：", "").replace(
            "；宽基ETF", f"（最近降息{cut}、降准{cut2}）；宽基ETF", 1)
        ev = (ev.replace("研究持续深化资本市场投融资综合改革", "深化资本市场改革")
              .replace("（首提“国家队”稳市、优化汇金类“平准基金”功能）",
                       "（提“国家队”稳市/汇金“平准基金”）")
              .replace("（国常会/国务院级）", "")
              .replace(" 亿元", "亿").replace("（历史分位 ", "（分位")
              .replace("，近5日 ", "、5日").replace("日 +", "日+").rstrip("。"))
        return (f"政策底｜{state}｜{ev}｜{b.scope}｜政策托底≠价格底")
    if b.name == "市场底":
        low = d.get("60日低点", "—").replace(" 个交易日", "个交易日")
        breadth = d.get("广度修复", "—").replace("20日 -1pp", "20日-1pp")
        if b.status.startswith("确认"):
            tail = "趋势已修复，顶部风险<0.4才可加仓"
        elif b.status.startswith("观察"):
            tail = "观察区≠买点，历史上还可能继续跌；确认后顶部风险<0.4才可加仓"
        else:
            tail = "未进观察区，下跌可能没走完；确认看连续5日站上200日线"
        return (f"市场底｜{b.status}｜60日低点{low}；"
                f"站上20日线{d.get('站上MA20', '—')}；广度{breadth}；"
                f"站上200日线5日：{'是' if b.status.startswith('确认') else '否'}"
                f"｜{b.scope}｜{tail}")
    if b.name == "盈利底":
        if b.status.startswith("确认"):
            tail = "盈利改善，基本面开始接棒"
        elif b.status.startswith("疑似"):
            tail = "盈利跌得少了=边际改善，但还没转正"
        else:
            tail = "盈利仍差=反弹缺基本面支撑，容易反复"
        return (f"盈利底｜{b.status}｜{b.evidence}（指数/PE反推，非官方）｜{b.scope}｜{tail}")
    scope = f"｜口径：{b.scope}" if getattr(b, "scope", "") else ""
    meaning = BOTTOM_MEANING.get(b.name, "")
    return f"{b.name}｜{b.status}｜{b.evidence}{scope}｜{meaning}"


def _decision_lines(pan) -> list[str]:
    """顶部四行结论：该不该买、谁最接近、大资金、阶段。"""
    top = [i.name for i in pan.indices if i.state.startswith("顶部")]
    strong = [i.name for i in pan.indices if "强" in i.state]
    weak = [i.name for i in pan.indices if "弱" in i.state]
    below = [i.name for i in pan.indices if pd.isna(i.ma200) or i.close < i.ma200]
    warn = [i.name for i in pan.indices if getattr(i, "top_adj", 0.0) >= 0.4]
    if top:
        stance = f"防守/减仓：{'、'.join(top)}已进顶部风险区，不是买的时候。"
    elif pan.bottoms.market.status.startswith("确认"):
        mixed = strong + weak
        if below or mixed:
            parts = []
            if below:
                parts.append(f"{'、'.join(below)}仍在200日线下")
            if mixed:
                rest = [n for n in mixed if n not in below]
                if rest:
                    parts.append(f"{'、'.join(rest)}仍在观察区")
                elif below:
                    parts.append("且均仍在观察区")
            stance = ("市场底已确认，但并非全部修复："
                      + "；".join(parts)
                      + "；重点看顶部风险，连续5个交易日跌破200日线就回到防守。")
        else:
            stance = ("市场底已确认，趋势修复；重点转向顶部风险，"
                      "连续5个交易日跌破200日线就回到防守。")
    elif strong:
        below_strong = [n for n in strong if n in below]
        above_strong = [n for n in strong if n not in below]
        if above_strong and not below_strong:
            stance = (f"偏强：{'、'.join(above_strong)}已站上200日线；"
                      "等连续5日站稳确认，仍不是追买信号。")
        elif above_strong:
            stance = (f"先观察，不急着买：{'、'.join(below_strong)}强观察但仍在200日线下；"
                      f"{'、'.join(above_strong)}已站上200日线，等连续5日站稳确认。")
        else:
            stance = "先观察，不急着买：强观察=跌得深、变便宜，但趋势没修复，不是买点。"
    elif weak:
        stance = "不是买点：弱观察=见底条件还不齐，趋势没修复。"
    elif warn:
        stance = (f"趋势还没坏，但顶部风险开始累积：{'、'.join(warn)}的风险条件已亮2项以上；"
                  "不加仓，连续5个交易日跌破200日线就防守。")
    else:
        stance = "没有明显的顶部或底部信号，按趋势规则持有或防守。"
    out = [f"· 操作：{stance}"]
    pos_groups: dict[tuple, list[str]] = {}
    for i in pan.indices:
        flags = getattr(i, "bottom_flags", {}) or {}
        if "强" in i.state or "弱" in i.state:
            label = "强观察" if "强" in i.state else "弱观察"
            key = (label, sum(1 for v in flags.values() if v), len(flags))
            pos_groups.setdefault(key, []).append(i.name)
    if pos_groups:
        pos = "；".join(f"{'、'.join(names)}{label}{hit}/{total}"
                        for (label, hit, total), names in pos_groups.items())
        out.append("· 位置：" + pos
                   + ("；均在200日线下" if len(below) == len(pan.indices) else ""))
    e = pan.etf
    if pd.notna(e.total_d20):
        d5 = f"近5日{_amt(e.total_d5)}亿" if pd.notna(e.total_d5) else "近5日—"
        out.append(f"· 大资金：近20日{_amt(e.total_d20)}亿（分位{_q(e.total_d20_pct)}），{d5}。")
    phase = pan.bottoms.phase
    if "磨底" in phase:
        phase = phase.replace("磨底", "磨底（底部反复震荡、未转强）")
    out.append(f"· 阶段：{phase}")
    return out


def _huijin_compact_lines(h) -> list[str]:
    if h is None:
        return ["■ 国家队ETF持仓（估算）", "· 底仓数据未准备好（data/huijin_baseline.csv 缺失）"]
    L = ["■ 国家队ETF持仓（估算，保守口径）"]
    L.append(f"· 持仓{h.est_value:,.0f}亿（{h.est_shares_total / 1e8:,.1f}亿份×收盘价；"
             f"占{h.n_funds}只规模{h.nt_share:.1%}）｜较前日{h.day_change:+,.0f}亿"
             f"（份额{h.share_effect:+,.0f}，占前日{h.share_effect_pct:.2%}；"
             f"价格{h.price_effect:+,.0f}）")
    L.append(f"· {h.n_funds}只总规模{h.total_scale:,.0f}亿｜当日净申赎{h.flow_today:+,.0f}亿"
             f"（沪{h.n_sh}只{h.flow_sh_today:+,.0f}／深{h.n_sz}只{h.flow_sz_today:+,.0f}）"
             f"｜份额至{h.date.date()}")
    rank_txt = f"净赎回第{h.rank_105}" if h.rank_105 else "净申购"
    ratio_txt = f"（今日{h.ratio_today_avg:+.2f}倍）" if h.ratio_today_avg is not None else ""
    L.append(f"· 近105日{rank_txt}；日均净额{h.avg_net_105:.0f}亿{ratio_txt}；"
             f"日均绝对额{h.avg_abs_105:.0f}亿；单日净赎回超100亿{h.days_over_100}天")
    L.append(f"· 7月以来{h.flow_since_july:+,.0f}亿"
             f"（宽基{h.flow_since_july_broad:+,.0f}／成长{h.flow_since_july_growth:+,.0f}）"
             f"｜近20日{h.flow_20d:+,.0f}亿")
    L.append("· 7月分指数：" + "、".join(f"{n} {_amt(v)}" for n, v in h.flow_since_july_by_index) + "（亿）")
    L.append("· 近5日加仓：" + "、".join(f"{n} {_amt(v)}" for n, v in h.by_index_5d) + "（亿）")
    L.append("· 定性：保守（当前）｜中性（+汇金资管单一资管计划）｜激进（+国新/诚通，未纳入）")
    tail = "；".join(n.rstrip("。") for n in h.notes[4:]) if len(h.notes) > 4 else "无"
    tail = (tail.replace("未在前十名持有人中披露汇金底仓，底仓按 0 计，不计入国家队估算",
                         "无披露底仓按0计（不计入估算）")
            .replace("估算触及 0 下限（份额降幅超过底仓），已按 0 计，估算偏保守",
                     "触及0下限按0计（偏保守）")
            .replace(" 只", "只").rstrip("。"))
    L.append(f"· 口径：保守=汇金投资+汇金资管；底仓锚{h.anchor_date}（汇金定期报告前十大持有人），"
             f"{h.n_funds}只中{h.n_with_baseline}只有底仓；日频按ETF总份额×收盘价估算；{tail}")
    L.append("· 假设：大额申赎假设主要来自汇金（也可能保险/私募等），非官方实时；"
             "二级买卖不改变份额（看不到）；拆分/合并会机械改份额，异常跳变先查公告")
    return L


def _dim_compact_line(d) -> str:
    def _item(it) -> str:
        change = (it.change.replace("历史分位 ", "分位")
                  .replace("数据截止 ", "截至")
                  .replace("（可用）", "")
                  .replace("覆盖 ", "")
                  .replace("两融截止 ", "截至")
                  .replace("（T-1）", "")
                  .replace("60日标准化", "60日")
                  .replace("（站上/跌破）", "")
                  .replace("站上/跌破", "")
                  .replace(" 个行业", "个行业")
                  .replace("3个月变化 ", "3月")
                  .replace("｜仅展示，不参与打分", "，仅展示不计分")
                  .replace("，仅展示，不参与打分", "，仅展示不计分")
                  .replace("｜", "，"))
        label = (it.label.replace("M1−M2 剪刀差", "M1−M2")
                 .replace("信用利差(AAA-国债)", "信用利差")
                 .replace("站上200日线行业", "200日线上行业")
                 .replace("两融余额20日", "两融20日")
                 .replace("成交额 z-score", "成交额z")
                 .replace("收盘 vs 200日线", "收盘vs200日线")
                 .replace("距52周高点", "距52周高")
                 .replace("20日新高−新低", "20日新高−新低占比"))
        if label == "两融20日":
            change = change.replace("分位", "余额分位", 1)
        if change.startswith("分位") and "（20日" in change:
            change = change.replace("（20日 ", "，20日").rstrip("）")
        if label == "10Y国债":
            m = re.search(r"(-?\d+)bp", change)
            if m:
                change = change.replace(
                    f"{m.group(1)}bp", f"{m.group(1)}bp≈{int(m.group(1)) / 100:+.2f}pp")
        change = change.replace("（）", "").replace(" +", "+").replace(" -", "-")
        return f"{label} {it.value}（{change}）" if change else f"{label} {it.value}"
    items = "；".join(_item(it) for it in d.items)
    extra = {
        "估值/风险溢价": "分位100%最贵、0%最便宜；ERP越高越划算。",
        "流动性/信用": "M1−M2为负=钱躺在定期/理财；10Y低=估值支撑，但可能经济预期弱。",
        "广度/趋势": "回升超10pp才算修复。",
        "情绪/仓位": "QVIX分位越高越恐慌。",
        "趋势/位置": "",
    }.get(d.name, "")
    if d.name == "广度/趋势" and d.tone != "bottom":
        extra = ""
    head = f"{d.name.split('/')[0]}｜{TONE.get(d.tone, d.tone)}"
    if items:
        head += f"｜{items}"
    return f"{head}｜{d.summary}{extra}"


def _watch_compact_lines(pan) -> list[str]:
    below = [i.name for i in pan.indices if pd.isna(i.ma200) or i.close < i.ma200]
    strong = [i.name for i in pan.indices if "强" in i.state]
    e = pan.etf
    if pan.bottoms.market.status.startswith("确认"):
        out = ["1. 顶部风险：连续5个交易日跌破200日线就回到防守。"]
    else:
        names = f"{len(below)}个指数" if len(below) == len(pan.indices) else ("、".join(below) or "主要指数")
        txt = (f"1. 市场底：{names}连续5日站上200日线；"
               "顶部风险<0.4（0到1，越低越安全）才可加仓，分数高=涨得太急，先别追。")
        if strong:
            txt += f"{'、'.join(strong)}已在强观察区，也在等这一项。"
        out = [txt]
    if pd.notna(e.total_d5) and e.total_d5 > 0:
        out.append("2. 托底：近5日净买入，看能否延续。")
    else:
        out.append("2. 托底：看宽基ETF近5日能否重新净买入。")
    out.append("3. 盈利：沪深300整体盈利同比能否止跌回升（月度更新）。")
    return out


def _glossary_line() -> str:
    return ("名词：200日线=约一年均价（中期牛熊线）；PE=股价÷每股盈利，越高越贵；"
            "20日线=约一月均价；社融=企业融资，同比转正=扩张意愿回升；"
            "分位90%=比过去90%的时间高；"
            "净买入=买入−卖出；宽基ETF=跟踪大盘指数的基金；EPS=每股盈利，同比=与去年同期比。")


def _alert_compact(a: str) -> str:
    plain = _plain_alert(a)
    m = re.match(r"今天的数据只更新到 (\d{4}-\d{2}-\d{2})，比最近该有的交易日 "
                 r"(\d{4}-\d{2}-\d{2}) 还晚，可能还没更新完；自动任务会继续重试，"
                 r"连续多日如此说明数据源延迟。", plain)
    if m:
        return (f"数据只到{m.group(1)}，比最近交易日{m.group(2)}晚；可能未更新完，"
                "自动任务会重试，连续多日即数据源延迟。")
    m = re.match(r"和上次检查相比，各项状态没有变化（上次检查是 (.+?)）。", plain)
    if m:
        return f"与上次（{m.group(1)}）相比，状态无变化。"
    return plain


def build_compact_message(pan) -> str:
    """日报紧凑版：结论置顶，所有数字保留，删掉重复解释和固定套话。"""
    L: list[str] = [f"【A股周期面板】{pan.date.date()} 收盘", ""]

    L.append("■ 结论")
    L.extend(_decision_lines(pan))
    L.append("")

    L.append("■ 今日变化")
    if not pan.alerts:
        L.append("· 无")
    else:
        for a in pan.alerts:
            L.append(f"· {_alert_compact(a)}")
    L.append("")

    L.append("■ 指数")
    for i in pan.indices:
        L.append(_index_compact_line(i))
    L.append("动作：防守=跌破200日线先不买；底部观察=连续5日站上200日线且顶部风险<0.4才可加仓；"
             "持有=趋势向上且顶部风险不到3项。")
    L.append("")

    L.append("■ 顶部风险")
    L.extend(_top_compact_lines(pan))
    if any("信用" not in (getattr(i, "top_flags", {}) or {}) for i in pan.indices):
        L.append("说明：社融数据太旧，“信用”这一项不参与，亮灯数按剩下的条件算。")
    L.append("规则：亮2项谨慎、不加仓；亮3项且价格在200日线上方=顶部风险区，减仓/防守；"
             "连续5个交易日跌破200日线=最硬防守线。")
    L.append("")

    L.append("■ 三个底（政策→市场→盈利，历史上按这个顺序出现）")
    market_confirmed = pan.bottoms.market.status.startswith("确认")
    for b in (pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings):
        if b.name == "政策底" and market_confirmed:
            L.append("政策底｜不适用（市场已修复；政策底只在下跌/磨底阶段看）"
                     "｜事件级：市场已修复，不再跟踪")
        else:
            L.append(_bottom_compact_line(b))
    L.append("")

    e = pan.etf
    L.append(f"■ 大资金（宽基ETF份额代理，T+1，截至{e.date.date()}）")
    L.append(f"当日{_flow(e.total_today)}；近5日{_flow(e.total_d5)}（历史分位{_q(e.total_d5_pct)}）；"
             f"近20日{_flow(e.total_d20)}（历史分位{_q(e.total_d20_pct)}）。")
    L.append(_etf_read(e))
    top_in = "、".join(f"{n} {v:,.0f}亿" for _, n, v in e.top_in) or "无"
    top_out = "、".join(f"{n} {abs(v):,.0f}亿" for _, n, v in e.top_out) or "无"
    L.append(f"当日买入前列：{top_in}；卖出前列：{top_out}。")
    L.append("口径：份额只在一级申购时增加；是所有大资金（国家队/保险/外资/量化等）的净结果，"
             "分不清是谁；20日分位会滚动，同看5日方向。")
    L.append("")

    L.extend(_huijin_compact_lines(getattr(pan, "huijin", None)))
    L.append("")

    L.append("■ 五维（沪深300）")
    for d in pan.dims:
        L.append(_dim_compact_line(d))
    L.append("")

    L.append("■ 接下来盯什么")
    L.extend(_watch_compact_lines(pan))
    L.append("")

    L.append(_glossary_line())
    L.append("")
    L.append(_data_dates_line(pan))
    L.append("参考信息，不是交易指令。")
    return "\n".join(L)


CARD_SEP = "━━━━━━━━━━━━━━━"


def _card_template(pan) -> str:
    """卡片标题色：顶部风险红 / 底部观察橙 / 趋势正常绿 / 无数据灰。"""
    states = [getattr(i, "state", "") or "" for i in pan.indices]
    if not any(states):
        return "grey"
    if any(s.startswith("顶部") for s in states):
        return "red"
    if getattr(pan.bottoms.market, "status", "").startswith("确认"):
        return "green"
    if any(s.startswith("底部观察") for s in states):
        return "orange"
    return "green"


def _md_bold_label(line: str) -> str:
    """“操作：xxx” → “**操作**：xxx”，其余原样返回。"""
    m = re.match(r"^([^：\s]+)：(.*)$", line)
    return f"**{m.group(1)}**：{m.group(2)}" if m else line


def _index_card_line(i) -> str:
    """指数行：名称加粗，末段动作加粗，去掉全角竖线改用 · 分隔。"""
    parts = _index_compact_line(i).split("｜")
    name, sep, rest = parts[0].partition(" ")
    head = f"**{name}** {rest}" if sep else f"**{name}**"
    if len(parts) < 2:
        return head
    bits = [head]
    body = " · ".join(parts[1:-1])
    if body:
        bits.append(body)
    if parts[-1]:
        bits.append(f"**{parts[-1]}**")
    return " · ".join(bits)


def _pipe_card_lines(line: str) -> list[str]:
    """“头｜状态｜细项…｜结论” → 加粗标题行 + 子条目，内容一字不丢。"""
    parts = line.split("｜")
    head = f"**{parts[0]}**"
    if len(parts) > 1 and parts[1]:
        head += f" · {parts[1]}"
    out = [head]
    for p in parts[2:]:
        if p:
            out.append(f"- {p}")
    return out


def build_compact_markdown(pan) -> str:
    """飞书卡片 markdown 版紧凑日报：内容与 build_compact_message 一致，只改版式。"""
    L: list[str] = []

    L.append("**🧭 结论**")
    for line in _decision_lines(pan):
        body = line.removeprefix("· ")
        m = re.match(r"^([^：\s]+)：(.*)$", body)
        L.append(f"- **{m.group(1)}**：{m.group(2)}" if m else f"- {body}")
    L.append(CARD_SEP)

    L.append("**🔄 今日变化**")
    if not pan.alerts:
        L.append("- 无")
    else:
        for a in pan.alerts:
            L.append(f"- {_alert_compact(a)}")
    L.append(CARD_SEP)

    L.append("**📊 指数**")
    for i in pan.indices:
        L.append(_index_card_line(i))
    L.append("📖 动作：防守=跌破200日线先不买；底部观察=连续5日站上200日线且顶部风险<0.4才可加仓；"
             "持有=趋势向上且顶部风险不到3项。")
    L.append(CARD_SEP)

    L.append("**⚠️ 顶部风险**")
    for line in _top_compact_lines(pan):
        L.append("- " + _md_bold_label(line))
    if any("信用" not in (getattr(i, "top_flags", {}) or {}) for i in pan.indices):
        L.append("📖 说明：社融数据太旧，“信用”这一项不参与，亮灯数按剩下的条件算。")
    L.append("📖 规则：亮2项谨慎、不加仓；亮3项且价格在200日线上方=顶部风险区，减仓/防守；"
             "连续5个交易日跌破200日线=最硬防守线。")
    L.append(CARD_SEP)

    L.append("**🧱 三个底**（政策→市场→盈利，历史上按这个顺序出现）")
    market_confirmed = pan.bottoms.market.status.startswith("确认")
    for idx, b in enumerate((pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings)):
        if b.name == "政策底" and market_confirmed:
            txt = ("政策底｜不适用（市场已修复；政策底只在下跌/磨底阶段看）"
                   "｜事件级：市场已修复，不再跟踪")
        else:
            txt = _bottom_compact_line(b)
        if idx:
            L.append("")
        L.extend(_pipe_card_lines(txt))
    L.append(CARD_SEP)

    e = pan.etf
    L.append(f"**💰 大资金**（宽基ETF份额代理，T+1，截至{e.date.date()}）")
    L.append(f"- 当日{_flow(e.total_today)}；近5日{_flow(e.total_d5)}（历史分位{_q(e.total_d5_pct)}）；"
             f"近20日{_flow(e.total_d20)}（历史分位{_q(e.total_d20_pct)}）。")
    L.append(f"- {_etf_read(e)}")
    top_in = "、".join(f"{n} {v:,.0f}亿" for _, n, v in e.top_in) or "无"
    top_out = "、".join(f"{n} {abs(v):,.0f}亿" for _, n, v in e.top_out) or "无"
    L.append(f"- 当日买入前列：{top_in}；卖出前列：{top_out}。")
    L.append("📖 口径：份额只在一级申购时增加；是所有大资金（国家队/保险/外资/量化等）的净结果，"
             "分不清是谁；20日分位会滚动，同看5日方向。")
    L.append(CARD_SEP)

    hl = _huijin_compact_lines(getattr(pan, "huijin", None))
    L.append("**🏛️ " + hl[0].removeprefix("■ ") + "**")
    for line in hl[1:]:
        L.append("- " + line.removeprefix("· ").replace("｜", " · "))
    L.append(CARD_SEP)

    L.append("**🩺 五维体检**（沪深300）")
    for idx, d in enumerate(pan.dims):
        if idx:
            L.append("")
        L.extend(_pipe_card_lines(_dim_compact_line(d)))
    L.append(CARD_SEP)

    L.append("**👀 接下来盯什么**")
    L.extend(_watch_compact_lines(pan))
    L.append(CARD_SEP)

    L.append("**📖 名词**：" + _glossary_line().removeprefix("名词："))
    L.append("")
    L.append("**📅 数据日期**：" + _data_dates_line(pan).removeprefix("数据日期："))
    L.append("参考信息，不是交易指令。")
    return "\n".join(L)


def build_card(pan) -> dict:
    """飞书 interactive 卡片：彩色标题 + markdown 正文（紧凑版内容）。"""
    return {
        "title": f"A股周期面板 · {pd.Timestamp(pan.date).strftime('%m.%d')}",
        "content": build_compact_markdown(pan),
        "template": _card_template(pan),
    }


def _data_dates_line(pan) -> str:
    hd = {h.name: h for h in pan.health}

    def _src(name: str) -> str:
        # 数据日期一律取实时健康检查结果，避免把“T-5”“停更”这类当天状态写成永久说明
        h = hd.get(name)
        if h is None:
            return "—"
        note = _note_plain(h)
        return f"{_date(h.date)}（{note}）" if note else _date(h.date)

    return ("数据日期："
            f"指数 {_src('指数行情')}；PE估值 {_src('PE估值')}；"
            f"ETF份额 {_src('ETF份额')}；两融 {_src('两融')}；"
            f"社融 {_src('社融')}；QVIX {_src('QVIX')}；信用利差 {_src('信用利差')}。")


def build_long_message(pan) -> str:
    """完整版（周报正文、排查用）。"""
    L = [f"【A股周期面板】{pan.date.date()} 收盘", "",
         f"一句话：{_plain_headline(pan)}", ""]
    L.extend(_long_body(pan))
    L.append("参考信息，不是交易指令。")
    return "\n".join(L)


def build_short_message(pan) -> str:
    """短卡：只留决策项，30 秒看完；日报正文走紧凑版 build_compact_message。"""
    L: list[str] = [f"【A股周期面板】{pan.date.date()} 收盘", "",
                    f"一句话：{_plain_headline(pan)}", ""]

    L.append("■ 今天变了什么")
    if not pan.alerts:
        L.append("· 无")
    else:
        for a in pan.alerts[:4]:
            # 短卡没有“下文”，去掉指向长卡的尾注
            L.append(f"· {_plain_alert(a).replace('（具体含义见下文）', '')}")
        if len(pan.alerts) > 4:
            L.append(f"· 另有 {len(pan.alerts) - 4} 条变化，见网页面板")
    L.append("")

    L.append("■ 指数状态")
    for i in pan.indices:
        move = "涨" if i.chg1 >= 0 else "跌"
        L.append(f"{i.name}：{i.close:,.2f}（{move} {abs(i.chg1) * 100:.2f}%）｜{i.state}")
        L.append(f"  怎么做：{_plain_action(i)}")
    L.append("")

    L.append("■ 顶部风险")
    rows = []
    for i in pan.indices:
        flags = getattr(i, "top_flags", {}) or {}
        rows.append(f"{i.name} {sum(1 for v in flags.values() if v)}/{len(flags)}"
                    if flags else f"{i.name} 数据不足")
    L.append("；".join(rows))
    L.append("单个指数亮到 2 项开始谨慎（不加仓）；亮到 3 项、"
             "且价格在200日线上方 = 顶部风险区，规则上减仓/防守。")
    L.append("")

    L.append("■ 三个底")
    L.append("｜".join(f"{b.name} {_bottom_state_plain(b)}"
                      for b in (pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings)))
    ev = next((v for k, v in pan.bottoms.policy.detail if k == "政策事件"), "")
    if ev and "无已核实" not in ev:
        L.append("政策事件：" + ev.split("（")[0])
    scopes = [f"{b.name}：{b.scope}" for b in
              (pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings) if b.scope]
    if scopes:
        L.append("口径：" + "；".join(scopes))
    L.append(f"现在走到哪一步：{pan.bottoms.phase}")
    L.append("")
    L.extend(_huijin_short_lines(getattr(pan, "huijin", None)))
    if getattr(pan, "huijin", None) is not None:
        L.append("")

    L.append("■ 接下来盯什么")
    L.extend(_watch_lines(pan))
    L.append("")
    L.append(_data_dates_line(pan))
    L.append("完整解释见周报和网页面板。参考信息，不是交易指令。")
    return "\n".join(L)


def build_message(pan) -> str:
    """每日推送走紧凑版（2026-12-13 用户要求：字数减、信息量不减）。

    build_long_message 保留给周报和人工排查；build_short_message 保留给临时查看。
    """
    return build_compact_message(pan)


def _get_token(creds: dict[str, str]) -> str | None:
    try:
        tok = requests.post(
            "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal",
            json={"app_id": creds["FEISHU_APP_ID"],
                  "app_secret": creds["FEISHU_APP_SECRET"]}, timeout=15).json()
    except Exception as exc:
        print(f"飞书 token 请求失败: {type(exc).__name__} {exc}")
        return None
    token = tok.get("tenant_access_token")
    if not token:
        print(f"飞书 token 失败: code={tok.get('code')} msg={tok.get('msg')}")
        return None
    return token


def _post_message(payload: dict, creds: dict[str, str]) -> bool:
    token = _get_token(creds)
    if not token:
        return False
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    for attempt in range(3):
        try:
            r = requests.post(
                "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=chat_id",
                json=payload, headers=headers, timeout=30)
            body = r.json()
            if r.status_code == 200 and body.get("code") == 0:
                print(f"飞书推送成功（{len(payload.get('content', ''))} 字符）")
                return True
            print(f"飞书推送失败: HTTP {r.status_code} code={body.get('code')} {str(body.get('msg'))[:100]}")
        except Exception as exc:
            print(f"飞书推送异常: {type(exc).__name__} {exc}")
        time.sleep(2 + attempt * 2)
    return False


def send_text(text: str, creds: dict[str, str]) -> bool:
    payload = {
        "receive_id": creds["FEISHU_CHAT_ID"],
        "msg_type": "text",
        "content": json.dumps({"text": text}, ensure_ascii=False),
        # 超时/重试时内容相同则 uuid 相同，飞书只会落一条，避免刷屏
        "uuid": _uuid(text),
    }
    return _post_message(payload, creds)


def send_card(card: dict, creds: dict[str, str]) -> bool:
    """与美股状态卡片同结构：彩色标题 + 单个 markdown 正文。"""
    body = {
        "header": {"template": card.get("template", "blue"),
                   "title": {"tag": "plain_text", "content": card["title"]}},
        "elements": [{"tag": "markdown", "content": card["content"]}],
    }
    payload = {
        "receive_id": creds["FEISHU_CHAT_ID"],
        "msg_type": "interactive",
        "content": json.dumps(body, ensure_ascii=False),
        "uuid": _uuid(card["title"] + card["content"]),
    }
    return _post_message(payload, creds)


def already_pushed(panel_date, run_date: date | None = None, fresh: bool = True) -> bool:
    """同一天、同一份面板只推一次。
    必须同时比对“运行日”：若今天的数据源没更新、面板日期还是昨天，
    不能因为昨天推过就静默跳过今天的推送。
    若上次是刷新失败/数据滞后时推的（fresh=False），本次数据已新鲜则允许补发一次。"""
    try:
        d = json.loads(MARK.read_text(encoding="utf-8"))
        run_date = run_date or date.today()
        if (d.get("panel_date") != str(pd.Timestamp(panel_date).date())
                or d.get("run_date") != str(run_date)):
            return False
        return not (fresh and d.get("fresh", True) is False)
    except Exception:
        return False


def last_pushed() -> dict:
    """读取推送标记；没有/损坏时返回空 dict（调用方按“没推过”处理）。"""
    try:
        return json.loads(MARK.read_text(encoding="utf-8"))
    except Exception:
        return {}


def mark_pushed(panel_date, run_date: date | None = None, fresh: bool = True) -> None:
    MARK.parent.mkdir(exist_ok=True)
    MARK.write_text(json.dumps(
        {"panel_date": str(pd.Timestamp(panel_date).date()),
         "run_date": str(run_date or date.today()),
         "fresh": bool(fresh),
         "pushed_at": pd.Timestamp.now().isoformat(timespec="seconds")},
        ensure_ascii=False, indent=2), encoding="utf-8")


def push_panel(pan, force: bool = False, dry_run: bool = False, fresh: bool = True,
               run_date: date | None = None) -> str:
    """返回 sent / skipped / dry-run / failed，便于调用方写准确的日志。
    fresh=False 表示本次数据未更新（刷新失败或数据源滞后），用于让之后的新数据补发。
    run_date 是这次任务“负责的那一天”（最近一个已收盘交易日），默认当前日期。
    用它而不是墙钟日期做去重键：23:55 推过、00:05 的重试班次不会重复发。"""
    if dry_run:
        print(build_message(pan))
        return "dry-run"
    if not force and already_pushed(pan.date, run_date=run_date, fresh=fresh):
        print(f"面板 {pan.date.date()} 已推送过，跳过（--force 可强制重发）")
        return "skipped"
    if not send_card(build_card(pan), load_credentials()):
        return "failed"
    mark_pushed(pan.date, run_date=run_date, fresh=fresh)
    return "sent"


def main() -> int:
    ap = argparse.ArgumentParser(description="推送日频周期面板到飞书")
    ap.add_argument("--dry-run", action="store_true", help="只打印消息，不发送")
    ap.add_argument("--force", action="store_true", help="忽略“今天已推送”标记")
    args = ap.parse_args()

    import panel_data
    pan = panel_data.build_panel()
    status = push_panel(pan, force=args.force, dry_run=args.dry_run)
    return 1 if status == "failed" else 0


if __name__ == "__main__":
    raise SystemExit(main())
