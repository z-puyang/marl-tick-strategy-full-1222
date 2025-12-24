# -*- coding: utf-8 -*-
"""
make_daily_slices.py  (带行业标注版本)
将 state17 秒级特征按天拆分，并打上市场状态标签 + 行业标签；同时输出 Parquet（逐秒日文件）、日报与分布汇总。

新增功能（在你原有基础上增加）：
- --stock-industry-csv : 股票行业映射表（例如 stocks_all.csv，包含“股票代码”、“行业”列）
- 所有输出 parquet 中新增一列：Industry
    - 日逐秒文件：{Symbol}_{YYYYMMDD}_state17_1s.parquet
    - daily_stats_<Symbol>.parquet
    - 月度合并文件（coalesced）
    - episodes_<Symbol>.parquet

典型用法（含阈值与新功能开关）：
python make_daily_slices.py \
  --src_dir /root/autodl-tmp/stateData \
  --dst /root/autodl-tmp/dailySlicesData_v2 \
  --trend_snr_hi 1.0 \
  --sc_liq_th 0.0006 \
  --sc_illiq_th 0.0011 \
  --depth_liq_th 5.4e7 \
  --depth_illiq_th 5.7e6 \
  --recompute_ret1s \
  --dayret_mode log \
  --depth_scale 100 \
  --resume --resume_mode overwrite \
  --coalesce monthly \
  --emit-episodes \
  --episodes_dir episodes \
  --stock-industry-csv /path/to/stocks_all.csv
"""

import os
import sys
import argparse
import logging
from typing import List, Tuple, Dict, Optional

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
# 股票 → 行业 映射加载
# -------------------------
def load_stock_industry_map(csv_path: Optional[str], logger: logging.Logger) -> Dict[str, str]:
    """
    从 stocks_all.csv 之类的表格构建 {Symbol -> Industry} 映射。

    约定：
      - 股票代码列名：'股票代码'
      - 行业列名：'行业'
      - 股票代码统一为不带前缀的 6 位字符串（如 '600000'）
    """
    mapping: Dict[str, str] = {}
    if not csv_path:
        logger.warning("[行业映射] 未提供 --stock-industry-csv，Industry 列将使用空字符串。")
        return mapping
    if not os.path.exists(csv_path):
        logger.warning(f"[行业映射] 找不到股票行业文件：{csv_path}，Industry 列将使用空字符串。")
        return mapping

    try:
        df = pd.read_csv(csv_path)
    except Exception as e:
        logger.warning(f"[行业映射] 读取 {csv_path} 失败：{e}，Industry 列将使用空字符串。")
        return mapping

    # 尝试识别列名
    code_col = None
    for cand in ["股票代码", "代码", "Symbol", "symbol", "证券代码"]:
        if cand in df.columns:
            code_col = cand
            break
    ind_col = None
    for cand in ["行业", "Industry", "industry", "板块"]:
        if cand in df.columns:
            ind_col = cand
            break

    if code_col is None or ind_col is None:
        logger.warning(f"[行业映射] 在 {csv_path} 中未找到“股票代码/行业”列，Industry 列将使用空字符串。")
        return mapping

    for _, row in df.iterrows():
        code = str(row[code_col]).strip()
        if not code or code == "nan":
            continue
        # 统一 6 位
        if code.isdigit():
            code = code.zfill(6)
        industry = str(row[ind_col]).strip()
        mapping[code] = industry

    logger.info(f"[行业映射] 已从 {csv_path} 读入 {len(mapping)} 条股票→行业 映射。")
    return mapping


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
    industry: str,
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
    g["Industry"] = industry

    new_cols = ["TradingDate", "DayRet", "RealizedVol", "SNR", "TrendRegime", "LiquidityRegime", "MarketState", "Industry"]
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
    industry: str,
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
            "Industry": industry,
        }]
    )

    if os.path.exists(rpt_path):
        old = pd.read_parquet(rpt_path)
        merged = pd.concat([old, new_row], ignore_index=True)
    else:
        merged = new_row

    _atomic_write_parquet(merged, rpt_path)


