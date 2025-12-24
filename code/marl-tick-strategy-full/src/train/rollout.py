import torch

def compute_logprob(logits, actions):
    logp = torch.log_softmax(logits, dim=-1)
    a = actions.view(-1,1)
    return logp.gather(-1, a).squeeze(-1)

class RolloutBuffer:
    def __init__(self):
        self.data = []
    def add(self, **kw):
        self.data.append(kw)
    def clear(self):
        self.data.clear()

def gae(rews, vals, dones, gamma, lam):
    T = len(rews)
    adv = torch.zeros_like(vals)
    lastgaelam = 0
    for t in reversed(range(T)):
        nextnonterminal = 1.0 - dones[t]
        nextvalue = vals[t+1] if t+1 < T else torch.zeros_like(vals[t])
        delta = rews[t] + gamma*nextvalue*nextnonterminal - vals[t]
        adv[t] = lastgaelam = delta + gamma*lam*nextnonterminal*lastgaelam
    returns = adv + vals
    return adv, returns
