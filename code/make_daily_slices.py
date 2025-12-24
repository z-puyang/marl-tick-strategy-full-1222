# # # # # -*- coding: utf-8 -*-
# # # # """
# # # # make_daily_slices.py
# # # # 将 state17 秒级特征按天拆分，并打上市场状态标签；同时输出 CSV 与 Parquet。
# # # #
# # # # 输入可以是：
# # # #   1) 单文件：--src path/to/000001_state17_1s.parquet 或 .csv
# # # #   2) 目录：--src_dir output1/  (脚本会自动匹配 *_state17_*.parquet/csv)
# # # #
# # # # 输出结构：
# # # #   dst/
# # # #     {Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.parquet
# # # #     {Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.csv
# # # #     reports/daily_stats_{Symbol}.csv  (追加写入)
# # # # """
# # # #
# # # # import os
# # # # import sys
# # # # import argparse
# # # # import logging
# # # # from typing import Optional, List, Tuple
# # # #
# # # # import numpy as np
# # # # import pandas as pd
# # # #
# # # #
# # # # # -------------------------
# # # # # 日志
# # # # # -------------------------
# # # # def setup_logger(log_file: Optional[str], level: str = "INFO") -> logging.Logger:
# # # #     logger = logging.getLogger("slice17")
# # # #     logger.handlers.clear()
# # # #     logger.setLevel(getattr(logging, level.upper(), logging.INFO))
# # # #
# # # #     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
# # # #
# # # #     sh = logging.StreamHandler(sys.stdout)
# # # #     sh.setFormatter(fmt)
# # # #     logger.addHandler(sh)
# # # #
# # # #     if log_file:
# # # #         os.makedirs(os.path.dirname(log_file), exist_ok=True)
# # # #         fh = logging.FileHandler(log_file, encoding="utf-8")
# # # #         fh.setFormatter(fmt)
# # # #         logger.addHandler(fh)
# # # #
# # # #     return logger
# # # #
# # # #
# # # # # -------------------------
# # # # # 读取工具
# # # # # -------------------------
# # # # def _read_any(path: str, logger: logging.Logger) -> pd.DataFrame:
# # # #     ext = os.path.splitext(path)[1].lower()
# # # #     if ext == ".parquet":
# # # #         df = pd.read_parquet(path)
# # # #     elif ext == ".csv":
# # # #         df = pd.read_csv(path)
# # # #     else:
# # # #         raise ValueError(f"不支持的文件类型: {path}")
# # # #     # 规范列
# # # #     if "DateTime" not in df.columns:
# # # #         raise ValueError(f"{path} 缺少 DateTime 列")
# # # #     if "Symbol" not in df.columns:
# # # #         raise ValueError(f"{path} 缺少 Symbol 列")
# # # #     df["DateTime"] = pd.to_datetime(df["DateTime"])
# # # #     # 关键特征若不存在，置为 NaN（便于标签计算）
# # # #     for c in ["MidPrice", "Return1s", "SpreadCostRatio", "DepthBid_1_5", "DepthAsk_1_5"]:
# # # #         if c not in df.columns:
# # # #             logger.warning(f"{os.path.basename(path)} 缺少列 {c}，将用 NaN 填充，标签可能退化。")
# # # #             df[c] = np.nan
# # # #     return df
# # # #
# # # #
# # # # def _discover_files(src: Optional[str], src_dir: Optional[str]) -> List[str]:
# # # #     files = []
# # # #     if src and os.path.isfile(src):
# # # #         files.append(src)
# # # #     if src_dir and os.path.isdir(src_dir):
# # # #         for fn in os.listdir(src_dir):
# # # #             lower = fn.lower()
# # # #             if lower.endswith(".parquet") or lower.endswith(".csv"):
# # # #                 if "_state17_" in lower:
# # # #                     files.append(os.path.join(src_dir, fn))
# # # #     return sorted(files)
# # # #
# # # #
# # # # # -------------------------
# # # # # 标签计算
# # # # # -------------------------
# # # # def compute_daily_labels(
# # # #     g: pd.DataFrame,
# # # #     trend_snr_hi: float,
# # # #     sc_liq_th: float,
# # # #     sc_illiq_th: float,
# # # #     depth_liq_th: float,
# # # #     depth_illiq_th: float,
# # # # ) -> Tuple[float, float, float, str, str, str]:
# # # #     """输入为某个 symbol 在某一天的所有秒级行，返回日指标与标签"""
# # # #     g = g.sort_values("DateTime")
# # # #     # MidPrice 退化处理
# # # #     mid = g["MidPrice"].astype("float64")
# # # #     if mid.notna().sum() >= 2:
# # # #         day_ret = float(mid.iloc[-1] / mid.iloc[0] - 1.0)
# # # #     else:
# # # #         day_ret = 0.0
# # # #
# # # #     ret1s = g["Return1s"].astype("float64")
# # # #     rv = float(np.sqrt(np.nansum(np.square(ret1s.to_numpy(dtype="float64", copy=False)))))  # realized vol
# # # #     snr = float(abs(day_ret) / (rv + 1e-12))
# # # #
# # # #     # 趋势标签
# # # #     if snr >= trend_snr_hi and day_ret > 0:
# # # #         trend = "trend_up"
# # # #     elif snr >= trend_snr_hi and day_ret < 0:
# # # #         trend = "trend_down"
# # # #     else:
# # # #         trend = "range"
# # # #
# # # #     # 流动性标签
# # # #     sc = float(np.nanmean(g["SpreadCostRatio"]))
# # # #     depth = float(np.nanmean(g["DepthBid_1_5"] + g["DepthAsk_1_5"]))
# # # #
# # # #     if (sc <= sc_liq_th) and (depth >= depth_liq_th):
# # # #         liq = "liquid"
# # # #     elif (sc >= sc_illiq_th) or (depth <= depth_illiq_th):
# # # #         liq = "illiquid"
# # # #     else:
# # # #         liq = "normal"
# # # #
# # # #     market_state = f"{trend}|{liq}"
# # # #     return day_ret, rv, snr, trend, liq, market_state
# # # #
# # # #
# # # # # -------------------------
# # # # # 保存
# # # # # -------------------------
# # # # def save_daily(
# # # #     g: pd.DataFrame,
# # # #     symbol: str,
# # # #     ymd: str,
# # # #     out_root: str,
# # # #     day_ret: float,
# # # #     rv: float,
# # # #     snr: float,
# # # #     trend: str,
# # # #     liq: str,
# # # #     market_state: str,
# # # #     logger: logging.Logger,
# # # # ) -> None:
# # # #     out_dir = os.path.join(out_root, symbol, ymd)
# # # #     os.makedirs(out_dir, exist_ok=True)
# # # #
# # # #     g = g.copy()
# # # #     g["TradingDate"] = ymd
# # # #     g["DayRet"] = day_ret
# # # #     g["RealizedVol"] = rv
# # # #     g["SNR"] = snr
# # # #     g["TrendRegime"] = trend
# # # #     g["LiquidityRegime"] = liq
# # # #     g["MarketState"] = market_state
# # # #
# # # #     # 排序和列顺序尽量保持原样，新增列放最后
# # # #     new_cols = ["TradingDate", "DayRet", "RealizedVol", "SNR", "TrendRegime", "LiquidityRegime", "MarketState"]
# # # #     cols = list(g.columns)
# # # #     for c in new_cols:
# # # #         if c in cols:
# # # #             cols.remove(c)
# # # #     cols = cols + new_cols
# # # #     g = g[cols]
# # # #
# # # #     base = f"{symbol}_{ymd}_state17_1s"
# # # #     pq_path = os.path.join(out_dir, base + ".parquet")
# # # #     csv_path = os.path.join(out_dir, base + ".csv")
# # # #
# # # #     # 写 parquet
# # # #     pq_ok = False
# # # #     try:
# # # #         import pyarrow  # noqa: F401
# # # #         g.to_parquet(pq_path, index=False)
# # # #         pq_ok = True
# # # #     except Exception as e:
# # # #         logger.warning(f"[写入] Parquet 失败，改写 CSV：{e}")
# # # #
# # # #     # 一定写 CSV
# # # #     g.to_csv(csv_path, index=False)
# # # #
# # # #     logger.info(f"[保存] {symbol} {ymd} → CSV: {csv_path}" + (f"；Parquet: {pq_path}" if pq_ok else ""))
# # # #
# # # #
# # # # def append_daily_report(
# # # #     out_root: str,
# # # #     symbol: str,
# # # #     ymd: str,
# # # #     day_ret: float,
# # # #     rv: float,
# # # #     snr: float,
# # # #     trend: str,
# # # #     liq: str,
# # # #     market_state: str,
# # # # ) -> None:
# # # #     rpt_dir = os.path.join(out_root, "reports")
# # # #     os.makedirs(rpt_dir, exist_ok=True)
# # # #     rpt_path = os.path.join(rpt_dir, f"daily_stats_{symbol}.csv")
# # # #
# # # #     row = {
# # # #         "Symbol": symbol,
# # # #         "TradingDate": ymd,
# # # #         "DayRet": day_ret,
# # # #         "RealizedVol": rv,
# # # #         "SNR": snr,
# # # #         "TrendRegime": trend,
# # # #         "LiquidityRegime": liq,
# # # #         "MarketState": market_state,
# # # #     }
# # # #     df = pd.DataFrame([row])
# # # #     header = not os.path.exists(rpt_path)
# # # #     df.to_csv(rpt_path, mode="a", header=header, index=False)
# # # #
# # # #
# # # # # -------------------------
# # # # # 主流程
# # # # # -------------------------
# # # # def process_file(
# # # #     path: str,
# # # #     out_root: str,
# # # #     trend_snr_hi: float,
# # # #     sc_liq_th: float,
# # # #     sc_illiq_th: float,
# # # #     depth_liq_th: float,
# # # #     depth_illiq_th: float,
# # # #     logger: logging.Logger,
# # # # ) -> None:
# # # #     df = _read_any(path, logger)
# # # #     # 规整
# # # #     df = df.sort_values(["Symbol", "DateTime"])
# # # #     df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")
# # # #
# # # #     symbol = str(df["Symbol"].iloc[0])
# # # #
# # # #     # 按日处理
# # # #     for ymd, g in df.groupby("TradingDate", sort=True):
# # # #         day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(
# # # #             g, trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th
# # # #         )
# # # #         save_daily(
# # # #             g, symbol, ymd, out_root,
# # # #             day_ret, rv, snr, trend, liq, market_state, logger
# # # #         )
# # # #         append_daily_report(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state)
# # # #
# # # #
# # # # def main():
# # # #     ap = argparse.ArgumentParser()
# # # #     src_group = ap.add_mutually_exclusive_group(required=True)
# # # #     src_group.add_argument("--src", help="单个 state17 文件路径（.parquet 或 .csv）")
# # # #     src_group.add_argument("--src_dir", help="包含 *_state17_*.parquet/csv 的目录")
# # # #
# # # #     ap.add_argument("--dst", required=True, help="输出根目录")
# # # #     ap.add_argument("--log_file", default=None)
# # # #     ap.add_argument("--log_level", default="INFO")
# # # #
# # # #     # 趋势与流动性阈值（可按品种调参）
# # # #     ap.add_argument("--trend_snr_hi", type=float, default=2.0,
# # # #                     help="趋势判断的日信噪比阈值，≥ 则判定为趋势")
# # # #     ap.add_argument("--sc_liq_th", type=float, default=6e-4,
# # # #                     help="日均价差成本比阈值，≤ 判定为流动性良好")
# # # #     ap.add_argument("--sc_illiq_th", type=float, default=1.5e-3,
# # # #                     help="日均价差成本比阈值，≥ 判定为流动性较差")
# # # #     ap.add_argument("--depth_liq_th", type=float, default=2e6,
# # # #                     help="日均总深度阈值，≥ 判定为流动性良好")
# # # #     ap.add_argument("--depth_illiq_th", type=float, default=5e5,
# # # #                     help="日均总深度阈值，≤ 判定为流动性较差")
# # # #
# # # #     args = ap.parse_args()
# # # #     logger = setup_logger(args.log_file, args.log_level)
# # # #
# # # #     files = _discover_files(args.src, args.src_dir)
# # # #     if not files:
# # # #         logger.error("未找到任何输入文件")
# # # #         sys.exit(1)
# # # #
# # # #     logger.info(f"待处理文件数：{len(files)}")
# # # #     os.makedirs(args.dst, exist_ok=True)
# # # #
# # # #     for p in files:
# # # #         logger.info(f"[开始] {p}")
# # # #         try:
# # # #             process_file(
# # # #                 path=p,
# # # #                 out_root=args.dst,
# # # #                 trend_snr_hi=args.trend_snr_hi,
# # # #                 sc_liq_th=args.sc_liq_th,
# # # #                 sc_illiq_th=args.sc_illiq_th,
# # # #                 depth_liq_th=args.depth_liq_th,
# # # #                 depth_illiq_th=args.depth_illiq_th,
# # # #                 logger=logger,
# # # #             )
# # # #             logger.info(f"[完成] {p}")
# # # #         except Exception as e:
# # # #             logger.exception(f"[失败] {p}: {e}")
# # # #
# # # #
# # # # if __name__ == "__main__":
# # # #     main()
# # #
# # #
# # #
# # #
# # #
# # #
# # # # -*- coding: utf-8 -*-
# # # """
# # # make_daily_slices.py
# # # 将 state17 秒级特征按天拆分，并打上市场状态标签；同时输出 CSV 与 Parquet。
# # #
# # # 输入：
# # #   目录：--src_dir output1/  (脚本自动匹配 *_state17_*.parquet)
# # #
# # # 输出结构：
# # #   dst/
# # #     {Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.parquet
# # #     {Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.csv
# # #     reports/daily_stats_{Symbol}.csv  (追加写入)
# # #     slice17.log  (固定日志文件)
# # # """
# # #
# # # import os
# # # import sys
# # # import argparse
# # # import logging
# # # from typing import Optional, List, Tuple
# # #
# # # import numpy as np
# # # import pandas as pd
# # #
# # #
# # # # -------------------------
# # # # 日志：固定输出到 out_dir/slice17.log
# # # # -------------------------
# # # def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
# # #     os.makedirs(out_root, exist_ok=True)
# # #     log_path = os.path.join(out_root, "slice17.log")
# # #
# # #     logger = logging.getLogger("slice17")
# # #     logger.handlers.clear()
# # #     logger.setLevel(getattr(logging, level.upper(), logging.INFO))
# # #
# # #     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
# # #
# # #     sh = logging.StreamHandler(sys.stdout)
# # #     sh.setFormatter(fmt)
# # #     logger.addHandler(sh)
# # #
# # #     fh = logging.FileHandler(log_path, encoding="utf-8")
# # #     fh.setFormatter(fmt)
# # #     logger.addHandler(fh)
# # #
# # #     logger.info(f"[日志] 输出日志文件路径：{log_path}")
# # #     return logger
# # #
# # #
# # # # -------------------------
# # # # 读取 parquet
# # # # -------------------------
# # # def _read_parquet(path: str, logger: logging.Logger) -> pd.DataFrame:
# # #     df = pd.read_parquet(path)
# # #     if "DateTime" not in df.columns:
# # #         raise ValueError(f"{path} 缺少 DateTime 列")
# # #     if "Symbol" not in df.columns:
# # #         raise ValueError(f"{path} 缺少 Symbol 列")
# # #     df["DateTime"] = pd.to_datetime(df["DateTime"])
# # #     # 关键特征缺失补 NaN
# # #     for c in ["MidPrice", "Return1s", "SpreadCostRatio", "DepthBid_1_5", "DepthAsk_1_5"]:
# # #         if c not in df.columns:
# # #             logger.warning(f"{os.path.basename(path)} 缺少列 {c}，用 NaN 填充。")
# # #             df[c] = np.nan
# # #     return df
# # #
# # #
# # # # -------------------------
# # # # 仅发现 parquet 文件
# # # # -------------------------
# # # def _discover_parquet_files(src_dir: str) -> List[str]:
# # #     files = []
# # #     if not os.path.isdir(src_dir):
# # #         return files
# # #     for fn in os.listdir(src_dir):
# # #         if fn.lower().endswith(".parquet") and "_state17_" in fn.lower():
# # #             files.append(os.path.join(src_dir, fn))
# # #     return sorted(files)
# # #
# # #
# # # # -------------------------
# # # # 标签计算
# # # # -------------------------
# # # def compute_daily_labels(
# # #     g: pd.DataFrame,
# # #     trend_snr_hi: float,
# # #     sc_liq_th: float,
# # #     sc_illiq_th: float,
# # #     depth_liq_th: float,
# # #     depth_illiq_th: float,
# # # ) -> Tuple[float, float, float, str, str, str]:
# # #     g = g.sort_values("DateTime")
# # #     mid = g["MidPrice"].astype("float64")
# # #
# # #     if mid.notna().sum() >= 2:
# # #         day_ret = float(mid.iloc[-1] / mid.iloc[0] - 1.0)
# # #     else:
# # #         day_ret = 0.0
# # #
# # #     ret1s = g["Return1s"].astype("float64")
# # #     rv = float(np.sqrt(np.nansum(np.square(ret1s.to_numpy(dtype="float64", copy=False)))))
# # #     snr = float(abs(day_ret) / (rv + 1e-12))
# # #
# # #     if snr >= trend_snr_hi and day_ret > 0:
# # #         trend = "trend_up"
# # #     elif snr >= trend_snr_hi and day_ret < 0:
# # #         trend = "trend_down"
# # #     else:
# # #         trend = "range"
# # #
# # #     sc = float(np.nanmean(g["SpreadCostRatio"]))
# # #     depth = float(np.nanmean(g["DepthBid_1_5"] + g["DepthAsk_1_5"]))
# # #
# # #     if (sc <= sc_liq_th) and (depth >= depth_liq_th):
# # #         liq = "liquid"
# # #     elif (sc >= sc_illiq_th) or (depth <= depth_illiq_th):
# # #         liq = "illiquid"
# # #     else:
# # #         liq = "normal"
# # #
# # #     market_state = f"{trend}|{liq}"
# # #     return day_ret, rv, snr, trend, liq, market_state
# # #
# # #
# # # # -------------------------
# # # # 保存
# # # # -------------------------
# # # def save_daily(
# # #     g: pd.DataFrame,
# # #     symbol: str,
# # #     ymd: str,
# # #     out_root: str,
# # #     day_ret: float,
# # #     rv: float,
# # #     snr: float,
# # #     trend: str,
# # #     liq: str,
# # #     market_state: str,
# # #     logger: logging.Logger,
# # # ) -> None:
# # #     out_dir = os.path.join(out_root, symbol, ymd)
# # #     os.makedirs(out_dir, exist_ok=True)
# # #
# # #     g = g.copy()
# # #     g["TradingDate"] = ymd
# # #     g["DayRet"] = day_ret
# # #     g["RealizedVol"] = rv
# # #     g["SNR"] = snr
# # #     g["TrendRegime"] = trend
# # #     g["LiquidityRegime"] = liq
# # #     g["MarketState"] = market_state
# # #
# # #     new_cols = ["TradingDate", "DayRet", "RealizedVol", "SNR", "TrendRegime", "LiquidityRegime", "MarketState"]
# # #     cols = [c for c in g.columns if c not in new_cols] + new_cols
# # #     g = g[cols]
# # #
# # #     base = f"{symbol}_{ymd}_state17_1s"
# # #     pq_path = os.path.join(out_dir, base + ".parquet")
# # #     csv_path = os.path.join(out_dir, base + ".csv")
# # #
# # #     pq_ok = False
# # #     try:
# # #         import pyarrow  # noqa
# # #         g.to_parquet(pq_path, index=False)
# # #         pq_ok = True
# # #     except Exception as e:
# # #         logger.warning(f"[写入] Parquet 失败，将仅写 CSV：{e}")
# # #
# # #     g.to_csv(csv_path, index=False)
# # #     logger.info(f"[保存] {symbol} {ymd} → CSV: {csv_path}" + (f"；Parquet: {pq_path}" if pq_ok else ""))
# # #
# # #
# # # def append_daily_report(
# # #     out_root: str,
# # #     symbol: str,
# # #     ymd: str,
# # #     day_ret: float,
# # #     rv: float,
# # #     snr: float,
# # #     trend: str,
# # #     liq: str,
# # #     market_state: str,
# # # ) -> None:
# # #     rpt_dir = os.path.join(out_root, "reports")
# # #     os.makedirs(rpt_dir, exist_ok=True)
# # #     rpt_path = os.path.join(rpt_dir, f"daily_stats_{symbol}.csv")
# # #
# # #     row = {
# # #         "Symbol": symbol,
# # #         "TradingDate": ymd,
# # #         "DayRet": day_ret,
# # #         "RealizedVol": rv,
# # #         "SNR": snr,
# # #         "TrendRegime": trend,
# # #         "LiquidityRegime": liq,
# # #         "MarketState": market_state,
# # #     }
# # #     df = pd.DataFrame([row])
# # #     header = not os.path.exists(rpt_path)
# # #     df.to_csv(rpt_path, mode="a", header=header, index=False)
# # #
# # #
# # # # -------------------------
# # # # 主流程
# # # # -------------------------
# # # def process_file(
# # #     path: str,
# # #     out_root: str,
# # #     trend_snr_hi: float,
# # #     sc_liq_th: float,
# # #     sc_illiq_th: float,
# # #     depth_liq_th: float,
# # #     depth_illiq_th: float,
# # #     logger: logging.Logger,
# # # ) -> None:
# # #     df = _read_parquet(path, logger)
# # #     df = df.sort_values(["Symbol", "DateTime"])
# # #     df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")
# # #
# # #     symbol = str(df["Symbol"].iloc[0])
# # #
# # #     for ymd, g in df.groupby("TradingDate", sort=True):
# # #         day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(
# # #             g, trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th
# # #         )
# # #         save_daily(g, symbol, ymd, out_root, day_ret, rv, snr, trend, liq, market_state, logger)
# # #         append_daily_report(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state)
# # #
# # #
# # # def main():
# # #     ap = argparse.ArgumentParser()
# # #     ap.add_argument("--src_dir", required=True, help="包含 *_state17_*.parquet 的目录（仅处理 parquet）")
# # #     ap.add_argument("--dst", required=True, help="输出根目录")
# # #     ap.add_argument("--log_level", default="INFO")
# # #
# # #     # 阈值
# # #     ap.add_argument("--trend_snr_hi", type=float, default=2.0)
# # #     ap.add_argument("--sc_liq_th", type=float, default=6e-4)
# # #     ap.add_argument("--sc_illiq_th", type=float, default=1.5e-3)
# # #     ap.add_argument("--depth_liq_th", type=float, default=2e6)
# # #     ap.add_argument("--depth_illiq_th", type=float, default=5e5)
# # #     args = ap.parse_args()
# # #
# # #     os.makedirs(args.dst, exist_ok=True)
# # #     logger = setup_logger(args.dst, args.log_level)
# # #
# # #     files = _discover_parquet_files(args.src_dir)
# # #     if not files:
# # #         logger.error("未找到任何 parquet 输入文件（匹配 *_state17_*.parquet）")
# # #         sys.exit(1)
# # #
# # #     logger.info(f"待处理文件数：{len(files)}")
# # #     for p in files:
# # #         logger.info(f"[开始] {p}")
# # #         try:
# # #             process_file(
# # #                 path=p,
# # #                 out_root=args.dst,
# # #                 trend_snr_hi=args.trend_snr_hi,
# # #                 sc_liq_th=args.sc_liq_th,
# # #                 sc_illiq_th=args.sc_illiq_th,
# # #                 depth_liq_th=args.depth_liq_th,
# # #                 depth_illiq_th=args.depth_illiq_th,
# # #                 logger=logger,
# # #             )
# # #             logger.info(f"[完成] {p}")
# # #         except Exception as e:
# # #             logger.exception(f"[失败] {p}: {e}")
# # #
# # #
# # # if __name__ == "__main__":
# # #     main()
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
# # # -*- coding: utf-8 -*-
# # import os
# # import sys
# # import argparse
# # import logging
# # from typing import List, Tuple
# #
# # import numpy as np
# # import pandas as pd
# #
# #
# # # -------------------------
# # # 日志：固定输出到 out_dir/slice17.log
# # # -------------------------
# # def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
# #     os.makedirs(out_root, exist_ok=True)
# #     log_path = os.path.join(out_root, "slice17.log")
# #
# #     logger = logging.getLogger("slice17")
# #     logger.handlers.clear()
# #     logger.setLevel(getattr(logging, level.upper(), logging.INFO))
# #
# #     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
# #
# #     sh = logging.StreamHandler(sys.stdout)
# #     sh.setFormatter(fmt)
# #     logger.addHandler(sh)
# #
# #     fh = logging.FileHandler(log_path, encoding="utf-8")
# #     fh.setFormatter(fmt)
# #     logger.addHandler(fh)
# #
# #     logger.info(f"[日志] 输出日志文件路径：{log_path}")
# #     return logger
# #
# #
# # # -------------------------
# # # 读取 parquet
# # # -------------------------
# # def _read_parquet(path: str, logger: logging.Logger) -> pd.DataFrame:
# #     df = pd.read_parquet(path)
# #     if "DateTime" not in df.columns:
# #         raise ValueError(f"{path} 缺少 DateTime 列")
# #     if "Symbol" not in df.columns:
# #         raise ValueError(f"{path} 缺少 Symbol 列")
# #     df["DateTime"] = pd.to_datetime(df["DateTime"])
# #     # 关键特征缺失补 NaN
# #     for c in ["MidPrice", "Return1s", "SpreadCostRatio", "DepthBid_1_5", "DepthAsk_1_5"]:
# #         if c not in df.columns:
# #             logger.warning(f"{os.path.basename(path)} 缺少列 {c}，用 NaN 填充。")
# #             df[c] = np.nan
# #     return df
# #
# #
# # # -------------------------
# # # 仅发现 parquet 文件
# # # -------------------------
# # def _discover_parquet_files(src_dir: str) -> List[str]:
# #     files = []
# #     if not os.path.isdir(src_dir):
# #         return files
# #     for fn in os.listdir(src_dir):
# #         if fn.lower().endswith(".parquet") and "_state17_" in fn.lower():
# #             files.append(os.path.join(src_dir, fn))
# #     return sorted(files)
# #
# #
# # # -------------------------
# # # 标签计算
# # # -------------------------
# # def compute_daily_labels(
# #     g: pd.DataFrame,
# #     trend_snr_hi: float,
# #     sc_liq_th: float,
# #     sc_illiq_th: float,
# #     depth_liq_th: float,
# #     depth_illiq_th: float,
# # ) -> Tuple[float, float, float, str, str, str]:
# #     g = g.sort_values("DateTime")
# #     mid = g["MidPrice"].astype("float64")
# #
# #     if mid.notna().sum() >= 2:
# #         day_ret = float(mid.iloc[-1] / mid.iloc[0] - 1.0)
# #     else:
# #         day_ret = 0.0
# #
# #     ret1s = g["Return1s"].astype("float64")
# #     rv = float(np.sqrt(np.nansum(np.square(ret1s.to_numpy(dtype="float64", copy=False)))))
# #     snr = float(abs(day_ret) / (rv + 1e-12))
# #
# #     if snr >= trend_snr_hi and day_ret > 0:
# #         trend = "trend_up"
# #     elif snr >= trend_snr_hi and day_ret < 0:
# #         trend = "trend_down"
# #     else:
# #         trend = "range"
# #
# #     sc = float(np.nanmean(g["SpreadCostRatio"]))
# #     depth = float(np.nanmean(g["DepthBid_1_5"] + g["DepthAsk_1_5"]))
# #
# #     if (sc <= sc_liq_th) and (depth >= depth_liq_th):
# #         liq = "liquid"
# #     elif (sc >= sc_illiq_th) or (depth <= depth_illiq_th):
# #         liq = "illiquid"
# #     else:
# #         liq = "normal"
# #
# #     market_state = f"{trend}|{liq}"
# #     return day_ret, rv, snr, trend, liq, market_state
# #
# #
# # # -------------------------
# # # 原子写入（Parquet）
# # # -------------------------
# # def _atomic_write_parquet(df: pd.DataFrame, final_path: str):
# #     tmp_path = final_path + ".part"
# #     df.to_parquet(tmp_path, index=False)
# #     os.replace(tmp_path, final_path)
# #
# #
# # # -------------------------
# # # 保存（仅 Parquet；不分天子文件夹）
# # # 目标路径：dst/<Symbol>/<Symbol>_<YYYYMMDD>_state17_1s.parquet
# # # -------------------------
# # def save_daily_parquet(
# #     g: pd.DataFrame,
# #     symbol: str,
# #     ymd: str,
# #     out_root: str,
# #     day_ret: float,
# #     rv: float,
# #     snr: float,
# #     trend: str,
# #     liq: str,
# #     market_state: str,
# #     logger: logging.Logger,
# # ) -> str:
# #     out_dir = os.path.join(out_root, symbol)   # 不再按天分文件夹
# #     os.makedirs(out_dir, exist_ok=True)
# #
# #     g = g.copy()
# #     g["TradingDate"] = ymd
# #     g["DayRet"] = day_ret
# #     g["RealizedVol"] = rv
# #     g["SNR"] = snr
# #     g["TrendRegime"] = trend
# #     g["LiquidityRegime"] = liq
# #     g["MarketState"] = market_state
# #
# #     new_cols = ["TradingDate", "DayRet", "RealizedVol", "SNR", "TrendRegime", "LiquidityRegime", "MarketState"]
# #     cols = [c for c in g.columns if c not in new_cols] + new_cols
# #     g = g[cols]
# #
# #     base = f"{symbol}_{ymd}_state17_1s"
# #     pq_path = os.path.join(out_dir, base + ".parquet")
# #
# #     try:
# #         import pyarrow  # noqa: F401
# #         _atomic_write_parquet(g, pq_path)
# #         logger.info(f"[保存] {symbol} {ymd} → Parquet: {pq_path}")
# #     except Exception as e:
# #         raise RuntimeError(f"[写入失败] Parquet 写入异常：{e}")
# #
# #     return pq_path
# #
# #
# # # -------------------------
# # # 每个标的的日度汇总报告（改为 Parquet，而非 CSV）
# # # 目标路径：dst/reports/daily_stats_<Symbol>.parquet
# # # 采用“读旧 + 追加 + 原子写回”的方式
# # # -------------------------
# # def append_daily_report_parquet(
# #     out_root: str,
# #     symbol: str,
# #     ymd: str,
# #     day_ret: float,
# #     rv: float,
# #     snr: float,
# #     trend: str,
# #     liq: str,
# #     market_state: str,
# # ):
# #     rpt_dir = os.path.join(out_root, "reports")
# #     os.makedirs(rpt_dir, exist_ok=True)
# #     rpt_path = os.path.join(rpt_dir, f"daily_stats_{symbol}.parquet")
# #
# #     new_row = pd.DataFrame(
# #         [{
# #             "Symbol": symbol,
# #             "TradingDate": ymd,
# #             "DayRet": day_ret,
# #             "RealizedVol": rv,
# #             "SNR": snr,
# #             "TrendRegime": trend,
# #             "LiquidityRegime": liq,
# #             "MarketState": market_state,
# #         }]
# #     )
# #
# #     if os.path.exists(rpt_path):
# #         old = pd.read_parquet(rpt_path)
# #         merged = pd.concat([old, new_row], ignore_index=True)
# #     else:
# #         merged = new_row
# #
# #     _atomic_write_parquet(merged, rpt_path)
# #
# #
# # # -------------------------
# # # 主流程（支持断点续跑）
# # # -------------------------
# # def process_file(
# #     path: str,
# #     out_root: str,
# #     trend_snr_hi: float,
# #     sc_liq_th: float,
# #     sc_illiq_th: float,
# #     depth_liq_th: float,
# #     depth_illiq_th: float,
# #     logger: logging.Logger,
# #     resume: bool,
# #     resume_mode: str,
# # ) -> None:
# #     df = _read_parquet(path, logger)
# #     df = df.sort_values(["Symbol", "DateTime"])
# #     df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")
# #
# #     symbol = str(df["Symbol"].iloc[0])
# #
# #     for ymd, g in df.groupby("TradingDate", sort=True):
# #         base = f"{symbol}_{ymd}_state17_1s"
# #         out_dir = os.path.join(out_root, symbol)
# #         pq_path = os.path.join(out_dir, base + ".parquet")
# #
# #         # ---- 断点续跑判定（仅看 Parquet）----
# #         if resume and resume_mode == "skip" and os.path.exists(pq_path):
# #             logger.info(f"[跳过] {symbol} {ymd}（Parquet 已存在）")
# #             continue
# #
# #         # 计算 & 保存
# #         day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(
# #             g, trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th
# #         )
# #
# #         save_daily_parquet(
# #             g, symbol, ymd, out_root, day_ret, rv, snr, trend, liq, market_state, logger
# #         )
# #
# #         # 汇总报告（Parquet 版本）
# #         append_daily_report_parquet(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state)
# #
# #
# # def main():
# #     ap = argparse.ArgumentParser()
# #     ap.add_argument("--src_dir", required=True, help="包含 *_state17_*.parquet 的目录（仅处理 parquet）")
# #     ap.add_argument("--dst", required=True, help="输出根目录")
# #     ap.add_argument("--log_level", default="INFO")
# #
# #     # 阈值
# #     ap.add_argument("--trend_snr_hi", type=float, default=2.0)
# #     ap.add_argument("--sc_liq_th", type=float, default=6e-4)
# #     ap.add_argument("--sc_illiq_th", type=float, default=1.5e-3)
# #     ap.add_argument("--depth_liq_th", type=float, default=2e6)
# #     ap.add_argument("--depth_illiq_th", type=float, default=5e5)
# #
# #     # 断点续跑
# #     ap.add_argument("--resume", action="store_true", help="开启断点续跑：存在同日输出则跳过（默认 skip）")
# #     ap.add_argument(
# #         "--resume_mode",
# #         choices=["skip", "overwrite"],
# #         default="skip",
# #         help="skip: 已有文件跳过；overwrite: 覆盖重算写回"
# #     )
# #
# #     args = ap.parse_args()
# #
# #     os.makedirs(args.dst, exist_ok=True)
# #     logger = setup_logger(args.dst, args.log_level)
# #
# #     files = _discover_parquet_files(args.src_dir)
# #     if not files:
# #         logger.error("未找到任何 parquet 输入文件（匹配 *_state17_*.parquet）")
# #         sys.exit(1)
# #
# #     logger.info(f"待处理文件数：{len(files)}")
# #     for p in files:
# #         logger.info(f"[开始] {p}")
# #         try:
# #             process_file(
# #                 path=p,
# #                 out_root=args.dst,
# #                 trend_snr_hi=args.trend_snr_hi,
# #                 sc_liq_th=args.sc_liq_th,
# #                 sc_illiq_th=args.sc_illiq_th,
# #                 depth_liq_th=args.depth_liq_th,
# #                 depth_illiq_th=args.depth_illiq_th,
# #                 logger=logger,
# #                 resume=args.resume,
# #                 resume_mode=args.resume_mode,
# #             )
# #             logger.info(f"[完成] {p}")
# #         except Exception as e:
# #             logger.exception(f"[失败] {p}: {e}")
# #
# #
# # if __name__ == "__main__":
# #     main()
# #
# #
# #
# #
# #
# #
# #
# #
# #
# #
#
#
#
# # -*- coding: utf-8 -*-
# import os
# import sys
# import argparse
# import logging
# from typing import List, Tuple
#
# import numpy as np
# import pandas as pd
#
#
# # -------------------------
# # 日志：固定输出到 out_dir/slice17.log
# # -------------------------
# def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
#     os.makedirs(out_root, exist_ok=True)
#     log_path = os.path.join(out_root, "slice17.log")
#
#     logger = logging.getLogger("slice17")
#     logger.handlers.clear()
#     logger.setLevel(getattr(logging, level.upper(), logging.INFO))
#
#     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
#
#     sh = logging.StreamHandler(sys.stdout)
#     sh.setFormatter(fmt)
#     logger.addHandler(sh)
#
#     fh = logging.FileHandler(log_path, encoding="utf-8")
#     fh.setFormatter(fmt)
#     logger.addHandler(fh)
#
#     logger.info(f"[日志] 输出日志文件路径：{log_path}")
#     return logger
#
#
# # -------------------------
# # 读取 parquet
# # -------------------------
# def _read_parquet(path: str, logger: logging.Logger) -> pd.DataFrame:
#     df = pd.read_parquet(path)
#     if "DateTime" not in df.columns:
#         raise ValueError(f"{path} 缺少 DateTime 列")
#     if "Symbol" not in df.columns:
#         raise ValueError(f"{path} 缺少 Symbol 列")
#     df["DateTime"] = pd.to_datetime(df["DateTime"])
#     # 关键特征缺失补 NaN
#     for c in ["MidPrice", "Return1s", "SpreadCostRatio", "DepthBid_1_5", "DepthAsk_1_5"]:
#         if c not in df.columns:
#             logger.warning(f"{os.path.basename(path)} 缺少列 {c}，用 NaN 填充。")
#             df[c] = np.nan
#     return df
#
#
# # -------------------------
# # 仅发现 parquet 文件
# # -------------------------
# def _discover_parquet_files(src_dir: str) -> List[str]:
#     files = []
#     if not os.path.isdir(src_dir):
#         return files
#     for fn in os.listdir(src_dir):
#         if fn.lower().endswith(".parquet") and "_state17_" in fn.lower():
#             files.append(os.path.join(src_dir, fn))
#     return sorted(files)
#
#
# # -------------------------
# # 标签计算
# # -------------------------
# def compute_daily_labels(
#     g: pd.DataFrame,
#     trend_snr_hi: float,
#     sc_liq_th: float,
#     sc_illiq_th: float,
#     depth_liq_th: float,
#     depth_illiq_th: float,
# ) -> Tuple[float, float, float, str, str, str]:
#     g = g.sort_values("DateTime")
#     mid = g["MidPrice"].astype("float64")
#
#     if mid.notna().sum() >= 2:
#         day_ret = float(mid.iloc[-1] / mid.iloc[0] - 1.0)
#     else:
#         day_ret = 0.0
#
#     ret1s = g["Return1s"].astype("float64")
#     rv = float(np.sqrt(np.nansum(np.square(ret1s.to_numpy(dtype="float64", copy=False)))))
#     snr = float(abs(day_ret) / (rv + 1e-12))
#
#     if snr >= trend_snr_hi and day_ret > 0:
#         trend = "trend_up"
#     elif snr >= trend_snr_hi and day_ret < 0:
#         trend = "trend_down"
#     else:
#         trend = "range"
#
#     sc = float(np.nanmean(g["SpreadCostRatio"]))
#     depth = float(np.nanmean(g["DepthBid_1_5"] + g["DepthAsk_1_5"]))
#
#     if (sc <= sc_liq_th) and (depth >= depth_liq_th):
#         liq = "liquid"
#     elif (sc >= sc_illiq_th) or (depth <= depth_illiq_th):
#         liq = "illiquid"
#     else:
#         liq = "normal"
#
#     market_state = f"{trend}|{liq}"
#     return day_ret, rv, snr, trend, liq, market_state
#
#
# # -------------------------
# # 原子写入（Parquet）
# # -------------------------
# def _atomic_write_parquet(df: pd.DataFrame, final_path: str):
#     tmp_path = final_path + ".part"
#     df.to_parquet(tmp_path, index=False)
#     os.replace(tmp_path, final_path)
#
#
# # -------------------------
# # 保存（仅 Parquet；不分天子文件夹）
# # 目标路径：dst/<Symbol>/<Symbol>_<YYYYMMDD>_state17_1s.parquet
# # -------------------------
# def save_daily_parquet(
#     g: pd.DataFrame,
#     symbol: str,
#     ymd: str,
#     out_root: str,
#     day_ret: float,
#     rv: float,
#     snr: float,
#     trend: str,
#     liq: str,
#     market_state: str,
#     logger: logging.Logger,
# ) -> str:
#     out_dir = os.path.join(out_root, symbol)   # 不再按天分文件夹
#     os.makedirs(out_dir, exist_ok=True)
#
#     g = g.copy()
#     g["TradingDate"] = ymd
#     g["DayRet"] = day_ret
#     g["RealizedVol"] = rv
#     g["SNR"] = snr
#     g["TrendRegime"] = trend
#     g["LiquidityRegime"] = liq
#     g["MarketState"] = market_state
#
#     new_cols = ["TradingDate", "DayRet", "RealizedVol", "SNR", "TrendRegime", "LiquidityRegime", "MarketState"]
#     cols = [c for c in g.columns if c not in new_cols] + new_cols
#     g = g[cols]
#
#     base = f"{symbol}_{ymd}_state17_1s"
#     pq_path = os.path.join(out_dir, base + ".parquet")
#
#     try:
#         import pyarrow  # noqa: F401
#         _atomic_write_parquet(g, pq_path)
#         logger.info(f"[保存] {symbol} {ymd} → Parquet: {pq_path}")
#     except Exception as e:
#         raise RuntimeError(f"[写入失败] Parquet 写入异常：{e}")
#
#     return pq_path
#
#
# # -------------------------
# # 每个标的的日度汇总报告（Parquet）
# # 目标路径：dst/reports/daily_stats_<Symbol>.parquet
# # 采用“读旧 + 追加 + 原子写回”的方式
# # -------------------------
# def append_daily_report_parquet(
#     out_root: str,
#     symbol: str,
#     ymd: str,
#     day_ret: float,
#     rv: float,
#     snr: float,
#     trend: str,
#     liq: str,
#     market_state: str,
# ):
#     rpt_dir = os.path.join(out_root, "reports")
#     os.makedirs(rpt_dir, exist_ok=True)
#     rpt_path = os.path.join(rpt_dir, f"daily_stats_{symbol}.parquet")
#
#     new_row = pd.DataFrame(
#         [{
#             "Symbol": symbol,
#             "TradingDate": ymd,
#             "DayRet": day_ret,
#             "RealizedVol": rv,
#             "SNR": snr,
#             "TrendRegime": trend,
#             "LiquidityRegime": liq,
#             "MarketState": market_state,
#         }]
#     )
#
#     if os.path.exists(rpt_path):
#         old = pd.read_parquet(rpt_path)
#         merged = pd.concat([old, new_row], ignore_index=True)
#     else:
#         merged = new_row
#
#     _atomic_write_parquet(merged, rpt_path)
#
#
# # -------------------------
# # 汇总分布报告（新增功能）
# # 从 dst/reports/daily_stats_*.parquet 汇总，输出到：
# #   - dst/reports/trend_dist_overall.parquet
# #   - dst/reports/trend_dist_by_symbol.parquet
# #   - dst/reports/liquidity_dist_overall.parquet
# #   - dst/reports/liquidity_dist_by_symbol.parquet
# #   - dst/reports/marketstate_dist_overall.parquet
# #   - dst/reports/marketstate_dist_by_symbol.parquet
# # -------------------------
# def _list_symbol_reports(report_dir: str) -> List[str]:
#     files = []
#     if not os.path.isdir(report_dir):
#         return files
#     for fn in os.listdir(report_dir):
#         if fn.lower().startswith("daily_stats_") and fn.lower().endswith(".parquet"):
#             files.append(os.path.join(report_dir, fn))
#     return sorted(files)
#
# def _concat_reports(report_files: List[str]) -> pd.DataFrame:
#     dfs = [pd.read_parquet(p) for p in report_files]
#     if not dfs:
#         return pd.DataFrame(columns=[
#             "Symbol","TradingDate","DayRet","RealizedVol","SNR",
#             "TrendRegime","LiquidityRegime","MarketState"
#         ])
#     return pd.concat(dfs, ignore_index=True)
#
# def _dist_overall(df: pd.DataFrame, col: str) -> pd.DataFrame:
#     ct = df[col].value_counts(dropna=False).rename_axis(col).reset_index(name="Count")
#     total = ct["Count"].sum()
#     ct["Ratio"] = ct["Count"] / (total if total else 1)
#     return ct
#
# def _dist_by_symbol(df: pd.DataFrame, col: str) -> pd.DataFrame:
#     ct = df.groupby(["Symbol", col]).size().reset_index(name="Count")
#     # 组内占比（每个 Symbol 内部占比）
#     totals = ct.groupby("Symbol")["Count"].transform("sum")
#     ct["Ratio"] = ct["Count"] / totals.replace(0, 1)
#     return ct
#
# def finalize_distribution_reports(out_root: str, logger: logging.Logger):
#     rpt_dir = os.path.join(out_root, "reports")
#     files = _list_symbol_reports(rpt_dir)
#     if not files:
#         logger.warning("[汇总] 未找到任何 daily_stats_*.parquet，跳过分布汇总。")
#         return
#
#     df = _concat_reports(files)
#     if df.empty:
#         logger.warning("[汇总] 报表为空，跳过分布汇总。")
#         return
#
#     # 确保必要列存在
#     for col in ["Symbol","TradingDate","TrendRegime","LiquidityRegime","MarketState"]:
#         if col not in df.columns:
#             logger.warning(f"[汇总] 缺少列 {col}，跳过分布汇总。")
#             return
#
#     # 计算分布
#     trend_overall = _dist_overall(df, "TrendRegime")
#     trend_by_symbol = _dist_by_symbol(df, "TrendRegime")
#
#     liq_overall = _dist_overall(df, "LiquidityRegime")
#     liq_by_symbol = _dist_by_symbol(df, "LiquidityRegime")
#
#     ms_overall = _dist_overall(df, "MarketState")
#     ms_by_symbol = _dist_by_symbol(df, "MarketState")
#
#     # 原子写出
#     _atomic_write_parquet(trend_overall, os.path.join(rpt_dir, "trend_dist_overall.parquet"))
#     _atomic_write_parquet(trend_by_symbol, os.path.join(rpt_dir, "trend_dist_by_symbol.parquet"))
#
#     _atomic_write_parquet(liq_overall, os.path.join(rpt_dir, "liquidity_dist_overall.parquet"))
#     _atomic_write_parquet(liq_by_symbol, os.path.join(rpt_dir, "liquidity_dist_by_symbol.parquet"))
#
#     _atomic_write_parquet(ms_overall, os.path.join(rpt_dir, "marketstate_dist_overall.parquet"))
#     _atomic_write_parquet(ms_by_symbol, os.path.join(rpt_dir, "marketstate_dist_by_symbol.parquet"))
#
#     logger.info("[汇总] 已生成分布汇总：trend/liquidity/marketstate（overall/by_symbol）")
#
#
# # -------------------------
# # 主流程（支持断点续跑）
# # -------------------------
# def process_file(
#     path: str,
#     out_root: str,
#     trend_snr_hi: float,
#     sc_liq_th: float,
#     sc_illiq_th: float,
#     depth_liq_th: float,
#     depth_illiq_th: float,
#     logger: logging.Logger,
#     resume: bool,
#     resume_mode: str,
# ) -> None:
#     df = _read_parquet(path, logger)
#     df = df.sort_values(["Symbol", "DateTime"])
#     df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")
#
#     symbol = str(df["Symbol"].iloc[0])
#
#     for ymd, g in df.groupby("TradingDate", sort=True):
#         base = f"{symbol}_{ymd}_state17_1s"
#         out_dir = os.path.join(out_root, symbol)
#         pq_path = os.path.join(out_dir, base + ".parquet")
#
#         # ---- 断点续跑判定（仅看 Parquet）----
#         if resume and resume_mode == "skip" and os.path.exists(pq_path):
#             logger.info(f"[跳过] {symbol} {ymd}（Parquet 已存在）")
#             continue
#
#         # 计算 & 保存
#         day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(
#             g, trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th
#         )
#
#         save_daily_parquet(
#             g, symbol, ymd, out_root, day_ret, rv, snr, trend, liq, market_state, logger
#         )
#
#         # 汇总报告（Parquet 版本）
#         append_daily_report_parquet(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state)
#
#
# def main():
#     ap = argparse.ArgumentParser()
#     ap.add_argument("--src_dir", required=True, help="包含 *_state17_*.parquet 的目录（仅处理 parquet）")
#     ap.add_argument("--dst", required=True, help="输出根目录")
#     ap.add_argument("--log_level", default="INFO")
#
#     # 阈值
#     ap.add_argument("--trend_snr_hi", type=float, default=2.0)
#     ap.add_argument("--sc_liq_th", type=float, default=6e-4)
#     ap.add_argument("--sc_illiq_th", type=float, default=1.5e-3)
#     ap.add_argument("--depth_liq_th", type=float, default=2e6)
#     ap.add_argument("--depth_illiq_th", type=float, default=5e5)
#
#     # 断点续跑
#     ap.add_argument("--resume", action="store_true", help="开启断点续跑：存在同日输出则跳过（默认 skip）")
#     ap.add_argument(
#         "--resume_mode",
#         choices=["skip", "overwrite"],
#         default="skip",
#         help="skip: 已有文件跳过；overwrite: 覆盖重算写回"
#     )
#
#     args = ap.parse_args()
#
#     os.makedirs(args.dst, exist_ok=True)
#     logger = setup_logger(args.dst, args.log_level)
#
#     files = _discover_parquet_files(args.src_dir)
#     if not files:
#         logger.error("未找到任何 parquet 输入文件（匹配 *_state17_*.parquet）")
#         sys.exit(1)
#
#     logger.info(f"待处理文件数：{len(files)}")
#     for p in files:
#         logger.info(f"[开始] {p}")
#         try:
#             process_file(
#                 path=p,
#                 out_root=args.dst,
#                 trend_snr_hi=args.trend_snr_hi,
#                 sc_liq_th=args.sc_liq_th,
#                 sc_illiq_th=args.sc_illiq_th,
#                 depth_liq_th=args.depth_liq_th,
#                 depth_illiq_th=args.depth_illiq_th,
#                 logger=logger,
#                 resume=args.resume,
#                 resume_mode=args.resume_mode,
#             )
#             logger.info(f"[完成] {p}")
#         except Exception as e:
#             logger.exception(f"[失败] {p}: {e}")
#
#     # 跑完后做一次整体分布汇总输出
#     try:
#         finalize_distribution_reports(args.dst, logger)
#     except Exception as e:
#         logger.exception(f"[汇总失败] 生成分布汇总时异常：{e}")
#
#
# if __name__ == "__main__":
#     main()
#










