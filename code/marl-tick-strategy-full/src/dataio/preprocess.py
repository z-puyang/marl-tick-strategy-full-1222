import os, argparse, pandas as pd, yaml, tqdm
from .dataset import discover_index, load_day
from .schema import *

def split_by_date(index_df, cfg):
    s, e = cfg['data']['train_date_start'], cfg['data']['train_date_end']
    sv, ev= cfg['data']['val_date_start'], cfg['data']['val_date_end']
    train = index_df[(index_df[TRADING_DATE]>=s)&(index_df[TRADING_DATE]<=e)].copy()
    val   = index_df[(index_df[TRADING_DATE]>=sv)&(index_df[TRADING_DATE]<=ev)].copy()
    return train, val

def build_daily_stats(index_df):
    recs = []
    for _,r in tqdm.tqdm(index_df.iterrows(), total=len(index_df)):
        df = load_day(r['path'])
        recs.append({'date': int(df[TRADING_DATE].iloc[0]), 'stock_id': r['stock_id'], 'DayRet': float(df[DAY_RET].iloc[0])})
    stats = pd.DataFrame(recs).pivot(index='date', columns='stock_id', values='DayRet').sort_index()
    return stats

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))

    raw_root = cfg['data']['raw_sliced_root']
    proc_root= cfg['data']['processed_root']
    os.makedirs(proc_root, exist_ok=True)

    idx = discover_index(raw_root)
    if idx.empty:
        raise SystemExit(f"No daily files found under {raw_root}")
    idx.to_parquet(os.path.join(proc_root, "index.parquet"), index=False)
    tr, va = split_by_date(idx, cfg)
    tr.to_parquet(os.path.join(proc_root, "index_train.parquet"), index=False)
    va.to_parquet(os.path.join(proc_root, "index_val.parquet"), index=False)

    stats = build_daily_stats(idx)
    stats.to_parquet(os.path.join(proc_root, "daily_stats.parquet"))
    print(f"Preprocess done. Train={len(tr)} Val={len(va)} Days={stats.index.nunique()}")

if __name__ == "__main__":
    main()
