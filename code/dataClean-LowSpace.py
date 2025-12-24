# # # # -*- coding: utf-8 -*-
# # # """
# # # ZIP内CSV -> 流式清洗 -> 时间规范化 -> 直接写 Parquet（无中间 cleaned 文件）
# # # 特性：
# # # - 多目录 --src-dirs，自动识别 trade/order/tick（文件名或父目录名）
# # # - 固定输出 Schema（含 DateTime），写入前强制对齐并 cast，解决 string/null、int/float 摇摆
# # # - 仅写 *_normalized.parquet，压缩算法默认 zstd
# # # - .part 临时文件 + 原子重命名，避免 0KB
# # # - 断点续跑：--resume（skip|overwrite）
# # # - 实时时间戳日志（终端 + 文件）
# # # - 单股报告 + 总汇总 CSV
# # # 依赖：pandas, pyarrow, numpy
# # # """
# # #
# # # import os
# # # import re
# # # import zipfile
# # # from datetime import datetime
# # # from collections import Counter, defaultdict
# # # from typing import Dict, List, Tuple, Optional
# # #
# # # import numpy as np
# # # import pandas as pd
# # # import pyarrow as pa
# # # import pyarrow.parquet as pq
# # #
# # #
# # # # ---------------- 日志 ----------------
# # # class Logger:
# # #     def __init__(self, log_path: str):
# # #         self.log_path = log_path
# # #         os.makedirs(os.path.dirname(log_path), exist_ok=True)
# # #         with open(log_path, "w", encoding="utf-8") as f:
# # #             f.write(f"==== 清洗任务开始 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ====\n")
# # #
# # #     def write(self, msg: str, level="INFO", console=True):
# # #         ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
# # #         line = f"[{ts}] [{level}] {msg}"
# # #         if console:
# # #             print(line)
# # #         with open(self.log_path, "a", encoding="utf-8") as f:
# # #             f.write(line + "\n")
# # #
# # #
# # # # ---------------- 业务：时间规范化 ----------------
# # # def normalize_time(df: pd.DataFrame, date_col: str, time_col: str) -> pd.DataFrame:
# # #     df = df.copy()
# # #     df[date_col] = df[date_col].astype(str).str.split(".").str[0].str.zfill(8)
# # #     df[time_col] = df[time_col].astype(str).str.split(".").str[0].str.zfill(9)
# # #     sec_part = df[time_col].str[:6]
# # #     ms_part = pd.to_numeric(df[time_col].str[6:], errors="coerce").fillna(0).astype(int)
# # #     df["DateTime"] = pd.to_datetime(df[date_col] + sec_part, format="%Y%m%d%H%M%S", errors="coerce") \
# # #                      + pd.to_timedelta(ms_part, unit="ms")
# # #     return df
# # #
# # #
# # # def validate_datetime(df: pd.DataFrame, date_col: str, time_col: str) -> List[str]:
# # #     errors = []
# # #     if date_col not in df.columns or time_col not in df.columns or "DateTime" not in df.columns:
# # #         errors.append("缺少关键列")
# # #         return errors
# # #     if not df[date_col].dropna().astype(str).str.match(r"^\d{8}$").all():
# # #         errors.append(f"{date_col} 列未全部为8位数字")
# # #     if not df[time_col].dropna().astype(str).str.match(r"^\d{9}$").all():
# # #         errors.append(f"{time_col} 列未全部为9位数字")
# # #     if df["DateTime"].isna().any():
# # #         errors.append("DateTime 列存在无法解析的值")
# # #     return errors
# # #
# # #
# # # # ---------------- 固定 Schema 定义（关键！） ----------------
# # # def build_norm_schema(t: str) -> pa.Schema:
# # #     """
# # #     按类型固定规范化后的输出 schema（允许空值，nullable=True）
# # #     可根据你的真实字段补充/调整。
# # #     """
# # #     if t == "trade":
# # #         fields = [
# # #             pa.field("SecuCode", pa.int64()),
# # #             pa.field("TradingDay", pa.string()),
# # #             pa.field("DealTime", pa.string()),
# # #             pa.field("BuyID", pa.int64()),
# # #             pa.field("SellID", pa.int64()),
# # #             pa.field("DealID", pa.int64()),
# # #             pa.field("Price", pa.int64()),
# # #             pa.field("Volume", pa.float64()),
# # #             pa.field("Side", pa.int64()),
# # #             pa.field("Channel", pa.int64()),
# # #             pa.field("BizIndex", pa.float64()),      # 固定 double，避免 int/double 摇摆
# # #             pa.field("DateTime", pa.timestamp("ns")),
# # #         ]
# # #     elif t == "order":
# # #         fields = [
# # #             pa.field("SecuCode", pa.int64()),
# # #             pa.field("TradingDay", pa.string()),
# # #             pa.field("OrderTime", pa.string()),
# # #             pa.field("OrderID", pa.int64()),
# # #             pa.field("Price", pa.int64()),
# # #             pa.field("Volume", pa.float64()),
# # #             pa.field("OrderType", pa.int64()),
# # #             pa.field("Channel", pa.int64()),
# # #             pa.field("BizIndex", pa.int64()),
# # #             pa.field("DBOrderID", pa.float64()),
# # #             pa.field("DateTime", pa.timestamp("ns")),
# # #         ]
# # #     elif t == "tick":
# # #         fields = [
# # #             pa.field("SecuCode", pa.int64()),
# # #             pa.field("TradingDay", pa.string()),
# # #             pa.field("TickTime", pa.string()),
# # #             pa.field("Price", pa.int64()),
# # #             pa.field("Volume", pa.float64()),
# # #             pa.field("Channel", pa.int64()),
# # #             pa.field("BizIndex", pa.float64()),
# # #             pa.field("DateTime", pa.timestamp("ns")),
# # #         ]
# # #     else:
# # #         raise ValueError(f"unknown type: {t}")
# # #     return pa.schema(fields)
# # #
# # #
# # # def coerce_chunk_to_schema(df: pd.DataFrame, schema: pa.Schema) -> pa.Table:
# # #     """
# # #     将 pandas 分块对齐到固定 schema：
# # #     - 缺列补空，多列丢弃
# # #     - 按目标列序重排
# # #     - 粗规范 pandas dtype，随后 Arrow 强制 cast 到 schema
# # #     """
# # #     df = df.copy()
# # #
# # #     # 补齐缺失列；多余列丢弃
# # #     for name in schema.names:
# # #         if name not in df.columns:
# # #             typ = schema.field(name).type
# # #             df[name] = None if pa.types.is_string(typ) else np.nan
# # #     df = df[[*schema.names]]
# # #
# # #     # 初步规范 pandas dtype（避免 object/混型）
# # #     for field in schema:
# # #         name = field.name
# # #         typ = field.type
# # #         if pa.types.is_string(typ):
# # #             df[name] = df[name].astype("string")  # pandas StringDtype（可空）
# # #         elif pa.types.is_integer(typ):
# # #             df[name] = pd.to_numeric(df[name], errors="coerce").astype("Int64")
# # #         elif pa.types.is_floating(typ):
# # #             df[name] = pd.to_numeric(df[name], errors="coerce").astype("float64")
# # #         elif pa.types.is_timestamp(typ):
# # #             if not np.issubdtype(df[name].dtype, np.datetime64):
# # #                 df[name] = pd.to_datetime(df[name], errors="coerce")
# # #
# # #     tbl = pa.Table.from_pandas(df, preserve_index=False)
# # #     if tbl.schema != schema:
# # #         tbl = tbl.cast(schema, safe=False)
# # #     return tbl
# # #
# # #
# # # def open_norm_writer(out_path: str, schema: pa.Schema, compression="zstd"):
# # #     """
# # #     使用固定 schema 打开 .part 临时 writer；返回 (writer, tmp_path)
# # #     """
# # #     tmp = out_path + ".part"
# # #     os.makedirs(os.path.dirname(out_path), exist_ok=True)
# # #     if os.path.exists(tmp):
# # #         os.remove(tmp)
# # #     return pq.ParquetWriter(tmp, schema, compression=compression), tmp
# # #
# # #
# # # # ---------------- 清洗器 ----------------
# # # class Cleaner:
# # #     def __init__(self, logger: Logger, out_dir: str, compression="zstd",
# # #                  chunk_size: int = 500_000, resume=False, resume_mode="skip"):
# # #         self.logger = logger
# # #         self.out_dir = out_dir
# # #         self.compression = compression
# # #         self.chunk_size = chunk_size
# # #         self.resume = bool(resume)
# # #         self.resume_mode = resume_mode.lower()
# # #         os.makedirs(self.out_dir, exist_ok=True)
# # #         os.makedirs(os.path.join(self.out_dir, "reports"), exist_ok=True)
# # #
# # #         # writer 句柄
# # #         self._writers: Dict[Tuple[str, str], pq.ParquetWriter] = {}
# # #         self._tmp_paths: Dict[Tuple[str, str], str] = {}
# # #         self._final_paths: Dict[Tuple[str, str], str] = {}
# # #
# # #         # 汇总
# # #         self._report_rows = []
# # #         self.valid_trade_sides = {0, 1, -1, -11}
# # #
# # #     # ---- 清洗规则 ----
# # #     def clean_trade(self, df: pd.DataFrame) -> pd.DataFrame:
# # #         if df is None or df.empty:
# # #             return df
# # #         if "Side" not in df.columns:
# # #             return df.iloc[0:0]
# # #         df = df[df["Side"].isin(self.valid_trade_sides)]
# # #         if "Volume" in df.columns:
# # #             df = df[df["Volume"] > 0]
# # #         if "Price" in df.columns:
# # #             m1 = df["Side"].isin([0, 1]) & (df["Price"] > 0)
# # #             m2 = df["Side"].isin([-1, -11]) & (df["Price"] == 0)
# # #             df = df[m1 | m2]
# # #         return df
# # #
# # #     def clean_order(self, df: pd.DataFrame) -> pd.DataFrame:
# # #         if df is None or df.empty:
# # #             return df
# # #         if "Price" in df.columns:
# # #             df = df[df["Price"] > 0]
# # #         if "Volume" in df.columns:
# # #             df = df[df["Volume"] > 0]
# # #         return df
# # #
# # #     def clean_tick(self, df: pd.DataFrame) -> pd.DataFrame:
# # #         if df is None or df.empty:
# # #             return df
# # #         if "Price" in df.columns:
# # #             df = df[df["Price"] > 0]
# # #         return df
# # #
# # #     @staticmethod
# # #     def date_cols(t: str):
# # #         return {
# # #             "trade": ("TradingDay", "DealTime"),
# # #             "order": ("TradingDay", "OrderTime"),
# # #             "tick":  ("TradingDay", "TickTime"),
# # #         }.get(t, (None, None))
# # #
# # #     # ---- parquet 有效性（断点续跑用） ----
# # #     @staticmethod
# # #     def parquet_valid(path: str) -> bool:
# # #         try:
# # #             if (not os.path.exists(path)) or os.path.getsize(path) <= 0:
# # #                 return False
# # #             pf = pq.ParquetFile(path)
# # #             return pf.metadata is not None and pf.metadata.num_row_groups > 0
# # #         except Exception:
# # #             return False
# # #
# # #     # ---- writer 生命周期 ----
# # #     def ensure_writer(self, code: str, t: str, schema: pa.Schema):
# # #         key = (code, t)
# # #         if key in self._writers:
# # #             return
# # #         final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
# # #
# # #         # 断点续跑：skip 模式且目标有效 → 不创建 writer，直接跳过写入
# # #         if self.resume and self.resume_mode == "skip" and self.parquet_valid(final_path):
# # #             self._writers[key] = None
# # #             self._final_paths[key] = final_path
# # #             self._tmp_paths[key] = final_path + ".part"
# # #             self.logger.write(f"[RESUME] 跳过写入：{final_path}")
# # #             return
# # #
# # #         writer, tmp = open_norm_writer(final_path, schema, compression=self.compression)
# # #         self._writers[key] = writer
# # #         self._final_paths[key] = final_path
# # #         self._tmp_paths[key] = tmp
# # #
# # #     def finalize_writer(self, key: Tuple[str, str]):
# # #         writer = self._writers.get(key)
# # #         final_path = self._final_paths.get(key)
# # #         tmp_path = self._tmp_paths.get(key)
# # #         if writer is not None:
# # #             try:
# # #                 writer.close()
# # #             except Exception as e:
# # #                 self.logger.write(f"关闭 writer 失败：{final_path} | {e}", "WARN")
# # #             try:
# # #                 os.replace(tmp_path, final_path)
# # #             except Exception as e:
# # #                 self.logger.write(f"重命名失败：{tmp_path} -> {final_path} | {e}", "ERROR")
# # #         # 清理注册
# # #         for d in (self._writers, self._final_paths, self._tmp_paths):
# # #             if key in d:
# # #                 del d[key]
# # #
# # #     def close_all(self):
# # #         for k in list(self._writers.keys()):
# # #             self.finalize_writer(k)
# # #
# # #     # ---- 主处理：一个 (code,type) 下的所有 members ----
# # #     def run_one_code_type(self, code: str, t: str, members: List[Tuple[str, str]], stats: Dict, side_counter: Counter):
# # #         schema = build_norm_schema(t)
# # #         date_col, time_col = self.date_cols(t)
# # #
# # #         # 如果 skip 且目标已有有效文件：上层已跳过，这里不进来
# # #         for zpath, mname in members:
# # #             try:
# # #                 with zipfile.ZipFile(zpath) as zf, zf.open(mname) as fo:
# # #                     reader = pd.read_csv(fo, chunksize=self.chunk_size, low_memory=False)
# # #                     for chunk in reader:
# # #                         before = len(chunk)
# # #
# # #                         # 清洗
# # #                         if t == "trade":
# # #                             chunk = self.clean_trade(chunk)
# # #                             if "Side" in chunk.columns:
# # #                                 side_counter.update(chunk["Side"].value_counts().to_dict())
# # #                         elif t == "order":
# # #                             chunk = self.clean_order(chunk)
# # #                         elif t == "tick":
# # #                             chunk = self.clean_tick(chunk)
# # #
# # #                         after = len(chunk)
# # #                         stats[f"{t}_before"] += before
# # #                         stats[f"{t}_after"] += after
# # #
# # #                         if after == 0:
# # #                             continue
# # #
# # #                         # 规范化
# # #                         try:
# # #                             if date_col in chunk.columns and time_col in chunk.columns:
# # #                                 chunk = normalize_time(chunk, date_col, time_col)
# # #                                 errs = validate_datetime(chunk, date_col, time_col)
# # #                                 status = "OK" if not errs else "CHECK_FAILED"
# # #                             else:
# # #                                 status = "SKIPPED"
# # #                                 errs = ["缺少时间列"]
# # #                         except Exception as e:
# # #                             status = "FAILED"
# # #                             errs = [str(e)]
# # #
# # #                         if status == "OK":
# # #                             stats[f"{t}_ok"] += 1
# # #                         else:
# # #                             stats[f"{t}_fail"] += 1
# # #
# # #                         # 写入（仅 normalized；固定 schema + 强制 cast）
# # #                         self.ensure_writer(code, t, schema)
# # #                         if self._writers.get((code, t)) is None:
# # #                             # resume skip 情况
# # #                             continue
# # #                         table = coerce_chunk_to_schema(chunk, schema)
# # #                         self._writers[(code, t)].write_table(table)
# # #
# # #             except Exception as e:
# # #                 self.logger.write(f"处理 {zpath}!{mname} 失败: {e}", "ERROR")
# # #
# # #         # 完成该 (code,type)
# # #         self.finalize_writer((code, t))
# # #
# # #
# # # # ---------------- 管道：扫描 + 运行 ----------------
# # # class Pipeline:
# # #     ZIP_NAME = re.compile(r"(?P<m1>\d{4})[_-](?P<m2>\d{4})(?:_(?P<t>trade|order|tick))?\.zip", re.I)
# # #     MEMBER_CSV = re.compile(r"(?P<code>\d{6})\.csv$", re.I)
# # #
# # #     def __init__(self, src_dirs: List[str], out_dir: str, types: List[str],
# # #                  chunk_size: int, compression: str, resume: bool, resume_mode: str,
# # #                  log_path: Optional[str] = None):
# # #         os.makedirs(out_dir, exist_ok=True)
# # #         self.logger = Logger(log_path or os.path.join(out_dir, "clean_log.txt"))
# # #         self.out_dir = out_dir
# # #         self.want_types = set([t.strip().lower() for t in types])
# # #         self.cleaner = Cleaner(self.logger, out_dir, compression, chunk_size, resume, resume_mode)
# # #         self.report_rows = []
# # #
# # #         self.src_dirs = src_dirs
# # #
# # #     @staticmethod
# # #     def infer_type_from_parent(path: str) -> Optional[str]:
# # #         parent = os.path.basename(os.path.dirname(path)).lower()
# # #         if ("成交" in parent) or ("trade" in parent):
# # #             return "trade"
# # #         if ("委托" in parent) or ("order" in parent):
# # #             return "order"
# # #         if ("行情" in parent) or ("tick" in parent):
# # #             return "tick"
# # #         return None
# # #
# # #     def parse_zip_type(self, zip_path: str) -> Optional[str]:
# # #         name = os.path.basename(zip_path).lower()
# # #         m = self.ZIP_NAME.match(name)
# # #         t = m.group("t") if m else None
# # #         return t or self.infer_type_from_parent(zip_path)
# # #
# # #     def iter_zip_files(self):
# # #         for base in self.src_dirs:
# # #             if not os.path.isdir(base):
# # #                 self.logger.write(f"[WARN] 非目录或不存在：{base}", "WARN")
# # #                 continue
# # #             for root, _, files in os.walk(base):
# # #                 for f in files:
# # #                     if f.lower().endswith(".zip"):
# # #                         yield os.path.join(root, f)
# # #
# # #     def run(self):
# # #         # 1) 收集
# # #         stock_members = defaultdict(lambda: defaultdict(list))
# # #         zip_cnt = 0
# # #         csv_cnt = 0
# # #
# # #         for zpath in self.iter_zip_files():
# # #             zip_cnt += 1
# # #             t = self.parse_zip_type(zpath)
# # #             if not t or t not in self.want_types:
# # #                 continue
# # #             try:
# # #                 with zipfile.ZipFile(zpath) as zf:
# # #                     for member in zf.namelist():
# # #                         if not member.lower().endswith(".csv"):
# # #                             continue
# # #                         m = self.MEMBER_CSV.search(os.path.basename(member))
# # #                         if not m:
# # #                             continue
# # #                         code = m.group("code")
# # #                         stock_members[code][t].append((zpath, member))
# # #                         csv_cnt += 1
# # #             except zipfile.BadZipFile:
# # #                 self.logger.write(f"ZIP 损坏：{zpath}", "WARN")
# # #             except Exception as e:
# # #                 self.logger.write(f"读取 ZIP 出错：{zpath} | {e}", "WARN")
# # #
# # #         self.logger.write(f"ZIP 总数: {zip_cnt}；匹配到的 CSV: {csv_cnt}；股票数: {len(stock_members)}")
# # #
# # #         # 2) 逐股票
# # #         for code, groups in stock_members.items():
# # #             self.logger.write(f"开始处理股票 {code}")
# # #             stats = {"code": code}
# # #             side_counter = Counter()
# # #
# # #             for t in sorted(self.want_types):
# # #                 members = groups.get(t, [])
# # #                 # 断点续跑：skip 且目标已有效 → 整个类型直接跳过
# # #                 final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
# # #                 if self.cleaner.resume and self.cleaner.resume_mode == "skip" and Cleaner.parquet_valid(final_path):
# # #                     self.logger.write(f"[RESUME] 跳过 {code}-{t}，已存在有效文件：{final_path}")
# # #                     stats[f"{t}_before"] = 0
# # #                     stats[f"{t}_after"] = 0
# # #                     stats[f"{t}_ok"] = 0
# # #                     stats[f"{t}_fail"] = 0
# # #                     continue
# # #
# # #                 # 初始化统计
# # #                 stats[f"{t}_before"] = 0
# # #                 stats[f"{t}_after"] = 0
# # #                 stats[f"{t}_ok"] = 0
# # #                 stats[f"{t}_fail"] = 0
# # #
# # #                 if not members:
# # #                     continue
# # #
# # #                 self.cleaner.run_one_code_type(code, t, members, stats, side_counter)
# # #
# # #             # 写 per-stock 报告
# # #             rpt_path = os.path.join(self.out_dir, "reports", f"{code}_report.txt")
# # #             with open(rpt_path, "w", encoding="utf-8") as f:
# # #                 f.write(f"清洗报告 - 股票 {code}\n")
# # #                 f.write("=" * 40 + "\n")
# # #                 for k in sorted(stats.keys()):
# # #                     f.write(f"{k}: {stats[k]}\n")
# # #                 for s in [-11, -1, 0, 1]:
# # #                     f.write(f"trade_side_{s}: {int(side_counter.get(s, 0))}\n")
# # #
# # #             self.report_rows.append({**stats,
# # #                                      "trade_side_-11": int(side_counter.get(-11, 0)),
# # #                                      "trade_side_-1": int(side_counter.get(-1, 0)),
# # #                                      "trade_side_0": int(side_counter.get(0, 0)),
# # #                                      "trade_side_1": int(side_counter.get(1, 0))})
# # #             self.cleaner.close_all()
# # #             self.logger.write(f"股票 {code} 清洗完成。")
# # #
# # #         # 3) 总汇总
# # #         if self.report_rows:
# # #             df = pd.DataFrame(self.report_rows).fillna(0)
# # #             out_csv = os.path.join(self.out_dir, "all_reports.csv")
# # #             df.to_csv(out_csv, index=False, encoding="utf-8-sig")
# # #             self.logger.write(f"[总清洗报告已生成] {out_csv}")
# # #         else:
# # #             self.logger.write("未产生任何汇总数据。", "WARN")
# # #
# # #         self.logger.write("任务完成。")
# # #
# # #
# # # # ---------------- CLI ----------------
# # # if __name__ == "__main__":
# # #     import argparse
# # #     parser = argparse.ArgumentParser(description="ZIP流式清洗+时间规范化，仅输出normalized Parquet（低空间版）")
# # #     parser.add_argument("--src-dirs", nargs="+", required=True, help="包含 ZIP 的目录（可多个）")
# # #     parser.add_argument("--out-dir", required=True, help="输出目录")
# # #     parser.add_argument("--types", type=str, default="trade,order,tick", help="处理类型，逗号分隔")
# # #     parser.add_argument("--chunk-size", type=int, default=500000, help="read_csv 分块大小")
# # #     parser.add_argument("--parquet-compression", type=str, default="zstd", help="zstd/snappy/gzip/lz4 等")
# # #     parser.add_argument("--resume", action="store_true", help="启用断点续跑（检测既有有效输出则跳过）")
# # #     parser.add_argument("--resume-mode", type=str, default="skip", choices=["skip", "overwrite"],
# # #                         help="断点策略：skip=存在即跳过，overwrite=无条件重算")
# # #     parser.add_argument("--log-file", type=str, default=None, help="自定义日志文件路径（默认 out_dir/clean_log.txt）")
# # #     args = parser.parse_args()
# # #
# # #     types = [t.strip() for t in args.types.split(",") if t.strip()]
# # #     log_path = args.log_file or os.path.join(args.out_dir, "clean_log.txt")
# # #
# # #     pipe = Pipeline(
# # #         src_dirs=args.src_dirs,
# # #         out_dir=args.out_dir,
# # #         types=types,
# # #         chunk_size=args.chunk_size,
# # #         compression=args.parquet_compression,
# # #         resume=args.resume,
# # #         resume_mode=args.resume_mode,
# # #         log_path=log_path,
# # #     )
# # #     pipe.run()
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
# # """
# # ZIP内CSV -> 流式清洗 -> 时间规范化 -> 直接写 Parquet（无中间 cleaned 文件）
# # 特性：
# # - 多目录 --src-dirs，自动识别 trade/order/tick（文件名或父目录名）
# # - 固定输出 Schema（含 DateTime），写入前强制对齐并 cast，解决 string/null、int/float 摇摆
# # - 仅写 *_normalized.parquet，压缩算法默认 zstd
# # - .part 临时文件 + 原子重命名，避免 0KB
# # - 断点续跑：--resume（skip|overwrite）
# # - 实时时间戳日志（终端 + 文件），日志中记录每个 chunk 的 before/after 与类型累计
# # - 单股报告 + 总汇总 CSV
# # 依赖：pandas, pyarrow, numpy
# # """
# #
# # import os
# # import re
# # import zipfile
# # from datetime import datetime
# # from collections import Counter, defaultdict
# # from typing import Dict, List, Tuple, Optional
# #
# # import numpy as np
# # import pandas as pd
# # import pyarrow as pa
# # import pyarrow.parquet as pq
# #
# #
# # # ---------------- 日志 ----------------
# # class Logger:
# #     def __init__(self, log_path: str):
# #         self.log_path = log_path
# #         os.makedirs(os.path.dirname(log_path), exist_ok=True)
# #         with open(log_path, "w", encoding="utf-8") as f:
# #             f.write(f"==== 清洗任务开始 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ====\n")
# #
# #     def write(self, msg: str, level="INFO", console=True):
# #         ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
# #         line = f"[{ts}] [{level}] {msg}"
# #         if console:
# #             print(line)
# #         with open(self.log_path, "a", encoding="utf-8") as f:
# #             f.write(line + "\n")
# #
# #
# # # ---------------- 业务：时间规范化 ----------------
# # def normalize_time(df: pd.DataFrame, date_col: str, time_col: str) -> pd.DataFrame:
# #     df = df.copy()
# #     df[date_col] = df[date_col].astype(str).str.split(".").str[0].str.zfill(8)
# #     df[time_col] = df[time_col].astype(str).str.split(".").str[0].str.zfill(9)
# #     sec_part = df[time_col].str[:6]
# #     ms_part = pd.to_numeric(df[time_col].str[6:], errors="coerce").fillna(0).astype(int)
# #     df["DateTime"] = pd.to_datetime(df[date_col] + sec_part, format="%Y%m%d%H%M%S", errors="coerce") \
# #                      + pd.to_timedelta(ms_part, unit="ms")
# #     return df
# #
# #
# # def validate_datetime(df: pd.DataFrame, date_col: str, time_col: str) -> List[str]:
# #     errors = []
# #     if date_col not in df.columns or time_col not in df.columns or "DateTime" not in df.columns:
# #         errors.append("缺少关键列")
# #         return errors
# #     if not df[date_col].dropna().astype(str).str.match(r"^\d{8}$").all():
# #         errors.append(f"{date_col} 列未全部为8位数字")
# #     if not df[time_col].dropna().astype(str).str.match(r"^\d{9}$").all():
# #         errors.append(f"{time_col} 列未全部为9位数字")
# #     if df["DateTime"].isna().any():
# #         errors.append("DateTime 列存在无法解析的值")
# #     return errors
# #
# #
# # # ---------------- 固定 Schema 定义（关键！） ----------------
# # def build_norm_schema(t: str) -> pa.Schema:
# #     """
# #     按类型固定规范化后的输出 schema（允许空值，nullable=True）
# #     可根据你的真实字段补充/调整。
# #     """
# #     if t == "trade":
# #         fields = [
# #             pa.field("SecuCode", pa.int64()),
# #             pa.field("TradingDay", pa.string()),
# #             pa.field("DealTime", pa.string()),
# #             pa.field("BuyID", pa.int64()),
# #             pa.field("SellID", pa.int64()),
# #             pa.field("DealID", pa.int64()),
# #             pa.field("Price", pa.int64()),
# #             pa.field("Volume", pa.float64()),
# #             pa.field("Side", pa.int64()),
# #             pa.field("Channel", pa.int64()),
# #             pa.field("BizIndex", pa.float64()),      # 固定 double，避免 int/double 摇摆
# #             pa.field("DateTime", pa.timestamp("ns")),
# #         ]
# #     elif t == "order":
# #         fields = [
# #             pa.field("SecuCode", pa.int64()),
# #             pa.field("TradingDay", pa.string()),
# #             pa.field("OrderTime", pa.string()),
# #             pa.field("OrderID", pa.int64()),
# #             pa.field("Price", pa.int64()),
# #             pa.field("Volume", pa.float64()),
# #             pa.field("OrderType", pa.int64()),
# #             pa.field("Channel", pa.int64()),
# #             pa.field("BizIndex", pa.int64()),
# #             pa.field("DBOrderID", pa.float64()),
# #             pa.field("DateTime", pa.timestamp("ns")),
# #         ]
# #     elif t == "tick":
# #         fields = [
# #             pa.field("SecuCode", pa.int64()),
# #             pa.field("TradingDay", pa.string()),
# #             pa.field("TickTime", pa.string()),
# #             pa.field("Price", pa.int64()),
# #             pa.field("Volume", pa.float64()),
# #             pa.field("Channel", pa.int64()),
# #             pa.field("BizIndex", pa.float64()),
# #             pa.field("DateTime", pa.timestamp("ns")),
# #         ]
# #     else:
# #         raise ValueError(f"unknown type: {t}")
# #     return pa.schema(fields)
# #
# #
# # def coerce_chunk_to_schema(df: pd.DataFrame, schema: pa.Schema) -> pa.Table:
# #     """
# #     将 pandas 分块对齐到固定 schema：
# #     - 缺列补空，多列丢弃
# #     - 按目标列序重排
# #     - 粗规范 pandas dtype，随后 Arrow 强制 cast 到 schema
# #     """
# #     df = df.copy()
# #
# #     # 补齐缺失列；多余列丢弃
# #     for name in schema.names:
# #         if name not in df.columns:
# #             typ = schema.field(name).type
# #             df[name] = None if pa.types.is_string(typ) else np.nan
# #     df = df[[*schema.names]]
# #
# #     # 初步规范 pandas dtype（避免 object/混型）
# #     for field in schema:
# #         name = field.name
# #         typ = field.type
# #         if pa.types.is_string(typ):
# #             df[name] = df[name].astype("string")  # pandas StringDtype（可空）
# #         elif pa.types.is_integer(typ):
# #             df[name] = pd.to_numeric(df[name], errors="coerce").astype("Int64")
# #         elif pa.types.is_floating(typ):
# #             df[name] = pd.to_numeric(df[name], errors="coerce").astype("float64")
# #         elif pa.types.is_timestamp(typ):
# #             if not np.issubdtype(df[name].dtype, np.datetime64):
# #                 df[name] = pd.to_datetime(df[name], errors="coerce")
# #
# #     tbl = pa.Table.from_pandas(df, preserve_index=False)
# #     if tbl.schema != schema:
# #         tbl = tbl.cast(schema, safe=False)
# #     return tbl
# #
# #
# # def open_norm_writer(out_path: str, schema: pa.Schema, compression="zstd"):
# #     """
# #     使用固定 schema 打开 .part 临时 writer；返回 (writer, tmp_path)
# #     """
# #     tmp = out_path + ".part"
# #     os.makedirs(os.path.dirname(out_path), exist_ok=True)
# #     if os.path.exists(tmp):
# #         os.remove(tmp)
# #     return pq.ParquetWriter(tmp, schema, compression=compression), tmp
# #
# #
# # # ---------------- 清洗器 ----------------
# # class Cleaner:
# #     def __init__(self, logger: Logger, out_dir: str, compression="zstd",
# #                  chunk_size: int = 500_000, resume=False, resume_mode="skip"):
# #         self.logger = logger
# #         self.out_dir = out_dir
# #         self.compression = compression
# #         self.chunk_size = chunk_size
# #         self.resume = bool(resume)
# #         self.resume_mode = resume_mode.lower()
# #         os.makedirs(self.out_dir, exist_ok=True)
# #         os.makedirs(os.path.join(self.out_dir, "reports"), exist_ok=True)
# #
# #         # writer 句柄
# #         self._writers: Dict[Tuple[str, str], pq.ParquetWriter] = {}
# #         self._tmp_paths: Dict[Tuple[str, str], str] = {}
# #         self._final_paths: Dict[Tuple[str, str], str] = {}
# #
# #         # 汇总
# #         self._report_rows = []
# #         self.valid_trade_sides = {0, 1, -1, -11}
# #
# #     # ---- 清洗规则 ----
# #     def clean_trade(self, df: pd.DataFrame) -> pd.DataFrame:
# #         if df is None or df.empty:
# #             return df
# #         if "Side" not in df.columns:
# #             return df.iloc[0:0]
# #         df = df[df["Side"].isin(self.valid_trade_sides)]
# #         if "Volume" in df.columns:
# #             df = df[df["Volume"] > 0]
# #         if "Price" in df.columns:
# #             m1 = df["Side"].isin([0, 1]) & (df["Price"] > 0)
# #             m2 = df["Side"].isin([-1, -11]) & (df["Price"] == 0)
# #             df = df[m1 | m2]
# #         return df
# #
# #     def clean_order(self, df: pd.DataFrame) -> pd.DataFrame:
# #         if df is None or df.empty:
# #             return df
# #         if "Price" in df.columns:
# #             df = df[df["Price"] > 0]
# #         if "Volume" in df.columns:
# #             df = df[df["Volume"] > 0]
# #         return df
# #
# #     def clean_tick(self, df: pd.DataFrame) -> pd.DataFrame:
# #         if df is None or df.empty:
# #             return df
# #         if "Price" in df.columns:
# #             df = df[df["Price"] > 0]
# #         return df
# #
# #     @staticmethod
# #     def date_cols(t: str):
# #         return {
# #             "trade": ("TradingDay", "DealTime"),
# #             "order": ("TradingDay", "OrderTime"),
# #             "tick":  ("TradingDay", "TickTime"),
# #         }.get(t, (None, None))
# #
# #     # ---- parquet 有效性（断点续跑用） ----
# #     @staticmethod
# #     def parquet_valid(path: str) -> bool:
# #         try:
# #             if (not os.path.exists(path)) or os.path.getsize(path) <= 0:
# #                 return False
# #             pf = pq.ParquetFile(path)
# #             return pf.metadata is not None and pf.metadata.num_row_groups > 0
# #         except Exception:
# #             return False
# #
# #     # ---- writer 生命周期 ----
# #     def ensure_writer(self, code: str, t: str, schema: pa.Schema):
# #         key = (code, t)
# #         if key in self._writers:
# #             return
# #         final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
# #
# #         # 断点续跑：skip 模式且目标有效 → 不创建 writer，直接跳过写入
# #         if self.resume and self.resume_mode == "skip" and self.parquet_valid(final_path):
# #             self._writers[key] = None
# #             self._final_paths[key] = final_path
# #             self._tmp_paths[key] = final_path + ".part"
# #             self.logger.write(f"[RESUME] 跳过写入：{final_path}")
# #             return
# #
# #         writer, tmp = open_norm_writer(final_path, schema, compression=self.compression)
# #         self._writers[key] = writer
# #         self._final_paths[key] = final_path
# #         self._tmp_paths[key] = tmp
# #
# #     def finalize_writer(self, key: Tuple[str, str]):
# #         writer = self._writers.get(key)
# #         final_path = self._final_paths.get(key)
# #         tmp_path = self._tmp_paths.get(key)
# #         if writer is not None:
# #             try:
# #                 writer.close()
# #             except Exception as e:
# #                 self.logger.write(f"关闭 writer 失败：{final_path} | {e}", "WARN")
# #             try:
# #                 os.replace(tmp_path, final_path)
# #             except Exception as e:
# #                 self.logger.write(f"重命名失败：{tmp_path} -> {final_path} | {e}", "ERROR")
# #         # 清理注册
# #         for d in (self._writers, self._final_paths, self._tmp_paths):
# #             if key in d:
# #                 del d[key]
# #
# #     def close_all(self):
# #         for k in list(self._writers.keys()):
# #             self.finalize_writer(k)
# #
# #     # ---- 主处理：一个 (code,type) 下的所有 members ----
# #     def run_one_code_type(self, code: str, t: str, members: List[Tuple[str, str]], stats: Dict, side_counter: Counter):
# #         schema = build_norm_schema(t)
# #         date_col, time_col = self.date_cols(t)
# #
# #         for zpath, mname in members:
# #             try:
# #                 with zipfile.ZipFile(zpath) as zf, zf.open(mname) as fo:
# #                     reader = pd.read_csv(fo, chunksize=self.chunk_size, low_memory=False)
# #                     for chunk_i, chunk in enumerate(reader, start=1):
# #                         before = len(chunk)
# #
# #                         # 清洗
# #                         if t == "trade":
# #                             chunk = self.clean_trade(chunk)
# #                             if "Side" in chunk.columns:
# #                                 side_counter.update(chunk["Side"].value_counts().to_dict())
# #                         elif t == "order":
# #                             chunk = self.clean_order(chunk)
# #                         elif t == "tick":
# #                             chunk = self.clean_tick(chunk)
# #
# #                         after = len(chunk)
# #                         stats[f"{t}_before"] += before
# #                         stats[f"{t}_after"] += after
# #
# #                         # ✅ 每个 chunk 日志
# #                         self.logger.write(
# #                             f"{os.path.basename(zpath)}!{mname} (chunk={chunk_i}): before={before}, after={after}"
# #                         )
# #
# #                         if after == 0:
# #                             continue
# #
# #                         # 规范化
# #                         try:
# #                             if date_col in chunk.columns and time_col in chunk.columns:
# #                                 chunk = normalize_time(chunk, date_col, time_col)
# #                                 errs = validate_datetime(chunk, date_col, time_col)
# #                                 status = "OK" if not errs else "CHECK_FAILED"
# #                             else:
# #                                 status = "SKIPPED"
# #                                 errs = ["缺少时间列"]
# #                         except Exception as e:
# #                             status = "FAILED"
# #                             errs = [str(e)]
# #
# #                         if status == "OK":
# #                             stats[f"{t}_ok"] = stats.get(f"{t}_ok", 0) + 1
# #                         else:
# #                             stats[f"{t}_fail"] = stats.get(f"{t}_fail", 0) + 1
# #
# #                         # 写入（仅 normalized；固定 schema + 强制 cast）
# #                         self.ensure_writer(code, t, schema)
# #                         if self._writers.get((code, t)) is None:
# #                             # resume skip 情况
# #                             continue
# #                         table = coerce_chunk_to_schema(chunk, schema)
# #                         self._writers[(code, t)].write_table(table)
# #
# #             except Exception as e:
# #                 self.logger.write(f"处理 {zpath}!{mname} 失败: {e}", "ERROR")
# #
# #         # ✅ 类型累计日志
# #         self.logger.write(
# #             f"累计 {t}_before_total={stats.get(f'{t}_before',0)}, {t}_after_total={stats.get(f'{t}_after',0)}"
# #         )
# #
# #         # 完成该 (code,type)
# #         self.finalize_writer((code, t))
# #
# #
# # # ---------------- 管道：扫描 + 运行 ----------------
# # class Pipeline:
# #     ZIP_NAME = re.compile(r"(?P<m1>\d{4})[_-](?P<m2>\d{4})(?:_(?P<t>trade|order|tick))?\.zip", re.I)
# #     MEMBER_CSV = re.compile(r"(?P<code>\d{6})\.csv$", re.I)
# #
# #     def __init__(self, src_dirs: List[str], out_dir: str, types: List[str],
# #                  chunk_size: int, compression: str, resume: bool, resume_mode: str,
# #                  log_path: Optional[str] = None):
# #         os.makedirs(out_dir, exist_ok=True)
# #         self.logger = Logger(log_path or os.path.join(out_dir, "clean_log.txt"))
# #         self.out_dir = out_dir
# #         self.want_types = set([t.strip().lower() for t in types])
# #         self.cleaner = Cleaner(self.logger, out_dir, compression, chunk_size, resume, resume_mode)
# #         self.report_rows = []
# #
# #         self.src_dirs = src_dirs
# #
# #     @staticmethod
# #     def infer_type_from_parent(path: str) -> Optional[str]:
# #         parent = os.path.basename(os.path.dirname(path)).lower()
# #         if ("成交" in parent) or ("trade" in parent):
# #             return "trade"
# #         if ("委托" in parent) or ("order" in parent):
# #             return "order"
# #         if ("行情" in parent) or ("tick" in parent):
# #             return "tick"
# #         return None
# #
# #     def parse_zip_type(self, zip_path: str) -> Optional[str]:
# #         name = os.path.basename(zip_path).lower()
# #         m = self.ZIP_NAME.match(name)
# #         t = m.group("t") if m else None
# #         return t or self.infer_type_from_parent(zip_path)
# #
# #     def iter_zip_files(self):
# #         for base in self.src_dirs:
# #             if not os.path.isdir(base):
# #                 self.logger.write(f"[WARN] 非目录或不存在：{base}", "WARN")
# #                 continue
# #             for root, _, files in os.walk(base):
# #                 for f in files:
# #                     if f.lower().endswith(".zip"):
# #                         yield os.path.join(root, f)
# #
# #     def run(self):
# #         # 1) 收集
# #         stock_members = defaultdict(lambda: defaultdict(list))
# #         zip_cnt = 0
# #         csv_cnt = 0
# #
# #         for zpath in self.iter_zip_files():
# #             zip_cnt += 1
# #             t = self.parse_zip_type(zpath)
# #             if not t or t not in self.want_types:
# #                 continue
# #             try:
# #                 with zipfile.ZipFile(zpath) as zf:
# #                     for member in zf.namelist():
# #                         if not member.lower().endswith(".csv"):
# #                             continue
# #                         m = self.MEMBER_CSV.search(os.path.basename(member))
# #                         if not m:
# #                             continue
# #                         code = m.group("code")
# #                         stock_members[code][t].append((zpath, member))
# #                         csv_cnt += 1
# #             except zipfile.BadZipFile:
# #                 self.logger.write(f"ZIP 损坏：{zpath}", "WARN")
# #             except Exception as e:
# #                 self.logger.write(f"读取 ZIP 出错：{zpath} | {e}", "WARN")
# #
# #         self.logger.write(f"ZIP 总数: {zip_cnt}；匹配到的 CSV: {csv_cnt}；股票数: {len(stock_members)}")
# #
# #         # 2) 逐股票
# #         for code, groups in stock_members.items():
# #             self.logger.write(f"开始处理股票 {code}")
# #             stats = {"code": code}
# #             side_counter = Counter()
# #
# #             for t in sorted(self.want_types):
# #                 members = groups.get(t, [])
# #                 # 断点续跑：skip 且目标已有效 → 整个类型直接跳过
# #                 final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
# #                 if self.cleaner.resume and self.cleaner.resume_mode == "skip" and Cleaner.parquet_valid(final_path):
# #                     self.logger.write(f"[RESUME] 跳过 {code}-{t}，已存在有效文件：{final_path}")
# #                     stats[f"{t}_before"] = 0
# #                     stats[f"{t}_after"] = 0
# #                     stats[f"{t}_ok"] = 0
# #                     stats[f"{t}_fail"] = 0
# #                     continue
# #
# #                 # 初始化统计
# #                 stats[f"{t}_before"] = 0
# #                 stats[f"{t}_after"] = 0
# #                 stats[f"{t}_ok"] = 0
# #                 stats[f"{t}_fail"] = 0
# #
# #                 if not members:
# #                     continue
# #
# #                 self.cleaner.run_one_code_type(code, t, members, stats, side_counter)
# #
# #             # 写 per-stock 报告
# #             rpt_path = os.path.join(self.out_dir, "reports", f"{code}_report.txt")
# #             with open(rpt_path, "w", encoding="utf-8") as f:
# #                 f.write(f"清洗报告 - 股票 {code}\n")
# #                 f.write("=" * 40 + "\n")
# #                 for k in sorted(stats.keys()):
# #                     f.write(f"{k}: {stats[k]}\n")
# #                 for s in [-11, -1, 0, 1]:
# #                     f.write(f"trade_side_{s}: {int(side_counter.get(s, 0))}\n")
# #
# #             # ✅ 股票级汇总日志
# #             self.logger.write(
# #                 f"[汇总] 股票 {code}: "
# #                 f"trade_before={stats.get('trade_before',0)}, trade_after={stats.get('trade_after',0)}, "
# #                 f"order_before={stats.get('order_before',0)}, order_after={stats.get('order_after',0)}, "
# #                 f"tick_before={stats.get('tick_before',0)}, tick_after={stats.get('tick_after',0)}"
# #             )
# #
# #             self.report_rows.append({**stats,
# #                                      "trade_side_-11": int(side_counter.get(-11, 0)),
# #                                      "trade_side_-1": int(side_counter.get(-1, 0)),
# #                                      "trade_side_0": int(side_counter.get(0, 0)),
# #                                      "trade_side_1": int(side_counter.get(1, 0))})
# #             self.cleaner.close_all()
# #             self.logger.write(f"股票 {code} 清洗完成。")
# #
# #         # 3) 总汇总
# #         if self.report_rows:
# #             df = pd.DataFrame(self.report_rows).fillna(0)
# #             out_csv = os.path.join(self.out_dir, "all_reports.csv")
# #             df.to_csv(out_csv, index=False, encoding="utf-8-sig")
# #             self.logger.write(f"[总清洗报告已生成] {out_csv}")
# #         else:
# #             self.logger.write("未产生任何汇总数据。", "WARN")
# #
# #         self.logger.write("任务完成。")
# #
# #
# # # ---------------- CLI ----------------
# # if __name__ == "__main__":
# #     import argparse
# #     parser = argparse.ArgumentParser(description="ZIP流式清洗+时间规范化，仅输出normalized Parquet（低空间版，含详细日志）")
# #     parser.add_argument("--src-dirs", nargs="+", required=True, help="包含 ZIP 的目录（可多个）")
# #     parser.add_argument("--out-dir", required=True, help="输出目录")
# #     parser.add_argument("--types", type=str, default="trade,order,tick", help="处理类型，逗号分隔")
# #     parser.add_argument("--chunk-size", type=int, default=500000, help="read_csv 分块大小")
# #     parser.add_argument("--parquet-compression", type=str, default="zstd", help="zstd/snappy/gzip/lz4 等")
# #     parser.add_argument("--resume", action="store_true", help="启用断点续跑（检测既有有效输出则跳过）")
# #     parser.add_argument("--resume-mode", type=str, default="skip", choices=["skip", "overwrite"],
# #                         help="断点策略：skip=存在即跳过，overwrite=无条件重算")
# #     parser.add_argument("--log-file", type=str, default=None, help="自定义日志文件路径（默认 out_dir/clean_log.txt）")
# #     args = parser.parse_args()
# #
# #     types = [t.strip() for t in args.types.split(",") if t.strip()]
# #     log_path = args.log_file or os.path.join(args.out_dir, "clean_log.txt")
# #
# #     pipe = Pipeline(
# #         src_dirs=args.src_dirs,
# #         out_dir=args.out_dir,
# #         types=types,
# #         chunk_size=args.chunk_size,
# #         compression=args.parquet_compression,
# #         resume=args.resume,
# #         resume_mode=args.resume_mode,
# #         log_path=log_path,
# #     )
# #     pipe.run()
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
#
# # -*- coding: utf-8 -*-
# """
# ZIP内CSV -> 流式清洗 -> 时间规范化 -> 直接写 Parquet（无中间 cleaned 文件）
# 特性：
# - 多目录 --src-dirs，自动识别 trade/order/tick（文件名或父目录名）
# - 只清洗白名单股票：--codes / --codes-file（二选一或同时用）
# - 固定输出 Schema（含 DateTime），写入前强制对齐并 cast，解决 string/null、int/float 摇摆
# - 仅写 *_normalized.parquet，压缩算法默认 zstd
# - .part 临时文件 + 原子重命名，避免 0KB
# - 断点续跑：--resume（skip|overwrite）
# - 实时时间戳日志（终端 + 文件），记录每个 chunk 的 before/after 与类型累计
# - 写完每个 parquet 后统计压缩率（压缩/未压缩字节与比例）
# - 防过热：限制 Arrow/OMP 线程 + 每 N 个 chunk 休眠
#
# 依赖：pandas, pyarrow, numpy
# """
#
# import os
# import re
# import time
# import zipfile
# from datetime import datetime
# from collections import Counter, defaultdict
# from typing import Dict, List, Tuple, Optional, Set
#
# import numpy as np
# import pandas as pd
# import pyarrow as pa
# import pyarrow.parquet as pq
#
#
# # ---------------- 日志 ----------------
# class Logger:
#     def __init__(self, log_path: str):
#         self.log_path = log_path
#         os.makedirs(os.path.dirname(log_path), exist_ok=True)
#         with open(log_path, "w", encoding="utf-8") as f:
#             f.write(f"==== 清洗任务开始 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ====\n")
#
#     def write(self, msg: str, level="INFO", console=True):
#         ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
#         line = f"[{ts}] [{level}] {msg}"
#         if console:
#             print(line)
#         with open(self.log_path, "a", encoding="utf-8") as f:
#             f.write(line + "\n")
#
#
# # ---------------- 业务：时间规范化 ----------------
# def normalize_time(df: pd.DataFrame, date_col: str, time_col: str) -> pd.DataFrame:
#     df = df.copy()
#     df[date_col] = df[date_col].astype(str).str.split(".").str[0].str.zfill(8)
#     df[time_col] = df[time_col].astype(str).str.split(".").str[0].str.zfill(9)
#     sec_part = df[time_col].str[:6]
#     ms_part = pd.to_numeric(df[time_col].str[6:], errors="coerce").fillna(0).astype(int)
#     df["DateTime"] = pd.to_datetime(df[date_col] + sec_part, format="%Y%m%d%H%M%S", errors="coerce") \
#                      + pd.to_timedelta(ms_part, unit="ms")
#     return df
#
#
# def validate_datetime(df: pd.DataFrame, date_col: str, time_col: str) -> List[str]:
#     errors = []
#     if date_col not in df.columns or time_col not in df.columns or "DateTime" not in df.columns:
#         errors.append("缺少关键列")
#         return errors
#     if not df[date_col].dropna().astype(str).str.match(r"^\d{8}$").all():
#         errors.append(f"{date_col} 列未全部为8位数字")
#     if not df[time_col].dropna().astype(str).str.match(r"^\d{9}$").all():
#         errors.append(f"{time_col} 列未全部为9位数字")
#     if df["DateTime"].isna().any():
#         errors.append("DateTime 列存在无法解析的值")
#     return errors
#
#
# # ---------------- 固定 Schema 定义（关键！） ----------------
# def build_norm_schema(t: str) -> pa.Schema:
#     if t == "trade":
#         fields = [
#             pa.field("SecuCode", pa.int64()),
#             pa.field("TradingDay", pa.string()),
#             pa.field("DealTime", pa.string()),
#             pa.field("BuyID", pa.int64()),
#             pa.field("SellID", pa.int64()),
#             pa.field("DealID", pa.int64()),
#             pa.field("Price", pa.int64()),
#             pa.field("Volume", pa.float64()),
#             pa.field("Side", pa.int64()),
#             pa.field("Channel", pa.int64()),
#             pa.field("BizIndex", pa.float64()),
#             pa.field("DateTime", pa.timestamp("ns")),
#         ]
#     elif t == "order":
#         fields = [
#             pa.field("SecuCode", pa.int64()),
#             pa.field("TradingDay", pa.string()),
#             pa.field("OrderTime", pa.string()),
#             pa.field("OrderID", pa.int64()),
#             pa.field("Price", pa.int64()),
#             pa.field("Volume", pa.float64()),
#             pa.field("OrderType", pa.int64()),
#             pa.field("Channel", pa.int64()),
#             pa.field("BizIndex", pa.int64()),
#             pa.field("DBOrderID", pa.float64()),
#             pa.field("DateTime", pa.timestamp("ns")),
#         ]
#     elif t == "tick":
#         fields = [
#             pa.field("SecuCode", pa.int64()),
#             pa.field("TradingDay", pa.string()),
#             pa.field("TickTime", pa.string()),
#             pa.field("Price", pa.int64()),
#             pa.field("Volume", pa.float64()),
#             pa.field("Channel", pa.int64()),
#             pa.field("BizIndex", pa.float64()),
#             pa.field("DateTime", pa.timestamp("ns")),
#         ]
#     else:
#         raise ValueError(f"unknown type: {t}")
#     return pa.schema(fields)
#
#
# def coerce_chunk_to_schema(df: pd.DataFrame, schema: pa.Schema) -> pa.Table:
#     df = df.copy()
#     # 补齐缺失列；多余列丢弃
#     for name in schema.names:
#         if name not in df.columns:
#             typ = schema.field(name).type
#             df[name] = None if pa.types.is_string(typ) else np.nan
#     df = df[[*schema.names]]
#
#     # 初步规范 pandas dtype（避免 object/混型）
#     for field in schema:
#         name = field.name
#         typ = field.type
#         if pa.types.is_string(typ):
#             df[name] = df[name].astype("string")
#         elif pa.types.is_integer(typ):
#             df[name] = pd.to_numeric(df[name], errors="coerce").astype("Int64")
#         elif pa.types.is_floating(typ):
#             df[name] = pd.to_numeric(df[name], errors="coerce").astype("float64")
#         elif pa.types.is_timestamp(typ):
#             if not np.issubdtype(df[name].dtype, np.datetime64):
#                 df[name] = pd.to_datetime(df[name], errors="coerce")
#
#     tbl = pa.Table.from_pandas(df, preserve_index=False)
#     if tbl.schema != schema:
#         tbl = tbl.cast(schema, safe=False)
#     return tbl
#
#
# def open_norm_writer(out_path: str, schema: pa.Schema, compression="zstd"):
#     tmp = out_path + ".part"
#     os.makedirs(os.path.dirname(out_path), exist_ok=True)
#     if os.path.exists(tmp):
#         os.remove(tmp)
#     return pq.ParquetWriter(tmp, schema, compression=compression), tmp
#
#
# # ---------------- 清洗器 ----------------
# class Cleaner:
#     def __init__(self, logger: Logger, out_dir: str, compression="zstd",
#                  chunk_size: int = 500_000, resume=False, resume_mode="skip",
#                  sleep_every_n_chunks: int = 0, sleep_ms: int = 250):
#         self.logger = logger
#         self.out_dir = out_dir
#         self.compression = compression
#         self.chunk_size = chunk_size
#         self.resume = bool(resume)
#         self.resume_mode = resume_mode.lower()
#         self.sleep_every_n_chunks = max(0, int(sleep_every_n_chunks))
#         self.sleep_ms = max(0, int(sleep_ms))
#         os.makedirs(self.out_dir, exist_ok=True)
#         os.makedirs(os.path.join(self.out_dir, "reports"), exist_ok=True)
#
#         self._writers: Dict[Tuple[str, str], pq.ParquetWriter] = {}
#         self._tmp_paths: Dict[Tuple[str, str], str] = {}
#         self._final_paths: Dict[Tuple[str, str], str] = {}
#
#         self._report_rows = []
#         self.valid_trade_sides = {0, 1, -1, -11}
#
#     # ---- 清洗规则 ----
#     def clean_trade(self, df: pd.DataFrame) -> pd.DataFrame:
#         if df is None or df.empty:
#             return df
#         if "Side" not in df.columns:
#             return df.iloc[0:0]
#         df = df[df["Side"].isin(self.valid_trade_sides)]
#         if "Volume" in df.columns:
#             df = df[df["Volume"] > 0]
#         if "Price" in df.columns:
#             m1 = df["Side"].isin([0, 1]) & (df["Price"] > 0)
#             m2 = df["Side"].isin([-1, -11]) & (df["Price"] == 0)
#             df = df[m1 | m2]
#         return df
#
#     def clean_order(self, df: pd.DataFrame) -> pd.DataFrame:
#         if df is None or df.empty:
#             return df
#         if "Price" in df.columns:
#             df = df[df["Price"] > 0]
#         if "Volume" in df.columns:
#             df = df[df["Volume"] > 0]
#         return df
#
#     def clean_tick(self, df: pd.DataFrame) -> pd.DataFrame:
#         if df is None or df.empty:
#             return df
#         if "Price" in df.columns:
#             df = df[df["Price"] > 0]
#         return df
#
#     @staticmethod
#     def date_cols(t: str):
#         return {
#             "trade": ("TradingDay", "DealTime"),
#             "order": ("TradingDay", "OrderTime"),
#             "tick":  ("TradingDay", "TickTime"),
#         }.get(t, (None, None))
#
#     # ---- parquet 有效性（断点续跑用） ----
#     @staticmethod
#     def parquet_valid(path: str) -> bool:
#         try:
#             if (not os.path.exists(path)) or os.path.getsize(path) <= 0:
#                 return False
#             pf = pq.ParquetFile(path)
#             return pf.metadata is not None and pf.metadata.num_row_groups > 0
#         except Exception:
#             return False
#
#     # ---- writer 生命周期 ----
#     def ensure_writer(self, code: str, t: str, schema: pa.Schema):
#         key = (code, t)
#         if key in self._writers:
#             return
#         final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
#
#         # 断点续跑：skip 模式且目标有效 → 不创建 writer，直接跳过写入
#         if self.resume and self.resume_mode == "skip" and self.parquet_valid(final_path):
#             self._writers[key] = None
#             self._final_paths[key] = final_path
#             self._tmp_paths[key] = final_path + ".part"
#             self.logger.write(f"[RESUME] 跳过写入：{final_path}")
#             return
#
#         writer, tmp = open_norm_writer(final_path, schema, compression=self.compression)
#         self._writers[key] = writer
#         self._final_paths[key] = final_path
#         self._tmp_paths[key] = tmp
#
#     # ---- 压缩率统计 ----
#     def _log_parquet_compression_stats(self, final_path: str):
#         try:
#             pf = pq.ParquetFile(final_path)
#             meta = pf.metadata
#             num_rows = meta.num_rows
#             num_row_groups = meta.num_row_groups
#             comp = 0
#             uncomp = 0
#             for rg in range(num_row_groups):
#                 rgm = meta.row_group(rg)
#                 for ci in range(rgm.num_columns):
#                     col = rgm.column(ci)
#                     c = getattr(col, "total_compressed_size", None) or getattr(col, "compressed_size", None)
#                     uc = getattr(col, "total_uncompressed_size", None) or getattr(col, "uncompressed_size", None)
#                     if c is not None: comp += int(c)
#                     if uc is not None: uncomp += int(uc)
#             file_size = os.path.getsize(final_path)
#             if comp == 0: comp = file_size
#             ratio = (comp / uncomp) if uncomp > 0 else None
#             def fmt_mb(x): return f"{x/1024/1024:.2f} MB"
#             if ratio is not None:
#                 self.logger.write(
#                     f"[压缩率] {os.path.basename(final_path)} | 压缩后={fmt_mb(comp)}, 未压缩≈{fmt_mb(uncomp)}, "
#                     f"压缩率={(ratio*100):.2f}% | row_groups={num_row_groups}, rows≈{num_rows}"
#                 )
#             else:
#                 self.logger.write(
#                     f"[压缩率] {os.path.basename(final_path)} | 文件={fmt_mb(file_size)}（无法获取未压缩字节） | "
#                     f"row_groups={num_row_groups}, rows≈{num_rows}"
#                 )
#         except Exception as e:
#             self.logger.write(f"[压缩率] 统计失败：{final_path} | {e}", "WARN")
#
#     def finalize_writer(self, key: Tuple[str, str]):
#         writer = self._writers.get(key)
#         final_path = self._final_paths.get(key)
#         tmp_path = self._tmp_paths.get(key)
#         if writer is not None:
#             try:
#                 writer.close()
#             except Exception as e:
#                 self.logger.write(f"关闭 writer 失败：{final_path} | {e}", "WARN")
#             try:
#                 os.replace(tmp_path, final_path)
#             except Exception as e:
#                 self.logger.write(f"重命名失败：{tmp_path} -> {final_path} | {e}", "ERROR")
#             # 写完后统计压缩率
#             if final_path and os.path.exists(final_path):
#                 self._log_parquet_compression_stats(final_path)
#         for d in (self._writers, self._final_paths, self._tmp_paths):
#             if key in d:
#                 del d[key]
#
#     def close_all(self):
#         for k in list(self._writers.keys()):
#             self.finalize_writer(k)
#
#     # ---- 主处理：一个 (code,type) 下的所有 members ----
#     def run_one_code_type(self, code: str, t: str, members: List[Tuple[str, str]], stats: Dict, side_counter: Counter):
#         schema = build_norm_schema(t)
#         date_col, time_col = self.date_cols(t)
#         chunk_counter = 0
#
#         for zpath, mname in members:
#             try:
#                 with zipfile.ZipFile(zpath) as zf, zf.open(mname) as fo:
#                     reader = pd.read_csv(fo, chunksize=self.chunk_size, low_memory=False)
#                     for chunk_i, chunk in enumerate(reader, start=1):
#                         chunk_counter += 1
#                         before = len(chunk)
#
#                         # 清洗
#                         if t == "trade":
#                             chunk = self.clean_trade(chunk)
#                             if "Side" in chunk.columns:
#                                 side_counter.update(chunk["Side"].value_counts().to_dict())
#                         elif t == "order":
#                             chunk = self.clean_order(chunk)
#                         elif t == "tick":
#                             chunk = self.clean_tick(chunk)
#
#                         after = len(chunk)
#                         stats[f"{t}_before"] += before
#                         stats[f"{t}_after"] += after
#
#                         # 每个 chunk 日志
#                         self.logger.write(
#                             f"{os.path.basename(zpath)}!{mname} (chunk={chunk_i}): before={before}, after={after}"
#                         )
#
#                         if after == 0:
#                             # 节流计数也算
#                             if self.sleep_every_n_chunks and (chunk_counter % self.sleep_every_n_chunks == 0):
#                                 self.logger.write(f"[节流] 已处理 {chunk_counter} 个 chunk，休眠 {self.sleep_ms} ms")
#                                 time.sleep(self.sleep_ms / 1000.0)
#                             continue
#
#                         # 规范化
#                         try:
#                             if date_col in chunk.columns and time_col in chunk.columns:
#                                 chunk = normalize_time(chunk, date_col, time_col)
#                                 errs = validate_datetime(chunk, date_col, time_col)
#                                 status = "OK" if not errs else "CHECK_FAILED"
#                             else:
#                                 status = "SKIPPED"
#                                 errs = ["缺少时间列"]
#                         except Exception as e:
#                             status = "FAILED"
#                             errs = [str(e)]
#
#                         if status == "OK":
#                             stats[f"{t}_ok"] = stats.get(f"{t}_ok", 0) + 1
#                         else:
#                             stats[f"{t}_fail"] = stats.get(f"{t}_fail", 0) + 1
#
#                         # 写入（仅 normalized；固定 schema + 强制 cast）
#                         self.ensure_writer(code, t, schema)
#                         if self._writers.get((code, t)) is None:
#                             # resume skip
#                             if self.sleep_every_n_chunks and (chunk_counter % self.sleep_every_n_chunks == 0):
#                                 self.logger.write(f"[节流] 已处理 {chunk_counter} 个 chunk，休眠 {self.sleep_ms} ms")
#                                 time.sleep(self.sleep_ms / 1000.0)
#                             continue
#                         table = coerce_chunk_to_schema(chunk, schema)
#                         self._writers[(code, t)].write_table(table)
#
#                         # 软限速，防过热
#                         if self.sleep_every_n_chunks and (chunk_counter % self.sleep_every_n_chunks == 0):
#                             self.logger.write(f"[节流] 已处理 {chunk_counter} 个 chunk，休眠 {self.sleep_ms} ms")
#                             time.sleep(self.sleep_ms / 1000.0)
#
#             except Exception as e:
#                 self.logger.write(f"处理 {zpath}!{mname} 失败: {e}", "ERROR")
#
#         # 类型累计日志
#         self.logger.write(
#             f"累计 {t}_before_total={stats.get(f'{t}_before',0)}, {t}_after_total={stats.get(f'{t}_after',0)}"
#         )
#
#         # 完成该 (code,type)
#         self.finalize_writer((code, t))
#
#
# # ---------------- 管道：扫描 + 运行 ----------------
# class Pipeline:
#     ZIP_NAME = re.compile(r"(?P<m1>\d{4})[_-](?P<m2>\d{4})(?:_(?P<t>trade|order|tick))?\.zip", re.I)
#     MEMBER_CSV = re.compile(r"(?P<code>\d{6})\.csv$", re.I)
#
#     def __init__(self, src_dirs: List[str], out_dir: str, types: List[str],
#                  chunk_size: int, compression: str, resume: bool, resume_mode: str,
#                  sleep_every_n_chunks: int, sleep_ms: int,
#                  log_path: Optional[str] = None,
#                  code_whitelist: Optional[Set[str]] = None):
#         os.makedirs(out_dir, exist_ok=True)
#         self.logger = Logger(log_path or os.path.join(out_dir, "clean_log.txt"))
#         self.out_dir = out_dir
#         self.want_types = set([t.strip().lower() for t in types])
#         self.cleaner = Cleaner(self.logger, out_dir, compression, chunk_size, resume, resume_mode,
#                                sleep_every_n_chunks=sleep_every_n_chunks, sleep_ms=sleep_ms)
#         self.report_rows = []
#         self.src_dirs = src_dirs
#         self.code_whitelist = code_whitelist if code_whitelist else None  # set or None
#
#     @staticmethod
#     def infer_type_from_parent(path: str) -> Optional[str]:
#         parent = os.path.basename(os.path.dirname(path)).lower()
#         if ("成交" in parent) or ("trade" in parent):
#             return "trade"
#         if ("委托" in parent) or ("order" in parent):
#             return "order"
#         if ("行情" in parent) or ("tick" in parent):
#             return "tick"
#         return None
#
#     def parse_zip_type(self, zip_path: str) -> Optional[str]:
#         name = os.path.basename(zip_path).lower()
#         m = self.ZIP_NAME.match(name)
#         t = m.group("t") if m else None
#         return t or self.infer_type_from_parent(zip_path)
#
#     def iter_zip_files(self):
#         for base in self.src_dirs:
#             if not os.path.isdir(base):
#                 self.logger.write(f"[WARN] 非目录或不存在：{base}", "WARN")
#                 continue
#             for root, _, files in os.walk(base):
#                 for f in files:
#                     if f.lower().endswith(".zip"):
#                         yield os.path.join(root, f)
#
#     def run(self):
#         stock_members = defaultdict(lambda: defaultdict(list))
#         zip_cnt = 0
#         csv_cnt = 0
#
#         if self.code_whitelist:
#             self.logger.write(f"启用股票白名单，共 {len(self.code_whitelist)} 个代码将被处理。")
#
#         for zpath in self.iter_zip_files():
#             zip_cnt += 1
#             t = self.parse_zip_type(zpath)
#             if not t or t not in self.want_types:
#                 continue
#             try:
#                 with zipfile.ZipFile(zpath) as zf:
#                     for member in zf.namelist():
#                         if not member.lower().endswith(".csv"):
#                             continue
#                         m = self.MEMBER_CSV.search(os.path.basename(member))
#                         if not m:
#                             continue
#                         code = m.group("code")
#                         # 白名单过滤
#                         if self.code_whitelist and (code not in self.code_whitelist):
#                             continue
#                         stock_members[code][t].append((zpath, member))
#                         csv_cnt += 1
#             except zipfile.BadZipFile:
#                 self.logger.write(f"ZIP 损坏：{zpath}", "WARN")
#             except Exception as e:
#                 self.logger.write(f"读取 ZIP 出错：{zpath} | {e}", "WARN")
#
#         self.logger.write(f"ZIP 总数: {zip_cnt}；匹配到的 CSV: {csv_cnt}；股票数: {len(stock_members)}")
#
#         for code, groups in stock_members.items():
#             self.logger.write(f"开始处理股票 {code}")
#             stats = {"code": code}
#             side_counter = Counter()
#
#             for t in sorted(self.want_types):
#                 members = groups.get(t, [])
#                 final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
#                 if self.cleaner.resume and self.cleaner.resume_mode == "skip" and Cleaner.parquet_valid(final_path):
#                     self.logger.write(f"[RESUME] 跳过 {code}-{t}，已存在有效文件：{final_path}")
#                     stats[f"{t}_before"] = 0
#                     stats[f"{t}_after"] = 0
#                     stats[f"{t}_ok"] = 0
#                     stats[f"{t}_fail"] = 0
#                     continue
#
#                 stats[f"{t}_before"] = 0
#                 stats[f"{t}_after"] = 0
#                 stats[f"{t}_ok"] = 0
#                 stats[f"{t}_fail"] = 0
#
#                 if not members:
#                     continue
#
#                 self.cleaner.run_one_code_type(code, t, members, stats, side_counter)
#
#             # per-stock 报告
#             rpt_path = os.path.join(self.out_dir, "reports", f"{code}_report.txt")
#             with open(rpt_path, "w", encoding="utf-8") as f:
#                 f.write(f"清洗报告 - 股票 {code}\n")
#                 f.write("=" * 40 + "\n")
#                 for k in sorted(stats.keys()):
#                     f.write(f"{k}: {stats[k]}\n")
#                 for s in [-11, -1, 0, 1]:
#                     f.write(f"trade_side_{s}: {int(side_counter.get(s, 0))}\n")
#
#             # 股票级汇总日志
#             self.logger.write(
#                 f"[汇总] 股票 {code}: "
#                 f"trade_before={stats.get('trade_before',0)}, trade_after={stats.get('trade_after',0)}, "
#                 f"order_before={stats.get('order_before',0)}, order_after={stats.get('order_after',0)}, "
#                 f"tick_before={stats.get('tick_before',0)}, tick_after={stats.get('tick_after',0)}"
#             )
#
#             self.report_rows.append({**stats,
#                                      "trade_side_-11": int(side_counter.get(-11, 0)),
#                                      "trade_side_-1": int(side_counter.get(-1, 0)),
#                                      "trade_side_0": int(side_counter.get(0, 0)),
#                                      "trade_side_1": int(side_counter.get(1, 0))})
#             self.cleaner.close_all()
#             self.logger.write(f"股票 {code} 清洗完成。")
#
#         if self.report_rows:
#             df = pd.DataFrame(self.report_rows).fillna(0)
#             out_csv = os.path.join(self.out_dir, "all_reports.csv")
#             df.to_csv(out_csv, index=False, encoding="utf-8-sig")
#             self.logger.write(f"[总清洗报告已生成] {out_csv}")
#         else:
#             self.logger.write("未产生任何汇总数据。", "WARN")
#
#         self.logger.write("任务完成。")
#
#
# # ---------------- CLI ----------------
# if __name__ == "__main__":
#     import argparse
#
#     parser = argparse.ArgumentParser(description="ZIP流式清洗+时间规范化，仅输出normalized Parquet（含压缩率日志、白名单与节流）")
#     parser.add_argument("--src-dirs", nargs="+", required=True, help="包含 ZIP 的目录（可多个）")
#     parser.add_argument("--out-dir", required=True, help="输出目录")
#     parser.add_argument("--types", type=str, default="trade,order,tick", help="处理类型，逗号分隔")
#     parser.add_argument("--chunk-size", type=int, default=500000, help="read_csv 分块大小")
#     parser.add_argument("--parquet-compression", type=str, default="zstd", help="zstd/snappy/gzip/lz4 等")
#     parser.add_argument("--resume", action="store_true", help="启用断点续跑（检测既有有效输出则跳过）")
#     parser.add_argument("--resume-mode", type=str, default="skip", choices=["skip", "overwrite"],
#                         help="断点策略：skip=存在即跳过，overwrite=无条件重算")
#     parser.add_argument("--log-file", type=str, default=None, help="自定义日志文件路径（默认 out_dir/clean_log.txt）")
#     # 节流防过热
#     parser.add_argument("--arrow-threads", type=int, default=None, help="限制 PyArrow 并行线程数，如 2 或 4")
#     parser.add_argument("--omp-threads", type=int, default=None, help="限制 OMP/BLAS 线程数，如 2 或 4")
#     parser.add_argument("--sleep-every-n-chunks", type=int, default=0, help="每处理 N 个 chunk 休眠一次（0=不休眠）")
#     parser.add_argument("--sleep-ms", type=int, default=250, help="每次休眠毫秒数")
#     # 白名单
#     parser.add_argument("--codes", nargs="*", default=None,
#                         help="只清洗这些股票代码（6位），空格分隔，如 000001 000002 600000")
#     parser.add_argument("--codes-file", type=str, default=None,
#                         help="包含股票代码列表的文件；支持逗号/空格/换行任意分隔")
#
#     args = parser.parse_args()
#
#     # —— 环境变量限线程：降低发热（需在创建 Pipeline 前设置）
#     if args.arrow_threads is not None:
#         os.environ["ARROW_NUM_THREADS"] = str(max(1, args.arrow_threads))
#     if args.omp_threads is not None:
#         v = str(max(1, args.omp_threads))
#         os.environ["OMP_NUM_THREADS"] = v
#         os.environ["OPENBLAS_NUM_THREADS"] = v
#         os.environ["MKL_NUM_THREADS"] = v
#         os.environ["NUMEXPR_NUM_THREADS"] = v
#
#     # —— 解析处理类型
#     types = [t.strip() for t in args.types.split(",") if t.strip()]
#
#     # —— 日志文件路径
#     log_path = args.log_file or os.path.join(args.out_dir, "clean_log.txt")
#
#     # —— 组装白名单
#     def _load_code_whitelist(a) -> Optional[Set[str]]:
#         pool = set()
#         if a.codes:
#             for c in a.codes:
#                 pool.update(re.findall(r"\d{6}", str(c)))
#         if a.codes_file and os.path.isfile(a.codes_file):
#             with open(a.codes_file, "r", encoding="utf-8") as f:
#                 txt = f.read()
#             pool.update(re.findall(r"\d{6}", txt))
#         return set(sorted(pool)) if pool else None
#
#     code_whitelist = _load_code_whitelist(args)
#
#     pipe = Pipeline(
#         src_dirs=args.src_dirs,
#         out_dir=args.out_dir,
#         types=types,
#         chunk_size=args.chunk_size,
#         compression=args.parquet_compression,
#         resume=args.resume,
#         resume_mode=args.resume_mode,
#         sleep_every_n_chunks=args.sleep_every_n_chunks,
#         sleep_ms=args.sleep_ms,
#         log_path=log_path,
#         code_whitelist=code_whitelist,
#     )
#     pipe.run()














