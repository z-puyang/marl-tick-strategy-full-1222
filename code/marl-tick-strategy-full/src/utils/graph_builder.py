import os, argparse, yaml, torch, pandas as pd, numpy as np
from ..dataio.schema import *

def rolling_corr_edges(dayrets_df, date, window_days=20, topk=5):
    dates = dayrets_df.index.tolist()
    if date not in dates:
        return None, None
    pos = dates.index(date)
    left = max(0, pos-window_days)
    sub = dayrets_df.iloc[left:pos+1]
    C = sub.corr().fillna(0.0).to_numpy()
    syms = sub.columns.tolist()
    rows, cols, wts = [], [], []
    for i in range(len(syms)):
        idx = np.argsort(-np.abs(C[i]))
        for j in idx[1:topk+1]:
            rows.append(j); cols.append(i); wts.append(C[i,j])
    edge_index = torch.tensor([rows, cols], dtype=torch.long)
    edge_weight= torch.tensor(wts, dtype=torch.float32)
    return edge_index, edge_weight

class GraphLoader:
    def __init__(self, cfg):
        self.cfg = cfg
        proc = cfg['data']['processed_root']
        self.graph_root = cfg['data']['graphs_root']
        os.makedirs(self.graph_root, exist_ok=True)
        self.dayrets = pd.read_parquet(os.path.join(proc, "daily_stats.parquet"))
    def __call__(self, date):
        cache = os.path.join(self.graph_root, f"{date}.pt")
        if os.path.exists(cache):
            g = torch.load(cache, weights_only=False)
            return g['edge_index'], g['edge_weight']
        if self.cfg['graph']['mode']=="identity":
            return None, None
        ei, ew = rolling_corr_edges(self.dayrets, date, self.cfg['graph']['window_days'], self.cfg['graph']['topk'])
        if ei is None:
            return None, None
        torch.save({'edge_index': ei, 'edge_weight': ew}, cache)
        return ei, ew

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
    gl = GraphLoader(cfg)
    for date in gl.dayrets.index.tolist():
        _ = gl(date)
    print("Graph precompute done. Files at", cfg['data']['graphs_root'])

if __name__ == "__main__":
    main()
