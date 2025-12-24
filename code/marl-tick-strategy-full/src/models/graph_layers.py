# import torch, torch.nn as nn

# class GraphMixer(nn.Module):
#     def __init__(self, d):
#         super().__init__()
#         self.Wq = nn.Linear(d,d); self.Wk = nn.Linear(d,d); self.Wv = nn.Linear(d,d)
#     def forward(self, h, edge_index, edge_weight=None):
#         if edge_index is None or h.size(0)==0:
#             return h
#         src, dst = edge_index
#         q, k, v = self.Wq(h), self.Wk(h), self.Wv(h)
#         alpha = (q[dst]*k[src]).sum(-1) / (h.size(-1)**0.5)
#         if edge_weight is not None:
#             alpha = alpha + edge_weight
#         alpha = torch.softmax(alpha, dim=0)
#         out = torch.zeros_like(h)
#         out.index_add_(0, dst, alpha.unsqueeze(-1) * v[src])
#         return h + out






import torch
import torch.nn as nn


class GraphMixer(nn.Module):
    def __init__(self, d):
        super().__init__()
        self.Wq = nn.Linear(d, d)
        self.Wk = nn.Linear(d, d)
        self.Wv = nn.Linear(d, d)

    def forward(self, h, edge_index, edge_weight=None):
        """
        h          : [N, d]
        edge_index : [2, E] (src, dst)
        edge_weight: [E] or None
        """
        # 没有图或没有节点，直接原样返回
        if edge_index is None or h.size(0) == 0:
            return h

        src, dst = edge_index  # [E], [E]
        num_nodes = h.size(0)

        # ---- 关键修复：过滤掉越界的边 ----
        src = src.long()
        dst = dst.long()
        valid = (src >= 0) & (src < num_nodes) & (dst >= 0) & (dst < num_nodes)

        if valid.dim() > 0:
            src = src[valid]
            dst = dst[valid]
            if edge_weight is not None:
                edge_weight = edge_weight[valid]

        # 如果过滤完没有任何边，就当没有图，直接返回 h
        if src.numel() == 0:
            return h

        # ---- 原有的注意力逻辑 ----
        q, k, v = self.Wq(h), self.Wk(h), self.Wv(h)

        # [E]
        alpha = (q[dst] * k[src]).sum(-1) / (h.size(-1) ** 0.5)

        if edge_weight is not None:
            # 你原来是相加，这里保持不变
            alpha = alpha + edge_weight

        alpha = torch.softmax(alpha, dim=0)

        out = torch.zeros_like(h)
        out.index_add_(0, dst, alpha.unsqueeze(-1) * v[src])

        return h + out
