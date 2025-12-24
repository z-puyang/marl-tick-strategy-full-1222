# # # -*- coding: utf-8 -*-
# # """
# # state17_pipeline-2.py
# # 构建 A 股 1s 状态特征（含撤单/提交方向/冲击成本等），并输出一致性校验日志。
# # 内存优化：仅在交易时段构造秒级网格；聚合先按“有数据的秒”，最后再对交易网格对齐。
# #
# # 本版改动：
# # - 日志文件固定为 out_dir/state17.log
# # - 一致性报告写死为代码内开关：REPORT_ENABLED = True/False（默认 True）
# #   若 True，则在 out_dir 输出：cancel_gap.csv, cancel_overlap.csv, direction_dist.csv
# # """
# #
# # import os
# # import sys
# # import argparse
# # import logging
# # import gc
# # from typing import Dict, List, Optional
# #
# # import numpy as np
# # import pandas as pd
# #
# # # ====== 写死的“是否输出一致性报告”开关（无需命令行参数）======
# # REPORT_ENABLED = True
# #
# # # ====== 一致性报告收集器 ======
# # REPORT_CANCEL_GAP = []
# # REPORT_CANCEL_OVERLAP = []
# # REPORT_DIRECTION = []
# #
# #
# # # =========================
# # # 日志
# # # =========================
# # def setup_logger(log_file: Optional[str], level: str = "INFO") -> logging.Logger:
# #     logger = logging.getLogger("state17")
# #     logger.handlers.clear()
# #     logger.setLevel(getattr(logging, level.upper(), logging.INFO))
# #
# #     fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
# #
# #     sh = logging.StreamHandler(sys.stdout)
# #     sh.setFormatter(fmt)
# #     logger.addHandler(sh)
# #
# #     if log_file:
# #         os.makedirs(os.path.dirname(log_file), exist_ok=True)
# #         fh = logging.FileHandler(log_file, encoding="utf-8")
# #         fh.setFormatter(fmt)
# #         logger.addHandler(fh)
# #
# #     return logger
# #
# #
# # # =========================
# # # 常量 & 方向映射
# # # =========================
# # # OrderType：沪={0:买,10:卖,-1:撤买,-11:撤卖}；深={1/2/3:买,11/12/13:卖,-1/-11撤单}
# # ORDER_BUY_TYPES   = {0, 1, 2, 3}
# # ORDER_SELL_TYPES  = {10, 11, 12, 13}
# # ORDER_CANCEL_BUY  = -1
# # ORDER_CANCEL_SELL = -11
# #
# # # Trade.Side：{0:主动买入, 1:主动卖出, -1:买撤, -11:卖撤}
# # TRADE_TAKER_BUY   = 0
# # TRADE_TAKER_SELL  = 1
# # TRADE_CANCEL_BUY  = -1
# # TRADE_CANCEL_SELL = -11
# #
# #
# # # =========================
# # # I/O：分块读取
# # # =========================
# # def read_csv_chunked(path: str,
# #                      usecols: List[str],
# #                      dtypes: Dict[str, str],
# #                      parse_dt: str = "DateTime",
# #                      chunksize: int = 500_000,
# #                      logger: Optional[logging.Logger] = None,
# #                      tag: str = "") -> pd.DataFrame:
# #     if not os.path.exists(path):
# #         raise FileNotFoundError(path)
# #
# #     count = 0
# #     parts = []
# #     reader = pd.read_csv(
# #         path,
# #         usecols=[c for c in usecols if c],
# #         dtype=dtypes,
# #         chunksize=chunksize,
# #         low_memory=True,
# #         encoding="utf-8",
# #         na_filter=False
# #     )
# #     for i, chunk in enumerate(reader, 1):
# #         if parse_dt in chunk.columns:
# #             chunk[parse_dt] = pd.to_datetime(chunk[parse_dt])
# #         parts.append(chunk)
# #         count += len(chunk)
# #         if logger:
# #             logger.info(f"[I/O] 读取分块 {i}, rows={len(chunk):,}, 累计={count:,} @ {tag}")
# #
# #     df = pd.concat(parts, axis=0, ignore_index=True) if parts else pd.DataFrame(columns=usecols)
# #     if logger:
# #         logger.info(f"[I/O] 完成 {tag}: {path}, total={len(df):,}")
# #     return df
# #
# #
# # # =========================
# # # 交易网格（仅交易时段）
# # # =========================
# # def build_cn_trading_grid_from_tick(tick: pd.DataFrame, freq: str) -> pd.DatetimeIndex:
# #     """
# #     基于 tick 的日期集合，构造 A股交易时段的规则时间网格：
# #     09:30:00-11:30:00，13:00:00-15:00:00（含端点），不含夜盘。
# #     """
# #     if tick.empty:
# #         return pd.DatetimeIndex([], name="DateTime")
# #
# #     dt = pd.to_datetime(tick["DateTime"])
# #     days = pd.to_datetime(dt.dt.date.unique())
# #
# #     grids: List[pd.DatetimeIndex] = []
# #     for d in days:
# #         dstr = d.strftime("%Y-%m-%d")
# #         am = pd.date_range(f"{dstr} 09:30:00", f"{dstr} 11:30:00", freq=freq)
# #         pm = pd.date_range(f"{dstr} 13:00:00", f"{dstr} 15:00:00", freq=freq)
# #         grids.append(am)
# #         grids.append(pm)
# #     if not grids:
# #         return pd.DatetimeIndex([], name="DateTime")
# #
# #     grid = grids[0]
# #     for g in grids[1:]:
# #         grid = grid.union(g)
# #     grid.name = "DateTime"
# #     return grid
# #
# #
# # # =========================
# # # Tick → 盘口特征（秒级）
# # # =========================
# # def build_book_from_tick(tick: pd.DataFrame,
# #                          freq: str,
# #                          logger: Optional[logging.Logger] = None) -> pd.DataFrame:
# #     if tick.empty:
# #         return pd.DataFrame()
# #
# #     tk = tick.copy()
# #     tk = tk.sort_values("DateTime")
# #     tk["DateTime"] = pd.to_datetime(tk["DateTime"])
# #     tk = tk.set_index("DateTime")
# #
# #     # 需要的列（缺了就补NaN）
# #     cols_need = ["BidPrice1", "AskPrice1", "BidVolume1", "AskVolume1"]
# #     for c in cols_need:
# #         if c not in tk.columns:
# #             tk[c] = np.nan
# #
# #     tk["BidPrice1"]  = tk["BidPrice1"].astype("float32")
# #     tk["AskPrice1"]  = tk["AskPrice1"].astype("float32")
# #     tk["BidVolume1"] = tk["BidVolume1"].astype("float32")
# #     tk["AskVolume1"] = tk["AskVolume1"].astype("float32")
# #
# #     # Mid/Spread
# #     tk["MidPrice"] = (tk["BidPrice1"] + tk["AskPrice1"]) / 2.0
# #     tk["Spread"]   = (tk["AskPrice1"] - tk["BidPrice1"])
# #
# #     # 深度 1-5（若仅有 L1，则退化为 L1）
# #     depth_bid_cols = [f"BidVolume{i}" for i in range(1, 6) if f"BidVolume{i}" in tk.columns]
# #     depth_ask_cols = [f"AskVolume{i}" for i in range(1, 6) if f"AskVolume{i}" in tk.columns]
# #     tk["DepthBid_1_5"] = tk[depth_bid_cols].sum(axis=1, min_count=1) if depth_bid_cols else tk["BidVolume1"]
# #     tk["DepthAsk_1_5"] = tk[depth_ask_cols].sum(axis=1, min_count=1) if depth_ask_cols else tk["AskVolume1"]
# #
# #     den = (tk["DepthBid_1_5"] + tk["DepthAsk_1_5"]).replace(0, np.nan)
# #     tk["LiquidityImbalance"] = ((tk["DepthBid_1_5"] - tk["DepthAsk_1_5"]) / den).astype("float32").fillna(0.0)
# #
# #     # 需要保留的“last”类字段
# #     last_cols = [
# #         "MidPrice","Spread","BidPrice1","AskPrice1","BidVolume1","AskVolume1",
# #         "DepthBid_1_5","DepthAsk_1_5","LiquidityImbalance"
# #     ]
# #     if "TotalVolume" in tk.columns:
# #         tk["TotalVolume"] = tk["TotalVolume"].astype("float32")
# #         last_cols.append("TotalVolume")
# #     if "TotalTurnover" in tk.columns:
# #         tk["TotalTurnover"] = tk["TotalTurnover"].astype("float32")
# #         last_cols.append("TotalTurnover")
# #
# #     # -------- 核心：只按“有数据的秒”聚合 --------
# #     sec = tk.index.floor(freq)
# #     per_sec = tk[last_cols].groupby(sec, sort=True).last()
# #     per_sec.index.name = "DateTime"
# #
# #     # 波动/收益（近似：1s=0，5s滚动std）
# #     mid = per_sec["MidPrice"].astype("float64")
# #     per_sec["Volatility1s"] = 0.0
# #     per_sec["Volatility5s"] = mid.rolling(5, min_periods=1).std(ddof=0).astype("float32")
# #     per_sec["Return1s"] = (mid / mid.shift(1) - 1.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
# #     per_sec["Return5s"] = (mid / mid.shift(5) - 1.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
# #
# #     # 只构造交易时段网格，避免全时段膨胀
# #     grid = build_cn_trading_grid_from_tick(tick, freq)
# #     book_1s = per_sec.reindex(grid).ffill()
# #
# #     # 压精度
# #     for c in book_1s.columns:
# #         if book_1s[c].dtype.kind == "f":
# #             book_1s[c] = book_1s[c].astype("float32")
# #
# #     if logger:
# #         logger.info(f"[STEP] 盘口基础特征完成；交易网格 bars={len(book_1s):,}")
# #     return book_1s
# #
# #
# # # =========================
# # # 方向判定（基于 Trade.Side）
# # # =========================
# # def classify_trade_side(side: pd.Series) -> pd.Series:
# #     out = pd.Series(index=side.index, dtype="object")
# #     out.loc[side == TRADE_TAKER_BUY]   = "buy_trade"
# #     out.loc[side == TRADE_TAKER_SELL]  = "sell_trade"
# #     out.loc[side == TRADE_CANCEL_BUY]  = "buy_cancel"
# #     out.loc[side == TRADE_CANCEL_SELL] = "sell_cancel"
# #     return out
# #
# #
# # # =========================
# # # 成交/撤单（来自 trade.Side）
# # # =========================
# # def aggregate_trade(trade_df: pd.DataFrame,
# #                     book_1s: pd.DataFrame,
# #                     freq: str,
# #                     logger: Optional[logging.Logger]) -> pd.DataFrame:
# #     if trade_df.empty:
# #         return pd.DataFrame(index=book_1s.index)
# #
# #     t = trade_df[["DateTime", "Side", "Price", "Volume"]].copy()
# #     t["DateTime"] = pd.to_datetime(t["DateTime"])
# #     t = t.sort_values("DateTime").set_index("DateTime")
# #     t["type"] = classify_trade_side(t["Side"])
# #
# #     sec = t.index.floor(freq)
# #
# #     # 计数
# #     trade_cnt = sec.value_counts().sort_index().rename("trade_cnt").astype("int32")
# #
# #     # vwap & slippage（仅成交）
# #     traded = t[t["type"].isin(["buy_trade", "sell_trade"])].copy()
# #     if len(traded):
# #         tsec = traded.index.floor(freq)
# #         vol_per_sec = traded.groupby(tsec)["Volume"].sum()
# #         money_per_sec = traded.assign(_money=traded["Price"] * traded["Volume"]).groupby(tsec)["_money"].sum()
# #         vwap = (money_per_sec / vol_per_sec).astype("float32").rename("vwap")
# #
# #         # slippage
# #         px = book_1s[["BidPrice1", "AskPrice1"]]
# #         px_at_trade = px.reindex(traded.index, method="ffill")
# #         ask1 = px_at_trade["AskPrice1"].to_numpy(dtype="float64", copy=False)
# #         bid1 = px_at_trade["BidPrice1"].to_numpy(dtype="float64", copy=False)
# #         price = traded["Price"].to_numpy(dtype="float64", copy=False)
# #         tdir  = traded["type"].to_numpy()
# #
# #         slip = np.full(len(traded), np.nan, dtype="float64")
# #         mb = (tdir == "buy_trade"); ms = (tdir == "sell_trade")
# #         if mb.any(): slip[mb] = price[mb] - ask1[mb]
# #         if ms.any(): slip[ms] = bid1[ms] - price[ms]
# #         traded["_slip"] = slip.astype("float32")
# #         SlippageMedian = traded.groupby(tsec)["_slip"].median().astype("float32").rename("SlippageMedian")
# #     else:
# #         vwap = pd.Series(dtype="float32", name="vwap")
# #         SlippageMedian = pd.Series(dtype="float32", name="SlippageMedian")
# #
# #     # 买卖量
# #     is_buy  = t["type"].eq("buy_trade")
# #     is_sell = t["type"].eq("sell_trade")
# #     buy_vol  = t.loc[is_buy,  "Volume"].groupby(sec[is_buy]).sum().astype("float32").rename("buy_vol")
# #     sell_vol = t.loc[is_sell, "Volume"].groupby(sec[is_sell]).sum().astype("float32").rename("sell_vol")
# #
# #     # 撤单
# #     is_cancel = t["type"].isin(["buy_cancel", "sell_cancel"])
# #     cancel_cnt = sec[is_cancel].value_counts().sort_index().astype("int32").rename("cancel_cnt")
# #     cancel_vol = t.loc[is_cancel, "Volume"].groupby(sec[is_cancel]).sum().astype("float32").rename("cancel_vol")
# #
# #     out = pd.concat([trade_cnt, buy_vol, sell_vol, cancel_cnt, cancel_vol, vwap, SlippageMedian], axis=1)
# #     out.index.name = "DateTime"
# #     out = out.reindex(book_1s.index)
# #
# #     out["TradeIntensity"] = out["trade_cnt"].fillna(0).astype("int32")
# #     # 填充
# #     for c in ["buy_vol","sell_vol","cancel_cnt","cancel_vol","trade_cnt","TradeIntensity","vwap","SlippageMedian"]:
# #         if c in out:
# #             if out[c].dtype.kind == "f":
# #                 out[c] = out[c].fillna(0.0).astype("float32")
# #             else:
# #                 out[c] = out[c].fillna(0).astype("int32")
# #
# #     if logger:
# #         logger.info("[STEP] 成交/撤单/滑点 聚合完成")
# #     return out
# #
# #
# # # =========================
# # # 提交单 / 冲击成本（来自 order.OrderType）
# # # =========================
# # def aggregate_order(order_df: pd.DataFrame,
# #                     book_1s: pd.DataFrame,
# #                     freq: str,
# #                     logger: Optional[logging.Logger]) -> pd.DataFrame:
# #     if order_df.empty:
# #         return pd.DataFrame(index=book_1s.index)
# #
# #     o = order_df[["DateTime", "Price", "Volume", "OrderType"]].copy()
# #     o["DateTime"] = pd.to_datetime(o["DateTime"])
# #     o = o.sort_values("DateTime").set_index("DateTime")
# #
# #     sec = o.index.floor(freq)
# #
# #     order_total_cnt = sec.value_counts().sort_index().astype("int32").rename("order_total_cnt")
# #     order_total_vol = o["Volume"].groupby(sec).sum().astype("float32").rename("order_total_vol")
# #
# #     # 提交方向（不含撤单）
# #     is_buy  = o["OrderType"].isin(ORDER_BUY_TYPES)
# #     is_sell = o["OrderType"].isin(ORDER_SELL_TYPES)
# #     is_submit = is_buy | is_sell
# #
# #     submit_cnt      = sec[is_submit].value_counts().sort_index().astype("int32").rename("submit_cnt")
# #     submit_buy_cnt  = sec[is_buy].value_counts().sort_index().astype("int32").rename("submit_buy_cnt")
# #     submit_sell_cnt = sec[is_sell].value_counts().sort_index().astype("int32").rename("submit_sell_cnt")
# #
# #     submit_buy_vol  = o.loc[is_buy,  "Volume"].groupby(sec[is_buy]).sum().astype("float32").rename("submit_buy_vol")
# #     submit_sell_vol = o.loc[is_sell, "Volume"].groupby(sec[is_sell]).sum().astype("float32").rename("submit_sell_vol")
# #
# #     # 冲击成本（每笔 submit vol / 对手盘 L1）
# #     if is_submit.any():
# #         depth_at = book_1s[["BidVolume1","AskVolume1"]].reindex(o.index, method="ffill")
# #         opp = pd.Series(index=o.index, dtype="float32")
# #         opp.loc[is_buy]  = depth_at.loc[is_buy,  "AskVolume1"].astype("float32")
# #         opp.loc[is_sell] = depth_at.loc[is_sell, "BidVolume1"].astype("float32")
# #         impact = (o.loc[is_submit, "Volume"].astype("float32") / opp.loc[is_submit].replace(0, np.nan)).replace([np.inf,-np.inf], np.nan)
# #         DepthImpact = impact.groupby(sec[is_submit]).median().fillna(0.0).astype("float32").rename("DepthImpact")
# #     else:
# #         DepthImpact = pd.Series(dtype="float32", name="DepthImpact")
# #
# #     out = pd.concat([
# #         order_total_cnt, order_total_vol,
# #         submit_cnt, submit_buy_cnt, submit_sell_cnt, submit_buy_vol, submit_sell_vol,
# #         DepthImpact
# #     ], axis=1)
# #     out.index.name = "DateTime"
# #     out = out.reindex(book_1s.index).fillna(0)
# #
# #     if logger:
# #         logger.info("[STEP] 提交单/冲击成本 聚合完成（向量化）")
# #     return out
# #
# #
# # # =========================
# # # 一致性校验（返回结果用于报告）
# # # =========================
# # def validate_consistency(symbol: str,
# #                          order_df: pd.DataFrame,
# #                          trade_df: pd.DataFrame,
# #                          freq: str,
# #                          logger: Optional[logging.Logger]):
# #     """
# #     返回三份结果字典（用于报告）：
# #     - cancel_gap:  trade 撤单 vs order 撤单 的总量对比与差异率
# #     - cancel_overlap: 秒级一致/差异率
# #     - direction: 提交方向 & 成交方向 分布与占比
# #     """
# #     try:
# #         # --- trade 撤单 ---
# #         td = trade_df[["DateTime","Side","Volume"]].copy()
# #         td["DateTime"] = pd.to_datetime(td["DateTime"])
# #         td = td.sort_values("DateTime").set_index("DateTime")
# #
# #         is_t_cancel = td["Side"].isin([TRADE_CANCEL_BUY, TRADE_CANCEL_SELL])
# #         t_cancel_cnt = int(is_t_cancel.sum())
# #         t_cancel_vol = float(td.loc[is_t_cancel, "Volume"].sum())
# #
# #         tsec_cnt = is_t_cancel.groupby(pd.Grouper(freq=freq)).sum().rename("t_cancel_sec_cnt")
# #         tsec_vol = td.loc[is_t_cancel, "Volume"].groupby(pd.Grouper(freq=freq)).sum().rename("t_cancel_sec_vol")
# #
# #         # --- order 撤单 ---
# #         od = order_df[["DateTime","OrderType","Volume"]].copy()
# #         od["DateTime"] = pd.to_datetime(od["DateTime"])
# #         od = od.sort_values("DateTime").set_index("DateTime")
# #
# #         is_o_cancel = od["OrderType"].isin([ORDER_CANCEL_BUY, ORDER_CANCEL_SELL])
# #         o_cancel_cnt = int(is_o_cancel.sum())
# #         o_cancel_vol = float(od.loc[is_o_cancel, "Volume"].sum())
# #
# #         osec_cnt = is_o_cancel.groupby(pd.Grouper(freq=freq)).sum().rename("o_cancel_sec_cnt")
# #         osec_vol = od.loc[is_o_cancel,"Volume"].groupby(pd.Grouper(freq=freq)).sum().rename("o_cancel_sec_vol")
# #
# #         # --- 对比（总量）
# #         def _ratio(a, b):
# #             a = float(a); b = float(b)
# #             if (a + b) == 0: return 0.0
# #             return abs(a - b) / max(a, b)
# #
# #         cnt_gap = _ratio(t_cancel_cnt, o_cancel_cnt)
# #         vol_gap = _ratio(t_cancel_vol, o_cancel_vol)
# #
# #         logger.info(f"[CHK][{symbol}] 撤单总量（trade vs order）: "
# #                     f"count={t_cancel_cnt:,} vs {o_cancel_cnt:,} (gap={cnt_gap:.2%}); "
# #                     f"vol={t_cancel_vol:,.0f} vs {o_cancel_vol:,.0f} (gap={vol_gap:.2%})")
# #
# #         # --- 秒级重合率
# #         sec = pd.concat([tsec_cnt, osec_cnt, tsec_vol, osec_vol], axis=1).fillna(0)
# #         same_cnt = (sec["t_cancel_sec_cnt"] == sec["o_cancel_sec_cnt"]).mean()
# #         same_vol = (np.isclose(sec["t_cancel_sec_vol"], sec["o_cancel_sec_vol"])).mean()
# #         diff_cnt = 1.0 - same_cnt
# #         diff_vol = 1.0 - same_vol
# #
# #         logger.info(f"[CHK][{symbol}] 撤单秒级重合：count一致率={same_cnt:.2%}，count差异率={diff_cnt:.2%}；"
# #                     f"vol一致率={same_vol:.2%}，vol差异率={diff_vol:.2%}")
# #
# #         # --- 提交方向分布（不含撤单）
# #         sub_buy  = od["OrderType"].isin(ORDER_BUY_TYPES).sum()
# #         sub_sell = od["OrderType"].isin(ORDER_SELL_TYPES).sum()
# #         sub_all = sub_buy + sub_sell
# #
# #         if sub_all > 0:
# #             logger.info(f"[CHK][{symbol}] 提交方向分布：buy={sub_buy:,} ({sub_buy/sub_all:.2%}), "
# #                         f"sell={sub_sell:,} ({sub_sell/sub_all:.2%}), total={sub_all:,}")
# #             submit_buy_ratio  = sub_buy / sub_all
# #             submit_sell_ratio = sub_sell / sub_all
# #         else:
# #             logger.info(f"[CHK][{symbol}] 提交方向分布：无提交记录")
# #             submit_buy_ratio = submit_sell_ratio = 0.0
# #
# #         # --- 成交方向分布
# #         taker_buy  = (td["Side"] == TRADE_TAKER_BUY).sum()
# #         taker_sell = (td["Side"] == TRADE_TAKER_SELL).sum()
# #         taker_all  = taker_buy + taker_sell
# #         if taker_all > 0:
# #             logger.info(f"[CHK][{symbol}] 成交方向分布：taker_buy={taker_buy:,} ({taker_buy/taker_all:.2%}), "
# #                         f"taker_sell={taker_sell:,} ({taker_sell/taker_all:.2%}), total={taker_all:,}")
# #             taker_buy_ratio  = taker_buy / taker_all
# #             taker_sell_ratio = taker_sell / taker_all
# #         else:
# #             logger.info(f"[CHK][{symbol}] 成交方向分布：无成交记录")
# #             taker_buy_ratio = taker_sell_ratio = 0.0
# #
# #         # ==== 返回三块结果 ====
# #         cancel_gap = dict(symbol=symbol,
# #                           t_cancel_cnt=t_cancel_cnt, o_cancel_cnt=o_cancel_cnt, cnt_gap=cnt_gap,
# #                           t_cancel_vol=t_cancel_vol, o_cancel_vol=o_cancel_vol, vol_gap=vol_gap)
# #
# #         cancel_overlap = dict(symbol=symbol,
# #                               same_cnt_rate=float(same_cnt), diff_cnt_rate=float(diff_cnt),
# #                               same_vol_rate=float(same_vol), diff_vol_rate=float(diff_vol))
# #
# #         direction = dict(symbol=symbol,
# #                          submit_buy=int(sub_buy), submit_sell=int(sub_sell), submit_total=int(sub_all),
# #                          submit_buy_ratio=float(submit_buy_ratio), submit_sell_ratio=float(submit_sell_ratio),
# #                          taker_buy=int(taker_buy), taker_sell=int(taker_sell), taker_total=int(taker_all),
# #                          taker_buy_ratio=float(taker_buy_ratio), taker_sell_ratio=float(taker_sell_ratio))
# #
# #         return cancel_gap, cancel_overlap, direction
# #
# #     except Exception as e:
# #         if logger:
# #             logger.warning(f"[CHK][{symbol}] 一致性校验失败：{e}")
# #         return (dict(symbol=symbol, error=str(e)),
# #                 dict(symbol=symbol, error=str(e)),
# #                 dict(symbol=symbol, error=str(e)))
# #
# #
# # # =========================
# # # 合并 & 派生指标
# # # =========================
# # def merge_blocks(symbol: str,
# #                  book_1s: pd.DataFrame,
# #                  trade_df: pd.DataFrame,
# #                  order_df: pd.DataFrame,
# #                  freq: str,
# #                  logger: Optional[logging.Logger]) -> pd.DataFrame:
# #
# #     trade_agg = aggregate_trade(trade_df, book_1s, freq, logger)
# #     order_agg = aggregate_order(order_df, book_1s, freq, logger)
# #     st = book_1s.join(trade_agg, how="left").join(order_agg, how="left")
# #
# #     # SpreadCostRatio
# #     st["SpreadCostRatio"] = (st["Spread"] / st["MidPrice"]).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
# #
# #     # OrderFlowImbalance
# #     if {"submit_buy_vol", "submit_sell_vol"}.issubset(st.columns):
# #         num = st["submit_buy_vol"] - st["submit_sell_vol"]
# #         den = (st["submit_buy_vol"] + st["submit_sell_vol"]).replace(0, np.nan)
# #         st["OrderFlowImbalance"] = (num / den).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
# #     else:
# #         st["OrderFlowImbalance"] = 0.0
# #
# #     # CancelRatio
# #     if {"cancel_cnt", "submit_cnt"}.issubset(st.columns):
# #         den = st["submit_cnt"].replace(0, np.nan)
# #         st["CancelRatio"] = (st["cancel_cnt"] / den).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
# #     else:
# #         st["CancelRatio"] = 0.0
# #
# #     # 确保输出字段齐全并按顺序
# #     cols_out = [
# #         "MidPrice","Spread","SpreadCostRatio",
# #         "BidPrice1","AskPrice1","BidVolume1","AskVolume1",
# #         "DepthBid_1_5","DepthAsk_1_5","LiquidityImbalance",
# #         "Return1s","Return5s","Volatility1s","Volatility5s",
# #         "TradeIntensity","SlippageMedian","vwap",
# #         "buy_vol","sell_vol","TotalVolume","TotalTurnover",
# #         "submit_cnt","submit_buy_cnt","submit_sell_cnt","submit_buy_vol","submit_sell_vol",
# #         "cancel_cnt","cancel_vol","OrderFlowImbalance","CancelRatio","DepthImpact",
# #         "order_total_cnt","order_total_vol"
# #     ]
# #     for c in cols_out:
# #         if c not in st.columns:
# #             st[c] = 0.0
# #
# #     st = st[cols_out].copy()
# #     st = st.reset_index().rename(columns={"index": "DateTime"})
# #     st["Symbol"] = symbol
# #
# #     final_cols = [
# #         "MidPrice","Spread","SpreadCostRatio",
# #         "BidPrice1","AskPrice1","BidVolume1","AskVolume1",
# #         "DepthBid_1_5","DepthAsk_1_5","LiquidityImbalance",
# #         "Return1s","Return5s","Volatility1s","Volatility5s",
# #         "TradeIntensity","SlippageMedian","vwap",
# #         "buy_vol","sell_vol","TotalVolume","TotalTurnover",
# #         "submit_cnt","submit_buy_cnt","submit_sell_cnt","submit_buy_vol","submit_sell_vol",
# #         "cancel_cnt","cancel_vol","OrderFlowImbalance","CancelRatio","DepthImpact",
# #         "order_total_cnt","order_total_vol",
# #         "DateTime","Symbol"
# #     ]
# #     st = st.reindex(columns=final_cols)
# #
# #     # 精度压缩
# #     for c in st.columns:
# #         if c in ("DateTime","Symbol"):
# #             continue
# #         if st[c].dtype.kind in ("f","i","u"):
# #             st[c] = st[c].astype("float32")
# #
# #     # 简单质量概览
# #     with np.errstate(divide="ignore", invalid="ignore"):
# #         nan_rate = st.drop(columns=["DateTime","Symbol"]).isna().mean().mean()
# #     if logger:
# #         logger.info(f"[CHK][{symbol}] 输出表 NaN 平均占比：{nan_rate:.4%}；"
# #                     f"CancelRatio>1 占比：{(st['CancelRatio']>1).mean():.4%}；"
# #                     f"OrderFlowImbalance ∉[-1,1] 占比：{((st['OrderFlowImbalance']<-1)|(st['OrderFlowImbalance']>1)).mean():.4%}")
# #
# #     return st
# #
# #
# # # =========================
# # # 主流程：读取 → 校验 → 组装 → 输出
# # # =========================
# # def build_state(symbol: str,
# #                 tick_df: pd.DataFrame,
# #                 order_df: pd.DataFrame,
# #                 trade_df: pd.DataFrame,
# #                 freq: str,
# #                 logger: Optional[logging.Logger]) -> pd.DataFrame:
# #
# #     if tick_df.empty:
# #         raise ValueError("Tick 为空，无法构建盘口特征")
# #
# #     # 一致性校验：返回报告
# #     cg, co, dd = validate_consistency(symbol, order_df, trade_df, freq, logger)
# #
# #     # 若开启报告：收集
# #     if REPORT_ENABLED:
# #         try:
# #             REPORT_CANCEL_GAP.append(cg)
# #             REPORT_CANCEL_OVERLAP.append(co)
# #             REPORT_DIRECTION.append(dd)
# #         except Exception:
# #             pass
# #
# #     # 构建与合并
# #     book_1s = build_book_from_tick(tick_df, freq=freq, logger=logger)
# #     st = merge_blocks(symbol, book_1s, trade_df, order_df, freq=freq, logger=logger)
# #     return st
# #
# #
# # def detect_symbols(in_dir: str) -> List[str]:
# #     syms = []
# #     for fn in os.listdir(in_dir):
# #         if fn.endswith("_tick_normalized.csv"):
# #             code = fn.split("_tick_normalized.csv")[0]
# #             syms.append(code)
# #     return sorted(syms)
# #
# #
# # def main():
# #     parser = argparse.ArgumentParser()
# #     parser.add_argument("build-states", nargs="?", help="构建状态特征", default="build-states")
# #     parser.add_argument("--in_dir", required=True)
# #     parser.add_argument("--out_dir", required=True)
# #     parser.add_argument("--freq", default="1s")
# #     parser.add_argument("--log_level", default="INFO")
# #     parser.add_argument("--chunksize_tick", type=int, default=500_000)
# #     parser.add_argument("--chunksize_order", type=int, default=500_000)
# #     parser.add_argument("--chunksize_trade", type=int, default=500_000)
# #     args = parser.parse_args()
# #
# #     in_dir  = args.in_dir
# #     out_dir = args.out_dir
# #     os.makedirs(out_dir, exist_ok=True)
# #
# #     # 写死日志路径：out_dir/state17.log
# #     log_path = os.path.join(out_dir, "second35.log")
# #     logger = setup_logger(log_path, args.log_level)
# #
# #     symbols = detect_symbols(in_dir)
# #     if not symbols:
# #         logger.error("未发现股票（按 *_tick_normalized.csv 推断）")
# #         sys.exit(1)
# #
# #     logger.info(f"发现 {len(symbols)} 支股票: {symbols}")
# #
# #     for sym in symbols:
# #         logger.info(f"[{sym}] 开始处理 ...")
# #
# #         tick_path  = os.path.join(in_dir, f"{sym}_tick_normalized.csv")
# #         order_path = os.path.join(in_dir, f"{sym}_order_normalized.csv")
# #         trade_path = os.path.join(in_dir, f"{sym}_trade_normalized.csv")
# #
# #         # --- 列定义 ---
# #         tick_usecols = [
# #             "SecuCode","TradingDay","TickTime","TickTimeDiff","Price","DealNum","Volume","Turnover",
# #             "TotalDealNum","TotalVolume","TotalTurnover","TotalBidVolume","TotalAskVolume","WeightBidPrice","WeightAskPrice",
# #             "AskPrice1","AskVolume1","AskPrice2","AskVolume2","AskPrice3","AskVolume3","AskPrice4","AskVolume4","AskPrice5","AskVolume5",
# #             "AskPrice6","AskVolume6","AskPrice7","AskVolume7","AskPrice8","AskVolume8","AskPrice9","AskVolume9","AskPrice10","AskVolume10",
# #             "BidPrice1","BidVolume1","BidPrice2","BidVolume2","BidPrice3","BidVolume3","BidPrice4","BidVolume4","BidPrice5","BidVolume5",
# #             "BidPrice6","BidVolume6","BidPrice7","BidVolume7","BidPrice8","BidVolume8","BidPrice9","BidVolume9","BidPrice10","BidVolume10",
# #             "BidOrder1","BidOrder2","BidOrder3","BidOrder4","BidOrder5","BidOrder6","BidOrder7","BidOrder8","BidOrder9","BidOrder10",
# #             "AskOrder1","AskOrder2","AskOrder3","AskOrder4","AskOrder5","AskOrder6","AskOrder7","AskOrder8","AskOrder9","AskOrder10",
# #             "DateTime"
# #         ]
# #         tick_dtypes = {c: "float32" for c in tick_usecols if c not in ("SecuCode","TradingDay","TickTime","DateTime")}
# #         tick_dtypes.update({
# #             "SecuCode": "int32",
# #             "TradingDay": "int32",
# #             "TickTime": "int32",
# #         })
# #
# #         order_usecols = ["SecuCode","TradingDay","OrderTime","OrderID","Price","Volume","OrderType","Channel","BizIndex","DBOrderID","DateTime"]
# #         order_dtypes  = {
# #             "SecuCode":"int32","TradingDay":"int32","OrderTime":"int32","OrderID":"int64",
# #             "Price":"float32","Volume":"float32","OrderType":"int32","Channel":"int32","BizIndex":"float32","DBOrderID":"float32"
# #         }
# #
# #         trade_usecols = ["SecuCode","TradingDay","DealTime","BuyID","SellID","DealID","Price","Volume","Side","Channel","BizIndex","DateTime"]
# #         trade_dtypes  = {
# #             "SecuCode":"int32","TradingDay":"int32","DealTime":"int32","BuyID":"int64","SellID":"int64","DealID":"int64",
# #             "Price":"float32","Volume":"float32","Side":"int32","Channel":"int32","BizIndex":"float32"
# #         }
# #
# #         # --- 读取 ---
# #         tick_df  = read_csv_chunked(tick_path,  tick_usecols,  tick_dtypes,  parse_dt="DateTime", chunksize=args.chunksize_tick,  logger=logger, tag="Tick")
# #         order_df = read_csv_chunked(order_path, order_usecols, order_dtypes, parse_dt="DateTime", chunksize=args.chunksize_order, logger=logger, tag="Order")
# #         trade_df = read_csv_chunked(trade_path, trade_usecols, trade_dtypes, parse_dt="DateTime", chunksize=args.chunksize_trade, logger=logger, tag="Trade")
# #
# #         # --- 构建状态 ---
# #         st = build_state(sym, tick_df, order_df, trade_df, freq=args.freq, logger=logger)
# #
# #         # --- 输出 ---
# #         csv_path = os.path.join(out_dir, f"{sym}_state17_{args.freq}.csv")
# #         pq_path  = os.path.join(out_dir, f"{sym}_state17_{args.freq}.parquet")
# #
# #         st.to_csv(csv_path, index=False)
# #         saved_parquet = False
# #         try:
# #             import pyarrow  # noqa: F401
# #             st.to_parquet(pq_path, index=False)
# #             saved_parquet = True
# #         except Exception as e:
# #             logger.warning(f"写 Parquet 失败（将仅输出 CSV）：{e}")
# #
# #         logger.info(f"[{sym}] 已保存 CSV → {csv_path}")
# #         if saved_parquet:
# #             logger.info(f"[{sym}] 已保存 Parquet → {pq_path}")
# #
# #         # 释放
# #         del tick_df, order_df, trade_df, st
# #         gc.collect()
# #
# #     # ===== 在主流程末尾：若开启报告，统一落盘 =====
# #     if REPORT_ENABLED:
# #         try:
# #             pd.DataFrame(REPORT_CANCEL_GAP).to_csv(os.path.join(out_dir, "cancel_gap.csv"), index=False, encoding="utf-8-sig")
# #             pd.DataFrame(REPORT_CANCEL_OVERLAP).to_csv(os.path.join(out_dir, "cancel_overlap.csv"), index=False, encoding="utf-8-sig")
# #             pd.DataFrame(REPORT_DIRECTION).to_csv(os.path.join(out_dir, "direction_dist.csv"), index=False, encoding="utf-8-sig")
# #             logger.info("[REPORT] 已输出一致性报告：cancel_gap.csv, cancel_overlap.csv, direction_dist.csv")
# #         except Exception as e:
# #             logger.warning(f"[REPORT] 写报告失败：{e}")
# #
# #
# # if __name__ == "__main__":
# #     main()
#
#
#
#
#
#
#
#
#
#
#
#
#
#
#


