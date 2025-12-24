import torch
from ..dataio.dataset import load_day, build_sequence
from ..dataio.schema import *

class DailyReplayEnv:
    """
    Each step is a day. Multi-agent: one agent per stock in that day.
    State (per agent): (X_seq, MarketState, stats).
    Action space: {0:sell, 1:hold, 2:buy} -> positions {-1,0,+1}.
    Reward per agent: pos_t * DayRet - cost_bps*|Δpos|/1e4
    """
    def __init__(self, index_df, cfg, feature_exclude):
        self.idx_by_date = {}
        for _,r in index_df.iterrows():
            d = int(r[TRADING_DATE]); self.idx_by_date.setdefault(d, []).append(r.to_dict())
        self.dates = sorted(self.idx_by_date.keys())
        self.cfg = cfg
        self.feature_exclude = feature_exclude
        self.window_T = cfg['data']['window_T']
        self.cost_bps = cfg['env']['transaction_cost_bps'] + cfg['env'].get('slippage_bps',0.0)
        self.reset()

    def reset(self):
        self.ptr = 0
        self.positions = {}
        return self._obs(self.ptr)

    def _obs(self, ptr):
        d = self.dates[ptr]
        rows = self.idx_by_date[d]
        obs = []
        for r in rows:
            df = load_day(r['path'])
            X_seq,_ = build_sequence(df, self.window_T, self.feature_exclude)
            ms  = str(df[MARKETSTATE].iloc[0]).replace("|"," ")
            stats = torch.tensor([float(df[DAY_RET].iloc[0]), float(df[REALIZED_VOL].iloc[0]), float(df[SNR].iloc[0])], dtype=torch.float32)
            obs.append({'stock_id': r['stock_id'], 'X_seq': X_seq, 'ms': ms, 'stats': stats, 'DayRet': float(df[DAY_RET].iloc[0])})
        return d, obs

    def step(self, actions):
        d = self.dates[self.ptr]
        rows = self.idx_by_date[d]
        rewards = {}
        infos = {}
        for r in rows:
            sid = r['stock_id']
            act = int(actions[sid])
            target_pos = {-1:-1, 0:0, 1:1, 2:1}[act] if act!=0 else 0
            prev = self.positions.get(sid, 0)
            self.positions[sid] = target_pos
            df = load_day(r['path'])
            dayret = float(df[DAY_RET].iloc[0])
            cost = self.cost_bps/1e4 * abs(target_pos - prev)
            rew = target_pos * dayret - cost
            rewards[sid] = rew
            infos[sid] = {'dayret': dayret, 'position': target_pos, 'cost': cost}
        self.ptr += 1
        done = self.ptr >= len(self.dates)
        next_obs = None if done else self._obs(self.ptr)
        return next_obs, rewards, done, infos
