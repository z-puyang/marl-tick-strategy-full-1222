import torch, torch.nn as nn
from .encoders import CNNLSTMEncoder
from .graph_layers import GraphMixer
from .market_state import MarketStateEncoder

class SharedPolicy(nn.Module):
    def __init__(self, in_dim, action_dim=3, d_ms=16, use_graph=True):
        super().__init__()
        self.enc   = CNNLSTMEncoder(in_dim)
        self.msenc = MarketStateEncoder(d_ms=d_ms)
        self.use_graph = use_graph
        self.gmix  = GraphMixer(128) if use_graph else None
        self.head  = nn.Sequential(
            nn.Linear(128 + d_ms + 3, 256), nn.ReLU(),
            nn.Linear(256, action_dim)
        )
    def forward(self, X_seq, ms_list, stats, edge_index=None, edge_weight=None):
        h = self.enc(X_seq)                       # [N,128]
        if self.use_graph:
            h = self.gmix(h, edge_index, edge_weight)
        ms = self.msenc(ms_list)                  # [N,d_ms]
        x = torch.cat([h, ms, stats], -1)
        logits = self.head(x)
        return logits, h, ms