# -*- coding: utf-8 -*-
"""
state17_pipeline-2.py
构建 A 股 1s 状态特征（含撤单/提交方向/冲击成本等），并输出一致性校验日志。
内存优化：仅在交易时段构造秒级网格；聚合先按“有数据的秒”，最后再对交易网格对齐。

本版改动：
- 日志文件固定为 out_dir/state17.log
- 一致性报告写死为代码内开关：REPORT_ENABLED = True/False（默认 True）
  若 True，则在 out_dir 输出：cancel_gap.csv, cancel_overlap.csv, direction_dist.csv
- 【本次修改】输入从 CSV 改为 Parquet（仅读取 .parquet）
"""

import os
import sys
import argparse
import logging
import gc
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

# ====== 写死的“是否输出一致性报告”开关（无需命令行参数）======
REPORT_ENABLED = True

# ====== 一致性报告收集器 ======
REPORT_CANCEL_GAP = []
REPORT_CANCEL_OVERLAP = []
REPORT_DIRECTION = []


# =========================
# 日志
# =========================
def setup_logger(log_file: Optional[str], level: str = "INFO") -> logging.Logger:
    logger = logging.getLogger("state17")
    logger.handlers.clear()
    logger.setLevel(getattr(logging, level.upper(), logging.INFO))

    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)

    return logger


