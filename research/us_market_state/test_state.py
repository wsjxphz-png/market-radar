# -*- coding: utf-8 -*-
"""状态机与白话渲染的最小测试。"""
from __future__ import annotations

import json
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))

import data  # noqa: E402
import push  # noqa: E402
import render  # noqa: E402
import sellside_radar  # noqa: E402
from config import MARKETS, Market  # noqa: E402
from sellside_radar import Digest, View  # noqa: E402
from render import render_brief, render_text  # noqa: E402
from state import (  # noqa: E402
    Analysis,
    Mag7State,
    MarketState,
    _reclaim,
    action_for,
    build_frame,
    classify_stage,
)

QQQ = Market("qqq", "纳指/科技", "QQQ", "🚀", "us")
SEMIS = Market("soxq", "半导体", "SOXQ", "💻", "semis")
CHINA = Market("kweb", "中概互联网", "KWEB", "🇨🇳", "china")


def make_df(closes, ma20, ma50, ma200, dd):
    n = len(closes)
    return pd.DataFrame({
        "close": closes,
        "ma20": [ma20] * n if not isinstance(ma20, list) else ma20,
        "ma50": [ma50] * n if not isinstance(ma50, list) else ma50,
        "ma200": [ma200] * n if not isinstance(ma200, list) else ma200,
        "dd": [dd] * n,
    })


def test_healthy_is_stage6():
    df = make_df([100] * 5, 95, 90, 80, -0.01)
    assert classify_stage(df) == 6


def test_deep_drawdown_is_stage2():
    df = make_df([70] * 5, 80, 85, 90, -0.30)
    assert classify_stage(df) == 2


def test_reclaim_20_after_5_days_below_is_stage3():
    closes = [70] * 9 + [75] * 5
    ma20 = [80] * 9 + [72] * 5
    df = make_df(closes, ma20, 85, 90, -0.25)
    assert classify_stage(df) == 3


def test_reclaim_50_is_stage4():
    closes = [70] * 24 + [86]
    ma50 = [85] * 24 + [85]
    df = make_df(closes, 80, ma50, 90, -0.20)
    assert classify_stage(df) == 4


def test_reclaim_200_is_stage5():
    closes = [70] * 24 + [96]
    ma200 = [90] * 24 + [90]
    df = make_df(closes, 80, 95, ma200, -0.10)
    assert classify_stage(df) == 5


def test_reclaim_requires_enough_days_below():
    closes = [88, 89, 90, 91]
    ma20 = [85, 85, 85, 85]
    assert not _reclaim(pd.Series(closes), pd.Series(ma20), 5)


def test_reclaim_persists_after_crossing():
    closes = pd.Series([70] * 10 + [80] * 10)
    ma = pd.Series([75] * 20)
    assert _reclaim(closes, ma, 5)


def test_reclaim_false_after_falling_back():
    closes = pd.Series([70] * 10 + [80] * 5 + [74] * 2)
    ma = pd.Series([75] * 17)
    assert not _reclaim(closes, ma, 5)


def test_stage3_persists_after_confirmation():
    closes = [70] * 9 + [75] * 5 + [76]
    ma20 = [80] * 9 + [72] * 6
    df = make_df(closes, ma20, 85, 90, -0.25)
    assert classify_stage(df) == 3


def test_stage4_pullback_is_observe_not_add():
    df = make_df([94] * 5, 90, 95, 80, -0.04)
    assert classify_stage(df) == 4
    s = MarketState(QQQ, 94, 90, 95, 80, -0.04, 4, 80)
    assert s.branch == "pullback"
    assert "不新加" in s.action


def test_death_cross_rebound_is_not_stage5():
    df = make_df([96] * 5, 80, 90, 95, -0.10)
    assert classify_stage(df) == 4


def test_action_is_specific():
    assert "1/3" in action_for(QQQ, 3)
    assert "不抄底" in action_for(QQQ, 2)
    assert "10–15%" in action_for(CHINA, 2)
    assert "减半" in action_for(SEMIS, 3)
    assert "数据不足" in action_for(QQQ, 0)


