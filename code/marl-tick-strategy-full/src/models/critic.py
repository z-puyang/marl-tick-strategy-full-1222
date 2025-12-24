import torch, torch.nn as nn

class CentralCritic(nn.Module):
    def __init__(self, n_agents, d_agent=128, d_ms=16):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(n_agents*(d_agent + d_ms + 3), 512), nn.ReLU(),
            nn.Linear(512, 1)
        )
    def forward(self, feats):
        return self.net(feats)