# -------------------------
# 汇总分布报告
# 从 dst/reports/daily_stats_*.parquet 汇总，输出到（Parquet）：
#   - trend/liquidity/marketstate/industry (overall/by_symbol)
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
            "TrendRegime","LiquidityRegime","MarketState","Industry"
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

    for col in ["Symbol","TradingDate","TrendRegime","LiquidityRegime","MarketState","Industry"]:
        if col not in df.columns:
            logger.warning(f"[汇总] 缺少列 {col}，跳过分布汇总。")
            return

    trend_overall = _dist_overall(df, "TrendRegime")
    trend_by_symbol = _dist_by_symbol(df, "TrendRegime")
    liq_overall = _dist_overall(df, "LiquidityRegime")
    liq_by_symbol = _dist_by_symbol(df, "LiquidityRegime")
    ms_overall = _dist_overall(df, "MarketState")
    ms_by_symbol = _dist_by_symbol(df, "MarketState")
    ind_overall = _dist_overall(df, "Industry")
    ind_by_symbol = _dist_by_symbol(df, "Industry")

    _atomic_write_parquet(trend_overall, os.path.join(rpt_dir, "trend_dist_overall.parquet"))
    _atomic_write_parquet(trend_by_symbol, os.path.join(rpt_dir, "trend_dist_by_symbol.parquet"))
    _atomic_write_parquet(liq_overall, os.path.join(rpt_dir, "liquidity_dist_overall.parquet"))
    _atomic_write_parquet(liq_by_symbol, os.path.join(rpt_dir, "liquidity_dist_by_symbol.parquet"))
    _atomic_write_parquet(ms_overall, os.path.join(rpt_dir, "marketstate_dist_overall.parquet"))
    _atomic_write_parquet(ms_by_symbol, os.path.join(rpt_dir, "marketstate_dist_by_symbol.parquet"))
    _atomic_write_parquet(ind_overall, os.path.join(rpt_dir, "industry_dist_overall.parquet"))
    _atomic_write_parquet(ind_by_symbol, os.path.join(rpt_dir, "industry_dist_by_symbol.parquet"))
    logger.info("[汇总] 已生成分布汇总：trend/liquidity/marketstate/industry（overall/by_symbol）")


# -------------------------
# 月度合并：coalesce_monthly
# 目标：dst/coalesced/<Symbol>/<Symbol>_<YYYYMM>.parquet
# 策略：读旧 + 追加 + 去重(Symbol, DateTime) + 排序 + 原子写回
# -------------------------
def coalesce_monthly(symbol: str, ymd: str, g: pd.DataFrame, out_root: str, logger: logging.Logger):
    ym = ymd[:6]
    out_dir = os.path.join(out_root, "coalesced", symbol)
    os.makedirs(out_dir, exist_ok=True)
    pq_path = os.path.join(out_dir, f"{symbol}_{ym}.parquet")

    append_df = g.copy()

    if os.path.exists(pq_path):
        try:
            old = pd.read_parquet(pq_path)
            merged = pd.concat([old, append_df], ignore_index=True)
        except Exception as e:
            logger.warning(f"[coalesce] 读取旧月度文件失败，改为仅写入新增数据：{e}")
            merged = append_df
    else:
        merged = append_df

    if "DateTime" in merged.columns:
        merged["DateTime"] = pd.to_datetime(merged["DateTime"])
        merged = merged.sort_values(["Symbol", "DateTime"]).drop_duplicates(
            subset=["Symbol", "DateTime"], keep="last"
        )
    else:
        merged = merged.sort_values(list(merged.columns))

    _atomic_write_parquet(merged, pq_path)