def test_expected_us_date():
    assert data._expected_us_date(date(2026, 11, 21)) == pd.Timestamp("2026-11-20")  # 周六
    assert data._expected_us_date(date(2026, 11, 23)) == pd.Timestamp("2026-11-20")  # 周一
    assert data._expected_us_date(date(2026, 11, 24)) == pd.Timestamp("2026-11-23")  # 周二


def test_expected_us_date_skips_market_holidays():
    # 感恩节（2026-11-26 周四）休市：11-27 早上应看到 11-25 的收盘，而不是死等 11-26
    assert data._expected_us_date(date(2026, 11, 27)) == pd.Timestamp("2026-11-25")
    # 圣诞节（2026-12-25 周五）休市：周六周报应看到 12-24 的收盘
    assert data._expected_us_date(date(2026, 12, 26)) == pd.Timestamp("2026-12-24")
    # 马丁·路德·金日（2026-01-19 周一）休市：周二应看到上周五
    assert data._expected_us_date(date(2026, 1, 20)) == pd.Timestamp("2026-01-16")


def test_us_market_holidays():
    assert not data._is_us_trading_day(date(2026, 11, 26))  # 感恩节
    assert not data._is_us_trading_day(date(2026, 4, 3))    # 耶稣受难日（复活节 4/5）
    assert not data._is_us_trading_day(date(2026, 7, 3))    # 独立日 7/4 周六 -> 7/3 补休
    assert not data._is_us_trading_day(date(2021, 12, 31))  # 2022 元旦周六 -> 前一年 12/31 补休
    assert not data._is_us_trading_day(date(2022, 12, 26))  # 圣诞 12/25 周日 -> 12/26 补休
    assert not data._is_us_trading_day(date(2026, 6, 19))   # 六月节
    assert data._is_us_trading_day(date(2026, 11, 25))      # 普通交易日
    assert data._is_us_trading_day(date(2026, 11, 27))      # 感恩节次日的半日市照常交易


def test_holiday_name_and_last_session():
    assert data._us_holiday_name(date(2026, 11, 26)) == "感恩节"
    assert data._us_holiday_name(date(2026, 11, 25)) is None
    assert data._last_session_date(date(2026, 11, 27)) == date(2026, 11, 26)
    assert data._last_session_date(date(2026, 11, 30)) == date(2026, 11, 27)  # 周一早上 -> 上周五


def test_last_session_date_et_clock():
    et = lambda s: pd.Timestamp(s, tz="America/New_York")
    assert data._last_session_date(now_et=et("2026-11-27 16:29")) == date(2026, 11, 26)
    assert data._last_session_date(now_et=et("2026-11-27 16:30")) == date(2026, 11, 27)
    assert data._last_session_date(now_et=et("2026-11-28 09:00")) == date(2026, 11, 27)
    assert data._last_session_date(now_et=et("2026-11-26 09:00")) == date(2026, 11, 25)


def test_expected_us_date_et_clock():
    et = lambda s: pd.Timestamp(s, tz="America/New_York")
    # 16:29 ET 时周四感恩节那场已结束但不算收盘，应回到周三
    assert data._expected_us_date(now_et=et("2026-11-27 16:29")) == pd.Timestamp("2026-11-25")
    # 16:30 ET 后周五半日市算已收盘
    assert data._expected_us_date(now_et=et("2026-11-27 16:30")) == pd.Timestamp("2026-11-27")


def test_split_adjustment_removes_fake_gap():
    dates = pd.date_range("2024-01-01", periods=5, freq="D")
    raw = pd.DataFrame({
        "date": dates,
        "open": [100, 101, 102, 10.3, 10.4],
        "high": [101, 102, 103, 10.5, 10.6],
        "low": [99, 100, 101, 10.2, 10.3],
        "close": [100, 101, 102, 10.4, 10.5],
    })
    adj = data._adjust_splits(raw)
    assert adj["close"].iloc[3] / adj["close"].iloc[2] > 0.9
    assert abs(adj["close"].iloc[0] - 10.0) < 0.01


