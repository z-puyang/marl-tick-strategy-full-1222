# import torch, torch.nn as nn, torch.nn.functional as F

# class CNNLSTMEncoder(nn.Module):
#     def __init__(self, in_dim, d_cnn=64, d_lstm=128):
#         super().__init__()
#         self.conv = nn.Conv1d(in_dim, d_cnn, kernel_size=5, padding=2)
#         self.lstm = nn.LSTM(d_cnn, d_lstm, batch_first=True, bidirectional=True)
#         self.proj = nn.Linear(d_lstm*2, 128)
#     def forward(self, X_seq):  # [N,T,F]
#         x = X_seq.transpose(1,2)             # [N,F,T]
#         x = F.leaky_relu(self.conv(x)).transpose(1,2)  # [N,T,d_cnn]
#         o,_ = self.lstm(x)                   # [N,T,2*d_lstm]
#         h = o[:,-1,:]
#         return self.proj(h)                  # [N,128]





# src/models/critic.py
import torch
import torch.nn as nn
import torch.nn.functional as F


class CentralCritic(nn.Module):
    """
    简化版中心价值网络：

    - 输入 feats: [B, D]，D 为“聚合后”的特征维度（例如对所有 agent 的特征取平均）
    - 输出 value: [B, 1]

    不再依赖固定的 n_agents，适配不同交易日股票数量变化。
    """

    def __init__(self, in_dim: int, hidden_dim: int = 512):
        super().__init__()
        self.net = nn.Sequential(
            nn.Linear(in_dim, hidden_dim),
            nn.ReLU(),
            nn.Linear(hidden_dim, 1),
        )

    def forward(self, feats: torch.Tensor) -> torch.Tensor:
        """
        feats: [B, D]
        return: [B, 1]
        """
        return self.net(feats)
