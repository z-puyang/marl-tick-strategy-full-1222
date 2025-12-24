import argparse, yaml, os, torch
from ..models.policy import SharedPolicy

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
    ck = os.path.join(cfg['save_dir'], "policy_marl.ckpt")
    if not os.path.exists(ck):
        print("No policy_marl.ckpt; run MARL training first.")
        return
    ckpt = torch.load(ck, map_location="cpu")
    print("Loaded policy for explanation; plug in Captum/UMAP here as needed.")
if __name__ == "__main__":
    main()
