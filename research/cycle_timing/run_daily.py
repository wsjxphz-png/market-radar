#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每个交易日收盘后自动：刷新数据 → 生成面板 → 推送飞书。

云端由 GitHub Actions 定时调用（电脑关机也照跑），本地 Windows 计划任务只作手动/调试入口。
休市日（周末、法定节假日）不推当天内容；定时任务延迟到次日凌晨时，送达的是最近一个
已收盘交易日的完整面板（周六白天仍可补发周五面板，周日不补发），不会在假期推旧数据。
也可以手动：
    python run_daily.py                 # 正常跑（只推最近一个已收盘交易日，超过 16 小时不补发）
    python run_daily.py --force         # 强制跑，忽略交易日、时间、已推送限制
    python run_daily.py --no-push       # 只生成面板，不推飞书
    python run_daily.py --skip-refresh  # 不联网，直接用缓存生成（调试用）

容错原则（2026-12-03 重写）：
- 定时任务延迟时，只推“最新完整面板”，绝不把昨天的旧面板当成今天的推送。
- 收盘后数据源还没发布（当天 15:00-20:00）：跳过，不发失败通知；等下一班。
- 次日凌晨才跑、但数据已更新：照常推，晚到但数据是完整的。
- 数据源比预期晚一天：允许补发最近一份完整面板（48 小时内），只发一次。
- 同一份面板已推过：静默跳过，不算失败，不重复发通知。
- 只有刷新失败或数据落后超过允许范围，才按失败退出并通知。
- 推送失败不写“已推送”标记；同一条内容用固定 uuid 交给飞书去重，重试不会刷屏。
- 全程写日志到 logs/run_YYYYMM.log，出问题可回查。
"""
from __future__ import annotations

import argparse
import traceback
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

BASE = Path(__file__).parent
CACHE = BASE / "cache"
LOGS = BASE / "logs"
CAL = CACHE / "trade_dates.csv"

# GitHub 定时任务实测常晚 5~22 小时（19:00 的班次经常次日凌晨/下午才真正跑到），
# 所以不能按“现在几点”判断要不要推，只能按“要推的那份面板离收盘多久”判断。
# 周末白天不补发周五旧面板；工作日允许晚到，但只推最新完整面板。
PUSH_WINDOW_HOURS = 16
# 数据源比预期晚一天时，允许补发最近一份完整面板的最大年龄。
MAX_CATCHUP_HOURS = 48


def log(msg: str) -> None:
    line = f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}"
    print(line, flush=True)
    LOGS.mkdir(exist_ok=True)
    with open(LOGS / f"run_{datetime.now():%Y%m}.log", "a", encoding="utf-8") as f:
        f.write(line + "\n")


def trading_days() -> set[date]:
    df = pd.read_csv(CAL, encoding="utf-8-sig")
    return set(pd.to_datetime(df["trade_date"]).dt.date)


def refresh_calendar() -> bool:
    """交易日历快到期时更新；失败就用旧日历（旧日历覆盖到年底，够用）。"""
    try:
        days = trading_days()
    except Exception:
        days = set()
    if days and max(days) >= date.today() + timedelta(days=30):
        return True
    try:
        import akshare as ak
        df = ak.tool_trade_date_hist_sina()
        if df is None or len(df) == 0:
            # 接口偶发空数据时不能覆盖掉缓存里可用的旧日历
            raise ValueError("交易日历接口返回空数据")
        df["trade_date"] = pd.to_datetime(df["trade_date"])
        df.to_csv(CAL, index=False, encoding="utf-8-sig")
        log(f"交易日历已更新至 {df['trade_date'].max().date()}")
        return True
    except Exception as exc:
        log(f"交易日历刷新失败，沿用旧日历: {type(exc).__name__} {exc}")
        return False


def is_trading_day(day: date) -> bool | None:
    """True/False＝日历明确；None＝日历不可用或没覆盖今天，无法判断。
    休市日绝不强推：判断不了时由调用方在刷新后看指数数据是否更新到今天。"""
    try:
        days = trading_days()
    except Exception as exc:
        log(f"读取交易日历失败，无法判断是否交易日: {type(exc).__name__} {exc}")
        return None
    if not days or day < min(days) or day > max(days):
        return None
    return day in days


def latest_trading_day(day: date) -> date | None:
    """最近一个交易日（含当天）。"""
    try:
        days = trading_days()
    except Exception:
        return None
    past = [d for d in days if d <= day]
    return max(past) if past else None


def latest_completed_trading_day(now: datetime) -> date | None:
    """此刻数据源理应更新到的最近一个“已收盘”交易日：
    交易日 16:00 前算上一个交易日，交易日 16:00 后和非交易日算最近交易日。"""
    day = now.date()
    if is_trading_day(day) and now.hour < 16:
        day -= timedelta(days=1)
    return latest_trading_day(day)


def hours_since_close(day: date, now: datetime) -> float:
    """day 收盘（15:00）到现在过了多少小时；负值表示还没到收盘。"""
    close_at = pd.Timestamp(day) + pd.Timedelta(hours=15)
    return (pd.Timestamp(now) - close_at).total_seconds() / 3600


def last_pushed_panel_date(now: datetime | None = None) -> date | None:
    """读取仓库里已提交的推送标记；标记来自别的测试/未来日期时忽略。"""
    try:
        import push_feishu
        raw = push_feishu.last_pushed()
        value = raw.get("panel_date")
        if not value:
            return None
        d = date.fromisoformat(str(value)[:10])
        if now is not None and d > now.date() + timedelta(days=1):
            return None
        return d
    except Exception:
        return None


def decide_action(pan_date: date, expected: date | None, last_panel: date | None,
                  now: datetime, refresh_ok: bool, force: bool) -> str:
    """决定本次运行该做什么（纯函数，便于测试）。

    返回：
      push_fresh    数据已更新到最近交易日，正常推送
      push_catchup  数据源比预期晚一天，补发最近一份完整面板（48 小时内）
      skip_already  这份（或更新的）面板已经推过
      skip_wait     当天刚收盘、数据源还没发布，先不推旧面板
      skip_expired  超出送达窗口，不补发
      fail_refresh  数据刷新失败
      fail_stale    数据落后超过允许范围，需要告警
    """
    if force:
        return "push_fresh"
    if not refresh_ok:
        return "fail_refresh"
    if last_panel is not None and pan_date <= last_panel:
        return "skip_already"
    if expected is None:
        # 日历不可用：沿用旧规则，只看这份面板离收盘多久
        return ("push_fresh" if hours_since_close(pan_date, now) <= PUSH_WINDOW_HOURS
                else "skip_expired")
    if pan_date >= expected:
        return "push_fresh"
    # 数据没更新到 expected：如果是 expected 当天收盘后，数据源通常还没发布，
    # 不要拿昨天的面板冒充今天；等下一班重试。
    if now.date() == expected:
        return "skip_wait"
    # 已经过了 expected 当天，数据源仍没出 expected：允许补发最近一份完整面板。
    age = hours_since_close(pan_date, now)
    if age <= MAX_CATCHUP_HOURS and now.weekday() < 5:
        return "push_catchup"
    return "fail_stale"


def main() -> int:
    ap = argparse.ArgumentParser(description="每日自动跑面板并推飞书")
    ap.add_argument("--force", action="store_true", help="忽略交易日/16:00/已推送限制")
    ap.add_argument("--no-push", action="store_true", help="只生成面板，不推飞书")
    ap.add_argument("--skip-refresh", action="store_true", help="不联网，直接用缓存")
    args = ap.parse_args()

    now = datetime.now()
    refresh_calendar()  # 先更新日历；失败会沿用旧日历
    today = now.date()
    target = latest_completed_trading_day(now)
    cal_unknown = False
    if not args.force:
        # 日历没覆盖今天（跨年后新日历还没拿到）时，target 会停在去年的最后一天，
        # 若按它算窗口，之后每天都会被判“过期”而静默不推。
        # 这种情况按“日历未知”处理：刷新后用指数数据日期判断今天开没开市。
        try:
            cal_stale = max(trading_days()) < today
        except Exception:
            cal_stale = True
        if target is None or cal_stale:
            # 日历没覆盖/取不到：先照常刷新，稍后用指数数据判断今天有没有开市
            cal_unknown = True
            log("交易日历不可用或未覆盖今天，无法提前判断是否交易日；刷新后按指数数据判断，判断不了就不推")
        else:
            # 周六允许补发周五面板（GitHub 曾把周五班次拖到周六 10:21，旧 16h 窗口
            # 直接把 12-11 的周五面板丢了）；周日仍不补发，避免周末推两天前的旧数据。
            if now.weekday() >= 5 and not (
                    now.weekday() == 5 and hours_since_close(target, now) <= MAX_CATCHUP_HOURS):
                log(f"周末且最近交易日 {target} 收盘已 "
                    f"{hours_since_close(target, now):.1f} 小时，不补发")
                return 0
            # 同一份面板已推送过：直接跳过，不重复刷新/不重复通知。
            if not args.no_push:
                try:
                    import push_feishu
                    if push_feishu.already_pushed(pd.Timestamp(target), run_date=target, fresh=True):
                        log(f"{target} 的面板已推送过，跳过重复刷新")
                        return 0
                except Exception as exc:
                    log(f"检查推送标记失败，继续执行: {type(exc).__name__} {exc}")

    alerts: list[str] = []
    refresh_ok = True
    if not args.skip_refresh:
        try:
            import panel
            failed = panel.refresh()
            if failed:
                alerts.append(
                    f"部分数据源刷新失败（{'、'.join(failed)}），这几项沿用旧缓存；"
                    "请看下方“数据日期”。")
                log(f"数据刷新部分失败（沿用旧缓存）: {', '.join(failed)}")
            else:
                log("数据刷新完成")
        except Exception as exc:
            refresh_ok = False
            alerts.append(
                f"自动刷新失败（{type(exc).__name__}），本次用缓存数据生成；"
                "数据可能不是今天的，请看下方“数据日期”。")
            log("数据刷新失败:\n" + traceback.format_exc())
    else:
        log("--skip-refresh：跳过数据刷新")

    import panel
    import panel_data
    try:
        # 状态基线等推送成功后再写：推送失败时下次重跑仍能带着“今天的变化”再推一遍，
        # 不会因为基线先推进去而把变化吞掉。
        pan = panel.run(
            no_state=not refresh_ok,
            extra_alerts=alerts,
            state_note="本次未更新状态基线（避免用旧数据误报“状态变化”）；数据恢复后会自动补上。",
            save_state=False,
        )
    except Exception:
        log("面板生成失败:\n" + traceback.format_exc())
        return 1
    log(f"面板已生成: {pan.date.date()} | {pan.headline}")

    # 日历不可用/未覆盖今天时，不能相信 latest_completed_trading_day 算出的 expected，
    # 否则会把四天前的面板当成“最新交易日”推出去。交给 decide_action 用年龄兜底。
    expected = None if cal_unknown else latest_completed_trading_day(now)
    last_panel = last_pushed_panel_date(now)
    action = decide_action(pan.date.date(), expected, last_panel, now, refresh_ok, args.force)
    log(f"决策：{action}（面板 {pan.date.date()} / 应到 {expected} / 上次推送 {last_panel}）")

    if action in ("skip_already", "skip_wait", "skip_expired"):
        log(f"不推送：{action}")
        return 0
    if action in ("fail_refresh", "fail_stale"):
        log(f"不推送，按失败处理：{action}；下一次定时任务会自动重试")
        return 1

    if action == "push_catchup":
        pan.alerts.insert(
            0, f"数据源还没更新到最近交易日 {expected}，本次补发最近一份完整面板（{pan.date.date()}）。")

    if args.no_push:
        panel_data.save_state(pan)
        log("--no-push：未推送飞书")
        return 0

    import push_feishu
    try:
        # 去重键统一用面板数据日期：日历未知时 target 可能是旧日期或 None；
        # --force 时 target 也可能和面板日期不同，混用会让下一次定时任务重发一遍。
        run_key = pan.date.date()
        status = push_feishu.push_panel(pan, force=args.force, fresh=True, run_date=run_key)
    except Exception:
        log("飞书推送异常:\n" + traceback.format_exc())
        return 1
    if status == "failed":
        log("飞书推送失败，未写“已推送”标记；下一次定时任务会自动重试")
        return 1
    if status == "skipped":
        log("今天已推送过，跳过重复发送")
        return 0
    panel_data.save_state(pan)
    log("飞书推送完成")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        # 兜底：连 main 内部都没包住的异常也要进日志，不能只丢在控制台
        log("未捕获异常:\n" + traceback.format_exc())
        raise SystemExit(1)
