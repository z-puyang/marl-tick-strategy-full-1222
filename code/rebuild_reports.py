# # # -*- coding: utf-8 -*-
# # """
# # rebuild_reports.py
# # --------------------------------
# # 仅重建分布统计（不重跑日切片计算）。

# # 输入：
# #     dst/reports/daily_stats_*.parquet
# # 输出：
# #     dst/reports/trend_dist_overall.parquet
# #     dst/reports/trend_dist_by_symbol.parquet
# #     dst/reports/liquidity_dist_overall.parquet
# #     dst/reports/liquidity_dist_by_symbol.parquet
# #     dst/reports/marketstate_dist_overall.parquet
# #     dst/reports/marketstate_dist_by_symbol.parquet
# # """

# # import os
# # import argparse
# # import logging
# # import pandas as pd


# # # -------------------------
# # # 日志模块（直接复用 make_daily_slices）
# # # -------------------------
# # def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
# #     os.makedirs(out_root, exist_ok=True)
# #     log_path = os.path.join(out_root, "slice17.log")

# #     logger = logging.getLogger("rebuild_reports")
# #     logger.handlers.clear()
# #     logger.setLevel(getattr(logging, level.upper(), logging.INFO))

# #     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
# #     sh = logging.StreamHandler()
# #     sh.setFormatter(fmt)
# #     logger.addHandler(sh)

# #     fh = logging.FileHandler(log_path, encoding="utf-8")
# #     fh.setFormatter(fmt)
# #     logger.addHandler(fh)

# #     logger.info(f"[日志] 输出日志路径：{log_path}")
# #     return logger


# # # -------------------------
# # # 汇总逻辑（从 make_daily_slices 复用）
# # # -------------------------
# # def _atomic_write_parquet(df: pd.DataFrame, final_path: str):
# #     """安全写出 parquet 文件（带 .part 临时文件）"""
# #     os.makedirs(os.path.dirname(final_path), exist_ok=True)
# #     tmp_path = final_path + ".part"
# #     df.to_parquet(tmp_path, index=False)
# #     os.replace(tmp_path, final_path)


# # def _list_symbol_reports(report_dir: str):
# #     """列出所有 daily_stats_*.parquet"""
# #     files = []
# #     if not os.path.isdir(report_dir):
# #         return files
# #     for fn in os.listdir(report_dir):
# #         if fn.lower().startswith("daily_stats_") and fn.lower().endswith(".parquet"):
# #             files.append(os.path.join(report_dir, fn))
# #     return sorted(files)


# # def _concat_reports(report_files):
# #     """合并所有日报"""
# #     dfs = [pd.read_parquet(p) for p in report_files]
# #     if not dfs:
# #         return pd.DataFrame(columns=[
# #             "Symbol","TradingDate","DayRet","RealizedVol","SNR",
# #             "TrendRegime","LiquidityRegime","MarketState"
# #         ])
# #     return pd.concat(dfs, ignore_index=True)


# # def _dist_overall(df: pd.DataFrame, col: str):
# #     """总体分布"""
# #     ct = df[col].value_counts(dropna=False).rename_axis(col).reset_index(name="Count")
# #     total = ct["Count"].sum()
# #     ct["Ratio"] = ct["Count"] / (total if total else 1)
# #     return ct


# # def _dist_by_symbol(df: pd.DataFrame, col: str):
# #     """分个股分布"""
# #     ct = df.groupby(["Symbol", col]).size().reset_index(name="Count")
# #     totals = ct.groupby("Symbol")["Count"].transform("sum")
# #     ct["Ratio"] = ct["Count"] / totals.replace(0, 1)
# #     return ct


# # def finalize_distribution_reports(out_root: str, logger: logging.Logger):
# #     """核心汇总函数"""
# #     rpt_dir = os.path.join(out_root, "reports")
# #     files = _list_symbol_reports(rpt_dir)
# #     if not files:
# #         logger.warning("[汇总] 未找到 daily_stats_*.parquet，退出。")
# #         return

# #     df = _concat_reports(files)
# #     if df.empty:
# #         logger.warning("[汇总] 报表为空，跳过分布汇总。")
# #         return

# #     # 必要列检查
# #     for col in ["Symbol","TradingDate","TrendRegime","LiquidityRegime","MarketState"]:
# #         if col not in df.columns:
# #             logger.warning(f"[汇总] 缺少列 {col}，退出。")
# #             return