# =========================
# 常量 & 方向映射
# =========================
# OrderType：沪={0:买,10:卖,-1:撤买,-11:撤卖}；深={1/2/3:买,11/12/13:卖,-1/-11撤单}
ORDER_BUY_TYPES   = {0, 1, 2, 3}
ORDER_SELL_TYPES  = {10, 11, 12, 13}
ORDER_CANCEL_BUY  = -1
ORDER_CANCEL_SELL = -11

# Trade.Side：{0:主动买入, 1:主动卖出, -1:买撤, -11:卖撤}
TRADE_TAKER_BUY   = 0
TRADE_TAKER_SELL  = 1
TRADE_CANCEL_BUY  = -1
TRADE_CANCEL_SELL = -11


# =========================
# I/O：读取 Parquet（选择列 + 类型规整）
# =========================
def read_parquet_selected(path: str,
                          usecols: List[str],
                          dtypes: Dict[str, str],
                          parse_dt: str = "DateTime",
                          logger: Optional[logging.Logger] = None,
                          tag: str = "") -> pd.DataFrame:
    """
    仅读取 Parquet 文件，按 usecols 选择列；按 dtypes 进行类型压缩；parse_dt 列转为 datetime。
    """
    if not os.path.exists(path):
        raise FileNotFoundError(path)

    # 只取存在的列，避免 parquet 中缺列时报错
    try:
        df = pd.read_parquet(path, columns=usecols)
    except Exception as e:
        # 若 parquet 列集与 usecols 不完全一致，退而只读交集
        import pyarrow.parquet as pq
        schema_cols = [f.name for f in pq.ParquetFile(path).schema_arrow]
        real_cols = [c for c in usecols if c in schema_cols]
        df = pd.read_parquet(path, columns=real_cols)

    # 统一列顺序（缺失列补 NaN）
    for c in usecols:
        if c not in df.columns:
            df[c] = np.nan
    df = df[usecols]

    # 解析日期
    if parse_dt in df.columns:
        # 兼容已为 datetime 或者字符串/整数的情况
        df[parse_dt] = pd.to_datetime(df[parse_dt], errors="coerce")

    # 类型规整（尽量与 dtypes 对齐）
    for c, tp in dtypes.items():
        if c in df.columns:
            # 避免将 datetime 列强转
            if c == parse_dt:
                continue
            try:
                df[c] = df[c].astype(tp)
            except Exception:
                # 对于无法直接转换的列，尽量先转为数值再 astype
                if df[c].dtype.kind not in ("f", "i", "u", "b"):
                    df[c] = pd.to_numeric(df[c], errors="coerce")
                try:
                    df[c] = df[c].astype(tp)
                except Exception:
                    # 转换失败则保持现状
                    pass

    if logger:
        logger.info(f"[I/O] 完成 {tag}: {path}, total={len(df):,}")

    return df