def test_actions_stage0_no_nan():
    states = [
        MarketState(m, float("nan"), float("nan"), float("nan"), float("nan"),
                    float("nan"), 0, float("nan"))
        for m in MARKETS
    ]
    a = Analysis(states, [], [], 0, float("nan"), pd.Timestamp("2026-11-20"))
    text = render_brief(a)
    assert "nan" not in text.lower()
    assert "数据不足" in text


def test_send_treats_webhook_failure_as_delivered(monkeypatch):
    """内部群成功、外部群失败时不再重试，避免内部群重复推送。"""
    monkeypatch.setattr(push, "_post_bot", lambda payload, creds: True)
    monkeypatch.setattr(push, "_post_webhook", lambda payload, creds: False)
    assert push._send({}, {}, {}) is True


def test_send_fails_when_bot_fails(monkeypatch):
    monkeypatch.setattr(push, "_post_bot", lambda payload, creds: False)
    monkeypatch.setattr(push, "_post_webhook", lambda payload, creds: True)
    assert push._send({}, {}, {}) is False


def test_push_markers_are_separate(tmp_path, monkeypatch):
    monkeypatch.setattr(push, "CACHE", tmp_path)
    push.mark_pushed("2026-11-20", kind="daily")
    push.mark_pushed("2026-W47", kind="weekly")
    assert push.already_pushed("2026-11-20", kind="daily")
    assert push.already_pushed("2026-W47", kind="weekly")
    assert not push.already_pushed("2026-W47", kind="daily")


def test_run_daily_records_status(tmp_path, monkeypatch):
    import run_daily
    monkeypatch.setattr(run_daily, "STATUS_FILE", tmp_path / "status.json")
    run_daily._record_status("live", pushed=True, day_key="2026-11-25", reason="推送成功")
    d = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert d["kind"] == "daily" and d["pushed"] is True
    assert d["day_key"] == "2026-11-25" and d["reason"] == "推送成功"


def test_run_weekly_records_status(tmp_path, monkeypatch):
    import run_weekly
    monkeypatch.setattr(run_weekly, "STATUS_FILE", tmp_path / "status.json")
    run_weekly._record_status("live", pushed=False, week_key="2026-W47", reason="飞书推送失败")
    d = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert d["kind"] == "weekly" and d["pushed"] is False
    assert d["day_key"] == "2026-W47" and d["reason"] == "飞书推送失败"


def test_failure_message_says_sent_when_pushed():
    import notify_failure
    status = {"kind": "daily", "date": "2026-11-27", "pushed": True,
              "day_key": "2026-11-25", "reason": "推送成功"}
    msg = notify_failure.build_message("daily", status, "保存状态", "URL", today="2026-11-27")
    assert "已发出" in msg and "数据日 2026-11-25" in msg and "保存状态" in msg


def test_failure_message_for_holiday_notice():
    import notify_failure
    status = {"kind": "daily", "date": "2026-11-27", "pushed": True,
              "day_key": None, "reason": "美股休市（感恩节），已发休市提示"}
    msg = notify_failure.build_message("daily", status, "保存状态", "URL", today="2026-11-27")
    assert "已发出（休市提示）" in msg


def test_failure_message_marker_proves_sent_today():
    """重试班次在生成前失败、本班次没有 status 时，早班次的推送标记能证明已发出。"""
    import notify_failure
    marker = {"key": "2026-11-25", "pushed_at": "2026-11-27"}
    msg = notify_failure.build_message("daily", {}, "数据源冒烟测试", "URL",
                                       today="2026-11-27", marker=marker)
    assert "已发出" in msg and "2026-11-25" in msg


