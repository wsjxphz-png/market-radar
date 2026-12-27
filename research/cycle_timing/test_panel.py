#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""日频面板的冒烟与规则测试。"""
from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, str(Path(__file__).parent))

import panel_data as p


def test_state_key():
    assert p.state_key("确认（趋势修复）") == "确认"
    assert p.state_key("疑似（边际改善）") == "疑似"
    # 强名单变化本身是信号，不能被压成笼统的“观察”
    assert p.state_key("观察（未确认；强：创业板指）") == "观察（强：创业板指）"
    assert p.state_key("观察（未确认）") == "观察"
    assert p.state_key("未出现（仍在恶化）") == "未出现"


def test_classify():
    assert p.classify(110, 100, 0.6, 0.0)[0] == "顶部风险区"
    assert p.classify(90, 100, 0.0, 0.8)[0] == "底部观察区（强）"
    assert p.classify(90, 100, 0.0, 0.6)[0] == "底部观察区（弱）"
    assert p.classify(110, 100, 0.2, 0.2)[0] == "趋势正常"
    assert p.classify(90, 100, 0.0, 0.2)[0] == "下跌趋势"


def test_score_requires_three_dims():
    assert np.isnan(p.score({"a": True, "b": False}))
    assert p.score({"a": True, "b": False, "c": True}) == pytest.approx(2 / 3)
    assert p.score({"a": False, "b": False, "c": False, "d": False}) == 0.0


def test_credit_flag_respects_point_in_time():
    row = pd.Series({
        "pe_pct": 0.5, "erp_pct": 0.5, "gap_chg3": -1.0, "cn_10y_chg60": 0.1,
        "sz_yoy": -0.1, "ret_60": 0.0, "breadth_ma200_chg20": 0.0,
        "breadth_ma200": 0.5, "drawdown_252": 0.0, "margin_20d_chg": 0.0,
        "turnover_z": 0.0, "margin_pct": 0.5, "qvix_pct": 0.5,
        "qvix_20d_chg": 0.0, "extension": 0.0, "ret_120": 0.0,
        "close": 100.0, "ma200": 100.0,
    })
    row["credit_ok"] = True
    top, _ = p.recompute_flags(row, set())
    assert "信用" in top and top["信用"] is True
    row["credit_ok"] = False
    top2, _ = p.recompute_flags(row, set())
    assert "信用" not in top2


def test_last_episode_skips_short_blip():
    n = 40
    s = pd.DataFrame({
        "date": pd.bdate_range("2024-01-01", periods=n),
        "close": np.arange(100.0, 100.0 + n),
        "top_adj": np.zeros(n),
    })
    s.loc[5:9, "top_adj"] = 0.6
    s.loc[20, "top_adj"] = 0.6
    ep = p.last_episode(s, "top_adj", 0.6, min_len=5)
    assert ep is not None
    assert ep["start"] == s["date"].iloc[5].date()
    assert ep["end"] == s["date"].iloc[9].date()
    assert ep["days"] == 5


def test_zone_stats_signs():
    # 区间起点 5、终点 12：需要 n-1 >= 12+120，125 行不足以算完整窗口
    n = 160
    close = np.r_[np.linspace(100, 110, 30), np.linspace(108, 90, 130)]
    s = pd.DataFrame({
        "date": pd.bdate_range("2024-01-01", periods=n),
        "close": close,
        "top_adj": np.where((np.arange(n) >= 5) & (np.arange(n) <= 12), 0.6, 0.0),
    })
    z = p.zone_stats(s, "top_adj", 0.6)
    assert z["n"] == 1
    assert z["n_full"] == 1
    assert z["fwd_dd_med"] < 0
    assert z["post_dd_med"] < 0


def test_zone_stats_post_prob_excludes_incomplete_window():
    n = 160
    close = np.full(n, 100.0)
    close[5:10] = 110.0
    close[10:] = 90.0
    close[140:145] = 110.0
    s = pd.DataFrame({
        "date": pd.bdate_range("2024-01-01", periods=n),
        "close": close,
        "top_adj": np.where(((np.arange(n) >= 5) & (np.arange(n) <= 9))
                            | ((np.arange(n) >= 140) & (np.arange(n) <= 144)), 0.6, 0.0),
    })
    z = p.zone_stats(s, "top_adj", 0.6)
    assert z["n"] == 2
    assert z["n_full"] == 1
    # 第二个区间观察窗不足 120 日（post 为 NaN），不能计入分母
    assert z["post_dd_10"] == pytest.approx(1.0)


def test_episodes_merges_runs_within_gap():
    n = 80
    s = pd.DataFrame({
        "date": pd.bdate_range("2024-01-01", periods=n),
        "close": np.full(n, 100.0),
        "top_adj": np.zeros(n),
    })
    # 两段相隔 16 个交易日（<=20）应合并；第三段相隔 31 日应独立
    s.loc[5:9, "top_adj"] = 0.6
    s.loc[25:29, "top_adj"] = 0.6
    s.loc[60:64, "top_adj"] = 0.6
    ep = p.episodes(s, "top_adj", 0.6, gap=20)
    assert ep == [(5, 29), (60, 64)]


def test_lpr_cuts_include_5y_only():
    cuts = p.lpr_cuts(p._load_lpr())
    row = cuts[cuts["date"] == pd.Timestamp("2024-02-20")].iloc[0]
    assert row["chg1"] == 0 and row["chg5"] < 0
    assert p.lpr_tenor(row) == "5Y"


def test_attach_credit_ok_current_and_history(tmp_path, monkeypatch):
    sig = p.load_signal("hs300")
    # 当前数据已补到 2026-10：最后一天仍在有效期内
    out = p.attach_credit_ok(sig).set_index("date")
    assert bool(out.iloc[-1]["credit_ok"]) is True
    # 模拟旧版社融只到 2026-04-30：45 个交易日后应失效
    social = pd.DataFrame({
        "month": pd.date_range("2024-01-31", "2026-04-30", freq="ME"),
        "sz_inc": 10000,
    })
    monkeypatch.setattr(p, "CACHE", tmp_path)
    social.to_csv(tmp_path / "social_financing.csv", index=False)
    out_old = p.attach_credit_ok(sig).set_index("date")
    after = sig[sig["date"] > pd.Timestamp("2026-04-30")].reset_index(drop=True)
    assert len(after) > 70
    near = after.iloc[10]["date"]
    far = after.iloc[60]["date"]
    assert bool(out_old.loc[near, "credit_ok"]) is True
    assert bool(out_old.loc[far, "credit_ok"]) is False


