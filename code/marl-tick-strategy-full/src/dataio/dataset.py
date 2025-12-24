import os, pandas as pd, numpy as np, torch
from torch.utils.data import Dataset
from .schema import *
from pathlib import Path


# def discover_index(raw_root):
#     rows = []
#     if not os.path.isdir(raw_root): 
#         raise FileNotFoundError(f"{raw_root} not found")
#     for sym in sorted(os.listdir(raw_root)):
#         sym_dir = os.path.join(raw_root, sym)
#         if not os.path.isdir(sym_dir): continue
#         for ymd in sorted(os.listdir(sym_dir)):
#             day_dir = os.path.join(sym_dir, ymd)
#             if not os.path.isdir(day_dir): continue
#             cands = [fn for fn in os.listdir(day_dir) if fn.endswith(".csv")]
#             if not cands:
#                 cands = [fn for fn in os.listdir(day_dir) if fn.endswith(".parquet")]
#             if not cands: continue
#             fn = sorted(cands)[0]
#             rows.append({'stock_id': sym, TRADING_DATE: int(ymd), 'path': os.path.join(day_dir, fn)})
#     return pd.DataFrame(rows).sort_values([TRADING_DATE,'stock_id']).reset_index(drop=True)

# def discover_index(raw_root: str) -> pd.DataFrame:
#     """
#     根据你现在的日切片结构构建索引：

#     raw_root/
#       ├── <Symbol>/
#       │     ├── <Symbol>_<YYYYMMDD>_state17_1s.parquet
#       │     └── ...
#       └── ...

#     返回列：
#       - TradingDate : int, 形如 20250205
#       - stock_id    : str, 比如 "000001.SZ"
#       - path        : str, parquet 的完整路径
#     """
#     root = Path(raw_root)
#     rows = []

#     if not root.is_dir():
#         return pd.DataFrame(columns=[TRADING_DATE, STOCK_ID, PATH_COL])

#     for sym_dir in root.iterdir():
#         if not sym_dir.is_dir():
#             continue

#         symbol = sym_dir.name  # 例如 "000001.SZ"

#         # 扫这个 symbol 目录下所有 parquet
#         for fp in sym_dir.glob("*.parquet"):
#             # 文件名类似：000001.SZ_20250205_state17_1s.parquet
#             stem = fp.stem  # 去掉 .parquet 后的部分

#             parts = stem.split("_")
#             # 预期结构 [symbol, ymd, "state17", "1s"]
#             if len(parts) < 2:
#                 continue

#             ymd = parts[1]
#             if not ymd.isdigit():
#                 continue

#             rows.append(
#                 {
#                     TRADING_DATE: int(ymd),  # 用 YYYYMMDD 整数，方便和 config 里的 train_date_* 对齐
#                     STOCK_ID: symbol,
#                     PATH_COL: str(fp),
#                 }
#             )

#     if not rows:
#         # 空表也要把列名建好，后面代码才不会再 KeyError
#         return pd.DataFrame(columns=[TRADING_DATE, STOCK_ID, PATH_COL])

#     idx = pd.DataFrame(rows)
#     idx = idx.sort_values([TRADING_DATE, STOCK_ID]).reset_index(drop=True)
#     return idx


# 统一列名，和 preprocess / 训练逻辑对齐
TRADING_DATE: str = "TradingDate"
STOCK_ID: str = "stock_id"
PATH_COL: str = "path"


