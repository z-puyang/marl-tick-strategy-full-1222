import argparse, yaml, os, torch, torch.nn.functional as F
from torch.utils.data import DataLoader
from ..dataio.dataset import discover_index, DailyTickDataset, collate_by_date
from ..utils.graph_builder import GraphLoader
from ..models.policy import SharedPolicy

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    args = ap.parse_args()
    cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
    device = torch.device(cfg['train']['device'])

    idx = discover_index(cfg['data']['raw_sliced_root'])
    tr = idx[(idx['TradingDate']>=cfg['data']['train_date_start'])&(idx['TradingDate']<=cfg['data']['train_date_end'])].copy()
    va = idx[(idx['TradingDate']>=cfg['data']['val_date_start'])&(idx['TradingDate']<=cfg['data']['val_date_end'])].copy()

    train_ds = DailyTickDataset(tr, cfg, mode="train")
    val_ds   = DailyTickDataset(va, cfg, mode="val")
    graph_loader = GraphLoader(cfg)
    def collate_fn(b): return collate_by_date(b, graph_loader)

    train_dl = DataLoader(train_ds, batch_size=cfg['train']['batch_size'], shuffle=True, collate_fn=collate_fn, num_workers=cfg['train']['num_workers'])
    val_dl   = DataLoader(val_ds,   batch_size=cfg['train']['batch_size'], shuffle=False, collate_fn=collate_fn, num_workers=cfg['train']['num_workers'])

    # infer feature dim
    in_dim = len(train_ds.feat_cols or [])
    if in_dim==0:
        b = next(iter(train_dl))
        in_dim = b['X_seq'].shape[-1]

    policy = SharedPolicy(in_dim, action_dim=cfg['model']['action_dim'],
                          d_ms=cfg['model']['d_ms'], use_graph=cfg['model']['use_graph']).to(device)
    optim = torch.optim.AdamW(policy.parameters(), lr=cfg['train']['lr'], weight_decay=cfg['train']['weight_decay'])

    os.makedirs(cfg['save_dir'], exist_ok=True)
    best = 1e9
    for epoch in range(cfg['train']['epochs']):
        policy.train()
        tr_loss, tr_n = 0.0, 0
        for batch in train_dl:
            if batch['y_bc'] is None: continue
            X = batch['X_seq'].to(device); st = batch['stats'].to(device)
            ms = batch['MarketState']; ei = batch['edge_index']; ew = batch['edge_weight']
            ei = ei.to(device) if ei is not None else None
            ew = ew.to(device) if ew is not None else None
            y = batch['y_bc'].to(device).view(-1)
            logits, *_ = policy(X, ms, st, ei, ew)
            loss = F.cross_entropy(logits, y)
            optim.zero_grad(); loss.backward()
            torch.nn.utils.clip_grad_norm_(policy.parameters(), cfg['train']['grad_clip'])
            optim.step()
            tr_loss += float(loss.item()) * X.size(0); tr_n += X.size(0)

        val_loss, val_n = 0.0, 0
        policy.eval()
        with torch.no_grad():
            for batch in val_dl:
                if batch['y_bc'] is None: continue
                X = batch['X_seq'].to(device); st = batch['stats'].to(device)
                ms = batch['MarketState']; ei = batch['edge_index']; ew = batch['edge_weight']
                ei = ei.to(device) if ei is not None else None
                ew = ew.to(device) if ew is not None else None
                y = batch['y_bc'].to(device).view(-1)
                logits, *_ = policy(X, ms, st, ei, ew)
                loss = F.cross_entropy(logits, y)
                val_loss += float(loss.item()) * X.size(0); val_n += X.size(0)

        print(f"[BC] epoch {epoch+1} trainCE={tr_loss/max(tr_n,1):.4f} valCE={val_loss/max(val_n,1):.4f}")
        if val_loss < best:
            best = val_loss
            torch.save({'state_dict': policy.state_dict(), 'in_dim': in_dim, 'cfg': cfg},
                       os.path.join(cfg['save_dir'], "policy.ckpt"))
            print("  saved best policy.ckpt")

if __name__ == "__main__":
    main()