def test_marker_sent_today_reads_committed_marker(tmp_path, monkeypatch):
    import notify_failure
    (tmp_path / "last_daily_push.json").write_text(
        json.dumps({"key": "2026-11-25", "pushed_at": "2026-11-27"}), encoding="utf-8")
    monkeypatch.setattr(notify_failure, "CACHE", tmp_path)
    m = notify_failure._marker_sent_today("daily", "2026-11-27")
    assert m and m["key"] == "2026-11-25"
    assert notify_failure._marker_sent_today("daily", "2026-11-28") is None


def test_failure_message_marks_shadow():
    import notify_failure
    status = {"kind": "daily", "date": "2026-11-27", "pushed": True,
              "day_key": "2026-11-25", "mode": "shadow"}
    msg = notify_failure.build_message("daily", status, "保存状态", "URL",
                                       today="2026-11-27")
    assert "【干跑】" in msg


def test_failure_message_says_not_sent_with_reason():
    import notify_failure
    status = {"kind": "daily", "date": "2026-11-27", "pushed": False,
              "day_key": "2026-11-25", "reason": "飞书推送失败"}
    msg = notify_failure.build_message("daily", status, "生成并推送日报", "URL",
                                       today="2026-11-27")
    assert "未发出" in msg and "飞书推送失败" in msg


def test_failure_message_says_never_started():
    import notify_failure
    msg = notify_failure.build_message("daily", {}, "数据源冒烟测试", "URL",
                                       today="2026-11-27")
    assert "没有生成" in msg and "数据源冒烟测试" in msg


def test_failed_steps():
    import notify_failure
    env = {"SMOKE_OUTCOME": "success", "REPORT_OUTCOME": "failure"}
    assert notify_failure.failed_steps(env, "daily") == "生成并推送日报"


def test_run_daily_skips_generation_when_already_pushed(tmp_path, monkeypatch):
    """重试班次：当天已推过就不再调 AI/搜索，也不因数据日旧而报错。"""
    import run_daily
    monkeypatch.setattr(run_daily, "STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(run_daily.data, "_last_session_date",
                        lambda today=None, now_et=None: date(2026, 11, 20))
    monkeypatch.setattr(run_daily.data, "_us_holiday_name", lambda d: None)
    monkeypatch.setattr(run_daily.state, "analyze", lambda force=False: _minimal_analysis())
    monkeypatch.setattr(run_daily.push, "already_pushed", lambda key, kind: True)
    monkeypatch.setattr(run_daily.sellside_radar, "fetch_digest",
                        lambda weekly: (_ for _ in ()).throw(AssertionError("不该调用")))
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    d = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert d["pushed"] is True and d["reason"] == "当天已推送，跳过"