# =========================
# 交易网格（仅交易时段）
# =========================
def build_cn_trading_grid_from_tick(tick: pd.DataFrame, freq: str) -> pd.DatetimeIndex:
    """
    基于 tick 的日期集合，构造 A股交易时段的规则时间网格：
    09:30:00-11:30:00，13:00:00-15:00:00（含端点），不含夜盘。
    """
    if tick.empty:
        return pd.DatetimeIndex([], name="DateTime")

    dt = pd.to_datetime(tick["DateTime"])
    days = pd.to_datetime(dt.dt.date.unique())

    grids: List[pd.DatetimeIndex] = []
    for d in days:
        dstr = d.strftime("%Y-%m-%d")
        am = pd.date_range(f"{dstr} 09:30:00", f"{dstr} 11:30:00", freq=freq)
        pm = pd.date_range(f"{dstr} 13:00:00", f"{dstr} 15:00:00", freq=freq)
        grids.append(am)
        grids.append(pm)
    if not grids:
        return pd.DatetimeIndex([], name="DateTime")

    grid = grids[0]
    for g in grids[1:]:
        grid = grid.union(g)
    grid.name = "DateTime"
    return grid


# =========================
# Tick → 盘口特征（秒级）
# =========================
def build_book_from_tick(tick: pd.DataFrame,
                         freq: str,
                         logger: Optional[logging.Logger] = None) -> pd.DataFrame:
    if tick.empty:
        return pd.DataFrame()

    tk = tick.copy()
    tk = tk.sort_values("DateTime")
    tk["DateTime"] = pd.to_datetime(tk["DateTime"])
    tk = tk.set_index("DateTime")

    # 需要的列（缺了就补NaN）
    cols_need = ["BidPrice1", "AskPrice1", "BidVolume1", "AskVolume1"]
    for c in cols_need:
        if c not in tk.columns:
            tk[c] = np.nan

    tk["BidPrice1"]  = tk["BidPrice1"].astype("float32")
    tk["AskPrice1"]  = tk["AskPrice1"].astype("float32")
    tk["BidVolume1"] = tk["BidVolume1"].astype("float32")
    tk["AskVolume1"] = tk["AskVolume1"].astype("float32")

    # Mid/Spread
    tk["MidPrice"] = (tk["BidPrice1"] + tk["AskPrice1"]) / 2.0
    tk["Spread"]   = (tk["AskPrice1"] - tk["BidPrice1"])

    # 深度 1-5（若仅有 L1，则退化为 L1）
    depth_bid_cols = [f"BidVolume{i}" for i in range(1, 6) if f"BidVolume{i}" in tk.columns]
    depth_ask_cols = [f"AskVolume{i}" for i in range(1, 6) if f"AskVolume{i}" in tk.columns]
    tk["DepthBid_1_5"] = tk[depth_bid_cols].sum(axis=1, min_count=1) if depth_bid_cols else tk["BidVolume1"]
    tk["DepthAsk_1_5"] = tk[depth_ask_cols].sum(axis=1, min_count=1) if depth_ask_cols else tk["AskVolume1"]

    den = (tk["DepthBid_1_5"] + tk["DepthAsk_1_5"]).replace(0, np.nan)
    tk["LiquidityImbalance"] = ((tk["DepthBid_1_5"] - tk["DepthAsk_1_5"]) / den).astype("float32").fillna(0.0)

    # 需要保留的“last”类字段
    last_cols = [
        "MidPrice","Spread","BidPrice1","AskPrice1","BidVolume1","AskVolume1",
        "DepthBid_1_5","DepthAsk_1_5","LiquidityImbalance"
    ]
    if "TotalVolume" in tk.columns:
        tk["TotalVolume"] = tk["TotalVolume"].astype("float32")
        last_cols.append("TotalVolume")
    if "TotalTurnover" in tk.columns:
        tk["TotalTurnover"] = tk["TotalTurnover"].astype("float32")
        last_cols.append("TotalTurnover")

    # -------- 核心：只按“有数据的秒”聚合 --------
    sec = tk.index.floor(freq)
    per_sec = tk[last_cols].groupby(sec, sort=True).last()
    per_sec.index.name = "DateTime"

    # 波动/收益（近似：1s=0，5s滚动std）
    mid = per_sec["MidPrice"].astype("float64")
    per_sec["Volatility1s"] = 0.0
    per_sec["Volatility5s"] = mid.rolling(5, min_periods=1).std(ddof=0).astype("float32")
    per_sec["Return1s"] = (mid / mid.shift(1) - 1.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
    per_sec["Return5s"] = (mid / mid.shift(5) - 1.0).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")

    # 只构造交易时段网格，避免全时段膨胀
    grid = build_cn_trading_grid_from_tick(tick, freq)
    book_1s = per_sec.reindex(grid).ffill()

    # 压精度
    for c in book_1s.columns:
        if book_1s[c].dtype.kind == "f":
            book_1s[c] = book_1s[c].astype("float32")

    if logger:
        logger.info(f"[STEP] 盘口基础特征完成；交易网格 bars={len(book_1s):,}")
    return book_1s


# =========================
# 方向判定（基于 Trade.Side）
# =========================
def classify_trade_side(side: pd.Series) -> pd.Series:
    out = pd.Series(index=side.index, dtype="object")
    out.loc[side == TRADE_TAKER_BUY]   = "buy_trade"
    out.loc[side == TRADE_TAKER_SELL]  = "sell_trade"
    out.loc[side == TRADE_CANCEL_BUY]  = "buy_cancel"
    out.loc[side == TRADE_CANCEL_SELL] = "sell_cancel"
    return out


# =========================
# 成交/撤单（来自 trade.Side）
# =========================
def aggregate_trade(trade_df: pd.DataFrame,
                    book_1s: pd.DataFrame,
                    freq: str,
                    logger: Optional[logging.Logger]) -> pd.DataFrame:
    if trade_df.empty:
        return pd.DataFrame(index=book_1s.index)

    t = trade_df[["DateTime", "Side", "Price", "Volume"]].copy()
    t["DateTime"] = pd.to_datetime(t["DateTime"])
    t = t.sort_values("DateTime").set_index("DateTime")
    t["type"] = classify_trade_side(t["Side"])

    sec = t.index.floor(freq)

    # 计数
    trade_cnt = sec.value_counts().sort_index().rename("trade_cnt").astype("int32")

    # vwap & slippage（仅成交）
    traded = t[t["type"].isin(["buy_trade", "sell_trade"])].copy()
    if len(traded):
        tsec = traded.index.floor(freq)
        vol_per_sec = traded.groupby(tsec)["Volume"].sum()
        money_per_sec = traded.assign(_money=traded["Price"] * traded["Volume"]).groupby(tsec)["_money"].sum()
        vwap = (money_per_sec / vol_per_sec).astype("float32").rename("vwap")

        # slippage
        px = book_1s[["BidPrice1", "AskPrice1"]]
        px_at_trade = px.reindex(traded.index, method="ffill")
        ask1 = px_at_trade["AskPrice1"].to_numpy(dtype="float64", copy=False)
        bid1 = px_at_trade["BidPrice1"].to_numpy(dtype="float64", copy=False)
        price = traded["Price"].to_numpy(dtype="float64", copy=False)
        tdir  = traded["type"].to_numpy()

        slip = np.full(len(traded), np.nan, dtype="float64")
        mb = (tdir == "buy_trade"); ms = (tdir == "sell_trade")
        if mb.any(): slip[mb] = price[mb] - ask1[mb]
        if ms.any(): slip[ms] = bid1[ms] - price[ms]
        traded["_slip"] = slip.astype("float32")
        SlippageMedian = traded.groupby(tsec)["_slip"].median().astype("float32").rename("SlippageMedian")
    else:
        vwap = pd.Series(dtype="float32", name="vwap")
        SlippageMedian = pd.Series(dtype="float32", name="SlippageMedian")

    # 买卖量
    is_buy  = t["type"].eq("buy_trade")
    is_sell = t["type"].eq("sell_trade")
    buy_vol  = t.loc[is_buy,  "Volume"].groupby(sec[is_buy]).sum().astype("float32").rename("buy_vol")
    sell_vol = t.loc[is_sell, "Volume"].groupby(sec[is_sell]).sum().astype("float32").rename("sell_vol")

    # 撤单
    is_cancel = t["type"].isin(["buy_cancel", "sell_cancel"])
    cancel_cnt = sec[is_cancel].value_counts().sort_index().astype("int32").rename("cancel_cnt")
    cancel_vol = t.loc[is_cancel, "Volume"].groupby(sec[is_cancel]).sum().astype("float32").rename("cancel_vol")

    out = pd.concat([trade_cnt, buy_vol, sell_vol, cancel_cnt, cancel_vol, vwap, SlippageMedian], axis=1)
    out.index.name = "DateTime"
    out = out.reindex(book_1s.index)

    out["TradeIntensity"] = out["trade_cnt"].fillna(0).astype("int32")
    # 填充
    for c in ["buy_vol","sell_vol","cancel_cnt","cancel_vol","trade_cnt","TradeIntensity","vwap","SlippageMedian"]:
        if c in out:
            if out[c].dtype.kind == "f":
                out[c] = out[c].fillna(0.0).astype("float32")
            else:
                out[c] = out[c].fillna(0).astype("int32")

    if logger:
        logger.info("[STEP] 成交/撤单/滑点 聚合完成")
    return out


# =========================
# 提交单 / 冲击成本（来自 order.OrderType）
# =========================
def aggregate_order(order_df: pd.DataFrame,
                    book_1s: pd.DataFrame,
                    freq: str,
                    logger: Optional[logging.Logger]) -> pd.DataFrame:
    if order_df.empty:
        return pd.DataFrame(index=book_1s.index)

    o = order_df[["DateTime", "Price", "Volume", "OrderType"]].copy()
    o["DateTime"] = pd.to_datetime(o["DateTime"])
    o = o.sort_values("DateTime").set_index("DateTime")

    sec = o.index.floor(freq)

    order_total_cnt = sec.value_counts().sort_index().astype("int32").rename("order_total_cnt")
    order_total_vol = o["Volume"].groupby(sec).sum().astype("float32").rename("order_total_vol")

    # 提交方向（不含撤单）
    is_buy  = o["OrderType"].isin(ORDER_BUY_TYPES)
    is_sell = o["OrderType"].isin(ORDER_SELL_TYPES)
    is_submit = is_buy | is_sell

    submit_cnt      = sec[is_submit].value_counts().sort_index().astype("int32").rename("submit_cnt")
    submit_buy_cnt  = sec[is_buy].value_counts().sort_index().astype("int32").rename("submit_buy_cnt")
    submit_sell_cnt = sec[is_sell].value_counts().sort_index().astype("int32").rename("submit_sell_cnt")

    submit_buy_vol  = o.loc[is_buy,  "Volume"].groupby(sec[is_buy]).sum().astype("float32").rename("submit_buy_vol")
    submit_sell_vol = o.loc[is_sell, "Volume"].groupby(sec[is_sell]).sum().astype("float32").rename("submit_sell_vol")

    # 冲击成本（每笔 submit vol / 对手盘 L1）
    if is_submit.any():
        depth_at = book_1s[["BidVolume1","AskVolume1"]].reindex(o.index, method="ffill")
        opp = pd.Series(index=o.index, dtype="float32")
        opp.loc[is_buy]  = depth_at.loc[is_buy,  "AskVolume1"].astype("float32")
        opp.loc[is_sell] = depth_at.loc[is_sell, "BidVolume1"].astype("float32")
        impact = (o.loc[is_submit, "Volume"].astype("float32") / opp.loc[is_submit].replace(0, np.nan)).replace([np.inf,-np.inf], np.nan)
        DepthImpact = impact.groupby(sec[is_submit]).median().fillna(0.0).astype("float32").rename("DepthImpact")
    else:
        DepthImpact = pd.Series(dtype="float32", name="DepthImpact")

    out = pd.concat([
        order_total_cnt, order_total_vol,
        submit_cnt, submit_buy_cnt, submit_sell_cnt, submit_buy_vol, submit_sell_vol,
        DepthImpact
    ], axis=1)
    out.index.name = "DateTime"
    out = out.reindex(book_1s.index).fillna(0)

    if logger:
        logger.info("[STEP] 提交单/冲击成本 聚合完成（向量化）")
    return out


# =========================
# 一致性校验（返回结果用于报告）
# =========================
def validate_consistency(symbol: str,
                         order_df: pd.DataFrame,
                         trade_df: pd.DataFrame,
                         freq: str,
                         logger: Optional[logging.Logger]):
    """
    返回三份结果字典（用于报告）：
    - cancel_gap:  trade 撤单 vs order 撤单 的总量对比与差异率
    - cancel_overlap: 秒级一致/差异率
    - direction: 提交方向 & 成交方向 分布与占比
    """
    try:
        # --- trade 撤单 ---
        td = trade_df[["DateTime","Side","Volume"]].copy()
        td["DateTime"] = pd.to_datetime(td["DateTime"])
        td = td.sort_values("DateTime").set_index("DateTime")

        is_t_cancel = td["Side"].isin([TRADE_CANCEL_BUY, TRADE_CANCEL_SELL])
        t_cancel_cnt = int(is_t_cancel.sum())
        t_cancel_vol = float(td.loc[is_t_cancel, "Volume"].sum())

        tsec_cnt = is_t_cancel.groupby(pd.Grouper(freq=freq)).sum().rename("t_cancel_sec_cnt")
        tsec_vol = td.loc[is_t_cancel, "Volume"].groupby(pd.Grouper(freq=freq)).sum().rename("t_cancel_sec_vol")

        # --- order 撤单 ---
        od = order_df[["DateTime","OrderType","Volume"]].copy()
        od["DateTime"] = pd.to_datetime(od["DateTime"])
        od = od.sort_values("DateTime").set_index("DateTime")

        is_o_cancel = od["OrderType"].isin([ORDER_CANCEL_BUY, ORDER_CANCEL_SELL])
        o_cancel_cnt = int(is_o_cancel.sum())
        o_cancel_vol = float(od.loc[is_o_cancel, "Volume"].sum())

        osec_cnt = is_o_cancel.groupby(pd.Grouper(freq=freq)).sum().rename("o_cancel_sec_cnt")
        osec_vol = od.loc[is_o_cancel,"Volume"].groupby(pd.Grouper(freq=freq)).sum().rename("o_cancel_sec_vol")

        # --- 对比（总量）
        def _ratio(a, b):
            a = float(a); b = float(b)
            if (a + b) == 0: return 0.0
            return abs(a - b) / max(a, b)

        cnt_gap = _ratio(t_cancel_cnt, o_cancel_cnt)
        vol_gap = _ratio(t_cancel_vol, o_cancel_vol)

        logger.info(f"[CHK][{symbol}] 撤单总量（trade vs order）: "
                    f"count={t_cancel_cnt:,} vs {o_cancel_cnt:,} (gap={cnt_gap:.2%}); "
                    f"vol={t_cancel_vol:,.0f} vs {o_cancel_vol:,.0f} (gap={vol_gap:.2%})")

        # --- 秒级重合率
        sec = pd.concat([tsec_cnt, osec_cnt, tsec_vol, osec_vol], axis=1).fillna(0)
        same_cnt = (sec["t_cancel_sec_cnt"] == sec["o_cancel_sec_cnt"]).mean()
        same_vol = (np.isclose(sec["t_cancel_sec_vol"], sec["o_cancel_sec_vol"])).mean()
        diff_cnt = 1.0 - same_cnt
        diff_vol = 1.0 - same_vol

        logger.info(f"[CHK][{symbol}] 撤单秒级重合：count一致率={same_cnt:.2%}，count差异率={diff_cnt:.2%}；"
                    f"vol一致率={same_vol:.2%}，vol差异率={diff_vol:.2%}")

        # --- 提交方向分布（不含撤单）
        sub_buy  = od["OrderType"].isin(ORDER_BUY_TYPES).sum()
        sub_sell = od["OrderType"].isin(ORDER_SELL_TYPES).sum()
        sub_all = sub_buy + sub_sell

        if sub_all > 0:
            logger.info(f"[CHK][{symbol}] 提交方向分布：buy={sub_buy:,} ({sub_buy/sub_all:.2%}), "
                        f"sell={sub_sell:,} ({sub_sell/sub_all:.2%}), total={sub_all:,}")
            submit_buy_ratio  = sub_buy / sub_all
            submit_sell_ratio = sub_sell / sub_all
        else:
            logger.info(f"[CHK][{symbol}] 提交方向分布：无提交记录")
            submit_buy_ratio = submit_sell_ratio = 0.0

        # --- 成交方向分布
        taker_buy  = (td["Side"] == TRADE_TAKER_BUY).sum()
        taker_sell = (td["Side"] == TRADE_TAKER_SELL).sum()
        taker_all  = taker_buy + taker_sell
        if taker_all > 0:
            logger.info(f"[CHK][{symbol}] 成交方向分布：taker_buy={taker_buy:,} ({taker_buy/taker_all:.2%}), "
                        f"taker_sell={taker_sell:,} ({taker_sell/taker_all:.2%}), total={taker_all:,}")
            taker_buy_ratio  = taker_buy / taker_all
            taker_sell_ratio = taker_sell / taker_all
        else:
            logger.info(f"[CHK][{symbol}] 成交方向分布：无成交记录")
            taker_buy_ratio = taker_sell_ratio = 0.0

        # ==== 返回三块结果 ====
        cancel_gap = dict(symbol=symbol,
                          t_cancel_cnt=t_cancel_cnt, o_cancel_cnt=o_cancel_cnt, cnt_gap=cnt_gap,
                          t_cancel_vol=t_cancel_vol, o_cancel_vol=o_cancel_vol, vol_gap=vol_gap)

        cancel_overlap = dict(symbol=symbol,
                              same_cnt_rate=float(same_cnt), diff_cnt_rate=float(diff_cnt),
                              same_vol_rate=float(same_vol), diff_vol_rate=float(diff_vol))

        direction = dict(symbol=symbol,
                         submit_buy=int(sub_buy), submit_sell=int(sub_sell), submit_total=int(sub_all),
                         submit_buy_ratio=float(submit_buy_ratio), submit_sell_ratio=float(submit_sell_ratio),
                         taker_buy=int(taker_buy), taker_sell=int(taker_sell), taker_total=int(taker_all),
                         taker_buy_ratio=float(taker_buy_ratio), taker_sell_ratio=float(taker_sell_ratio))

        return cancel_gap, cancel_overlap, direction

    except Exception as e:
        if logger:
            logger.warning(f"[CHK][{symbol}] 一致性校验失败：{e}")
        return (dict(symbol=symbol, error=str(e)),
                dict(symbol=symbol, error=str(e)),
                dict(symbol=symbol, error=str(e)))


# =========================
# 合并 & 派生指标
# =========================
def merge_blocks(symbol: str,
                 book_1s: pd.DataFrame,
                 trade_df: pd.DataFrame,
                 order_df: pd.DataFrame,
                 freq: str,
                 logger: Optional[logging.Logger]) -> pd.DataFrame:

    trade_agg = aggregate_trade(trade_df, book_1s, freq, logger)
    order_agg = aggregate_order(order_df, book_1s, freq, logger)
    st = book_1s.join(trade_agg, how="left").join(order_agg, how="left")

    # SpreadCostRatio
    st["SpreadCostRatio"] = (st["Spread"] / st["MidPrice"]).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")

    # OrderFlowImbalance
    if {"submit_buy_vol", "submit_sell_vol"}.issubset(st.columns):
        num = st["submit_buy_vol"] - st["submit_sell_vol"]
        den = (st["submit_buy_vol"] + st["submit_sell_vol"]).replace(0, np.nan)
        st["OrderFlowImbalance"] = (num / den).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
    else:
        st["OrderFlowImbalance"] = 0.0

    # CancelRatio
    if {"cancel_cnt", "submit_cnt"}.issubset(st.columns):
        den = st["submit_cnt"].replace(0, np.nan)
        st["CancelRatio"] = (st["cancel_cnt"] / den).replace([np.inf, -np.inf], np.nan).fillna(0.0).astype("float32")
    else:
        st["CancelRatio"] = 0.0

    # 确保输出字段齐全并按顺序
    cols_out = [
        "MidPrice","Spread","SpreadCostRatio",
        "BidPrice1","AskPrice1","BidVolume1","AskVolume1",
        "DepthBid_1_5","DepthAsk_1_5","LiquidityImbalance",
        "Return1s","Return5s","Volatility1s","Volatility5s",
        "TradeIntensity","SlippageMedian","vwap",
        "buy_vol","sell_vol","TotalVolume","TotalTurnover",
        "submit_cnt","submit_buy_cnt","submit_sell_cnt","submit_buy_vol","submit_sell_vol",
        "cancel_cnt","cancel_vol","OrderFlowImbalance","CancelRatio","DepthImpact",
        "order_total_cnt","order_total_vol"
    ]
    for c in cols_out:
        if c not in st.columns:
            st[c] = 0.0

    st = st[cols_out].copy()
    st = st.reset_index().rename(columns={"index": "DateTime"})
    st["Symbol"] = symbol

    final_cols = [
        "MidPrice","Spread","SpreadCostRatio",
        "BidPrice1","AskPrice1","BidVolume1","AskVolume1",
        "DepthBid_1_5","DepthAsk_1_5","LiquidityImbalance",
        "Return1s","Return5s","Volatility1s","Volatility5s",
        "TradeIntensity","SlippageMedian","vwap",
        "buy_vol","sell_vol","TotalVolume","TotalTurnover",
        "submit_cnt","submit_buy_cnt","submit_sell_cnt","submit_buy_vol","submit_sell_vol",
        "cancel_cnt","cancel_vol","OrderFlowImbalance","CancelRatio","DepthImpact",
        "order_total_cnt","order_total_vol",
        "DateTime","Symbol"
    ]
    st = st.reindex(columns=final_cols)

    # 精度压缩
    for c in st.columns:
        if c in ("DateTime","Symbol"):
            continue
        if st[c].dtype.kind in ("f","i","u"):
            st[c] = st[c].astype("float32")

    # 简单质量概览
    with np.errstate(divide="ignore", invalid="ignore"):
        nan_rate = st.drop(columns=["DateTime","Symbol"]).isna().mean().mean()
    if logger:
        logger.info(f"[CHK][{symbol}] 输出表 NaN 平均占比：{nan_rate:.4%}；"
                    f"CancelRatio>1 占比：{(st['CancelRatio']>1).mean():.4%}；"
                    f"OrderFlowImbalance ∉[-1,1] 占比：{((st['OrderFlowImbalance']<-1)|(st['OrderFlowImbalance']>1)).mean():.4%}")

    return st


# =========================
# 主流程：读取 → 校验 → 组装 → 输出
# =========================
def build_state(symbol: str,
                tick_df: pd.DataFrame,
                order_df: pd.DataFrame,
                trade_df: pd.DataFrame,
                freq: str,
                logger: Optional[logging.Logger]) -> pd.DataFrame:

    if tick_df.empty:
        raise ValueError("Tick 为空，无法构建盘口特征")

    # 一致性校验：返回报告
    cg, co, dd = validate_consistency(symbol, order_df, trade_df, freq, logger)

    # 若开启报告：收集
    if REPORT_ENABLED:
        try:
            REPORT_CANCEL_GAP.append(cg)
            REPORT_CANCEL_OVERLAP.append(co)
            REPORT_DIRECTION.append(dd)
        except Exception:
            pass

    # 构建与合并
    book_1s = build_book_from_tick(tick_df, freq=freq, logger=logger)
    st = merge_blocks(symbol, book_1s, trade_df, order_df, freq=freq, logger=logger)
    return st


def detect_symbols(in_dir: str) -> List[str]:
    syms = []
    for fn in os.listdir(in_dir):
        if fn.endswith("_tick_normalized.parquet"):
            code = fn.split("_tick_normalized.parquet")[0]
            syms.append(code)
    return sorted(syms)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("build-states", nargs="?", help="构建状态特征", default="build-states")
    parser.add_argument("--in_dir", required=True)
    parser.add_argument("--out_dir", required=True)
    parser.add_argument("--freq", default="1s")
    parser.add_argument("--log_level", default="INFO")
    parser.add_argument("--chunksize_tick", type=int, default=500_000)
    parser.add_argument("--chunksize_order", type=int, default=500_000)
    parser.add_argument("--chunksize_trade", type=int, default=500_000)
    args = parser.parse_args()

    in_dir  = args.in_dir
    out_dir = args.out_dir
    os.makedirs(out_dir, exist_ok=True)

    # 写死日志路径：out_dir/state17.log （下行保持你现有命名 second35.log，不改其它逻辑）
    log_path = os.path.join(out_dir, "second35.log")
    logger = setup_logger(log_path, args.log_level)

    symbols = detect_symbols(in_dir)
    if not symbols:
        logger.error("未发现股票（按 *_tick_normalized.parquet 推断）")
        sys.exit(1)

    logger.info(f"发现 {len(symbols)} 支股票: {symbols}")

    for sym in symbols:
        logger.info(f"[{sym}] 开始处理 ...")

        # ========== 新增：断点续跑检查（3行）==========
        pq_path = os.path.join(out_dir, f"{sym}_state17_{args.freq}.parquet")  # 目标输出文件路径
        if os.path.exists(pq_path):  # 检查文件是否已存在
            logger.info(f"[{sym}] 目标文件已存在，跳过处理 → {pq_path}")
            continue  # 跳过当前标的，直接处理下一个
        # ==============================================
    
        tick_path  = os.path.join(in_dir, f"{sym}_tick_normalized.parquet")
        order_path = os.path.join(in_dir, f"{sym}_order_normalized.parquet")
        trade_path = os.path.join(in_dir, f"{sym}_trade_normalized.parquet")

        # --- 列定义 ---
        tick_usecols = [
            "SecuCode","TradingDay","TickTime","TickTimeDiff","Price","DealNum","Volume","Turnover",
            "TotalDealNum","TotalVolume","TotalTurnover","TotalBidVolume","TotalAskVolume","WeightBidPrice","WeightAskPrice",
            "AskPrice1","AskVolume1","AskPrice2","AskVolume2","AskPrice3","AskVolume3","AskPrice4","AskVolume4","AskPrice5","AskVolume5",
            "AskPrice6","AskVolume6","AskPrice7","AskVolume7","AskPrice8","AskVolume8","AskPrice9","AskVolume9","AskPrice10","AskVolume10",
            "BidPrice1","BidVolume1","BidPrice2","BidVolume2","BidPrice3","BidVolume3","BidPrice4","BidVolume4","BidPrice5","BidVolume5",
            "BidPrice6","BidVolume6","BidPrice7","BidVolume7","BidPrice8","BidVolume8","BidPrice9","BidVolume9","BidPrice10","BidVolume10",
            "BidOrder1","BidOrder2","BidOrder3","BidOrder4","BidOrder5","BidOrder6","BidOrder7","BidOrder8","BidOrder9","BidOrder10",
            "AskOrder1","AskOrder2","AskOrder3","AskOrder4","AskOrder5","AskOrder6","AskOrder7","AskOrder8","AskOrder9","AskOrder10",
            "DateTime"
        ]
        tick_dtypes = {c: "float32" for c in tick_usecols if c not in ("SecuCode","TradingDay","TickTime","DateTime")}
        tick_dtypes.update({
            "SecuCode": "int32",
            "TradingDay": "int32",
            "TickTime": "int32",
        })

        order_usecols = ["SecuCode","TradingDay","OrderTime","OrderID","Price","Volume","OrderType","Channel","BizIndex","DBOrderID","DateTime"]
        order_dtypes  = {
            "SecuCode":"int32","TradingDay":"int32","OrderTime":"int32","OrderID":"int64",
            "Price":"float32","Volume":"float32","OrderType":"int32","Channel":"int32","BizIndex":"float32","DBOrderID":"float32"
        }

        trade_usecols = ["SecuCode","TradingDay","DealTime","BuyID","SellID","DealID","Price","Volume","Side","Channel","BizIndex","DateTime"]
        trade_dtypes  = {
            "SecuCode":"int32","TradingDay":"int32","DealTime":"int32","BuyID":"int64","SellID":"int64","DealID":"int64",
            "Price":"float32","Volume":"float32","Side":"int32","Channel":"int32","BizIndex":"float32"
        }

        # --- 读取（Parquet） ---
        tick_df  = read_parquet_selected(tick_path,  tick_usecols,  tick_dtypes,  parse_dt="DateTime", logger=logger, tag="Tick")
        order_df = read_parquet_selected(order_path, order_usecols, order_dtypes, parse_dt="DateTime", logger=logger, tag="Order")
        trade_df = read_parquet_selected(trade_path, trade_usecols, trade_dtypes, parse_dt="DateTime", logger=logger, tag="Trade")

        # --- 构建状态 ---
        st = build_state(sym, tick_df, order_df, trade_df, freq=args.freq, logger=logger)

        # --- 输出 ---
        #csv_path = os.path.join(out_dir, f"{sym}_state17_{args.freq}.csv")
        # #st.to_csv(csv_path, index=False)
        #saved_parquet = False
        pq_path  = os.path.join(out_dir, f"{sym}_state17_{args.freq}.parquet")
        st.to_parquet(pq_path, index=False)
        logger.info(f"[{sym}] 已保存 Parquet → {pq_path}")

        # 释放
        del tick_df, order_df, trade_df, st
        gc.collect()

    # ===== 在主流程末尾：若开启报告，统一落盘 =====
    if REPORT_ENABLED:
        try:
            pd.DataFrame(REPORT_CANCEL_GAP).to_csv(os.path.join(out_dir, "cancel_gap.csv"), index=False, encoding="utf-8-sig")
            pd.DataFrame(REPORT_CANCEL_OVERLAP).to_csv(os.path.join(out_dir, "cancel_overlap.csv"), index=False, encoding="utf-8-sig")
            pd.DataFrame(REPORT_DIRECTION).to_csv(os.path.join(out_dir, "direction_dist.csv"), index=False, encoding="utf-8-sig")
            logger.info("[REPORT] 已输出一致性报告：cancel_gap.csv, cancel_overlap.csv, direction_dist.csv")
        except Exception as e:
            logger.warning(f"[REPORT] 写报告失败：{e}")


if __name__ == "__main__":
    main()