def discover_index(raw_root: str) -> pd.DataFrame:
    """
    扫描 raw_root 下的所有日切片文件，返回一个索引 DataFrame。

    返回列：
        - TradingDate : int, 形如 20250205
        - stock_id    : str, 例如 "000001.SZ"
        - path        : str, parquet 的完整路径
    """
    root = Path(raw_root)
    rows: List[Dict[str, Any]] = []

    if not root.is_dir():
        # 返回空表，但列名要齐全，避免后续 KeyError
        return pd.DataFrame(columns=[TRADING_DATE, STOCK_ID, PATH_COL])

    # 第一层：symbol 目录
    for sym_dir in root.iterdir():
        if not sym_dir.is_dir():
            continue

        symbol = sym_dir.name  # 例如 "000001.SZ"

        # 第二层：这个 symbol 目录下的所有 parquet
        for fp in sym_dir.glob("*.parquet"):
            # 文件名形如：000001.SZ_20250205_state17_1s.parquet
            stem = fp.stem  # 去掉 .parquet
            parts = stem.split("_")

            # 预期结构：[symbol, ymd, "state17", "1s"...]，至少要有 symbol + ymd 两段
            if len(parts) < 2:
                continue

            ymd = parts[1]
            # 要求是 8 位数字 YYYYMMDD
            if not (ymd.isdigit() and len(ymd) == 8):
                continue

            rows.append(
                {
                    TRADING_DATE: int(ymd),
                    STOCK_ID: symbol,
                    PATH_COL: str(fp),
                }
            )

    if not rows:
        return pd.DataFrame(columns=[TRADING_DATE, STOCK_ID, PATH_COL])

    idx = pd.DataFrame(rows)
    idx = idx.sort_values([TRADING_DATE, STOCK_ID]).reset_index(drop=True)
    return idx


__all__ = ["discover_index", "TRADING_DATE", "STOCK_ID", "PATH_COL"]



def load_day(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == ".csv":
        df = pd.read_csv(path)
    else:
        df = pd.read_parquet(path)
    df[DATETIME] = pd.to_datetime(df[DATETIME])
    return df.sort_values(DATETIME)

def build_sequence(df, window_T, feature_exclude):
    # Build numeric feature matrix [T, F] from the tail of day
    cols = [c for c in df.columns if c not in feature_exclude]
    num_cols = [c for c in cols if np.issubdtype(df[c].dtype, np.number)]
    if len(num_cols)==0:
        raise ValueError("No numeric features available after exclusion.")
    X = df[num_cols].tail(window_T).to_numpy(dtype=np.float32, copy=False)
    if X.shape[0] < window_T:
        pad = np.zeros((window_T - X.shape[0], X.shape[1]), dtype=np.float32)
        X = np.concatenate([pad, X], axis=0)
    return torch.from_numpy(X), num_cols

class DailyTickDataset(Dataset):
    def __init__(self, index_df, cfg, mode="train"):
        self.idx   = index_df.reset_index(drop=True)
        self.cfg   = cfg
        self.mode  = mode
        self.feat_cols = None
    def __len__(self): return len(self.idx)
    def __getitem__(self, k):
        r = self.idx.iloc[k]
        df = load_day(r['path'])
        ymd = int(df[TRADING_DATE].iloc[0])
        day_ret = float(df[DAY_RET].iloc[0])
        rv   = float(df[REALIZED_VOL].iloc[0])
        snr  = float(df[SNR].iloc[0])
        ms   = str(df[MARKETSTATE].iloc[0]).replace("|"," ")
        X_seq, cols = build_sequence(df, self.cfg['data']['window_T'], self.cfg['data']['feature_exclude'])
        if self.feat_cols is None: self.feat_cols = cols
        y_bc = None
        if 'action_threshold' in self.cfg['data']:
            th = float(self.cfg['data']['action_threshold'])
            y_bc = 1  # hold
            if day_ret > th: y_bc = 2  # buy
            elif day_ret < -th: y_bc = 0  # sell
        item = {
            'stock_id': r['stock_id'],
            'date': int(ymd),
            'X_seq': X_seq,
            'stats': torch.tensor([day_ret, rv, snr], dtype=torch.float32),
            MARKETSTATE: ms,
            'y_bc': None if y_bc is None else torch.tensor(y_bc, dtype=torch.long)
        }
        return item

def collate_by_date(batch, graph_loader):
    assert len({b['date'] for b in batch})==1, "batch must be same date"
    date = batch[0]['date']
    edge_index, edge_weight = graph_loader(date)
    X_seq = torch.stack([b['X_seq'] for b in batch], 0)
    stats = torch.stack([b['stats'] for b in batch], 0)
    ms_list = [b[MARKETSTATE] for b in batch]
    y_bc = None
    if batch[0]['y_bc'] is not None:
        y_bc = torch.stack([b['y_bc'] for b in batch], 0)
    return {
        'date': date,
        'stock_ids': [b['stock_id'] for b in batch],
        'X_seq': X_seq, 'stats': stats, MARKETSTATE: ms_list,
        'edge_index': edge_index, 'edge_weight': edge_weight,
        'y_bc': y_bc
    }