def test_market_bottom_is_confirmed_once_trend_repairs():
    # 趋势修复就是底成立的证据；后来涨出顶部风险，不能反过来把底“撤回”
    st, tone = p.market_bottom_status(True, 0.6, [], [])
    assert st.startswith("确认")
    assert "顶部风险" in st
    assert p.state_key(st) == "确认"
    assert tone == "watch"
    assert p.market_bottom_status(True, 0.2, [], []) == ("确认（趋势修复）", "ok")
    assert p.market_bottom_status(False, 0.2, ["创业板指"], [])[0].startswith("观察")


def test_phase_text_uses_all_three_statuses():
    assert "均已确认" in p.phase_text("确认", "确认（趋势修复）", "确认（改善）")
    assert "盈利底未现" in p.phase_text("确认", "确认（趋势修复）", "未出现（仍在恶化）")
    assert "边际改善" in p.phase_text("确认", "确认（趋势修复）", "疑似（边际改善）")
    assert "磨底" in p.phase_text("疑似", "观察（未确认；强：创业板指）", "未出现（仍在恶化）")


def test_fmt_handles_nan():
    assert p.fmt(float("nan"), "+.1%") == "—"
    assert p.fmt(1.234, ".0%") == "123%"


def test_pct_of_last_constant_window_is_nan():
    s = pd.Series(np.zeros(40))
    assert np.isnan(p.pct_of_last(s))
    assert np.isnan(p.pct_of_last(pd.Series(np.arange(10.0))))


def test_panel_smoke():
    pan = p.build_panel()
    assert isinstance(pan.date, pd.Timestamp)
    assert len(pan.indices) == 4
    assert len(pan.dims) == 5
    for i in pan.indices:
        assert 0.0 <= i.top_adj <= 1.0
        assert 0.0 <= i.bottom_adj <= 1.0
        assert i.top_adj == pytest.approx(p.score(i.top_flags))
        assert i.bottom_adj == pytest.approx(p.score(i.bottom_flags))
    assert pan.etf.date <= pan.date
    assert len(pan.etf.baskets) >= 4
    health_names = [h.name for h in pan.health]
    for key in ("指数行情", "指数行情(其余)", "成交额(沪深300)", "PE估值",
                "PE估值(其余)", "LPR", "社融", "两融", "QVIX"):
        assert key in health_names
    assert [b.name for b in (pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings)] == \
        ["政策底", "市场底", "盈利底"]


def test_push_short_message_keeps_decisions_not_jargon():
    import push_feishu
    pan = p.build_panel()
    msg = push_feishu.build_short_message(pan)
    for key in ("一句话", "顶部风险", "三个底", "国家队ETF", "数据日期", "不是交易指令", "怎么做"):
        assert key in msg
    assert "nan" not in msg.lower()
    assert "None" not in msg
    # 短卡没有“下文”，不能出现指向长卡的尾注或内部记号
    for jargon in ("top<0.4", "top≥0.6", "MA20", "pp", "T-", "净申赎", "分位", "底部分数",
                   "具体含义见下文"):
        assert jargon not in msg, f"短卡里还有黑话: {jargon}"
    # 短卡必须能独立支撑决策：每个指数都有状态和动作
    for i in pan.indices:
        assert i.name in msg
        assert push_feishu._plain_action(i) in msg


def test_push_long_message_keeps_full_explanation():
    import push_feishu
    pan = p.build_panel()
    msg = push_feishu.build_long_message(pan)
    for key in ("一句话", "顶部风险", "三个底", "国家队ETF持仓", "五维体检", "数据日期", "名词小抄", "不是交易指令"):
        assert key in msg
    # 上涨阶段要有对称的顶部检查，不能只找底
    assert "风险条件亮了" in msg
    assert "已经进入顶部风险区" not in msg or any(i.state.startswith("顶部") for i in pan.indices)
    for i in pan.indices:
        assert i.name in msg and push_feishu._index_meaning(i)


def test_push_data_dates_come_from_health_not_hardcoded():
    import push_feishu
    pan = p.build_panel()
    msg = push_feishu.build_message(pan)
    line = next(l for l in msg.splitlines() if l.startswith("数据日期"))
    for name in ("指数行情", "PE估值", "ETF份额", "两融", "社融"):
        h = next(x for x in pan.health if x.name == name)
        assert push_feishu._note_plain(h) in line, f"推送缺少 {name} 的实时状态说明"
    # 旧版把“两融 T-5”“社融停更”写死；数据源恢复后会变成错误信息
    assert "T-5" not in line and "停更" not in line


def test_note_plain_translates_internal_marks():
    import push_feishu

    class H:
        def __init__(self, note):
            self.note = note

    assert push_feishu._note_plain(H("当日")) == "和行情同一天"
    assert push_feishu._note_plain(H("T-5")) == "比行情晚 5 个交易日"
    assert "5 个交易日" in push_feishu._note_plain(H("滞后 5 个交易日"))
    assert "没更新" in push_feishu._note_plain(H("停更/过期 130 个交易日，不参与判断"))
    assert "没更新" in push_feishu._note_plain(H("停更/过期 20 个交易日，不参与判断"))


def test_push_alert_hides_cli_commands():
    import push_feishu
    out = push_feishu._plain_alert("数据可能未更新；请运行 panel.py --refresh。")
    assert "请运行" not in out and "panel.py" not in out
    assert "自动任务" in out


def test_stale_weekend_run_skips_without_pushing(monkeypatch):
    import run_daily
    from datetime import datetime as real_datetime

    class FakeDT:
        @staticmethod
        def now():
            return real_datetime(2026, 11, 15, 9, 0)  # 周日早上：周五面板已 42 小时，不补发

    pushed = []
    monkeypatch.setattr(run_daily, "datetime", FakeDT)
    monkeypatch.setattr(run_daily, "refresh_calendar", lambda: True)
    monkeypatch.setattr(run_daily, "trading_days",
                        lambda: {real_datetime(2026, 11, 13).date(),
                                 real_datetime(2026, 11, 16).date()})
    monkeypatch.setattr(run_daily, "is_trading_day", lambda d: False)
    monkeypatch.setattr(run_daily, "log", lambda msg: None)
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0  # 周日不补发周五的面板
    assert pushed == []


def test_saturday_late_delivery_pushes_friday_panel(monkeypatch):
    """2026-12-11 事故回归：GitHub 把周五的班次拖到周六 10:21，要补发周五面板。"""
    import run_daily
    import panel_data
    import push_feishu
    from datetime import date, datetime as real_datetime

    class FakeDT:
        @staticmethod
        def now():
            return real_datetime(2026, 12, 12, 10, 21)  # 周六上午，周五收盘已过 19 小时

    class FakePanel:
        @staticmethod
        def refresh():
            return []

        @staticmethod
        def run(**kwargs):
            class P:
                date = pd.Timestamp("2026-12-11")
                headline = "test"
                alerts = []
            return P()

    sent = []
    monkeypatch.setattr(run_daily, "datetime", FakeDT)
    monkeypatch.setattr(run_daily, "refresh_calendar", lambda: True)
    monkeypatch.setattr(run_daily, "trading_days",
                        lambda: {real_datetime(2026, 12, 10).date(),
                                 real_datetime(2026, 12, 11).date(),
                                 real_datetime(2026, 12, 14).date()})
    monkeypatch.setattr(run_daily, "log", lambda msg: None)
    monkeypatch.setitem(sys.modules, "panel", FakePanel)
    monkeypatch.setattr(panel_data, "save_state", lambda pan: None)
    monkeypatch.setattr(push_feishu, "already_pushed", lambda *a, **kw: False)
    monkeypatch.setattr(push_feishu, "push_panel",
                        lambda pan, **kw: sent.append(pan.date.date()) or "sent")
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    assert sent == [date(2026, 12, 11)]