# -------------------------
# Episode 导出：emit_day_episodes
# 概念：在“日内逐秒序列”上，把 MarketState 连续不变的片段划成一个 episode
# 输出：dst/<episodes_dir>/episodes_<Symbol>.parquet（按股票追加）
# 字段：Symbol, TradingDate, Industry, state, trend, liquidity,
#       start_time, end_time, duration_s, n_ticks,
#       episode_ret, episode_rv, snr, spreadcost_mean, depth_mean, next_state
# -------------------------
def emit_day_episodes(
    g: pd.DataFrame, symbol: str, ymd: str, industry: str, out_root: str, episodes_dir: str, logger: logging.Logger
):
    if g.empty:
        return

    df = g.copy().sort_values("DateTime")
    df["DateTime"] = pd.to_datetime(df["DateTime"])

    # 必要列守护
    for col in ["MarketState", "TrendRegime", "LiquidityRegime", "MidPrice"]:
        if col not in df.columns:
            logger.warning(f"[episodes] 缺少列 {col}，跳过 {symbol} {ymd}")
            return

    # 逐秒 logreturn
    logp = np.log(df["MidPrice"].astype("float64").replace(0, np.nan))
    ret1s = logp.diff().to_numpy(dtype="float64")
    if len(ret1s) > 0 and (np.isnan(ret1s[0]) or np.isinf(ret1s[0])):
        ret1s[0] = 0.0
    ret1s = np.nan_to_num(ret1s, nan=0.0, posinf=0.0, neginf=0.0)
    df["_logret"] = ret1s

    # 深度与成本
    sc = df.get("SpreadCostRatio", pd.Series(index=df.index, dtype="float64"))
    depth = df.get("DepthBid_1_5", pd.Series(0.0, index=df.index, dtype="float64")).astype("float64").fillna(0.0) + \
            df.get("DepthAsk_1_5", pd.Series(0.0, index=df.index, dtype="float64")).astype("float64").fillna(0.0)
    df["_sc"] = sc
    df["_depth"] = depth

    # MarketState 连续分段
    st = df["MarketState"].astype(str)
    change = (st != st.shift()).fillna(True)
    seg_id = change.cumsum()

    episodes = []
    for sid, seg in df.groupby(seg_id):
        if seg.empty:
            continue
        start_time = seg["DateTime"].iloc[0]
        end_time   = seg["DateTime"].iloc[-1]
        duration_s = int((end_time - start_time).total_seconds()) + 1
        n_ticks    = int(seg.shape[0])

        # 区间收益与波动（logret）
        episode_logret = float(np.nansum(seg["_logret"].to_numpy(dtype="float64", copy=False)))
        episode_ret = float(np.exp(episode_logret) - 1.0)
        episode_rv  = float(np.sqrt(np.nansum(np.square(seg["_logret"].to_numpy(dtype="float64", copy=False)))))

        spreadcost_mean = float(np.nanmean(seg["_sc"])) if "_sc" in seg else np.nan
        depth_mean      = float(np.nanmean(seg["_depth"])) if "_depth" in seg else np.nan

        # SNR（区间）
        snr = float(abs(episode_ret) / (episode_rv + 1e-12))

        state = str(seg["MarketState"].iloc[0])
        trend = str(seg["TrendRegime"].iloc[0]) if "TrendRegime" in seg else ""
        liq   = str(seg["LiquidityRegime"].iloc[0]) if "LiquidityRegime" in seg else ""

        episodes.append({
            "Symbol": symbol,
            "TradingDate": ymd,
            "Industry": industry,
            "state": state,
            "trend": trend,
            "liquidity": liq,
            "start_time": start_time,
            "end_time": end_time,
            "duration_s": duration_s,
            "n_ticks": n_ticks,
            "episode_ret": episode_ret,
            "episode_rv": episode_rv,
            "snr": snr,
            "spreadcost_mean": spreadcost_mean,
            "depth_mean": depth_mean,
        })

    if not episodes:
        return

    # 标注 next_state（同日内下一段）
    for i in range(len(episodes) - 1):
        episodes[i]["next_state"] = episodes[i + 1]["state"]
    if episodes:
        episodes[-1]["next_state"] = ""

    ep_df = pd.DataFrame(episodes)

    # 追加写入并去重（Symbol, TradingDate, start_time）
    ep_root = os.path.join(out_root, episodes_dir)
    os.makedirs(ep_root, exist_ok=True)
    ep_path = os.path.join(ep_root, f"episodes_{symbol}.parquet")

    if os.path.exists(ep_path):
        try:
            old = pd.read_parquet(ep_path)
            merged = pd.concat([old, ep_df], ignore_index=True)
        except Exception as e:
            # 旧文件损坏或版本不兼容时仅写新增
            logger.warning(f"[episodes] 读取旧 episodes 失败，改为仅写新增：{e}")
            merged = ep_df
    else:
        merged = ep_df

    if {"TradingDate", "start_time", "Symbol"}.issubset(merged.columns):
        merged = merged.drop_duplicates(
            subset=["Symbol", "TradingDate", "start_time"], keep="last"
        ).sort_values(["Symbol", "TradingDate", "start_time"])

    _atomic_write_parquet(merged, ep_path)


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
    coalesce: str,
    emit_episodes: bool,
    episodes_dir: str,
    stock_industry_map: Dict[str, str],
) -> None:
    df = _read_parquet(path, logger)
    df = df.sort_values(["Symbol", "DateTime"])
    df["TradingDate"] = df["DateTime"].dt.strftime("%Y%m%d")

    symbol = str(df["Symbol"].iloc[0])
    symbol_key = symbol
    if symbol_key.isdigit():
        symbol_key = symbol_key.zfill(6)
    industry = stock_industry_map.get(symbol_key, "")

    for ymd, g in df.groupby("TradingDate", sort=True):
        base = f"{symbol}_{ymd}_state17_1s"
        out_dir = os.path.join(out_root, symbol)
        pq_path = os.path.join(out_dir, base + ".parquet")

        # ---- 断点续跑判定（仅看 Parquet）----
        if resume and resume_mode == "skip" and os.path.exists(pq_path):
            logger.info(f"[跳过] {symbol} {ymd}（Parquet 已存在）")
            continue

        # 计算 & 保存
        day_ret, rv, snr, trend, liq, market_state = compute_daily_labels(
            g,
            trend_snr_hi, sc_liq_th, sc_illiq_th, depth_liq_th, depth_illiq_th,
            recompute_ret1s=recompute_ret1s,
            dayret_mode=dayret_mode,
            depth_scale=depth_scale,
        )
        save_daily_parquet(
            g, symbol, ymd, out_root, day_ret, rv, snr, trend, liq, market_state, industry, logger
        )
        append_daily_report_parquet(out_root, symbol, ymd, day_ret, rv, snr, trend, liq, market_state, industry)

        # —— 可选：月度合并 ——
        if coalesce == "monthly":
            coalesce_monthly(
                symbol=symbol,
                ymd=ymd,
                g=g.assign(
                    TradingDate=ymd,
                    DayRet=day_ret,
                    RealizedVol=rv,
                    SNR=snr,
                    TrendRegime=trend,
                    LiquidityRegime=liq,
                    MarketState=market_state,
                    Industry=industry,
                ),
                out_root=out_root,
                logger=logger,
            )

        # —— 可选：日内 episode 导出 ——
        if emit_episodes:
            emit_day_episodes(
                g=g.assign(
                    TradingDate=ymd,
                    DayRet=day_ret,
                    RealizedVol=rv,
                    SNR=snr,
                    TrendRegime=trend,
                    LiquidityRegime=liq,
                    MarketState=market_state,
                    Industry=industry,
                ),
                symbol=symbol,
                ymd=ymd,
                industry=industry,
                out_root=out_root,
                episodes_dir=episodes_dir,
                logger=logger,
            )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src_dir", required=True, help="包含 *_state17_*.parquet 的目录（仅处理 parquet）")
    ap.add_argument("--dst", required=True, help="输出根目录")
    ap.add_argument("--log_level", default="INFO")

    # 阈值（默认给出相对“紧”的示例值，可按需覆盖）
    ap.add_argument("--trend_snr_hi", type=float, default=1.2)
    ap.add_argument("--sc_liq_th", type=float, default=2e-3)
    ap.add_argument("--sc_illiq_th", type=float, default=5e-3)
    ap.add_argument("--depth_liq_th", type=float, default=5e4)
    ap.add_argument("--depth_illiq_th", type=float, default=1e4)

    # 断点续跑
    ap.add_argument("--resume", action="store_true", help="开启断点续跑：存在同日输出则跳过（默认 skip）")
    ap.add_argument("--resume_mode", choices=["skip", "overwrite"], default="skip",
                    help="skip: 已有文件跳过；overwrite: 覆盖重算写回")

    # 收益与深度控制
    ap.add_argument("--recompute_ret1s", action="store_true",
                    help="忽略文件内 Return1s，改用 MidPrice 计算对数逐秒收益")
    ap.add_argument("--dayret_mode", choices=["simple", "log"], default="log",
                    help="日收益聚合方式；log=逐秒对数收益求和再指数化，simple=首尾比")
    ap.add_argument("--depth_scale", type=float, default=100.0,
                    help="盘口深度缩放系数（深度单位为‘手’→设 100；若已是‘股’→设 1）")

    # —— 新增：月度合并与 episode 导出 ——
    ap.add_argument("--coalesce", choices=["none", "monthly"], default="none",
                    help="按股票做月度合并：dst/coalesced/<Symbol>/<Symbol>_<YYYYMM>.parquet")
    ap.add_argument("--emit-episodes", action="store_true",
                    help="基于日内逐秒标签导出 episode 表（MarketState 连续片段）")
    ap.add_argument("--episodes_dir", default="episodes",
                    help="episode 输出相对目录（位于 dst 下），默认 episodes/")

    # —— 新增：股票→行业 映射表 ——
    ap.add_argument("--stock-industry-csv", default=None,
                    help="包含‘股票代码’+‘行业’列的 CSV 路径，用于给输出文件增加 Industry 列")

    args = ap.parse_args()

    os.makedirs(args.dst, exist_ok=True)
    logger = setup_logger(args.dst, args.log_level)

    stock_industry_map = load_stock_industry_map(args.stock_industry_csv, logger)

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
                coalesce=args.coalesce,
                emit_episodes=args.emit_episodes,
                episodes_dir=args.episodes_dir,
                stock_industry_map=stock_industry_map,
            )
            logger.info(f"[完成] {p}")
        except Exception as e:
            logger.exception(f"[失败] {p}: {e}")

    # 跑完做一次整体分布汇总
    try:
        finalize_distribution_reports(args.dst, logger)
    except Exception as e:
        logger.exception(f"[汇总失败] 生成分布汇总时异常：{e}")


if __name__ == "__main__":
    main()