# -*- coding: utf-8 -*-
import os
import sys
import argparse
import logging
from typing import List, Tuple

import numpy as np
import pandas as pd


# -------------------------
# 日志：固定输出到 out_dir/slice17.log
# -------------------------
def setup_logger(out_root: str, level: str = "INFO") -> logging.Logger:
    os.makedirs(out_root, exist_ok=True)
    log_path = os.path.join(out_root, "slice17.log")

    logger = logging.getLogger("slice17")
    logger.handlers.clear()
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    fh = logging.FileHandler(log_path, encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    logger.info(f"[日志] 输出日志文件路径：{log_path}")
    return logger


# -------------------------
# 读取 parquet
# -------------------------
def _read_parquet(path: str, logger: logging.Logger) -> pd.DataFrame:
    df = pd.read_parquet(path)
    if "DateTime" not in df.columns:
        raise ValueError(f"{path} 缺少 DateTime 列")
    if "Symbol" not in df.columns:
        raise ValueError(f"{path} 缺少 Symbol 列")
    df["DateTime"] = pd.to_datetime(df["DateTime"])
    # 关键特征缺失补 NaN
    for c in ["MidPrice", "Return1s", "SpreadCostRatio", "DepthBid_1_5", "DepthAsk_1_5"]:
        if c not in df.columns:
            logger.warning(f"{os.path.basename(path)} 缺少列 {c}，用 NaN 填充。")
            df[c] = np.nan
    return df


# -------------------------
# 仅发现 parquet 文件
# -------------------------
def _discover_parquet_files(src_dir: str) -> List[str]:
    files = []
    if not os.path.isdir(src_dir):
        return files
    for fn in os.listdir(src_dir):
        if fn.lower().endswith(".parquet") and "_state17_" in fn.lower():
            files.append(os.path.join(src_dir, fn))
    return sorted(files)


# -------------------------
# 标签计算（支持：对数逐秒收益重算、对数日收益聚合、深度单位缩放）
# -------------------------
def compute_daily_labels(
    g: pd.DataFrame,
    trend_snr_hi: float,
    sc_liq_th: float,
    sc_illiq_th: float,
    depth_liq_th: float,
    depth_illiq_th: float,
    recompute_ret1s: bool,
    dayret_mode: str,
    depth_scale: float,
) -> Tuple[float, float, float, str, str, str]:
    g = g.sort_values("DateTime").copy()
    mid = g["MidPrice"].astype("float64")

    # --- 逐秒收益 ---
    if recompute_ret1s:
        logp = np.log(mid.replace(0, np.nan))
        ret1s = logp.diff().to_numpy(dtype="float64")
        if len(ret1s) > 0 and (np.isnan(ret1s[0]) or np.isinf(ret1s[0])):
            ret1s[0] = 0.0
        ret1s = np.nan_to_num(ret1s, nan=0.0, posinf=0.0, neginf=0.0)
    else:
        ret1s = g["Return1s"].astype("float64").to_numpy()
        ret1s = np.nan_to_num(ret1s, nan=0.0, posinf=0.0, neginf=0.0)

    # --- 日收益 ---
    if dayret_mode == "log":
        day_ret = float(np.exp(np.nansum(ret1s)) - 1.0)
    else:
        if mid.notna().sum() >= 2:
            day_ret = float(mid.iloc[-1] / mid.iloc[0] - 1.0)
        else:
            day_ret = 0.0

    # --- 已实现波动 ---
    rv = float(np.sqrt(np.nansum(np.square(ret1s))))

    # --- SNR 与趋势 ---
    snr = float(abs(day_ret) / (rv + 1e-12))
    if snr >= trend_snr_hi and day_ret > 0:
        trend = "trend_up"
    elif snr >= trend_snr_hi and day_ret < 0:
        trend = "trend_down"
    else:
        trend = "range"

    # --- 流动性（注意深度单位：手 → 股）
    sc = float(np.nanmean(g["SpreadCostRatio"]))
    depth_vals = (
        g["DepthBid_1_5"].astype("float64").fillna(0.0)
        + g["DepthAsk_1_5"].astype("float64").fillna(0.0)
    ) * float(depth_scale)
    depth = float(np.nanmean(depth_vals))

    if (sc <= sc_liq_th) and (depth >= depth_liq_th):
        liq = "liquid"
    elif (sc >= sc_illiq_th) or (depth <= depth_illiq_th):
        liq = "illiquid"
    else:
        liq = "normal"

    market_state = f"{trend}|{liq}"
    return day_ret, rv, snr, trend, liq, market_state


# -------------------------
# 原子写入（Parquet）
# -------------------------
def _atomic_write_parquet(df: pd.DataFrame, final_path: str):
    os.makedirs(os.path.dirname(final_path), exist_ok=True)
    tmp_path = final_path + ".part"
    df.to_parquet(tmp_path, index=False)
    os.replace(tmp_path, final_path)


# -------------------------
# 保存（仅 Parquet；不分天子文件夹）
# 目标路径：dst/<Symbol>/<Symbol>_<YYYYMMDD>_state17_1s.parquet
# -------------------------
def save_daily_parquet(
    g: pd.DataFrame,
    symbol: str,
    ymd: str,
    out_root: str,
    day_ret: float,
    rv: float,
    snr: float,
    trend: str,
    liq: str,
    market_state: str,
    logger: logging.Logger,
) -> str:
    out_dir = os.path.join(out_root, symbol)
    os.makedirs(out_dir, exist_ok=True)

    g = g.copy()
    g["TradingDate"] = ymd
    g["DayRet"] = day_ret
    g["RealizedVol"] = rv
    g["SNR"] = snr
    g["TrendRegime"] = trend
    g["LiquidityRegime"] = liq
    g["MarketState"] = market_state

    new_cols = ["TradingDate", "DayRet", "RealizedVol", "SNR", "TrendRegime", "LiquidityRegime", "MarketState"]
    cols = [c for c in g.columns if c not in new_cols] + new_cols
    g = g[cols]

    base = f"{symbol}_{ymd}_state17_1s"
    pq_path = os.path.join(out_dir, base + ".parquet")

    _atomic_write_parquet(g, pq_path)
    logger.info(f"[保存] {symbol} {ymd} → Parquet: {pq_path}")
    return pq_path


# -------------------------
# 每个标的的日度汇总报告（Parquet）
# 目标路径：dst/reports/daily_stats_<Symbol>.parquet
# -------------------------
def append_daily_report_parquet(
    out_root: str,
    symbol: str,
    ymd: str,
    day_ret: float,
    rv: float,
    snr: float,
    trend: str,
    liq: str,
    market_state: str,
):
    rpt_dir = os.path.join(out_root, "reports")
    os.makedirs(rpt_dir, exist_ok=True)
    rpt_path = os.path.join(rpt_dir, f"daily_stats_{symbol}.parquet")

    new_row = pd.DataFrame(
        [{
            "Symbol": symbol,
            "TradingDate": ymd,
            "DayRet": day_ret,
            "RealizedVol": rv,
            "SNR": snr,
            "TrendRegime": trend,
            "LiquidityRegime": liq,
            "MarketState": market_state,
        }]
    )

    if os.path.exists(rpt_path):
        old = pd.read_parquet(rpt_path)
        merged = pd.concat([old, new_row], ignore_index=True)
    else:
        merged = new_row

    _atomic_write_parquet(merged, rpt_path)


# -------------------------
# 汇总分布报告（沿用你之前的版本）
# -------------------------
def _list_symbol_reports(report_dir: str) -> List[str]:
    files = []
    if not os.path.isdir(report_dir):
        return files
    for fn in os.listdir(report_dir):
        if fn.lower().startswith("daily_stats_") and fn.lower().endswith(".parquet"):
            files.append(os.path.join(report_dir, fn))
    return sorted(files)

def _concat_reports(report_files: List[str]) -> pd.DataFrame:
    dfs = [pd.read_parquet(p) for p in report_files]
    if not dfs:
        return pd.DataFrame(columns=[
            "Symbol","TradingDate","DayRet","RealizedVol","SNR",
            "TrendRegime","LiquidityRegime","MarketState"
        ])
    return pd.concat(dfs, ignore_index=True)

def _dist_overall(df: pd.DataFrame, col: str) -> pd.DataFrame:
    ct = df[col].value_counts(dropna=False).rename_axis(col).reset_index(name="Count")
    total = ct["Count"].sum()
    ct["Ratio"] = ct["Count"] / (total if total else 1)
    return ct

def _dist_by_symbol(df: pd.DataFrame, col: str) -> pd.DataFrame:
    ct = df.groupby(["Symbol", col]).size().reset_index(name="Count")
    totals = ct.groupby("Symbol")["Count"].transform("sum")
    ct["Ratio"] = ct["Count"] / totals.replace(0, 1)
    return ct

def finalize_distribution_reports(out_root: str, logger: logging.Logger):
    rpt_dir = os.path.join(out_root, "reports")
    files = _list_symbol_reports(rpt_dir)
    if not files:
        logger.warning("[汇总] 未找到任何 daily_stats_*.parquet，跳过分布汇总。")
        return

    df = _concat_reports(files)
    if df.empty:
        logger.warning("[汇总] 报表为空，跳过分布汇总。")
        return

    for col in ["Symbol","TradingDate","TrendRegime","LiquidityRegime","MarketState"]:
        if col not in df.columns:
            logger.warning(f"[汇总] 缺少列 {col}，跳过分布汇总。")
            return

    trend_overall = _dist_overall(df, "TrendRegime")
    trend_by_symbol = _dist_by_symbol(df, "TrendRegime")

    liq_overall = _dist_overall(df, "LiquidityRegime")
    liq_by_symbol = _dist_by_symbol(df, "LiquidityRegime")

    ms_overall = _dist_overall(df, "MarketState")
    ms_by_symbol = _dist_by_symbol(df, "MarketState")

    _atomic_write_parquet(trend_overall, os.path.join(rpt_dir, "trend_dist_overall.parquet"))
    _atomic_write_parquet(trend_by_symbol, os.path.join(rpt_dir, "trend_dist_by_symbol.parquet"))
    _atomic_write_parquet(liq_overall, os.path.join(rpt_dir, "liquidity_dist_overall.parquet"))
    _atomic_write_parquet(liq_by_symbol, os.path.join(rpt_dir, "liquidity_dist_by_symbol.parquet"))
    _atomic_write_parquet(ms_overall, os.path.join(rpt_dir, "marketstate_dist_overall.parquet"))
    _atomic_write_parquet(ms_by_symbol, os.path.join(rpt_dir, "marketstate_dist_by_symbol.parquet"))
    logger.info("[汇总] 已生成分布汇总：trend/liquidity/marketstate（overall/by_symbol）")


# -------------------------
# 主流程（支持断点续跑）
# -------------------------
def process_file(
    path: str,
    out_root: str,
    trend_snr_hi: float,
    sc_liq_th: float,
    sc_illiq_th: float,
    depth_liq_th: float,
    depth_illiq_th: float,
    logger: logging.Logger,
    resume: bool,
    resume_mode: str,
    recompute_ret1s: bool,
    dayret_mode: str,
    depth_scale: float,
) -> None:
    df = _read_parquet(path, logger)
    df = df.sort_values(["Symbol", "DateTime"])
    df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")

    symbol = str(df["Symbol"].iloc[0])

    for ymd, g in df.groupby("TradingDate", sort=True):
        base = f"{symbol}_{ymd}_state17_1s"
        out_dir = os.path.join(out_root, symbol)
        pq_path = os.path.join(out_dir, base + ".parquet")

        if resume and resume_mode == "skip" and os.path.exists(pq_path):
            logger.info(f"[跳过] {symbol} {ymd}（Parquet 已存在）")
            continue

        day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(
            g,
            trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th,
            recompute_ret1s=recompute_ret1s,
            dayret_mode=dayret_mode,
            depth_scale=depth_scale,
        )
        save_daily_parquet(
            g, symbol, ymd, out_root, day_ret, rv, snr, trend, liq, market_state, logger
        )
        append_daily_report_parquet(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src_dir", required=True, help="包含 *_state17_*.parquet 的目录（仅处理 parquet）")
    ap.add_argument("--dst", required=True, help="输出根目录")
    ap.add_argument("--log_level", default="INFO")

    # 阈值（新的默认）
    ap.add_argument("--trend_snr_hi", type=float, default=1.2)
    ap.add_argument("--sc_liq_th", type=float, default=2e-3)
    ap.add_argument("--sc_illiq_th", type=float, default=5e-3)
    ap.add_argument("--depth_liq_th", type=float, default=5e4)
    ap.add_argument("--depth_illiq_th", type=float, default=1e4)

    # 断点续跑
    ap.add_argument("--resume", action="store_true", help="开启断点续跑：存在同日输出则跳过（默认 skip）")
    ap.add_argument("--resume_mode", choices=["skip", "overwrite"], default="skip",
                    help="skip: 已有文件跳过；overwrite: 覆盖重算写回")

    # 新增：收益与深度控制
    ap.add_argument("--recompute_ret1s", action="store_true",
                    help="忽略文件内 Return1s，改用 MidPrice 计算对数逐秒收益")
    ap.add_argument("--dayret_mode", choices=["simple", "log"], default="log",
                    help="日收益聚合方式；log=逐秒对数收益求和再指数化，simple=首尾比")
    ap.add_argument("--depth_scale", type=float, default=100.0,
                    help="盘口深度缩放系数（深度单位为‘手’→设 100；若已是‘股’→设 1）")

    args = ap.parse_args()

    os.makedirs(args.dst, exist_ok=True)
    logger = setup_logger(args.dst, args.log_level)

    files = _discover_parquet_files(args.src_dir)
    if not files:
        logger.error("未找到任何 parquet 输入文件（匹配 *_state17_*.parquet）")
        sys.exit(1)

    logger.info(f"待处理文件数：{len(files)}")
    for p in files:
        logger.info(f"[开始] {p}")
        try:
            process_file(
                path=p,
                out_root=args.dst,
                trend_snr_hi=args.trend_snr_hi,
                sc_liq_th=args.sc_liq_th,
                sc_illiq_th=args.sc_illiq_th,
                depth_liq_th=args.depth_liq_th,
                depth_illiq_th=args.depth_illiq_th,
                logger=logger,
                resume=args.resume,
                resume_mode=args.resume_mode,
                recompute_ret1s=args.recompute_ret1s,
                dayret_mode=args.dayret_mode,
                depth_scale=args.depth_scale,
            )
            logger.info(f"[完成] {p}")
        except Exception as e:
            logger.exception(f"[失败] {p}: {e}")

    # 汇总输出
    try:
        finalize_distribution_reports(args.dst, logger)
    except Exception as e:
        logger.exception(f"[汇总失败] 生成分布汇总时异常：{e}")


if __name__ == "__main__":
    main()