def test_watchdog_expected_day_and_dispatch():
    import watchdog
    from datetime import date, datetime

    days = {date(2026, 12, 24), date(2026, 12, 25), date(2026, 12, 28)}
    # 周六/周一看的都是周五；周二看周一
    assert watchdog.expected_panel_day(datetime(2026, 12, 26, 10, 0), days) == date(2026, 12, 25)
    assert watchdog.expected_panel_day(datetime(2026, 12, 28, 10, 0), days) == date(2026, 12, 25)
    assert watchdog.expected_panel_day(datetime(2026, 12, 29, 10, 0), days) == date(2026, 12, 28)
    assert watchdog.expected_panel_day(datetime(2026, 12, 24, 10, 0), days) is None
    assert watchdog.needs_dispatch(date(2026, 12, 25), date(2026, 12, 25)) is False
    assert watchdog.needs_dispatch(date(2026, 12, 25), date(2026, 12, 24)) is True
    assert watchdog.needs_dispatch(date(2026, 12, 25), None) is True
    assert watchdog.needs_dispatch(None, date(2026, 12, 24)) is False


def test_overnight_delayed_run_pushes_last_completed_day(monkeypatch):
    """GitHub 定时任务实测常晚 5~10 小时：周二 02:00 才跑到，也应推周一的面板。"""
    import run_daily
    from datetime import date, datetime as real_datetime

    class FakeDT:
        @staticmethod
        def now():
            return real_datetime(2026, 11, 17, 2, 0)  # 周二凌晨，周一已收盘

    class FakePanel:
        @staticmethod
        def refresh():
            pass

        @staticmethod
        def run(**kwargs):
            class P:
                date = pd.Timestamp("2026-11-16")
                headline = "test"
            return P()

    import panel_data
    import push_feishu

    sent = []

    def fake_push(pan, **kwargs):
        sent.append((pan.date.date(), kwargs.get("run_date")))
        return "sent"

    monkeypatch.setattr(run_daily, "datetime", FakeDT)
    monkeypatch.setattr(run_daily, "refresh_calendar", lambda: True)
    # 固定日历：全新克隆里没有 cache/trade_dates.csv，别让测试依赖本地缓存
    monkeypatch.setattr(
        run_daily, "trading_days",
        lambda: {real_datetime(2026, 11, 13).date(),
                 real_datetime(2026, 11, 16).date(),
                 real_datetime(2026, 11, 17).date()})
    monkeypatch.setattr(run_daily, "log", lambda msg: None)
    monkeypatch.setitem(sys.modules, "panel", FakePanel)
    monkeypatch.setattr(panel_data, "save_state", lambda pan: None)
    monkeypatch.setattr(push_feishu, "already_pushed", lambda *a, **kw: False)
    monkeypatch.setattr(push_feishu, "push_panel", fake_push)
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    assert sent and sent[0][0] == date(2026, 11, 16)  # 推的是周一的面板
    # 去重键也是周一：23:55 推过、00:05 的重试班次不会重复发
    assert sent[0][1] == date(2026, 11, 16)


def test_unknown_calendar_uses_index_data_before_pushing(monkeypatch):
    import run_daily
    from datetime import datetime as real_datetime

    class FakeDT:
        @staticmethod
        def now():
            return real_datetime(2026, 11, 14, 19, 0)  # 日历坏了，无法判断

    class FakePanel:
        date = pd.Timestamp("2026-11-13")
        headline = "test"

        @staticmethod
        def refresh():
            pass

        @staticmethod
        def run(**kwargs):
            class P:
                date = pd.Timestamp("2026-11-13")
                headline = "test"
            return P()

    pushed = []
    monkeypatch.setattr(run_daily, "datetime", FakeDT)
    monkeypatch.setattr(run_daily, "refresh_calendar", lambda: True)
    monkeypatch.setattr(run_daily, "is_trading_day", lambda d: None)
    monkeypatch.setattr(run_daily, "latest_completed_trading_day", lambda now: None)
    monkeypatch.setattr(run_daily, "log", lambda msg: None)
    monkeypatch.setitem(sys.modules, "panel", FakePanel)
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    # 指数数据停在昨天：无法证明今天开市，按休市处理，不推旧面板
    assert run_daily.main() == 0
    assert pushed == []


@pytest.mark.parametrize("pan_date, expect_push", [
    ("2026-11-17", True),   # 跨年后日历没更新，但指数数据已到今天：照常推
    ("2026-11-13", False),  # 日历没更新、指数数据也停在旧日期（假期）：不推
])
def test_stale_calendar_decides_by_index_data(monkeypatch, pan_date, expect_push):
    import run_daily
    from datetime import date, datetime as real_datetime

    class FakeDT:
        @staticmethod
        def now():
            return real_datetime(2026, 11, 17, 2, 0)

    class P:
        date = pd.Timestamp(pan_date)
        headline = "test"

    class FakePanel:
        @staticmethod
        def refresh():
            pass

        @staticmethod
        def run(**kwargs):
            return P()

    import panel_data
    import push_feishu

    sent = []

    def fake_push(pan, **kwargs):
        sent.append((pan.date.date(), kwargs.get("run_date")))
        return "sent"

    monkeypatch.setattr(run_daily, "datetime", FakeDT)
    monkeypatch.setattr(run_daily, "refresh_calendar", lambda: True)
    # 日历只到 11-13（没覆盖 11-17），模拟跨年新日历还没拿到
    monkeypatch.setattr(run_daily, "trading_days",
                        lambda: {real_datetime(2026, 11, 13).date()})
    monkeypatch.setattr(run_daily, "log", lambda msg: None)
    monkeypatch.setitem(sys.modules, "panel", FakePanel)
    monkeypatch.setattr(panel_data, "save_state", lambda pan: None)
    monkeypatch.setattr(push_feishu, "already_pushed", lambda *a, **kw: False)
    monkeypatch.setattr(push_feishu, "push_panel", fake_push)
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    if expect_push:
        assert sent and sent[0][0] == date.fromisoformat(pan_date)
        # 去重键用面板数据日期（当天稳定），不用停在去年的 target
        assert sent[0][1] == date.fromisoformat(pan_date)
    else:
        assert sent == []


