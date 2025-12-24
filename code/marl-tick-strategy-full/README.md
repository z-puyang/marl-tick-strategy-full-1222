# MARL Tick Strategy (CTDE + Graph + Conditioned Policy)

This project provides a runnable skeleton for **multi-agent microstructure trading strategy extraction**
over tick/order/trade data split by day with **MarketState** labels (e.g., `"trend_up|liquid"` appended to each day's seconds data).

**Pipeline**: Behavior Cloning (BC) → Multi-Agent RL (MAPPO-style CTDE) → Strategy Extraction/Explain.

## Folder layout
```
marl-tick-strategy/
  configs/                   # YAML configs for BC & MARL
  scripts/                   # one-liners to run pipeline
  src/
    dataio/                  # data discovery, dataset & preprocess
    models/                  # encoders, market-state emb, graph mixer, policy & critic
    env/                     # daily replay environment (multi-agent, per-stock)
    train/                   # BC & MARL training loops
    utils/                   # graph builder, metrics, viz, seed
    eval/                    # evaluation + explanation entry points
  tools/                     # your market-state tagging script can be placed here
```
You provide daily files via `make_daily_slices.py`, producing e.g.:
```
data/raw_sliced/{Symbol}/{YYYYMMDD}/{Symbol}_{YYYYMMDD}_state17_1s.csv
```
Each CSV should include *appended* day-level columns:
`TradingDate, DayRet, RealizedVol, SNR, TrendRegime, LiquidityRegime, MarketState`.

## Quick Start
```bash
# 0) prepare your daily-sliced files under data/raw_sliced/...
bash scripts/run_preprocess.sh      # build processed indices + rolling-corr graphs
bash scripts/run_bc.sh              # behavior cloning (pretrain)
bash scripts/run_marl.sh            # multi-agent RL (CTDE)
```

- The environment is **daily replay** (one step = one day). Reward per stock:
  `position_t * DayRet - cost_bps * |Δposition|/1e4`.
- Graphs are built from rolling correlations of `DayRet` across symbols; you can switch to identity (no graph) or extend to industry graphs.
- Replace the simple `GraphMixer` with PyG's `GATConv/GraphSAGE` if desired.
- Replace the simple PPO update with a full PPO (recompute log-probs) or plug in RLlib/SB3.

## Config knobs
- `configs/config_bc.yaml` / `configs/config_marl.yaml` control data ranges, `window_T`, excluded columns, graph mode, and training hyperparameters.
- Set `device: "cuda"` when running on GPU.

## Outputs
- `outputs/bc/policy.ckpt` – pretrained shared policy
- `outputs/marl/policy_marl.ckpt` – finetuned (MARL) policy

## License
For research use. No warranty.
