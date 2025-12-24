import argparse, yaml, os, torch, numpy as np
from ..utils.metrics import sharpe, max_drawdown

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
    f = os.path.join(cfg['save_dir'], "rewards.npy")
    if os.path.exists(f):
        r = np.load(f)
        print("Sharpe:", sharpe(r))
        print("MaxDD:", max_drawdown(np.cumsum(r)))
    else:
        print("No rewards.npy found. Train MARL first.")
if __name__ == "__main__":
    main()