def test_latest_completed_trading_day_uses_previous_day_before_close(monkeypatch):
    import run_daily
    from datetime import date, datetime as real_datetime
    # 固定日历：不依赖本地 cache/trade_dates.csv
    monkeypatch.setattr(run_daily, "trading_days",
                        lambda: {date(2026, 11, 13), date(2026, 11, 16)})
    # 2026-11-16 周一：开盘前/盘中应算上周五，收盘后才算当天
    assert run_daily.latest_completed_trading_day(real_datetime(2026, 11, 16, 9, 0)) == date(2026, 11, 13)
    assert run_daily.latest_completed_trading_day(real_datetime(2026, 11, 16, 19, 0)) == date(2026, 11, 16)
    assert run_daily.latest_completed_trading_day(real_datetime(2026, 11, 14, 9, 0)) == date(2026, 11, 13)


def test_index_meaning_handles_missing_ma200():
    import push_feishu

    class I:
        state = "底部观察区（强）"
        top_adj = 0.0
        bottom_adj = 1.0
        ma200 = float("nan")
        close = 100.0
        drawdown_252 = float("nan")

    text = push_feishu._index_meaning(I)
    assert "数据不足" in text
    assert "已站上" not in text


def test_etf_read_follows_numbers_not_hardcoded():
    import push_feishu

    class E:
        total_d20 = 500.0
        total_d20_pct = 0.98
        total_d5 = -20.0

    assert "极高" in push_feishu._etf_read(E)
    assert "暂停" in push_feishu._etf_read(E)

    class F:
        total_d20 = 500.0
        total_d20_pct = 0.98
        total_d5 = 30.0

    read = push_feishu._etf_read(F)
    assert "在继续" in read and "暂停" not in read


def test_push_marker_is_per_panel_date(tmp_path, monkeypatch):
    import push_feishu
    monkeypatch.setattr(push_feishu, "MARK", tmp_path / "last_push.json")
    from datetime import date
    d = pd.Timestamp("2026-11-12")
    run_day = date(2026, 11, 12)
    assert not push_feishu.already_pushed(d, run_date=run_day)
    push_feishu.mark_pushed(d, run_date=run_day)
    assert push_feishu.already_pushed(d, run_date=run_day)
    assert not push_feishu.already_pushed(pd.Timestamp("2026-11-13"), run_date=run_day)
    # 数据源没更新时，面板日期仍是昨天；换了一个运行日必须重新推送，
    # 不能因为“昨天推过”就静默跳过今天的提醒。
    assert not push_feishu.already_pushed(d, run_date=date(2026, 11, 13))


def test_trading_day_gate():
    from datetime import date
    import run_daily
    assert run_daily.is_trading_day(date(2026, 11, 12)) is True   # 周四
    assert run_daily.is_trading_day(date(2026, 11, 14)) is False  # 周六


def test_stale_mark_allows_one_fresh_correction(tmp_path, monkeypatch):
    import push_feishu
    monkeypatch.setattr(push_feishu, "MARK", tmp_path / "last_push.json")
    d = pd.Timestamp("2026-11-12")
    run_day = __import__("datetime").date(2026, 11, 12)
    push_feishu.mark_pushed(d, run_date=run_day, fresh=False)
    # 旧数据推过一次：同一天的新数据要允许补发；仍然没新数据则不重复
    assert not push_feishu.already_pushed(d, run_date=run_day, fresh=True)
    assert push_feishu.already_pushed(d, run_date=run_day, fresh=False)
    push_feishu.mark_pushed(d, run_date=run_day, fresh=True)
    assert push_feishu.already_pushed(d, run_date=run_day, fresh=True)


def test_feishu_uuid_is_content_keyed():
    import push_feishu
    a = push_feishu._uuid("内容 A")
    assert a == push_feishu._uuid("内容 A")
    assert a != push_feishu._uuid("内容 B")
    assert len(a) <= 50


def test_push_message_adapts_to_confirmed_market_bottom():
    import push_feishu
    pan = p.build_panel()
    pan.bottoms.market.status = "确认（趋势修复）"
    pan.bottoms.market.plain = (
        "市场底已经确认：价格连续5个交易日站在200日线上方，同时顶部风险很低。")
    msg = push_feishu.build_long_message(pan)
    assert "市场底：已确认，下跌趋势修复" in msg
    assert "市场底已经确认" in msg
    assert "现在只是观察区，不是买点" not in msg
    # 市场已修复后，政策底不再说“还没出现”，否则像还在等底
    assert "政策底：当前不适用" in msg
    assert "政策底：还没出现" not in msg
    # 短卡也要给出确认后的下一步
    short = push_feishu.build_short_message(pan)
    assert "市场底已经确认" in short
    # 紧凑日报：市场已修复后，政策底不能再写“疑似/未出现”；混态要限定“并非全部修复”
    compact = push_feishu.build_compact_message(pan)
    assert "政策底｜不适用（市场已修复" in compact
    assert "政策底｜疑似" not in compact
    assert "不再跟踪" in compact
    assert "并非全部修复" in compact


def test_headline_warns_when_top_risk_builds():
    import push_feishu
    pan = p.build_panel()
    for i in pan.indices:
        i.state = "趋势正常"
        i.top_adj = 0.4
    out = push_feishu._plain_headline(pan)
    assert "顶部风险开始累积" in out
    assert "不加仓" in out


def test_push_failure_leaves_no_marker(tmp_path, monkeypatch):
    import push_feishu

    class P:
        date = pd.Timestamp("2026-11-12")

    monkeypatch.setattr(push_feishu, "MARK", tmp_path / "last_push.json")
    monkeypatch.setattr(push_feishu, "build_card",
                        lambda pan: {"title": "t", "content": "c", "template": "grey"})
    monkeypatch.setattr(push_feishu, "load_credentials", lambda: {})
    monkeypatch.setattr(push_feishu, "send_card", lambda card, creds: False)
    assert push_feishu.push_panel(P) == "failed"
    assert not push_feishu.already_pushed(P.date)

    # 同一天重试成功后写标记；再次调用不再重复发送
    monkeypatch.setattr(push_feishu, "send_card", lambda card, creds: True)
    assert push_feishu.push_panel(P) == "sent"
    assert push_feishu.already_pushed(P.date)
    assert push_feishu.push_panel(P) == "skipped"


def test_failure_message_sent():
    import notify_failure
    msg = notify_failure.build_message(
        {"panel_date": "2026-11-27"}, date(2026, 11, 27), "URL")
    assert "已发出" in msg and "2026-11-27" in msg


