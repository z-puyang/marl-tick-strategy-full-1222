import numpy as np

def sharpe(returns, eps=1e-9):
    r = np.array(returns, dtype=float)
    if r.size==0: return 0.0
    return r.mean() / (r.std()+eps)

def max_drawdown(cumret):
    x = np.array(cumret, dtype=float)
    peak = np.maximum.accumulate(x)
    dd = (x - peak)
    return dd.min()