# #     logger.info(f"[汇总] 已读取 {len(df)} 条日报记录，开始计算分布...")

# #     # 各类分布
# #     trend_overall = _dist_overall(df, "TrendRegime")
# #     trend_by_symbol = _dist_by_symbol(df, "TrendRegime")

# #     liq_overall = _dist_overall(df, "LiquidityRegime")
# #     liq_by_symbol = _dist_by_symbol(df, "LiquidityRegime")

# #     ms_overall = _dist_overall(df, "MarketState")
# #     ms_by_symbol = _dist_by_symbol(df, "MarketState")

# #     # 输出路径
# #     _atomic_write_parquet(trend_overall, os.path.join(rpt_dir, "trend_dist_overall.parquet"))
# #     _atomic_write_parquet(trend_by_symbol, os.path.join(rpt_dir, "trend_dist_by_symbol.parquet"))
# #     _atomic_write_parquet(liq_overall, os.path.join(rpt_dir, "liquidity_dist_overall.parquet"))
# #     _atomic_write_parquet(liq_by_symbol, os.path.join(rpt_dir, "liquidity_dist_by_symbol.parquet"))
# #     _atomic_write_parquet(ms_overall, os.path.join(rpt_dir, "marketstate_dist_overall.parquet"))
# #     _atomic_write_parquet(ms_by_symbol, os.path.join(rpt_dir, "marketstate_dist_by_symbol.parquet"))

# #     logger.info("[完成] 已重新生成 trend/liquidity/marketstate 分布文件。")


# # # -------------------------
# # # CLI 主入口
# # # -------------------------
# # def main():
# #     ap = argparse.ArgumentParser(description="仅重建分布统计，不重算日数据。")
# #     ap.add_argument("--dst", required=True, help="dailySlices 输出根目录（包含 reports/）")
# #     ap.add_argument("--log_level", default="INFO", help="日志等级")
# #     args = ap.parse_args()

# #     out_root = args.dst
# #     logger = setup_logger(out_root, args.log_level)
# #     finalize_distribution_reports(out_root, logger)


# # if __name__ == "__main__":
# #     main()






# # -*- coding: utf-8 -*-
# """
# rebuild_reports.py
# --------------------------------
# 仅重建分布统计（不重跑日切片计算）。

# 输入：
#     --src 目录中应存在 reports/daily_stats_*.parquet 文件
# 输出：
#     --dst 目录中将生成六个汇总分布文件：
#         trend/liquidity/marketstate (overall/by_symbol)
# """

# import os
# import argparse
# import logging
# import pandas as pd


# # -------------------------
# # 日志模块（复用 make_daily_slices 风格）
# # -------------------------
# def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
#     os.makedirs(out_root, exist_ok=True)
#     log_path = os.path.join(out_root, "rebuild_reports.log")

#     logger = logging.getLogger("rebuild_reports")
#     logger.handlers.clear()
#     logger.setLevel(getattr(logging, level.upper(), logging.INFO))

#     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

#     sh = logging.StreamHandler()
#     sh.setFormatter(fmt)
#     logger.addHandler(sh)

#     fh = logging.FileHandler(log_path, encoding="utf-8")
#     fh.setFormatter(fmt)
#     logger.addHandler(fh)

#     logger.info(f"[日志] 输出日志文件路径：{log_path}")
#     return logger


# # -------------------------
# # 工具函数
# # -------------------------
# def _atomic_write_parquet(df: pd.DataFrame, final_path: str):
#     """安全写出 parquet 文件（.part 临时写入）"""
#     os.makedirs(os.path.dirname(final_path), exist_ok=True)
#     tmp_path = final_path + ".part"
#     df.to_parquet(tmp_path, index=False)
#     os.replace(tmp_path, final_path)


# def _list_symbol_reports(report_dir: str):
#     """列出所有 daily_stats_*.parquet"""
#     if not os.path.isdir(report_dir):
#         return []
#     return sorted([
#         os.path.join(report_dir, fn)
#         for fn in os.listdir(report_dir)
#         if fn.lower().startswith("daily_stats_") and fn.lower().endswith(".parquet")
#     ])