def test_failure_message_unconfirmed():
    import notify_failure
    msg = notify_failure.build_message(
        {"panel_date": "2026-11-26", "pushed_at": "2026-11-26T19:05:00"},
        date(2026, 11, 27), "URL", today="2026-11-27")
    assert "未发出新面板" in msg and "2026-11-26" in msg and "2026-11-27" in msg


def test_failure_message_stale_panel_pushed_today():
    import notify_failure
    msg = notify_failure.build_message(
        {"panel_date": "2026-11-26", "pushed_at": "2026-11-27T23:55:00"},
        date(2026, 11, 27), "URL", today="2026-11-27")
    assert "旧面板" in msg and "2026-11-26" in msg


def test_failure_message_no_record():
    import notify_failure
    msg = notify_failure.build_message({}, date(2026, 11, 27), "URL")
    assert "未发出" in msg


def test_failure_uuid_ignores_run_url():
    """同一状态、不同 run id 的重试班次只应发一条通知。"""
    import notify_failure
    mark = {"panel_date": "2026-12-01", "pushed_at": "2026-12-02T16:39:33"}
    a = notify_failure.build_message(mark, date(2026, 12, 2), "URL/runs/1", today="2026-12-02")
    b = notify_failure.build_message(mark, date(2026, 12, 2), "URL/runs/2", today="2026-12-02")
    assert notify_failure._dedupe_uuid(a) == notify_failure._dedupe_uuid(b)
    assert notify_failure._dedupe_uuid(a) != notify_failure._dedupe_uuid("别的内容")


def test_decide_action_matrix():
    import run_daily
    from datetime import date, datetime

    # 当天刚收盘、数据源还没发布：不推旧面板
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 2), date(2026, 11, 30),
        datetime(2026, 12, 2, 16, 39), True, False) == "skip_wait"
    # 次日凌晨数据已更新：正常推
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 1), None,
        datetime(2026, 12, 2, 2, 0), True, False) == "push_fresh"
    # 同一份已推过：静默跳过
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 1), date(2026, 12, 1),
        datetime(2026, 12, 2, 2, 0), True, False) == "skip_already"
    # 数据源落后一天：48 小时内补发
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 2), None,
        datetime(2026, 12, 3, 8, 0), True, False) == "push_catchup"
    # 超过 48 小时：按失败告警
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 2), None,
        datetime(2026, 12, 4, 9, 0), True, False) == "fail_stale"
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 1), None,
        datetime(2026, 12, 2, 2, 0), False, False) == "fail_refresh"
    assert run_daily.decide_action(
        date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 1),
        datetime(2026, 12, 2, 16, 39), True, True) == "push_fresh"


def test_policy_status_uses_event_layer():
    import panel_data as pdm
    assert pdm.policy_status(3, False) == "确认"
    assert pdm.policy_status(2, False) == "疑似"
    assert pdm.policy_status(1, True) == "疑似"
    assert pdm.policy_status(1, False) == "未出现"
    assert pdm.policy_status(0, True) == "未出现"
    # 不在下跌周期：政策底不适用，而不是“未出现”
    assert pdm.policy_status(3, True, in_downcycle=False) == "不适用"


def test_policy_event_major_uses_level():
    import panel_data as pdm
    assert pdm.policy_event_major(pd.DataFrame({"level": [3], "kind": ["supporting"], "confidence": ["high"]})) is False
    assert pdm.policy_event_major(pd.DataFrame({"level": [2], "kind": ["major"], "confidence": ["medium"]})) is True
    assert pdm.policy_event_major(pd.DataFrame({"level": [1], "kind": ["major"], "confidence": ["high"]})) is True


def test_cycle_anchor_rolls_with_new_high():
    import panel_data as pdm
    dates = pd.date_range("2026-01-01", periods=300, freq="B")
    close = pd.Series([100.0] * 300)
    close.iloc[200] = 120.0   # 旧高点
    close.iloc[280] = 130.0   # 新高：锚点应自动前移
    drawdown = pd.Series([-0.12] * 300)
    drawdown.iloc[-1] = -0.05  # 回撤不到 10%：不在下跌周期
    s = pd.DataFrame({"date": dates, "close": close, "drawdown_252": drawdown})
    start, high, dd, in_down = pdm.cycle_anchor(s)
    assert start == dates[280].date()
    assert high == pytest.approx(130.0)
    assert in_down is False

    s.loc[s.index[-1], "drawdown_252"] = -0.15
    start2, high2, dd2, in_down2 = pdm.cycle_anchor(s)
    assert start2 == dates[280].date()
    assert in_down2 is True


def test_policy_events_loaded_and_scoped():
    import panel_data as pdm
    events = pdm.load_policy_events(pd.Timestamp("2026-12-01"))
    assert len(events) >= 1
    assert pdm.policy_event_major(events)
    old = pdm.load_policy_events(pd.Timestamp("2025-12-01"))
    assert old.empty


def test_each_bottom_has_cycle_scope():
    pan = p.build_panel()
    for b in (pan.bottoms.policy, pan.bottoms.market, pan.bottoms.earnings):
        assert b.scope, f"{b.name} 缺少周期口径"
    assert "本轮下行周期" in pan.bottoms.market.scope
    assert "季度级" in pan.bottoms.earnings.scope


def test_sse_margin_empty_is_not_fatal(monkeypatch):
    import download_data as dd

    def boom(**kwargs):
        raise ValueError("Length mismatch")

    monkeypatch.setattr(dd.ak, "stock_margin_sse", boom)
    out = dd._sse_margin_range("20261203", "20261203")
    assert out.empty


def test_parse_pbc_social_periods():
    import download_data as dd
    cases = [
        ("<p>二、2026年1月份社会融资规模增量为7.22万亿元</p>", {"year": 2026, "month": 1, "kind": "monthly", "value": 7.22}),
        ("<p>2026年前10个月社会融资规模增量累计为28.61万亿元</p>", {"year": 2026, "month": 10, "kind": "cumulative", "value": 28.61}),
        ("<p>2026年前三季度社会融资规模增量累计为27.46万亿元</p>", {"year": 2026, "month": 9, "kind": "cumulative", "value": 27.46}),
        ("<p>2026年上半年社会融资规模增量累计为20.84万亿元</p>", {"year": 2026, "month": 6, "kind": "cumulative", "value": 20.84}),
        ("<p>2026年一季度社会融资规模增量累计为14.83万亿元</p>", {"year": 2026, "month": 3, "kind": "cumulative", "value": 14.83}),
        ("<p>2025年全年社会融资规模增量累计为35.6万亿元</p>", {"year": 2025, "month": 12, "kind": "cumulative", "value": 35.6}),
    ]
    for html, expected in cases:
        got = dd.parse_pbc_social("title", html)
        assert got == expected, (html, got)


