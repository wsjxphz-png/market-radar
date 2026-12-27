#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""看门狗：检查「昨天及以前的最近交易日」的面板是否已推送。

GitHub Actions 定时任务偶尔整个班次不落地（没有 run 就没有失败告警），
由 cycle-panel-watchdog.yml 每天上午独立查一次，缺了就用 gh workflow run 补班。
退出码：0 = 已推送或无法判断；1 = 缺面板，需要补班。
"""
from __future__ import annotations

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

BASE = Path(__file__).parent
sys.path.insert(0, str(BASE))


def expected_panel_day(now: datetime, trading_days: set[date]) -> date | None:
    """此刻理应已推送的最新交易日 = 昨天及以前的最近交易日。
    按「昨天」算而不是「今天」：面板本来就可能次日凌晨才到，也不能在当天收盘后误判缺推。"""
    yesterday = now.date() - timedelta(days=1)
    past = [d for d in trading_days if d <= yesterday]
    return max(past) if past else None


def needs_dispatch(expected: date | None, last_pushed: date | None) -> bool:
    if expected is None:
        return False
    if last_pushed is None:
        return True
    return last_pushed < expected


def main() -> int:
    import run_daily

    run_daily.refresh_calendar()
    now = datetime.now()
    try:
        days = run_daily.trading_days()
    except Exception as exc:
        print(f"读取交易日历失败，不派发: {type(exc).__name__} {exc}")
        return 0
    expected = expected_panel_day(now, days)
    last = run_daily.last_pushed_panel_date(now)
    print(f"应推交易日={expected} 已推={last}")
    if needs_dispatch(expected, last):
        print("最近交易日面板未推送，需要补班")
        return 1
    print("面板已推送，无需补班")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