def test_run_daily_sends_holiday_notice(tmp_path, monkeypatch):
    """休市日发灰色卡片，只装一句“美股休市（节日）”，不发整张日报卡。"""
    import run_daily
    monkeypatch.setattr(run_daily, "STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(run_daily.data, "_last_session_date", lambda: date(2026, 11, 26))
    monkeypatch.setattr(run_daily.data, "_us_holiday_name", lambda d: "感恩节")
    monkeypatch.setattr(run_daily.push, "already_pushed", lambda key, kind: False)
    monkeypatch.setattr(run_daily.push, "load_credentials", lambda: {})
    sent, marked = {}, {}
    monkeypatch.setattr(run_daily.push, "send_card",
                        lambda title, content, template, creds:
                        sent.update(title=title, content=content, template=template) is None)
    monkeypatch.setattr(run_daily.push, "mark_pushed",
                        lambda key, kind: marked.update({"key": key, "kind": kind}))
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    assert sent["title"] == "美股休市 · 11.26"
    assert sent["template"] == "grey"
    assert "今天美股不开盘" in sent["content"] and "11月26日" in sent["content"]
    assert "感恩节" in sent["content"] and "没有新行情" in sent["content"]
    assert marked == {"key": "closed-2026-11-26", "kind": "notice"}
    d = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert d["pushed"] is True and "休市" in d["reason"]


def test_run_daily_holiday_notice_dedup(tmp_path, monkeypatch):
    """重试班次不重复发休市提示。"""
    import run_daily
    monkeypatch.setattr(run_daily, "STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(run_daily.data, "_last_session_date", lambda: date(2026, 11, 26))
    monkeypatch.setattr(run_daily.data, "_us_holiday_name", lambda d: "感恩节")
    monkeypatch.setattr(run_daily.push, "already_pushed", lambda key, kind: True)
    monkeypatch.setattr(run_daily.push, "send_card",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不该重发")))
    monkeypatch.setattr(sys, "argv", ["run_daily.py"])
    assert run_daily.main() == 0
    d = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert d["pushed"] is True and "跳过重复" in d["reason"]


def test_failure_alert_sends_interactive_card(monkeypatch):
    """失败告警也用卡片：未发出=红色，已发出但某步失败=橙色。"""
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
    msg = "⚠️ 美股状态周报今天没有生成，也没有发出：「数据源冒烟测试」失败。\nURL"
    assert notify_failure._send_alert(msg, creds, "weekly")
    bot = [p for u, p in calls if "im/v1/messages" in u][0]
    assert bot["msg_type"] == "interactive"
    body = json.loads(bot["content"])
    assert body["header"]["template"] == "red"
    assert "周报" in body["header"]["title"]["content"]
    assert body["elements"][0]["content"] == msg
    hook = [p for u, p in calls if u == "https://hook"][0]
    assert hook["msg_type"] == "interactive" and hook["card"] == body

    calls.clear()
    sent_msg = "⚠️ 美股状态日报已发出（数据日 2026-12-17），但「保存状态」失败。\nURL"
    assert notify_failure._send_alert(sent_msg, creds, "daily")
    body2 = json.loads([p for u, p in calls if "im/v1/messages" in u][0]["content"])
    assert body2["header"]["template"] == "orange"


def test_holiday_check_writes_github_output(tmp_path, monkeypatch):
    import holiday_check
    monkeypatch.setattr(holiday_check.data, "_last_session_date", lambda: date(2026, 11, 26))
    monkeypatch.setattr(holiday_check.data, "_us_holiday_name", lambda d: "感恩节")
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    assert holiday_check.main() == 0
    assert "closed=true" in out.read_text(encoding="utf-8")


def test_run_daily_shadow_card_is_prefixed(tmp_path, monkeypatch):
    import run_daily
    monkeypatch.setattr(run_daily, "STATUS_FILE", tmp_path / "status.json")
    monkeypatch.setattr(run_daily.data, "_last_session_date", lambda today=None: date(2026, 11, 20))
    monkeypatch.setattr(run_daily.data, "_us_holiday_name", lambda d: None)
    monkeypatch.setattr(run_daily.data, "_expected_us_date",
                        lambda today=None: pd.Timestamp("2026-11-20"))
    monkeypatch.setattr(run_daily.state, "analyze", lambda force=False: _minimal_analysis())
    monkeypatch.setattr(run_daily.sellside_radar, "fetch_digest",
                        lambda weekly: Digest(status="unavailable", reason=""))
    monkeypatch.setattr(run_daily.push, "load_credentials", lambda: {})
    captured = {}
    monkeypatch.setattr(run_daily.push, "send_card",
                        lambda title, text, template, creds:
                        captured.update(title=title, text=text) or True)
    monkeypatch.setattr(run_daily.push, "mark_pushed",
                        lambda key, kind: (_ for _ in ()).throw(AssertionError("干跑不写标记")))
    monkeypatch.setattr(sys, "argv", ["run_daily.py", "--shadow"])
    assert run_daily.main() == 0
    assert captured["title"].startswith("【干跑】")
    assert captured["text"].startswith("【干跑】")


def test_card_has_title_template_and_markdown():
    s = MarketState(QQQ, 100, 95, 90, 80, -0.10, 4, 85)
    m = Mag7State("AAPL", "苹果", 100, 90, 5)
    a = Analysis([s], [m], [], 1, -0.03, pd.Timestamp("2026-11-20"))
    c = render.card(a, weekly=False)
    assert c["title"].startswith("美股状态日报")
    assert "🇺🇸" not in c["title"] and "US" not in c["title"]
    assert c["template"] in ("red", "orange", "green", "grey")
    assert "**一句话：**" in c["content"]
    assert "**🧭 今天怎么做**" in c["content"]


def test_validate_voices_drops_unsourced():
    sources = [{"url": "https://example.com/a"}]
    data = {"views": [
        {"house": "高盛", "person": "Kostin", "stance": "多",
         "point": "盈利支撑", "change": "上调", "source": "https://example.com/a"},
        {"house": "美银", "person": "Hartnett", "stance": "空",
         "point": "信用走阔", "change": "下调", "source": "https://fake.example/b"},
    ], "consensus": "分歧较大", "divergence": ""}
    d = sellside_radar._validate(data, sources, "2026-11-22")
    assert d.status == "ok"
    assert len(d.views) == 1
    assert d.views[0].house == "高盛"


def test_voices_blocked_domains():
    assert not sellside_radar._is_ok_url("https://www.instagram.com/p/x")
    assert not sellside_radar._is_ok_url("https://x.com/foo/status/1")
    assert sellside_radar._is_ok_url("https://www.goldmansachs.com/insights/x")


def test_validate_voices_caps_per_house():
    sources = [{"url": u} for u in ("https://a", "https://b", "https://c", "https://d")]
    data = {"views": [
        {"house": "高盛", "point": "1", "source": "https://a"},
        {"house": "高盛", "point": "2", "source": "https://b"},
        {"house": "高盛", "point": "3", "source": "https://c"},
        {"house": "美银", "point": "4", "source": "https://d"},
    ]}
    d = sellside_radar._validate(data, sources, "2026-11-22")
    assert sum(1 for v in d.views if v.house == "高盛") == 2
    assert any(v.house == "美银" for v in d.views)


def _minimal_analysis() -> Analysis:
    s = MarketState(QQQ, 100, 95, 90, 80, -0.10, 4, 85)
    m = Mag7State("AAPL", "苹果", 100, 90, 5)
    return Analysis([s], [m], [], 1, -0.03, pd.Timestamp("2026-11-20"))


def test_validate_voices_uses_source_date():
    sources = [{"url": "https://a", "published_date": "Thu, 20 Nov 2026 21:00:00 GMT"}]
    data = {"views": [{"house": "高盛", "point": "x", "source": "https://a"}]}
    d = sellside_radar._validate(data, sources, "2026-11-22")
    assert d.views[0].published == "2026-11-20"


def test_render_voices_block():
    d = Digest(
        views=[View("高盛", "Kostin", "多", "盈利支撑", "上调",
                    "https://example.com/a", published="2026-11-20")],
        consensus="多数偏多，但对估值有分歧",
        status="ok",
    )
    text = render.render_brief(_minimal_analysis(), digest=d)
    assert "市场声音" in text and "高盛" in text
    assert "2026-11-20" in text
    assert "https://example.com/a" in text
    assert "Kostin" not in text  # 人物不展示，避免把记者误认成策略师


def test_render_voices_unavailable():
    d = Digest(status="unavailable", reason="未配置 AI_API_KEY")
    text = render.render_brief(_minimal_analysis(), digest=d)
    assert "AI 摘要暂不可用" in text


def test_build_frame_has_indicators():
    idx = pd.date_range("2024-01-01", periods=320, freq="B")
    close = pd.Series([100 + i * 0.1 for i in range(320)], index=idx)
    df = build_frame(close)
    assert pd.notna(df["ma200"].iloc[-1])
    assert df["dd"].iloc[-1] <= 0


def test_render_contains_plain_language_sections():
    s = MarketState(QQQ, 100, 95, 90, 80, -0.10, 4, 85)
    m = Mag7State("AAPL", "苹果", 100, 90, 5)
    a = Analysis(
        states=[s], mag7=[m], risk_flags=[("趋势", "大盘在 200 日线下方")],
        mag7_breadth=1, rsp_spy_20d=-0.03,
        data_date=pd.Timestamp("2026-11-20"),
    )
    text = render_text(a)
    for must in ("这意味着", "现在怎么做", "小白词典", "什么会改变这个判断", "规则输出"):
        assert must in text
    assert "200 日线" in text
    assert "top_adj" not in text


def test_render_brief_contains_actions_and_levels():
    states = [
        MarketState(MARKETS[0], 689, 678, 710, 733, -0.115, 1, 640),
        MarketState(MARKETS[1], 608, 678, 711, 683, -0.199, 1, 608),
        MarketState(MARKETS[2], 66, 80, 90, 86, -0.425, 2, 66),
        MarketState(MARKETS[3], 20, 23, 24, 27, -0.455, 2, 20),
        MarketState(MARKETS[4], 31, 33, 34, 35, -0.234, 2, 31),
    ]
    mag7 = [
        Mag7State("AAPL", "苹果", 342, 300, 6),
        Mag7State("NVDA", "英伟达", 125, 200, 2),
    ]
    a = Analysis(states, mag7, [("趋势", "大盘在 200 日线下方")], 1, -0.03,
                 pd.Timestamp("2026-11-20"))
    text = render_brief(a)
    for must in ("这意味着", "今天怎么做", "关键价位", "什么会改变", "规则输出"):
        assert must in text
    assert "AAPL" in text and "NVDA" in text


def test_fred_api_parses_observations(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "k123")
    seen = {}

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"observations": [
                {"date": "2026-12-17", "value": "23.77"},
                {"date": "2026-12-18", "value": "17.39"},
            ]}

    def fake_get(url, params=None, timeout=None):
        seen["url"], seen["params"] = url, params
        return Resp()

    monkeypatch.setattr(data.requests, "get", fake_get)
    text = data._fred_via_api("VIXCLS")
    assert seen["url"] == "https://api.stlouisfed.org/fred/series/observations"
    assert seen["params"]["series_id"] == "VIXCLS"
    assert seen["params"]["api_key"] == "k123"
    assert text.splitlines()[0] == "observation_date,VIXCLS"
    assert "2026-12-17,23.77" in text


def test_fred_api_masks_key_in_error(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "secretkey")
    monkeypatch.setattr(
        data.requests, "get",
        lambda *a, **k: (_ for _ in ()).throw(
            data.requests.ConnectionError("url ...api_key=secretkey failed")),
    )
    try:
        data._fred_via_api("VIXCLS")
    except RuntimeError as exc:
        assert "secretkey" not in str(exc)
        assert "***" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")


def test_fred_transform_parses_api_csv(monkeypatch, tmp_path):
    """走通 fetch_fred：API JSON → DataFrame → 缓存文件。"""
    monkeypatch.setenv("FRED_API_KEY", "k123")
    monkeypatch.setattr(data, "CACHE", tmp_path)
    monkeypatch.setattr(data, "_cache_path", lambda name: tmp_path / f"{name}.csv")

    class Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"observations": [
                {"date": "2026-12-16", "value": "23.77"},
                {"date": "2026-12-17", "value": "."},
                {"date": "2026-12-18", "value": "17.39"},
            ]}

    monkeypatch.setattr(data.requests, "get", lambda *a, **k: Resp())
    s = data.fetch_fred("VIXCLS", force=True)
    assert list(s.index.strftime("%Y-%m-%d")) == ["2026-12-16", "2026-12-18"]
    assert float(s.iloc[-1]) == 17.39
    assert (tmp_path / "fred_VIXCLS.csv").exists()