def test_realized_vol_proxy(tmp_path, monkeypatch):
    import download_data as dd
    monkeypatch.setattr(dd, "CACHE", tmp_path)
    dates = pd.date_range("2026-01-01", periods=40, freq="B")
    close = pd.Series([100.0 + (i % 2) * 5 for i in range(40)])
    pd.DataFrame({"date": dates, "close": close}).to_csv(tmp_path / "index_hs300.csv", index=False)
    v = dd.realized_vol_proxy(dates[-1])
    assert v is not None and v > 0


def test_huijin_tracker_estimate_and_floor(tmp_path, monkeypatch):
    import huijin_tracker as ht
    monkeypatch.setattr(ht, "CACHE", tmp_path)
    monkeypatch.setattr(ht, "BASELINE", tmp_path / "huijin_baseline.csv")
    pd.DataFrame([
        {"code": "510300", "index": "沪深300", "name": "华泰柏瑞沪深300ETF",
         "anchor_date": "2025-12-31", "huijin_shares": 200e8, "plan_shares": 0},
        {"code": "159901", "index": "深证100", "name": "易方达深证100ETF",
         "anchor_date": "2025-12-31", "huijin_shares": 100e8, "plan_shares": 0},
    ]).to_csv(ht.BASELINE, index=False)
    dates = pd.to_datetime(["2025-12-31", "2026-12-01", "2026-12-02"])
    shares = pd.DataFrame(
        [{"date": d, "code": "510300", "shares": s}
         for d, s in zip(dates, [1000e8, 1050e8, 1100e8])]
        + [{"date": d, "code": "159901", "shares": s}
           for d, s in zip(dates, [1000e8, 950e8, 850e8])])
    prices = pd.DataFrame(
        [{"date": d, "code": "510300", "close": p}
         for d, p in zip(dates, [10.0, 9.5, 10.0])]
        + [{"date": d, "code": "159901", "close": p}
           for d, p in zip(dates, [10.0, 9.5, 10.0])])
    shares.to_csv(tmp_path / "etf_shares.csv", index=False)
    prices.to_csv(tmp_path / "etf_prices.csv", index=False)
    panel = ht.build_huijin_panel()
    assert panel is not None and panel.n_funds == 2 and panel.n_floor == 1
    assert panel.est_value == pytest.approx(3000.0)
    assert panel.total_scale == pytest.approx(19500.0)
    assert panel.day_change == pytest.approx(150.0)
    assert panel.share_effect == pytest.approx(0.0)
    assert panel.price_effect == pytest.approx(150.0)
    assert panel.flow_today == pytest.approx(-500.0)
    by = dict(panel.by_index_5d)
    assert by["沪深300"] == pytest.approx(975.0)
    assert by["深证100"] == pytest.approx(-1475.0)


def test_panel_includes_huijin_tracker():
    pan = p.build_panel()
    assert pan.huijin is not None
    assert pan.huijin.n_funds == 16
    assert pan.huijin.total_scale > 10000


def test_daily_push_uses_compact_message():
    import push_feishu
    pan = p.build_panel()
    msg = push_feishu.build_message(pan)
    assert msg == push_feishu.build_compact_message(pan)
    for key in ("■ 结论", "■ 指数", "■ 顶部风险", "■ 三个底", "■ 大资金",
                "■ 国家队ETF持仓", "■ 五维", "数据日期"):
        assert key in msg
    # 比完整版短，但仍比只留决策项的短卡信息多；同时守住长度上限
    assert len(msg) < len(push_feishu.build_long_message(pan))
    assert len(msg) > len(push_feishu.build_short_message(pan))
    assert len(msg) <= 3600, f"紧凑日报又变长了: {len(msg)} 字符"


def test_daily_compact_message_keeps_full_version_numbers():
    """用户要求“字数减、信息量不减”：完整版里的每个数字都要在日报里。"""
    import re
    import push_feishu
    pan = p.build_panel()
    compact = push_feishu.build_compact_message(pan)
    full = push_feishu.build_long_message(pan)
    pat = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?%?")

    def toks(text: str) -> set[str]:
        return {m.replace(",", "").lstrip("+").lstrip("-") for m in pat.findall(text)}

    missing = toks(full) - toks(compact)
    assert not missing, f"紧凑日报缺少完整版中的数字: {sorted(missing)}"


def test_daily_compact_message_keeps_key_values():
    import push_feishu
    pan = p.build_panel()
    msg = push_feishu.build_compact_message(pan)
    assert f"{pan.indices[0].close:,.2f}" in msg
    assert f"{pan.huijin.est_value:,.0f}" in msg
    assert f"{pan.huijin.flow_since_july:+,.0f}" in msg
    assert f"{pan.etf.total_d20:+,.0f}" in msg


def test_compact_dimensions_are_state_aware():
    """五维结论必须跟 status/tone 走，不能把“底部阶段”的判断写死。"""
    import push_feishu

    class D:
        def __init__(self, name, tone, summary):
            self.name, self.tone, self.summary = name, tone, summary
            self.items = []

    breadth = D("广度/趋势", "ok", "大多数行业和指数的方向差不多，市场内部没有明显的恶化或改善。")
    sentiment = D("情绪/仓位", "ok", "情绪不狂热也不恐慌：单看情绪没有明显信号。")
    trend = D("趋势/位置", "ok", "价格在200日线上方、而且离得不远，趋势健康，可以按规则持有。")
    b = push_feishu._dim_compact_line(breadth)
    s = push_feishu._dim_compact_line(sentiment)
    t = push_feishu._dim_compact_line(trend)
    assert "内部极弱" not in b and "大多数行业" in b
    assert "回升超10pp" not in b
    assert "去杠杆" not in s and "不狂热" in s
    assert "趋势转弱" not in t and "趋势健康" in t


def test_compact_index_uses_actual_action():
    """强观察但价格已在200日线上方时，动作必须是“持有”，不能写“等站上”。"""
    import push_feishu
    from types import SimpleNamespace

    i = SimpleNamespace(
        name="沪深300", close=4100.0, chg1=0.01,
        state="底部观察区（强）", ma200=4000.0, drawdown_252=-0.05,
        bottom_flags={"估值": True, "信用": True, "广度": True, "趋势": True, "情绪": False},
        action="持有：趋势向上且top<0.6")
    line = push_feishu._index_compact_line(i)
    assert "持有" in line and "等站上200日线" not in line
    assert "200日线上2.5%" in line


