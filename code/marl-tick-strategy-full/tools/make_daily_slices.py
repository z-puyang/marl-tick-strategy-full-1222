# -*- coding: utf-8 -*-
"""
make_daily_slices.py
将 state17 秒级特征按天拆分，并打上市场状态标签；同时输出 CSV 与 Parquet。

输入可以是：
  1) 单文件：--src path/to/000001_state17_1s.parquet 或 .csv
  2) 目录：--src_dir output1/  (脚本会自动匹配 *_state17_*.parquet/csv)

输出结构：
  dst/
    {Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.parquet
    {Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.csv
    reports/daily_stats_{Symbol}.csv  (追加写入)
"""
import os, sys, argparse, logging
from typing import Optional, List, Tuple
import numpy as np
import pandas as pd

def setup_logger(log_file: Optional[str], level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger("slice17")
    logger.handlers.clear()
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    sh = logging.StreamHandler(sys.stdout); sh.setFormatter(fmt); logger.addHandler(sh)
    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8"); fh.setFormatter(fmt); logger.addHandler(fh)
    return logger

def _read_any(path: str, logger: logging.Logger) -> pd.DataFrame:
    ext = os.path.splitext(path)[1].lower()
    if ext == ".parquet": df = pd.read_parquet(path)
    elif ext == ".csv":   df = pd.read_csv(path)
    else: raise ValueError(f"不支持的文件类型: {path}")
    if "DateTime" not in df.columns: raise ValueError(f"{path} 缺少 DateTime 列")
    if "Symbol" not in df.columns:   raise ValueError(f"{path} 缺少 Symbol 列")
    df["DateTime"] = pd.to_datetime(df["DateTime"])
    for c in ["MidPrice","Return1s","SpreadCostRatio","DepthBid_1_5","DepthAsk_1_5"]:
        if c not in df.columns:
            logger.warning(f"{os.path.basename(path)} 缺少列 {c}，将用 NaN 填充，标签可能退化。")
            df[c] = np.nan
    return df

def _discover_files(src: Optional[str], src_dir: Optional[str]) -> List[str]:
    files = []
    if src and os.path.isfile(src): files.append(src)
    if src_dir and os.path.isdir(src_dir):
        for fn in os.listdir(src_dir):
            lower = fn.lower()
            if (lower.endswith(".parquet") or lower.endswith(".csv")) and "_state17_" in lower:
                files.append(os.path.join(src_dir, fn))
    return sorted(files)

def compute_daily_labels(g: pd.DataFrame, trend_snr_hi: float, sc_liq_th: float, sc_illiq_th: float, depth_liq_th: float, depth_illiq_th: float) -> Tuple[float, float, float, str, str, str]:
    g = g.sort_values("DateTime")
    mid = g["MidPrice"].astype("float64")
    day_ret = float(mid.iloc[-1] / mid.iloc[0] - 1.0) if mid.notna().sum() >= 2 else 0.0
    ret1s = g["Return1s"].astype("float64")
    rv = float(np.sqrt(np.nansum(np.square(ret1s.to_numpy(dtype="float64", copy=False)))))
    snr = float(abs(day_ret) / (rv + 1e-12))
    if snr >= trend_snr_hi and day_ret > 0:   trend = "trend_up"
    elif snr >= trend_snr_hi and day_ret < 0: trend = "trend_down"
    else:                                      trend = "range"
    sc = float(np.nanmean(g["SpreadCostRatio"]))
    depth = float(np.nanmean(g["DepthBid_1_5"] + g["DepthAsk_1_5"]))
    if (sc <= sc_liq_th) and (depth >= depth_liq_th):        liq = "liquid"
    elif (sc >= sc_illiq_th) or (depth <= depth_illiq_th):    liq = "illiquid"
    else:                                                     liq = "normal"
    market_state = f"{trend}|{liq}"
    return day_ret, rv, snr, trend, liq, market_state

def save_daily(g: pd.DataFrame, symbol: str, ymd: str, out_root: str, day_ret: float, rv: float, snr: float, trend: str, liq: str, market_state: str, logger: logging.Logger) -> None:
    out_dir = os.path.join(out_root, symbol, ymd); os.makedirs(out_dir, exist_ok=True)
    g = g.copy()
    g["TradingDate"] = ymd; g["DayRet"] = day_ret; g["RealizedVol"] = rv; g["SNR"] = snr
    g["TrendRegime"] = trend; g["LiquidityRegime"] = liq; g["MarketState"] = market_state
    new_cols = ["TradingDate","DayRet","RealizedVol","SNR","TrendRegime","LiquidityRegime","MarketState"]
    cols = list(g.columns); 
    for c in new_cols:
        if c in cols: cols.remove(c)
    cols = cols + new_cols; g = g[cols]
    base = f"{symbol}_{ymd}_state17_1s"
    pq_path = os.path.join(out_dir, base + ".parquet")
    csv_path = os.path.join(out_dir, base + ".csv")
    pq_ok = False
    try:
        import pyarrow  # noqa: F401
        g.to_parquet(pq_path, index=False)
        pq_ok = True
    except Exception as e:
        logger.warning(f"[写入] Parquet 失败，改写 CSV：{e}")
    g.to_csv(csv_path, index=False)
    logger.info(f"[保存] {symbol} {ymd} → CSV: {csv_path}" + (f"；Parquet: {pq_path}" if pq_ok else ""))

def append_daily_report(out_root: str, symbol: str, ymd: str, day_ret: float, rv: float, snr: float, trend: str, liq: str, market_state: str) -> None:
    rpt_dir = os.path.join(out_root, "reports"); os.makedirs(rpt_dir, exist_ok=True)
    rpt_path = os.path.join(rpt_dir, f"daily_stats_{symbol}.csv")
    row = {"Symbol": symbol,"TradingDate": ymd,"DayRet": day_ret,"RealizedVol": rv,"SNR": snr,"TrendRegime": trend,"LiquidityRegime": liq,"MarketState": market_state}
    import pandas as pd
    df = pd.DataFrame([row]); header = not os.path.exists(rpt_path)
    df.to_csv(rpt_path, mode="a", header=header, index=False)

def process_file(path: str, out_root: str, trend_snr_hi: float, sc_liq_th: float, sc_illiq_th: float, depth_liq_th: float, depth_illiq_th: float, logger: logging.Logger) -> None:
    df = _read_any(path, logger)
    df = df.sort_values(["Symbol", "DateTime"])
    df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")
    symbol = str(df["Symbol"].iloc[0])
    for ymd, g in df.groupby("TradingDate", sort=True):
        day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(g, trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th)
        save_daily(g, symbol, ymd, out_root, day_ret, rv, snr, trend, liq, market_state, logger)
        append_daily_report(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state)

def main():
    ap = argparse.ArgumentParser()
    src_group = ap.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--src", help="单个 state17 文件路径（.parquet 或 .csv）")
    src_group.add_argument("--src_dir", help="包含 *_state17_*.parquet/csv 的目录")
    ap.add_argument("--dst", required=True, help="输出根目录")
    ap.add_argument("--log_file", default=None)
    ap.add_argument("--log_level", default="INFO")
    ap.add_argument("--trend_snr_hi", type=float, default=2.0)
    ap.add_argument("--sc_liq_th", type=float, default=6e-4)
    ap.add_argument("--sc_illiq_th", type=float, default=1.5e-3)
    ap.add_argument("--depth_liq_th", type=float, default=2e6)
    ap.add_argument("--depth_illiq_th", type=float, default=5e5)
    args = ap.parse_args()
    logger = setup_logger(args.log_file, args.log_level)
    files = _discover_files(args.src, args.src_dir)
    if not files:
        logger.error("未找到任何输入文件"); sys.exit(1)
    logger.info(f"待处理文件数：{len(files)}"); os.makedirs(args.dst, exist_ok=True)
    for p in files:
        logger.info(f"[开始] {p}")
        try:
            process_file(p, args.dst, args.trend_snr_hi, args.sc_liq_th, args.sc_illiq_th, args.depth_liq_th, args.depth_illiq_th, logger)
            logger.info(f"[完成] {p}")
        except Exception as e:
            logger.exception(f"[失败] {p}: {e}")

if __name__ == "__main__":
    main()
