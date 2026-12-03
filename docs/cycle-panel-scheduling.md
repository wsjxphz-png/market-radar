# A股周期面板的定时调度

## 问题

GitHub Actions 的 `schedule` 只是“尽力而为”：本仓库实测晚 5~22 小时。
19:00 的班次可能次日 04:00 才跑，也可能次日 16:39 才跑。对“收盘后当天送达”的
面板来说，单班次不可靠。

## 现在仓库里做了什么

1. **多班次**：`cycle-panel.yml` 在北京时间 17:00-21:30 每 30 分钟跑一班。
   数据发布后第一班推送，后面的班次看到“已推送”标记直接跳过（约 27 秒）。
2. **只推最新完整面板**：`run_daily.py` 的数据没更新到今天时：
   - 当天收盘后（数据源还没发布）→ 跳过，不推旧面板、不发失败通知；
   - 次日凌晨数据已更新 → 正常推，晚到但数据完整；
   - 数据源比预期晚一天 → 48 小时内补发最近一份完整面板，只发一次；
   - 同一份已推过 → 静默跳过。
3. **通知去重**：失败通知的 uuid 不再包含 run id，同一状态的重试班次只发一条。

这套组合能把“当天送达”的概率大幅提高，但**不能保证**：如果 GitHub 把所有班次
都延迟到次日 00:00 之后，面板仍会晚到（数据是完整的，不会推旧数据）。

## 要“保证当天送达”的唯一办法

用一个外部定时器，在北京时间 17:10 调 GitHub 的 `workflow_dispatch`：

```bash
curl -X POST \
  -H "Authorization: Bearer <FINE_GRAINED_PAT>" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/wsjxphz-png/market-radar/actions/workflows/cycle-panel.yml/dispatches \
  -d '{"ref":"main"}'
```

- PAT 用 fine-grained token，只给这个仓库的 **Actions: write** 权限。
- 定时器可以用 cron-job.org、Cloudflare Worker Cron、或任何一台常开机器。
- PAT 存在定时器服务的加密变量里，不要写进仓库。
- 外部定时器只负责“叫醒”，推不推、推哪天仍由 `run_daily.py` 判断；重复触发会被
  推送标记挡住。

## 验证

- 手动触发：`gh workflow run cycle-panel.yml --repo wsjxphz-png/market-radar`
- 看最近运行：`gh run list --workflow cycle-panel.yml --repo wsjxphz-png/market-radar`
- 看日志里的“决策：push_fresh / skip_wait / skip_already / push_catchup / fail_stale”。