def test_compact_policy_without_major_event_does_not_claim_one():
    import push_feishu
    from panel_data import BottomState

    b = BottomState(
        name="政策底", status="疑似", tone="watch",
        evidence=("降准/降息：90日内无；宽基ETF 20日净申购 +100 亿元（历史分位 50%），"
                  "近5日 +10 亿元；沪深300距52周高点 -12%；政策事件：无已核实事件。"),
        meaning="",
        detail=[("最近降息", "2025-05-20（376 个交易日前）"),
                ("最近降准", "2025-05-07（385 个交易日前）"),
                ("托底资金", "20日 +100 亿元（分位 50%）；近5日 +10 亿元"),
                ("市场压力", "回撤 -12%"),
                ("政策事件", "无已核实事件")],
        scope="事件级：本轮下行周期", plain="")
    line = push_feishu._bottom_compact_line(b)
    assert "有高层级政策事件" not in line
    assert "疑似（量化条件不齐）" in line


def test_compact_message_handles_missing_huijin():
    import push_feishu
    pan = p.build_panel()
    pan.huijin = None
    msg = push_feishu.build_compact_message(pan)
    assert "底仓数据未准备好" in msg
    assert "None" not in msg


def test_compact_headline_does_not_claim_strong_index_below_ma200():
    """强观察指数已站上200日线时，结论不能再说“趋势没修复”。"""
    import push_feishu
    pan = p.build_panel()
    strong = next(i for i in pan.indices if "强" in i.state)
    strong.close = strong.ma200 * 1.02
    strong.action = "持有：趋势向上且top<0.6"
    text = "\n".join(push_feishu._decision_lines(pan))
    assert "已站上200日线" in text
    assert "趋势没修复，不是买点" not in text


def test_compact_huijin_notes_fallback_is_honest():
    import push_feishu
    pan = p.build_panel()
    pan.huijin.notes = pan.huijin.notes[:4]
    text = "\n".join(push_feishu._huijin_compact_lines(pan.huijin))
    assert "无披露底仓按0计" not in text


def test_compact_handles_empty_flags_and_nan_flow():
    import push_feishu
    from types import SimpleNamespace

    i = SimpleNamespace(
        name="X", close=100.0, chg1=float("nan"), state="趋势正常",
        ma200=float("nan"), drawdown_252=float("nan"),
        bottom_flags={}, action="持有：趋势向上且top<0.6")
    line = push_feishu._index_compact_line(i)
    assert "见底—" in line and "0/0" not in line
    pan = p.build_panel()
    pan.etf.total_d5 = float("nan")
    msg = push_feishu.build_compact_message(pan)
    assert "近5日—亿" not in msg


def test_render_panel_with_huijin():
    import panel_render
    pan = p.build_panel()
    txt = panel_render.render_text(pan)
    html = panel_render.render_html(pan)
    assert "国家队 ETF 持仓追踪" in txt
    assert "国家队 ETF 持仓追踪" in html


def test_cleanup_cache_only_removes_allowlisted(tmp_path, monkeypatch):
    import cleanup_cache
    monkeypatch.setattr(cleanup_cache, "CACHE", tmp_path)
    (tmp_path / "all_a_pb.csv").write_text("x")
    (tmp_path / "index_hs300.csv").write_text("x")
    (tmp_path / "unknown.csv").write_text("x")
    assert cleanup_cache.main() == 0
    assert not (tmp_path / "all_a_pb.csv").exists()
    assert (tmp_path / "index_hs300.csv").exists()
    assert (tmp_path / "unknown.csv").exists()


def test_compute_iv_proxy_interpolates_30d():
    import download_data as dd
    df = pd.DataFrame({
        "CONTRACT_ID": [
            "510300C2612M04000", "510300P2612M04000",
            "510300C2701M04000", "510300P2701M04000",
        ],
        "DELTA_VALUE": [0.55, -0.45, 0.50, -0.50],
        "IMPLC_VOLATLTY": [0.15, 0.25, 0.16, 0.26],
    })
    got = dd.compute_iv_proxy(df, "2026-12-02")
    # 12月到期 21 天，1月到期 56 天；30 天插值 = 20.2571%
    assert got == pytest.approx(20.2571, abs=1e-3)
    empty = pd.DataFrame({"CONTRACT_ID": ["510050C2612M04000"],
                          "DELTA_VALUE": [0.5], "IMPLC_VOLATLTY": [0.2]})
    assert dd.compute_iv_proxy(empty, "2026-12-02") is None


def test_pbc_title_period():
    import download_data as dd
    assert dd.pbc_title_period("2026年10月金融统计数据报告") == (2026, 10)
    assert dd.pbc_title_period("2026年前三季度金融统计数据报告") == (2026, 9)
    assert dd.pbc_title_period("2026年上半年金融统计数据报告") == (2026, 6)
    assert dd.pbc_title_period("2026年一季度金融统计数据报告") == (2026, 3)
    assert dd.pbc_title_period("2025年金融统计数据报告") == (2025, 12)


def test_pbc_monthly_increments_from_cumulative():
    import download_data as dd
    rows = [
        {"year": 2026, "month": 1, "kind": "monthly", "value": 7.22},
        {"year": 2026, "month": 2, "kind": "cumulative", "value": 11.50},
        {"year": 2026, "month": 3, "kind": "cumulative", "value": 14.83},
        {"year": 2026, "month": 4, "kind": "cumulative", "value": 15.0},  # 4月单月 0.17
    ]
    out = dd.pbc_monthly_increments(rows)
    assert len(out) == 4
    assert out["sz_inc"].tolist() == [72200, 42800, 33300, 1700]


def test_compose_margin_units_and_filter():
    import download_data as dd
    sse = pd.DataFrame({
        "date": pd.to_datetime(["2026-12-01", "2026-12-02"]),
        "balance": [1_100_000_000_000.0, 1_120_000_000_000.0],
    })
    szse = {
        pd.Timestamp("2026-12-01"): 1_000_000_000_000.0,
        # 12-02 深市缺失：该日应被跳过
    }
    out = dd.compose_margin(sse, szse)
    assert len(out) == 1
    assert out.iloc[0]["date"] == pd.Timestamp("2026-12-01")
    assert out.iloc[0]["balance"] == pytest.approx(2_100_000_000_000.0)


def test_card_is_markdown_with_same_content_as_compact():
    """卡片版式：彩色标题 + markdown；数字 token 与紧凑纯文本版一致（信息量不减）。"""
    import re
    import push_feishu
    pan = p.build_panel()
    card = push_feishu.build_card(pan)
    assert card["title"] == f"A股周期面板 · {pan.date.strftime('%m.%d')}"
    assert card["template"] in ("green", "orange", "red", "grey")
    md = card["content"]
    for key in ("**🧭 结论**", "**📊 指数**", "**⚠️ 顶部风险**", "**🧱 三个底**",
                "**💰 大资金**", "**🏛️ 国家队ETF持仓", "**🩺 五维体检**",
                "**👀 接下来盯什么**", "**📅 数据日期**"):
        assert key in md
    assert "nan" not in md.lower() and "None" not in md
    assert "■ " not in md  # 旧纯文本方块标题不应再出现在卡片里
    pat = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?%?")
    toks = lambda t: {m.replace(",", "").lstrip("+").lstrip("-")
                      for m in pat.findall(t)}
    missing = toks(push_feishu.build_compact_message(pan)) - toks(md)
    assert not missing, f"卡片缺少紧凑版中的数字: {sorted(missing)}"