# -*- coding: utf-8 -*-
"""
ZIP内CSV -> 流式清洗 -> 时间规范化 -> 直接写 Parquet（无中间 cleaned 文件）

特性：
- 多目录 --src-dirs，自动识别 trade/order/tick（文件名或父目录名）
- 只清洗白名单股票：--codes / --codes-file（二选一或同时用）
- 固定输出 Schema（含 DateTime），写入前强制对齐并 cast，解决 string/null、int/float 摇摆
- 仅写 *_normalized.parquet，压缩算法默认 zstd
- .part 临时文件 + 原子重命名，避免 0KB
- 断点续跑：--resume（skip|overwrite）
- 实时时间戳日志（终端 + 文件），记录每个 chunk 的 before/after 与类型累计
- 写完每个 parquet 后统计压缩率（压缩/未压缩字节与比例）
- 防过热：限制 Arrow/OMP 线程 + 每 N 个 chunk 休眠

依赖：pandas, pyarrow, numpy
"""

import os
import re
import time
import zipfile
from datetime import datetime
from collections import Counter, defaultdict
from typing import Dict, List, Tuple, Optional, Set

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


# ---------------- 日志 ----------------
class Logger:
    def __init__(self, log_path: str):
        self.log_path = log_path
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(f"==== 清洗任务开始 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ====\n")

    def write(self, msg: str, level="INFO", console=True):
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] [{level}] {msg}"
        if console:
            print(line)
        with open(self.log_path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


# ---------------- 业务：时间规范化 ----------------
def normalize_time(df: pd.DataFrame, date_col: str, time_col: str) -> pd.DataFrame:
    df = df.copy()
    df[date_col] = df[date_col].astype(str).str.split(".").str[0].str.zfill(8)
    df[time_col] = df[time_col].astype(str).str.split(".").str[0].str.zfill(9)
    sec_part = df[time_col].str[:6]
    ms_part = pd.to_numeric(df[time_col].str[6:], errors="coerce").fillna(0).astype(int)
    df["DateTime"] = pd.to_datetime(df[date_col] + sec_part, format="%Y%m%d%H%M%S", errors="coerce") \
                     + pd.to_timedelta(ms_part, unit="ms")
    return df


def validate_datetime(df: pd.DataFrame, date_col: str, time_col: str) -> List[str]:
    errors = []
    if date_col not in df.columns or time_col not in df.columns or "DateTime" not in df.columns:
        errors.append("缺少关键列")
        return errors
    if not df[date_col].dropna().astype(str).str.match(r"^\d{8}$").all():
        errors.append(f"{date_col} 列未全部为8位数字")
    if not df[time_col].dropna().astype(str).str.match(r"^\d{9}$").all():
        errors.append(f"{time_col} 列未全部为9位数字")
    if df["DateTime"].isna().any():
        errors.append("DateTime 列存在无法解析的值")
    return errors


# ---------------- 固定 Schema 定义（关键！） ----------------
def build_norm_schema(t: str) -> pa.Schema:
    """
    按类型固定规范化后的输出 schema（允许空值，nullable=True）
    tick 分支已扩展为与你样例一致的“深度+汇总字段”集合；其余 trade/order 保持原口径。
    """
    if t == "trade":
        fields = [
            pa.field("SecuCode", pa.int64()),
            pa.field("TradingDay", pa.string()),
            pa.field("DealTime", pa.string()),
            pa.field("BuyID", pa.int64()),
            pa.field("SellID", pa.int64()),
            pa.field("DealID", pa.int64()),
            pa.field("Price", pa.int64()),
            pa.field("Volume", pa.float64()),
            pa.field("Side", pa.int64()),
            pa.field("Channel", pa.int64()),
            pa.field("BizIndex", pa.float64()),
            pa.field("DateTime", pa.timestamp("ns")),
        ]
        return pa.schema(fields)

    elif t == "order":
        fields = [
            pa.field("SecuCode", pa.int64()),
            pa.field("TradingDay", pa.string()),
            pa.field("OrderTime", pa.string()),
            pa.field("OrderID", pa.int64()),
            pa.field("Price", pa.int64()),
            pa.field("Volume", pa.float64()),
            pa.field("OrderType", pa.int64()),
            pa.field("Channel", pa.int64()),
            pa.field("BizIndex", pa.int64()),
            pa.field("DBOrderID", pa.float64()),
            pa.field("DateTime", pa.timestamp("ns")),
        ]
        return pa.schema(fields)

    elif t == "tick":
        fields = [
            pa.field("SecuCode", pa.int64()),
            pa.field("TradingDay", pa.string()),
            pa.field("TickTime", pa.string()),
            # L1-L10 ask/bid 价量/挂单
            *[pa.field(f"AskPrice{i}", pa.float64()) for i in range(1, 11)],
            *[pa.field(f"AskVolume{i}", pa.float64()) for i in range(1, 11)],
            *[pa.field(f"AskOrder{i}", pa.float64()) for i in range(1, 11)],
            *[pa.field(f"BidPrice{i}", pa.float64()) for i in range(1, 11)],
            *[pa.field(f"BidVolume{i}", pa.float64()) for i in range(1, 11)],
            *[pa.field(f"BidOrder{i}", pa.float64()) for i in range(1, 11)],
            # 汇总/加权/累计
            pa.field("Price", pa.float64()),
            pa.field("Volume", pa.float64()),
            pa.field("Turnover", pa.float64()),
            pa.field("TotalDealNum", pa.float64()),
            pa.field("TotalVolume", pa.float64()),
            pa.field("TotalTurnover", pa.float64()),
            pa.field("TotalBidVolume", pa.float64()),
            pa.field("TotalAskVolume", pa.float64()),
            pa.field("WeightBidPrice", pa.float64()),
            pa.field("WeightAskPrice", pa.float64()),
            # 可选渠道/索引
            pa.field("Channel", pa.int64()),
            pa.field("BizIndex", pa.float64()),
            # 目标：规范化后的时间
            pa.field("DateTime", pa.timestamp("ns")),
        ]
        return pa.schema(fields)

    else:
        raise ValueError(f"unknown type: {t}")


def coerce_chunk_to_schema(df: pd.DataFrame, schema: pa.Schema) -> pa.Table:
    df = df.copy()
    # 补齐缺失列；多余列丢弃
    for name in schema.names:
        if name not in df.columns:
            typ = schema.field(name).type
            df[name] = None if pa.types.is_string(typ) else np.nan
    df = df[[*schema.names]]

    # 初步规范 pandas dtype（避免 object/混型）
    for field in schema:
        name = field.name
        typ = field.type
        if pa.types.is_string(typ):
            df[name] = df[name].astype("string")
        elif pa.types.is_integer(typ):
            df[name] = pd.to_numeric(df[name], errors="coerce").astype("Int64")
        elif pa.types.is_floating(typ):
            df[name] = pd.to_numeric(df[name], errors="coerce").astype("float64")
        elif pa.types.is_timestamp(typ):
            if not np.issubdtype(df[name].dtype, np.datetime64):
                df[name] = pd.to_datetime(df[name], errors="coerce")

    tbl = pa.Table.from_pandas(df, preserve_index=False)
    if tbl.schema != schema:
        tbl = tbl.cast(schema, safe=False)
    return tbl


def open_norm_writer(out_path: str, schema: pa.Schema, compression="zstd"):
    tmp = out_path + ".part"
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    if os.path.exists(tmp):
        os.remove(tmp)
    return pq.ParquetWriter(tmp, schema, compression=compression), tmp


# ---------------- 清洗器 ----------------
class Cleaner:
    def __init__(self, logger: Logger, out_dir: str, compression="zstd",
                 chunk_size: int = 500_000, resume=False, resume_mode="skip",
                 sleep_every_n_chunks: int = 0, sleep_ms: int = 250):
        self.logger = logger
        self.out_dir = out_dir
        self.compression = compression
        self.chunk_size = chunk_size
        self.resume = bool(resume)
        self.resume_mode = resume_mode.lower()
        self.sleep_every_n_chunks = max(0, int(sleep_every_n_chunks))
        self.sleep_ms = max(0, int(sleep_ms))
        os.makedirs(self.out_dir, exist_ok=True)
        os.makedirs(os.path.join(self.out_dir, "reports"), exist_ok=True)

        self._writers: Dict[Tuple[str, str], pq.ParquetWriter] = {}
        self._tmp_paths: Dict[Tuple[str, str], str] = {}
        self._final_paths: Dict[Tuple[str, str], str] = {}

        self._report_rows = []
        self.valid_trade_sides = {0, 1, -1, -11}

    # ---- 清洗规则：trade ----
    def clean_trade(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or df.empty:
            return df
        if "Side" not in df.columns:
            return df.iloc[0:0]
        df = df[df["Side"].isin(self.valid_trade_sides)]
        if "Volume" in df.columns:
            df = df[df["Volume"] > 0]
        if "Price" in df.columns:
            m1 = df["Side"].isin([0, 1]) & (df["Price"] > 0)
            m2 = df["Side"].isin([-1, -11]) & (df["Price"] == 0)
            df = df[m1 | m2]
        return df

    # ---- 清洗规则：order ----
    def clean_order(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or df.empty:
            return df
        if "Price" in df.columns:
            df = df[df["Price"] > 0]
        if "Volume" in df.columns:
            df = df[df["Volume"] > 0]
        return df

    # ---- 清洗规则：tick（对齐你的样例 + L1兜底）----
    def clean_tick(self, df: pd.DataFrame) -> pd.DataFrame:
        if df is None or df.empty:
            return df

        # 1) 列名映射（常见别名按需扩展）
        ALIASES = {
            "BuyPrice1": "BidPrice1", "SellPrice1": "AskPrice1",
            "BuyQty1": "BidVolume1",  "SellQty1": "AskVolume1",
            "bp1": "BidPrice1", "ap1": "AskPrice1",
            "bq1": "BidVolume1","aq1": "AskVolume1",
            "WeightedBidPrice": "WeightBidPrice",
            "WeightedAskPrice": "WeightAskPrice",
            "成交价格": "Price", "成交量": "Volume",
        }
        df = df.rename(columns=ALIASES)

        # 2) 基本过滤
        if "Price" in df.columns:
            df["Price"] = pd.to_numeric(df["Price"], errors="coerce")
            df = df[df["Price"] > 0]
        if "Volume" in df.columns:
            df["Volume"] = pd.to_numeric(df["Volume"], errors="coerce")
            df = df[df["Volume"] >= 0]

        # 3) 目标字段集合（与 tick schema 保持一致）
        target_cols = [
            "SecuCode","TradingDay","TickTime",
            *[f"AskPrice{i}" for i in range(1,11)],
            *[f"AskVolume{i}" for i in range(1,11)],
            *[f"AskOrder{i}" for i in range(1,11)],
            *[f"BidPrice{i}" for i in range(1,11)],
            *[f"BidVolume{i}" for i in range(1,11)],
            *[f"BidOrder{i}" for i in range(1,11)],
            "Price","Volume","Turnover",
            "TotalDealNum","TotalVolume","TotalTurnover",
            "TotalBidVolume","TotalAskVolume",
            "WeightBidPrice","WeightAskPrice",
            "Channel","BizIndex","DateTime"
        ]
        for c in target_cols:
            if c not in df.columns:
                df[c] = np.nan

        # 4) 轻度类型规范（避免 object）
        num_cols = [c for c in target_cols if c not in ("SecuCode","TradingDay","TickTime","DateTime")]
        df[num_cols] = df[num_cols].apply(pd.to_numeric, errors="coerce")

        # 5) L1 兜底：若 Bid/Ask 都缺而 Price 在，则退化 L1 价格（避免后续 Mid/Spread 全空）
        bid_missing = "BidPrice1" not in df.columns or df["BidPrice1"].isna().all()
        ask_missing = "AskPrice1" not in df.columns or df["AskPrice1"].isna().all()
        if bid_missing and ask_missing and "Price" in df.columns:
            df["BidPrice1"] = df["BidPrice1"].fillna(df["Price"])
            df["AskPrice1"] = df["AskPrice1"].fillna(df["Price"])
            self.logger.write("[Tick] 缺少有效 L1 (Bid/Ask)，已退化使用 Price 生成 L1（深度保留 NaN）", "WARN")

        return df

    @staticmethod
    def date_cols(t: str):
        return {
            "trade": ("TradingDay", "DealTime"),
            "order": ("TradingDay", "OrderTime"),
            "tick":  ("TradingDay", "TickTime"),
        }.get(t, (None, None))

    # ---- parquet 有效性（断点续跑用） ----
    @staticmethod
    def parquet_valid(path: str) -> bool:
        try:
            if (not os.path.exists(path)) or os.path.getsize(path) <= 0:
                return False
            pf = pq.ParquetFile(path)
            return pf.metadata is not None and pf.metadata.num_row_groups > 0
        except Exception:
            return False

    # ---- writer 生命周期 ----
    def ensure_writer(self, code: str, t: str, schema: pa.Schema):
        key = (code, t)
        if key in self._writers:
            return
        final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")

        # 断点续跑：skip 模式且目标有效 → 不创建 writer，直接跳过写入
        if self.resume and self.resume_mode == "skip" and self.parquet_valid(final_path):
            self._writers[key] = None
            self._final_paths[key] = final_path
            self._tmp_paths[key] = final_path + ".part"
            self.logger.write(f"[RESUME] 跳过写入：{final_path}")
            return

        writer, tmp = open_norm_writer(final_path, schema, compression=self.compression)
        self._writers[key] = writer
        self._final_paths[key] = final_path
        self._tmp_paths[key] = tmp

    # ---- 压缩率统计 ----
    def _log_parquet_compression_stats(self, final_path: str):
        try:
            pf = pq.ParquetFile(final_path)
            meta = pf.metadata
            num_rows = meta.num_rows
            num_row_groups = meta.num_row_groups
            comp = 0
            uncomp = 0
            for rg in range(num_row_groups):
                rgm = meta.row_group(rg)
                for ci in range(rgm.num_columns):
                    col = rgm.column(ci)
                    c = getattr(col, "total_compressed_size", None) or getattr(col, "compressed_size", None)
                    uc = getattr(col, "total_uncompressed_size", None) or getattr(col, "uncompressed_size", None)
                    if c is not None: comp += int(c)
                    if uc is not None: uncomp += int(uc)
            file_size = os.path.getsize(final_path)
            if comp == 0: comp = file_size
            ratio = (comp / uncomp) if uncomp > 0 else None
            def fmt_mb(x): return f"{x/1024/1024:.2f} MB"
            if ratio is not None:
                self.logger.write(
                    f"[压缩率] {os.path.basename(final_path)} | 压缩后={fmt_mb(comp)}, 未压缩≈{fmt_mb(uncomp)}, "
                    f"压缩率={(ratio*100):.2f}% | row_groups={num_row_groups}, rows≈{num_rows}"
                )
            else:
                self.logger.write(
                    f"[压缩率] {os.path.basename(final_path)} | 文件={fmt_mb(file_size)}（无法获取未压缩字节） | "
                    f"row_groups={num_row_groups}, rows≈{num_rows}"
                )
        except Exception as e:
            self.logger.write(f"[压缩率] 统计失败：{final_path} | {e}", "WARN")

    def finalize_writer(self, key: Tuple[str, str]):
        writer = self._writers.get(key)
        final_path = self._final_paths.get(key)
        tmp_path = self._tmp_paths.get(key)
        if writer is not None:
            try:
                writer.close()
            except Exception as e:
                self.logger.write(f"关闭 writer 失败：{final_path} | {e}", "WARN")
            try:
                os.replace(tmp_path, final_path)
            except Exception as e:
                self.logger.write(f"重命名失败：{tmp_path} -> {final_path} | {e}", "ERROR")
            # 写完后统计压缩率
            if final_path and os.path.exists(final_path):
                self._log_parquet_compression_stats(final_path)
        for d in (self._writers, self._final_paths, self._tmp_paths):
            if key in d:
                del d[key]

    def close_all(self):
        for k in list(self._writers.keys()):
            self.finalize_writer(k)

    # ---- 主处理：一个 (code,type) 下的所有 members ----
    def run_one_code_type(self, code: str, t: str, members: List[Tuple[str, str]], stats: Dict, side_counter: Counter):
        schema = build_norm_schema(t)
        date_col, time_col = self.date_cols(t)
        chunk_counter = 0

        for zpath, mname in members:
            try:
                with zipfile.ZipFile(zpath) as zf, zf.open(mname) as fo:
                    reader = pd.read_csv(fo, chunksize=self.chunk_size, low_memory=False)
                    for chunk_i, chunk in enumerate(reader, start=1):
                        chunk_counter += 1
                        before = len(chunk)

                        # 清洗
                        if t == "trade":
                            chunk = self.clean_trade(chunk)
                            if "Side" in chunk.columns:
                                side_counter.update(chunk["Side"].value_counts().to_dict())
                        elif t == "order":
                            chunk = self.clean_order(chunk)
                        elif t == "tick":
                            chunk = self.clean_tick(chunk)

                        after = len(chunk)
                        stats[f"{t}_before"] += before
                        stats[f"{t}_after"] += after

                        # 每个 chunk 日志
                        self.logger.write(
                            f"{os.path.basename(zpath)}!{mname} (chunk={chunk_i}): before={before}, after={after}"
                        )

                        if after == 0:
                            # 节流计数也算
                            if self.sleep_every_n_chunks and (chunk_counter % self.sleep_every_n_chunks == 0):
                                self.logger.write(f"[节流] 已处理 {chunk_counter} 个 chunk，休眠 {self.sleep_ms} ms")
                                time.sleep(self.sleep_ms / 1000.0)
                            continue

                        # 规范化时间
                        try:
                            if date_col in chunk.columns and time_col in chunk.columns:
                                chunk = normalize_time(chunk, date_col, time_col)
                                errs = validate_datetime(chunk, date_col, time_col)
                                status = "OK" if not errs else "CHECK_FAILED"
                                if errs:
                                    self.logger.write(f"[时间校验] {errs[:3]}", "WARN")
                            else:
                                status = "SKIPPED"
                                self.logger.write("[时间校验] 缺少时间列，跳过规范化", "WARN")
                        except Exception as e:
                            status = "FAILED"
                            self.logger.write(f"[时间校验] 异常：{e}", "WARN")

                        if status == "OK":
                            stats[f"{t}_ok"] = stats.get(f"{t}_ok", 0) + 1
                        else:
                            stats[f"{t}_fail"] = stats.get(f"{t}_fail", 0) + 1

                        # 写入（固定 schema + 强制 cast）
                        self.ensure_writer(code, t, schema)
                        if self._writers.get((code, t)) is None:
                            # resume skip
                            if self.sleep_every_n_chunks and (chunk_counter % self.sleep_every_n_chunks == 0):
                                self.logger.write(f"[节流] 已处理 {chunk_counter} 个 chunk，休眠 {self.sleep_ms} ms")
                                time.sleep(self.sleep_ms / 1000.0)
                            continue
                        table = coerce_chunk_to_schema(chunk, schema)
                        self._writers[(code, t)].write_table(table)

                        # 软限速，防过热
                        if self.sleep_every_n_chunks and (chunk_counter % self.sleep_every_n_chunks == 0):
                            self.logger.write(f"[节流] 已处理 {chunk_counter} 个 chunk，休眠 {self.sleep_ms} ms")
                            time.sleep(self.sleep_ms / 1000.0)

            except Exception as e:
                self.logger.write(f"处理 {zpath}!{mname} 失败: {e}", "ERROR")

        # 类型累计日志
        self.logger.write(
            f"累计 {t}_before_total={stats.get(f'{t}_before',0)}, {t}_after_total={stats.get(f'{t}_after',0)}"
        )

        # 完成该 (code,type)
        self.finalize_writer((code, t))


# ---------------- 管道：扫描 + 运行 ----------------
class Pipeline:
    ZIP_NAME = re.compile(r"(?P<m1>\d{4})[_-](?P<m2>\d{4})(?:_(?P<t>trade|order|tick))?\.zip", re.I)
    MEMBER_CSV = re.compile(r"(?P<code>\d{6})\.csv$", re.I)

    def __init__(self, src_dirs: List[str], out_dir: str, types: List[str],
                 chunk_size: int, compression: str, resume: bool, resume_mode: str,
                 sleep_every_n_chunks: int, sleep_ms: int,
                 log_path: Optional[str] = None,
                 code_whitelist: Optional[Set[str]] = None):
        os.makedirs(out_dir, exist_ok=True)
        self.logger = Logger(log_path or os.path.join(out_dir, "clean_log.txt"))
        self.out_dir = out_dir
        self.want_types = set([t.strip().lower() for t in types])
        self.cleaner = Cleaner(self.logger, out_dir, compression, chunk_size, resume, resume_mode,
                               sleep_every_n_chunks=sleep_every_n_chunks, sleep_ms=sleep_ms)
        self.report_rows = []
        self.src_dirs = src_dirs
        self.code_whitelist = code_whitelist if code_whitelist else None  # set or None

    @staticmethod
    def infer_type_from_parent(path: str) -> Optional[str]:
        parent = os.path.basename(os.path.dirname(path)).lower()
        if ("成交" in parent) or ("trade" in parent):
            return "trade"
        if ("委托" in parent) or ("order" in parent):
            return "order"
        if ("行情" in parent) or ("tick" in parent):
            return "tick"
        return None

    def parse_zip_type(self, zip_path: str) -> Optional[str]:
        name = os.path.basename(zip_path).lower()
        m = self.ZIP_NAME.match(name)
        t = m.group("t") if m else None
        return t or self.infer_type_from_parent(zip_path)

    def iter_zip_files(self):
        for base in self.src_dirs:
            if not os.path.isdir(base):
                self.logger.write(f"[WARN] 非目录或不存在：{base}", "WARN")
                continue
            for root, _, files in os.walk(base):
                for f in files:
                    if f.lower().endswith(".zip"):
                        yield os.path.join(root, f)

    def run(self):
        stock_members = defaultdict(lambda: defaultdict(list))
        zip_cnt = 0
        csv_cnt = 0

        if self.code_whitelist:
            self.logger.write(f"启用股票白名单，共 {len(self.code_whitelist)} 个代码将被处理。")

        for zpath in self.iter_zip_files():
            zip_cnt += 1
            t = self.parse_zip_type(zpath)
            if not t or t not in self.want_types:
                continue
            try:
                with zipfile.ZipFile(zpath) as zf:
                    for member in zf.namelist():
                        if not member.lower().endswith(".csv"):
                            continue
                        m = self.MEMBER_CSV.search(os.path.basename(member))
                        if not m:
                            continue
                        code = m.group("code")
                        # 白名单过滤
                        if self.code_whitelist and (code not in self.code_whitelist):
                            continue
                        stock_members[code][t].append((zpath, member))
                        csv_cnt += 1
            except zipfile.BadZipFile:
                self.logger.write(f"ZIP 损坏：{zpath}", "WARN")
            except Exception as e:
                self.logger.write(f"读取 ZIP 出错：{zpath} | {e}", "WARN")

        self.logger.write(f"ZIP 总数: {zip_cnt}；匹配到的 CSV: {csv_cnt}；股票数: {len(stock_members)}")

        for code, groups in stock_members.items():
            self.logger.write(f"开始处理股票 {code}")
            stats = {"code": code}
            side_counter = Counter()

            for t in sorted(self.want_types):
                members = groups.get(t, [])
                final_path = os.path.join(self.out_dir, f"{code}_{t}_normalized.parquet")
                if self.cleaner.resume and self.cleaner.resume_mode == "skip" and Cleaner.parquet_valid(final_path):
                    self.logger.write(f"[RESUME] 跳过 {code}-{t}，已存在有效文件：{final_path}")
                    stats[f"{t}_before"] = 0
                    stats[f"{t}_after"] = 0
                    stats[f"{t}_ok"] = 0
                    stats[f"{t}_fail"] = 0
                    continue

                stats[f"{t}_before"] = 0
                stats[f"{t}_after"] = 0
                stats[f"{t}_ok"] = 0
                stats[f"{t}_fail"] = 0

                if not members:
                    continue

                self.cleaner.run_one_code_type(code, t, members, stats, side_counter)

            # per-stock 报告
            rpt_path = os.path.join(self.out_dir, "reports", f"{code}_report.txt")
            with open(rpt_path, "w", encoding="utf-8") as f:
                f.write(f"清洗报告 - 股票 {code}\n")
                f.write("=" * 40 + "\n")
                for k in sorted(stats.keys()):
                    f.write(f"{k}: {stats[k]}\n")
                for s in [-11, -1, 0, 1]:
                    f.write(f"trade_side_{s}: {int(side_counter.get(s, 0))}\n")

            # 股票级汇总日志
            self.logger.write(
                f"[汇总] 股票 {code}: "
                f"trade_before={stats.get('trade_before',0)}, trade_after={stats.get('trade_after',0)}, "
                f"order_before={stats.get('order_before',0)}, order_after={stats.get('order_after',0)}, "
                f"tick_before={stats.get('tick_before',0)}, tick_after={stats.get('tick_after',0)}"
            )

            self.report_rows.append({**stats,
                                     "trade_side_-11": int(side_counter.get(-11, 0)),
                                     "trade_side_-1": int(side_counter.get(-1, 0)),
                                     "trade_side_0": int(side_counter.get(0, 0)),
                                     "trade_side_1": int(side_counter.get(1, 0))})
            self.cleaner.close_all()
            self.logger.write(f"股票 {code} 清洗完成。")

        if self.report_rows:
            df = pd.DataFrame(self.report_rows).fillna(0)
            out_csv = os.path.join(self.out_dir, "all_reports.csv")
            df.to_csv(out_csv, index=False, encoding="utf-8-sig")
            self.logger.write(f"[总清洗报告已生成] {out_csv}")
        else:
            self.logger.write("未产生任何汇总数据。", "WARN")

        self.logger.write("任务完成。")


# ---------------- CLI ----------------
if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="ZIP流式清洗+时间规范化，仅输出normalized Parquet（含压缩率日志、白名单与节流）")
    parser.add_argument("--src-dirs", nargs="+", required=True, help="包含 ZIP 的目录（可多个）")
    parser.add_argument("--out-dir", required=True, help="输出目录")
    parser.add_argument("--types", type=str, default="trade,order,tick", help="处理类型，逗号分隔")
    parser.add_argument("--chunk-size", type=int, default=500000, help="read_csv 分块大小")
    parser.add_argument("--parquet-compression", type=str, default="zstd", help="zstd/snappy/gzip/lz4 等")
    parser.add_argument("--resume", action="store_true", help="启用断点续跑（检测既有有效输出则跳过）")
    parser.add_argument("--resume-mode", type=str, default="skip", choices=["skip", "overwrite"],
                        help="断点策略：skip=存在即跳过，overwrite=无条件重算")
    parser.add_argument("--log-file", type=str, default=None, help="自定义日志文件路径（默认 out_dir/clean_log.txt）")
    # 节流防过热
    parser.add_argument("--arrow-threads", type=int, default=None, help="限制 PyArrow 并行线程数，如 2 或 4")
    parser.add_argument("--omp-threads", type=int, default=None, help="限制 OMP/BLAS 线程数，如 2 或 4")
    parser.add_argument("--sleep-every-n-chunks", type=int, default=0, help="每处理 N 个 chunk 休眠一次（0=不休眠）")
    parser.add_argument("--sleep-ms", type=int, default=250, help="每次休眠毫秒数")
    # 白名单
    parser.add_argument("--codes", nargs="*", default=None,
                        help="只清洗这些股票代码（6位），空格分隔，如 000001 000002 600000")
    parser.add_argument("--codes-file", type=str, default=None,
                        help="包含股票代码列表的文件；支持逗号/空格/换行任意分隔")

    args = parser.parse_args()

    # —— 环境变量限线程：降低发热（需在创建 Pipeline 前设置）
    if args.arrow_threads is not None:
        os.environ["ARROW_NUM_THREADS"] = str(max(1, args.arrow_threads))
    if args.omp_threads is not None:
        v = str(max(1, args.omp_threads))
        os.environ["OMP_NUM_THREADS"] = v
        os.environ["OPENBLAS_NUM_THREADS"] = v
        os.environ["MKL_NUM_THREADS"] = v
        os.environ["NUMEXPR_NUM_THREADS"] = v

    # —— 解析处理类型
    types = [t.strip() for t in args.types.split(",") if t.strip()]

    # —— 日志文件路径
    log_path = args.log_file or os.path.join(args.out_dir, "clean_log.txt")

    # —— 组装白名单
    def _load_code_whitelist(a) -> Optional[Set[str]]:
        pool = set()
        if a.codes:
            for c in a.codes:
                pool.update(re.findall(r"\d{6}", str(c)))
        if a.codes_file and os.path.isfile(a.codes_file):
            with open(a.codes_file, "r", encoding="utf-8") as f:
                txt = f.read()
            pool.update(re.findall(r"\d{6}", txt))
        return set(sorted(pool)) if pool else None

    code_whitelist = _load_code_whitelist(args)

    pipe = Pipeline(
        src_dirs=args.src_dirs,
        out_dir=args.out_dir,
        types=types,
        chunk_size=args.chunk_size,
        compression=args.parquet_compression,
        resume=args.resume,
        resume_mode=args.resume_mode,
        sleep_every_n_chunks=args.sleep_every_n_chunks,
        sleep_ms=args.sleep_ms,
        log_path=log_path,
        code_whitelist=code_whitelist,
    )
    pipe.run()
