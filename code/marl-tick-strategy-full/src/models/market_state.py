import torch, torch.nn as nn

class MarketStateEncoder(nn.Module):
    def __init__(self, trends=('trend_up','trend_down','range'), liqs=('liquid','normal','illiquid'), d_ms=16):
        super().__init__()
        self.t2i = {t:i for i,t in enumerate(trends)}
        self.l2i = {l:i for i,l in enumerate(liqs)}
        self.emb_t = nn.Embedding(len(trends), d_ms//2)
        self.emb_l = nn.Embedding(len(liqs),   d_ms//2)
    def forward(self, ms_list):
        t,l = [], []
        for ms in ms_list:
            if isinstance(ms, str):
                if "|" in ms: ms = ms.replace("|"," ")
            tt,ll = ms.split()
            t.append(self.t2i[tt]); l.append(self.l2i[ll])
        device = self.emb_t.weight.device
        t = torch.tensor(t, dtype=torch.long, device=device)
        l = torch.tensor(l, dtype=torch.long, device=device)
        return torch.cat([self.emb_t(t), self.emb_l(l)], -1)