# def _concat_reports(report_files):
#     """合并日报"""
#     dfs = [pd.read_parquet(p) for p in report_files]
#     if not dfs:
#         return pd.DataFrame(columns=[
#             "Symbol", "TradingDate", "DayRet", "RealizedVol", "SNR",
#             "TrendRegime", "LiquidityRegime", "MarketState"
#         ])
#     return pd.concat(dfs, ignore_index=True)


# def _dist_overall(df: pd.DataFrame, col: str):
#     ct = df[col].value_counts(dropna=False).rename_axis(col).reset_index(name="Count")
#     total = ct["Count"].sum()
#     ct["Ratio"] = ct["Count"] / (total if total else 1)
#     return ct


# def _dist_by_symbol(df: pd.DataFrame, col: str):
#     ct = df.groupby(["Symbol", col]).size().reset_index(name="Count")
#     totals = ct.groupby("Symbol")["Count"].transform("sum")
#     ct["Ratio"] = ct["Count"] / totals.replace(0, 1)
#     return ct


# # -------------------------
# # 主汇总函数
# # -------------------------
# def rebuild_distribution_reports(src_root: str, dst_root: str, logger: logging.Logger):
#     src_reports = os.path.join(src_root, "reports")
#     files = _list_symbol_reports(src_reports)
#     if not files:
#         logger.error(f"[汇总] 未在 {src_reports} 找到任何 daily_stats_*.parquet 文件。")
#         return

#     df = _concat_reports(files)
#     if df.empty:
#         logger.warning("[汇总] 报表为空，跳过分布汇总。")
#         return

#     for col in ["Symbol", "TradingDate", "TrendRegime", "LiquidityRegime", "MarketState"]:
#         if col not in df.columns:
#             logger.warning(f"[汇总] 缺少列 {col}，退出。")
#             return

#     logger.info(f"[汇总] 共加载 {len(df):,} 条日报记录，开始计算分布...")

#     # 分布计算
#     trend_overall = _dist_overall(df, "TrendRegime")
#     trend_by_symbol = _dist_by_symbol(df, "TrendRegime")

#     liq_overall = _dist_overall(df, "LiquidityRegime")
#     liq_by_symbol = _dist_by_symbol(df, "LiquidityRegime")

#     ms_overall = _dist_overall(df, "MarketState")
#     ms_by_symbol = _dist_by_symbol(df, "MarketState")

#     # 输出路径
#     _atomic_write_parquet(trend_overall, os.path.join(dst_root, "trend_dist_overall.parquet"))
#     _atomic_write_parquet(trend_by_symbol, os.path.join(dst_root, "trend_dist_by_symbol.parquet"))
#     _atomic_write_parquet(liq_overall, os.path.join(dst_root, "liquidity_dist_overall.parquet"))
#     _atomic_write_parquet(liq_by_symbol, os.path.join(dst_root, "liquidity_dist_by_symbol.parquet"))
#     _atomic_write_parquet(ms_overall, os.path.join(dst_root, "marketstate_dist_overall.parquet"))
#     _atomic_write_parquet(ms_by_symbol, os.path.join(dst_root, "marketstate_dist_by_symbol.parquet"))

#     logger.info(f"[完成] 已将分布汇总写入：{dst_root}")


# # -------------------------
# # CLI
# # -------------------------
# def main():
#     ap = argparse.ArgumentParser(description="仅重建分布统计，不重算日数据。")
#     ap.add_argument("--src", required=True, help="源目录（包含 reports/daily_stats_*.parquet）")
#     ap.add_argument("--dst", required=True, help="输出目录（生成新的分布统计文件）")
#     ap.add_argument("--log_level", default="INFO")
#     args = ap.parse_args()

#     logger = setup_logger(args.dst, args.log_level)
#     rebuild_distribution_reports(args.src, args.dst, logger)


# if __name__ == "__main__":
#     main()











# -*- coding: utf-8 -*-
"""
rebuild_reports.py
--------------------------------
仅重建分布统计（不重跑日切片计算）。
输入：
    --src 目录中应存在 reports/daily_stats_*.parquet 文件
输出：
    --dst 目录中生成六个汇总分布 CSV：
        trend/liquidity/marketstate (overall/by_symbol)
"""

import os
import argparse
import logging
import pandas as pd


# -------------------------
# 日志模块（与 make_daily_slices 一致）
# -------------------------
def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
    os.makedirs(out_root, exist_ok=True)
    log_path = os.path.join(out_root, "rebuild_reports.log")

    logger = logging.getLogger("rebuild_reports")
    logger.handlers.clear()
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    logger.info(f"[日志] 输出日志文件路径：{log_path}")
    return logger