def test_card_template_reflects_state():
    import push_feishu
    pan = p.build_panel()
    pan.bottoms.market.status = "观察（未确认）"
    for i in pan.indices:
        i.state = "顶部风险区"
    assert push_feishu.build_card(pan)["template"] == "red"
    for i in pan.indices:
        i.state = "底部观察区（弱）"
    assert push_feishu.build_card(pan)["template"] == "orange"
    for i in pan.indices:
        i.state = "趋势正常"
    assert push_feishu.build_card(pan)["template"] == "green"


def test_send_card_posts_interactive_card(monkeypatch):
    import json as _json
    import push_feishu

    calls = []

    class Resp:
        status_code = 200

        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append((url, json))
        if "tenant_access_token" in url:
            return Resp({"tenant_access_token": "tok"})
        return Resp({"code": 0, "msg": "ok"})

    monkeypatch.setattr(push_feishu.requests, "post", fake_post)
    creds = {"FEISHU_APP_ID": "a", "FEISHU_APP_SECRET": "b", "FEISHU_CHAT_ID": "c"}
    ok = push_feishu.send_card(
        {"title": "A股周期面板 · 12.18", "content": "**x**", "template": "green"}, creds)
    assert ok
    msg = calls[-1][1]
    assert msg["msg_type"] == "interactive"
    body = _json.loads(msg["content"])
    assert body["header"]["template"] == "green"
    assert body["header"]["title"]["content"] == "A股周期面板 · 12.18"
    assert body["elements"][0] == {"tag": "markdown", "content": "**x**"}


def test_failure_alert_sends_interactive_card(monkeypatch):
    import json as _json
    import notify_failure
    calls = []

    def fake_post(url, payload, headers=None):
        calls.append((url, payload))
        if "tenant_access_token" in url:
            return {"tenant_access_token": "tok"}
        return {"code": 0, "msg": "ok"}

    monkeypatch.setattr(notify_failure, "_post_json", fake_post)
    creds = {"FEISHU_APP_ID": "a", "FEISHU_APP_SECRET": "b",
             "FEISHU_CHAT_ID": "c", "FEISHU_WEBHOOK_URL": "https://hook"}
    msg = "⚠️ A股周期面板未发出新面板：最近一次成功推送是 2026-12-18 的面板。\nURL"
    assert notify_failure._send_alert(msg, creds)
    bot = [p for u, p in calls if "im/v1/messages" in u][0]
    assert bot["msg_type"] == "interactive"
    body = _json.loads(bot["content"])
    assert body["header"]["template"] == "red"
    assert "A股周期面板" in body["header"]["title"]["content"]
    assert body["elements"][0]["content"] == msg
    hook = [p for u, p in calls if u == "https://hook"][0]
    assert hook["msg_type"] == "interactive" and hook["card"] == body

    calls.clear()
    sent_msg = "⚠️ A股周期面板已发出（面板日期 2026-12-18），但收尾步骤失败，面板不用补看。\nURL"
    assert notify_failure._send_alert(sent_msg, creds)
    body2 = _json.loads([p for u, p in calls if "im/v1/messages" in u][0]["content"])
    assert body2["header"]["template"] == "orange"


def test_update_step_failure_keeps_other_steps(monkeypatch):
    """2026-12-25 事故回归：PE 源抓不到 csrf 时，其余数据源不能跟着断。"""
    import download_data as dd

    called = []

    def ok():
        called.append("ok")

    for name in ("update_indexes", "update_bond", "update_money", "update_social",
                 "update_credit_spread", "update_margin", "update_qvix", "update_sectors"):
        monkeypatch.setattr(dd, name, ok)

    def boom():
        called.append("pe")
        raise AttributeError("'NoneType' object has no attribute 'attrs'")

    monkeypatch.setattr(dd, "update_pe", boom)
    failed = dd.update()
    assert failed == ["PE"]
    assert called == ["ok", "pe"] + ["ok"] * 7


def test_update_pe_symbol_failure_is_isolated_and_retried(monkeypatch, tmp_path):
    import download_data as dd

    monkeypatch.setattr(dd, "CACHE", tmp_path)
    monkeypatch.setattr(dd.time, "sleep", lambda *_: None)
    calls = []

    def fake_pe(symbol):
        calls.append(symbol)
        if symbol == "中证500":
            raise AttributeError("'NoneType' object has no attribute 'attrs'")
        return pd.DataFrame({
            "日期": ["2026-12-25"], "滚动市盈率": [12.66],
            "滚动市盈率中位数": [18.0]})

    monkeypatch.setattr(dd.ak, "stock_index_pe_lg", fake_pe)
    with pytest.raises(RuntimeError, match="中证500"):
        dd.update_pe()
    # 只对失败的指数重试；其余指数照常落盘
    assert calls.count("中证500") == 3
    assert (tmp_path / "pe_hs300.csv").exists()
    assert (tmp_path / "pe_cyb50.csv").exists()
    assert not (tmp_path / "pe_zz500.csv").exists()


def test_partial_refresh_failure_still_pushes_with_alert(monkeypatch):
    """部分数据源失败不再让整张面板停推：推送时带一条数据告警。"""
    import run_daily
    import panel_data
    import push_feishu
    from datetime import date, datetime as real_datetime

    class FakeDT:
        @staticmethod
        def now():
            return real_datetime(2026, 11, 17, 2, 0)

    seen = {}

    class FakePanel:
        @staticmethod
        def refresh():
            return ["PE"]

        @staticmethod
        def run(**kwargs):
            seen.update(kwargs)

            class P:
                date = pd.Timestamp("2026-11-16")
                headline = "test"
                alerts = []
            return P()

    pushed = []
    monkeypatch.setattr(run_daily, "datetime", FakeDT)
    monkeypatch.setattr(run_daily, "refresh_calendar", lambda: True)
    monkeypatch.setattr(run_daily, "trading_days",
                        lambda: {real_datetime(2026, 11, 13).date(),
                                 real_datetime(2026, 11, 16).date()})
    monkeypatch.setattr(run_daily, "log", lambda msg: None)
    monkeypatch.setitem(sys.modules, "panel", FakePanel)
    monkeypatch.setattr(panel_data, "save_state", lambda pan: None)
    monkeypatch.setattr(push_feishu, "already_pushed", lambda *a, **kw: False)
    monkeypatch.setattr(push_feishu, "push_panel",
                        lambda pan, **kw: pushed.append(pan.date.date()) or "sent")
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    assert pushed == [date(2026, 11, 16)]
    assert any("PE" in a for a in seen["extra_alerts"])
