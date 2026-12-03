#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""删除历史遗留、生产代码不再读取的缓存文件。

只删显式清单里的文件；清单外的文件一律保留。
每次定时任务在刷新前跑一次，避免旧缓存被 actions/cache 一代代带下去。
清单依据：全仓库检索确认这些文件不被 build_signals / panel_data / panel 读取，
只有 probe_data.py / prepare_from_probe.py 这类一次性研究脚本引用。
"""
from __future__ import annotations

from pathlib import Path

CACHE = Path(__file__).parent / "cache"

UNUSED = [
    "all_a_pb.csv",
    "bond_cn_us.csv",
    "high_low_all.csv",
    "index_cyb_em.csv",
    "index_hs300_em.csv",
    "index_sse_em.csv",
    "index_zz1000_em.csv",
    "index_zz500_em.csv",
    "margin_sh.csv",
    "margin_sz.csv",
    "new_funds.csv",
    "new_funds_em.csv",
    "pe_cyb50_lg.csv",
    "pe_hs300_lg.csv",
    "pe_zz1000_lg.csv",
    "pe_zz500_lg.csv",
    "qvix_300etf.csv",
    "shibor_all.csv",
]


def main() -> int:
    removed = []
    for name in UNUSED:
        p = CACHE / name
        if p.is_file():
            p.unlink()
            removed.append(name)
    print(f"cleaned {len(removed)} unused cache files")
    for name in removed:
        print("  -", name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