# -------------------------
# 工具函数
# -------------------------
def _list_symbol_reports(report_dir: str):
    """列出所有 daily_stats_*.parquet"""
    if not os.path.isdir(report_dir):
        return []
    return sorted([
        os.path.join(report_dir, fn)
        for fn in os.listdir(report_dir)
        if fn.lower().startswith("daily_stats_") and fn.lower().endswith(".parquet")
    ])


def _concat_reports(report_files):
    """合并日报"""
    dfs = [pd.read_parquet(p) for p in report_files]
    if not dfs:
        return pd.DataFrame(columns=[
            "Symbol", "TradingDate", "DayRet", "RealizedVol", "SNR",
            "TrendRegime", "LiquidityRegime", "MarketState"
        ])
    return pd.concat(dfs, ignore_index=True)


def _dist_overall(df: pd.DataFrame, col: str):
    ct = df[col].value_counts(dropna=False).rename_axis(col).reset_index(name="Count")
    total = ct["Count"].sum()
    ct["Ratio"] = ct["Count"] / (total if total else 1)
    return ct


def _dist_by_symbol(df: pd.DataFrame, col: str):
    ct = df.groupby(["Symbol", col]).size().reset_index(name="Count")
    totals = ct.groupby("Symbol")["Count"].transform("sum")
    ct["Ratio"] = ct["Count"] / totals.replace(0, 1)
    return ct


# -------------------------
# 主汇总函数（仅写 CSV）
# -------------------------
def rebuild_distribution_reports(src_root: str, dst_root: str, logger: logging.Logger):
    src_reports = os.path.join(src_root, "reports")
    files = _list_symbol_reports(src_reports)
    if not files:
        logger.error(f"[汇总] 未在 {src_reports} 找到任何 daily_stats_*.parquet 文件。")
        return

    df = _concat_reports(files)
    if df.empty:
        logger.warning("[汇总] 报表为空，跳过分布汇总。")
        return

    for col in ["Symbol", "TradingDate", "TrendRegime", "LiquidityRegime", "MarketState"]:
        if col not in df.columns:
            logger.warning(f"[汇总] 缺少列 {col}，退出。")
            return

    logger.info(f"[汇总] 共加载 {len(df):,} 条日报记录，开始计算分布...")

    # 各类分布
    trend_overall = _dist_overall(df, "TrendRegime")
    trend_by_symbol = _dist_by_symbol(df, "TrendRegime")

    liq_overall = _dist_overall(df, "LiquidityRegime")
    liq_by_symbol = _dist_by_symbol(df, "LiquidityRegime")

    ms_overall = _dist_overall(df, "MarketState")
    ms_by_symbol = _dist_by_symbol(df, "MarketState")

    os.makedirs(dst_root, exist_ok=True)

    trend_overall.to_csv(os.path.join(dst_root, "trend_dist_overall.csv"), index=False)
    trend_by_symbol.to_csv(os.path.join(dst_root, "trend_dist_by_symbol.csv"), index=False)
    liq_overall.to_csv(os.path.join(dst_root, "liquidity_dist_overall.csv"), index=False)
    liq_by_symbol.to_csv(os.path.join(dst_root, "liquidity_dist_by_symbol.csv"), index=False)
    ms_overall.to_csv(os.path.join(dst_root, "marketstate_dist_overall.csv"), index=False)
    ms_by_symbol.to_csv(os.path.join(dst_root, "marketstate_dist_by_symbol.csv"), index=False)

    logger.info(f"[完成] 已将分布汇总 CSV 写入：{dst_root}")


# -------------------------
# CLI
# -------------------------
def main():
    ap = argparse.ArgumentParser(description="仅重建分布统计（CSV 版，不重算日数据）。")
    ap.add_argument("--src", required=True, help="源目录（包含 reports/daily_stats_*.parquet）")
    ap.add_argument("--dst", required=True, help="输出目录（生成新的分布 CSV）")
    ap.add_argument("--log_level", default="INFO")
    args = ap.parse_args()

    logger = setup_logger(args.dst, args.log_level)
    rebuild_distribution_reports(args.src, args.dst, logger)


if __name__ == "__main__":
    main()