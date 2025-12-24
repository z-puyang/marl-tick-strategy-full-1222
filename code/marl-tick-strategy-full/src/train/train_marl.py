# # # import argparse, yaml, os, torch, torch.nn.functional as F
# # # from ..dataio.dataset import discover_index, DailyTickDataset
# # # from ..models.policy import SharedPolicy
# # # from ..models.critic import CentralCritic
# # # from ..env.market_env import DailyReplayEnv
# # # from .rollout import compute_logprob, RolloutBuffer, gae

# # # def main():
# # #     ap = argparse.ArgumentParser()
# # #     ap.add_argument("--cfg", required=True)
# # #     args = ap.parse_args()
# # #     cfg  = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
# # #     device = torch.device(cfg['device']) if 'device' in cfg else torch.device("cpu")

# # #     idx = discover_index(cfg['data']['raw_sliced_root'])
# # #     tr = idx[(idx['TradingDate']>=cfg['data']['train_date_start'])&(idx['TradingDate']<=cfg['data']['train_date_end'])].copy()

# # #     tmp_ds = DailyTickDataset(tr.head(1), cfg)
# # #     tmp = tmp_ds[0]
# # #     in_dim = tmp['X_seq'].shape[-1]

# # #     policy = SharedPolicy(in_dim, action_dim=3, d_ms=cfg.get('model',{}).get('d_ms',16), use_graph=False).to(device)
# # #     if os.path.exists(cfg.get('init_policy','')):
# # #         ckpt = torch.load(cfg['init_policy'], map_location=device)
# # #         policy.load_state_dict(ckpt['state_dict'], strict=False)
# # #         print(f"Loaded init policy from {cfg['init_policy']}")

# # #     first_day = int(tr['TradingDate'].min())
# # #     n_agents = (tr['TradingDate']==first_day).sum()
# # #     critic = CentralCritic(n_agents=n_agents).to(device)

# # #     opt_pi = torch.optim.Adam(policy.parameters(), lr=cfg['mappo']['lr_actor'])
# # #     opt_v  = torch.optim.Adam(critic.parameters(), lr=cfg['mappo']['lr_critic'])

# # #     env = DailyReplayEnv(tr, cfg, cfg['data']['feature_exclude'])

# # #     for epoch in range(cfg['mappo']['epochs']):
# # #         rb = RolloutBuffer()
# # #         obs = env.reset()
# # #         done = False
# # #         ep_rewards = []
# # #         steps = 0
# # #         while not done and steps < cfg['mappo']['rollout_steps']:
# # #             date, obs_list = obs
# # #             X = torch.stack([o['X_seq'] for o in obs_list], 0).to(device)
# # #             st= torch.stack([o['stats'] for o in obs_list], 0).to(device)
# # #             ms= [o['ms'] for o in obs_list]
# # #             logits, h, ms_emb = policy(X, ms, st, edge_index=None, edge_weight=None)
# # #             probs = torch.softmax(logits, dim=-1)
# # #             actions = torch.distributions.Categorical(probs).sample()
# # #             logp = compute_logprob(logits, actions)
# # #             act_map = {obs_list[i]['stock_id']: int(actions[i].item()) for i in range(len(obs_list))}
# # #             next_obs, rewards, done, infos = env.step(act_map)
# # #             feats = torch.cat([h, ms_emb, st], -1).view(1,-1).to(device)
# # #             value = critic(feats).view(-1)
# # #             rew_vec = torch.tensor([rewards[o['stock_id']] for o in obs_list], dtype=torch.float32, device=device)
# # #             rb.add(date=date, actions=actions.detach(), logp=logp.detach(), value=value.detach(),
# # #                    reward=rew_vec.mean().detach(), done=torch.tensor(float(done), device=device), feats=feats.detach())
# # #             ep_rewards.append(rew_vec.mean().item())
# # #             obs = next_obs
# # #             steps += 1

# # #         rewards = torch.stack([x['reward'] for x in rb.data], 0).to(device)
# # #         values  = torch.stack([x['value']  for x in rb.data], 0).to(device).squeeze(-1)
# # #         dones   = torch.stack([x['done']   for x in rb.data], 0).to(device)
# # #         adv, ret= gae(rewards, values, dones, cfg['mappo']['gamma'], cfg['mappo']['lam'])
# # #         adv = (adv - adv.mean())/(adv.std()+1e-8)

# # #         loss_pi_tot = 0.0; loss_v_tot = 0.0
# # #         for t,x in enumerate(rb.data):
# # #             # For simplicity, we keep ratio=1 (no recomputation of logits) -> minimal PPO-like update
# # #             ratio = torch.ones_like(x['logp'])
# # #             surr1 = ratio * adv[t]
# # #             surr2 = torch.clamp(ratio, 1.0-cfg['mappo']['clip_ratio'], 1.0+cfg['mappo']['clip_ratio']) * adv[t]
# # #             loss_pi = -torch.min(surr1, surr2) - cfg['mappo']['ent_coef']*0.0
# # #             v = critic(x['feats']).view(-1)
# # #             loss_v = F.mse_loss(v, ret[t].view_as(v)) * cfg['mappo']['vf_coef']
# # #             opt_pi.zero_grad(); loss_pi.backward(retain_graph=True); opt_pi.step()
# # #             opt_v.zero_grad();  loss_v.backward(); opt_v.step()
# # #             loss_pi_tot += float(loss_pi.item()); loss_v_tot += float(loss_v.item())
# # #         print(f"[MARL] epoch {epoch+1} ep_return={sum(ep_rewards):.6f} steps={steps} loss_pi={loss_pi_tot:.4f} loss_v={loss_v_tot:.4f}")
# # #     os.makedirs(cfg['save_dir'], exist_ok=True)
# # #     torch.save({'state_dict': policy.state_dict(), 'in_dim': in_dim, 'cfg': cfg},
# # #                os.path.join(cfg['save_dir'], "policy_marl.ckpt"))
# # #     print("Saved MARL policy to", os.path.join(cfg['save_dir'], "policy_marl.ckpt"))

# # # if __name__ == "__main__":
# # #     main()












# # import argparse
# # import yaml
# # import os
# # import sys
# # import logging

# # import torch
# # import torch.nn.functional as F

# # from ..dataio.dataset import discover_index, DailyTickDataset
# # from ..models.policy import SharedPolicy
# # from ..models.critic import CentralCritic
# # from ..env.market_env import DailyReplayEnv
# # from .rollout import compute_logprob, RolloutBuffer, gae


# # # -----------------------------------------------------------------------------
# # # 日志：同时输出到终端和文件 save_dir/train.log
# # # -----------------------------------------------------------------------------
# # def get_logger(save_dir: str) -> logging.Logger:
# #     os.makedirs(save_dir, exist_ok=True)

# #     logger = logging.getLogger("marl")
# #     logger.handlers.clear()
# #     logger.setLevel(logging.INFO)

# #     fmt = logging.Formatter(
# #         "%(asctime)s [%(levelname)s] %(message)s",
# #         datefmt="%Y-%m-%d %H:%M:%S"
# #     )

# #     sh = logging.StreamHandler(sys.stdout)
# #     sh.setFormatter(fmt)
# #     logger.addHandler(sh)

# #     fh = logging.FileHandler(os.path.join(save_dir, "train.log"), encoding="utf-8")
# #     fh.setFormatter(fmt)
# #     logger.addHandler(fh)

# #     return logger


# # # -----------------------------------------------------------------------------
# # # 对所有 agent 做分块前向，避免一次性 [N_agents, T, F] 过大导致 OOM
# # # -----------------------------------------------------------------------------
# # def run_policy_batched(obs_list, policy, device, max_agents_per_batch: int):
# #     """
# #     obs_list: list[dict]，每个元素包含 'X_seq', 'stats', 'ms'
# #     返回：
# #         logits: [N, A]
# #         h:      [N, d_ms]
# #         ms_emb: [N, d_ms]
# #     """
# #     N = len(obs_list)
# #     all_logits = []
# #     all_h = []
# #     all_ms_emb = []

# #     for start in range(0, N, max_agents_per_batch):
# #         end = min(start + max_agents_per_batch, N)
# #         batch = obs_list[start:end]

# #         X_batch = torch.stack([o["X_seq"] for o in batch], 0).to(device)
# #         st_batch = torch.stack([o["stats"] for o in batch], 0).to(device)
# #         ms_batch = [o["ms"] for o in batch]

# #         logits_b, h_b, ms_emb_b = policy(
# #             X_batch,
# #             ms_batch,
# #             st_batch,
# #             edge_index=None,
# #             edge_weight=None,
# #         )
# #         all_logits.append(logits_b)
# #         all_h.append(h_b)
# #         all_ms_emb.append(ms_emb_b)

# #     logits = torch.cat(all_logits, dim=0)
# #     h = torch.cat(all_h, dim=0)
# #     ms_emb = torch.cat(all_ms_emb, dim=0)
# #     return logits, h, ms_emb


# # def main():
# #     ap = argparse.ArgumentParser()
# #     ap.add_argument("--cfg", required=True)
# #     args = ap.parse_args()

# #     # -------------------- 读取配置 --------------------
# #     cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
# #     device = torch.device(cfg.get("device", "cpu"))

# #     save_dir = cfg.get("save_dir", "outputs1126/marl_strong")
# #     logger = get_logger(save_dir)

# #     logger.info(f"Loaded config from {args.cfg}")
# #     logger.info(f"Using device: {device}")

# #     # 每次 policy 前向最多同时处理多少个 agent（防止 OOM）
# #     max_agents_per_batch = cfg.get("mappo", {}).get("max_agents_per_batch", 128)
# #     logger.info(f"max_agents_per_batch={max_agents_per_batch}")

# #     # -------------------- 数据索引 & 输入维度 --------------------
# #     idx = discover_index(cfg["data"]["raw_sliced_root"])
# #     tr = idx[
# #         (idx["TradingDate"] >= cfg["data"]["train_date_start"])
# #         & (idx["TradingDate"] <= cfg["data"]["train_date_end"])
# #     ].copy()

# #     if tr.empty:
# #         logger.error("Train index is empty. Please check date range and raw_sliced_root.")
# #         return

# #     tmp_ds = DailyTickDataset(tr.head(1), cfg)
# #     tmp = tmp_ds[0]
# #     in_dim = tmp["X_seq"].shape[-1]
# #     logger.info(f"in_dim = {in_dim}")

# #     # -------------------- Policy & Critic --------------------
# #     d_ms = cfg.get("model", {}).get("d_ms", 16)
# #     policy = SharedPolicy(
# #         in_dim,
# #         action_dim=3,
# #         d_ms=d_ms,
# #         use_graph=False,
# #     ).to(device)

# #     init_policy_path = cfg.get("init_policy", "")
# #     if init_policy_path and os.path.exists(init_policy_path):
# #         ckpt = torch.load(init_policy_path, map_location=device, weights_only=False)
# #         policy.load_state_dict(ckpt["state_dict"], strict=False)
# #         logger.info(f"Loaded init policy from {init_policy_path}")
# #     else:
# #         logger.warning(f"No init policy found at {init_policy_path}, training from scratch.")

# #     first_day = int(tr["TradingDate"].min())
# #     n_agents = int((tr["TradingDate"] == first_day).sum())
# #     critic = CentralCritic(n_agents=n_agents).to(device)
# #     logger.info(f"n_agents for critic = {n_agents}")

# #     opt_pi = torch.optim.Adam(policy.parameters(), lr=cfg["mappo"]["lr_actor"])
# #     opt_v = torch.optim.Adam(critic.parameters(), lr=cfg["mappo"]["lr_critic"])

# #     env = DailyReplayEnv(tr, cfg, cfg["data"]["feature_exclude"])

# #     # -------------------- MARL 训练循环 --------------------
# #     for epoch in range(cfg["mappo"]["epochs"]):
# #         rb = RolloutBuffer()
# #         obs = env.reset()
# #         done = False
# #         ep_rewards = []
# #         steps = 0

# #         while (not done) and (steps < cfg["mappo"]["rollout_steps"]):
# #             date, obs_list = obs
# #             # 关键：按 max_agents_per_batch 分块跑 policy，防止 OOM
# #             logits, h, ms_emb = run_policy_batched(
# #                 obs_list, policy, device, max_agents_per_batch
# #             )

# #             probs = torch.softmax(logits, dim=-1)
# #             actions = torch.distributions.Categorical(probs).sample()
# #             logp = compute_logprob(logits, actions)

# #             act_map = {
# #                 obs_list[i]["stock_id"]: int(actions[i].item())
# #                 for i in range(len(obs_list))
# #             }

# #             next_obs, rewards, done, infos = env.step(act_map)

# #             st = torch.stack([o["stats"] for o in obs_list], 0).to(device)
# #             feats = torch.cat([h, ms_emb, st], dim=-1).view(1, -1).to(device)
# #             value = critic(feats).view(-1)

# #             rew_vec = torch.tensor(
# #                 [rewards[o["stock_id"]] for o in obs_list],
# #                 dtype=torch.float32,
# #                 device=device,
# #             )

# #             rb.add(
# #                 date=date,
# #                 actions=actions.detach(),
# #                 logp=logp.detach(),
# #                 value=value.detach(),
# #                 reward=rew_vec.mean().detach(),
# #                 done=torch.tensor(float(done), device=device),
# #                 feats=feats.detach(),
# #             )

# #             ep_rewards.append(rew_vec.mean().item())
# #             obs = next_obs
# #             steps += 1

# #         if len(rb.data) == 0:
# #             logger.warning(f"Epoch {epoch+1}: rollout buffer is empty, skipping.")
# #             continue

# #         # -------------------- GAE & 目标值 --------------------
# #         rewards = torch.stack([x["reward"] for x in rb.data], 0).to(device)
# #         values = torch.stack([x["value"] for x in rb.data], 0).to(device).squeeze(-1)
# #         dones = torch.stack([x["done"] for x in rb.data], 0).to(device)

# #         adv, ret = gae(
# #             rewards,
# #             values,
# #             dones,
# #             cfg["mappo"]["gamma"],
# #             cfg["mappo"]["lam"],
# #         )
# #         adv = (adv - adv.mean()) / (adv.std() + 1e-8)

# #         # -------------------- 更新 Policy & Critic --------------------
# #         loss_pi_tot = 0.0
# #         loss_v_tot = 0.0

# #         for t, x in enumerate(rb.data):
# #             # 简化版 PPO：ratio 固定为 1，不重算 logits
# #             ratio = torch.ones_like(x["logp"])
# #             surr1 = ratio * adv[t]
# #             surr2 = torch.clamp(
# #                 ratio,
# #                 1.0 - cfg["mappo"]["clip_ratio"],
# #                 1.0 + cfg["mappo"]["clip_ratio"],
# #             ) * adv[t]
# #             loss_pi = -torch.min(surr1, surr2) - cfg["mappo"]["ent_coef"] * 0.0

# #             v = critic(x["feats"]).view(-1)
# #             loss_v = F.mse_loss(v, ret[t].view_as(v)) * cfg["mappo"]["vf_coef"]

# #             opt_pi.zero_grad()
# #             loss_pi.backward()          # 不需要 retain_graph=True
# #             opt_pi.step()

# #             opt_v.zero_grad()
# #             loss_v.backward()
# #             opt_v.step()

# #             loss_pi_tot += float(loss_pi.item())
# #             loss_v_tot += float(loss_v.item())

# #         logger.info(
# #             f"[MARL] epoch {epoch+1} "
# #             f"ep_return={sum(ep_rewards):.6f} "
# #             f"steps={steps} "
# #             f"loss_pi={loss_pi_tot:.4f} "
# #             f"loss_v={loss_v_tot:.4f}"
# #         )

# #     # -------------------- 保存最终策略 --------------------
# #     os.makedirs(save_dir, exist_ok=True)
# #     out_path = os.path.join(save_dir, "policy_marl.ckpt")
# #     torch.save(
# #         {"state_dict": policy.state_dict(), "in_dim": in_dim, "cfg": cfg},
# #         out_path,
# #     )
# #     logger.info(f"Saved MARL policy to {out_path}")


# # if __name__ == "__main__":
# #     main()


















# import argparse
# import yaml
# import os
# import sys
# import logging

# import torch
# import torch.nn.functional as F

# from ..dataio.dataset import discover_index, DailyTickDataset
# from ..models.policy import SharedPolicy
# from ..models.critic import CentralCritic
# from ..env.market_env import DailyReplayEnv
# from .rollout import compute_logprob, RolloutBuffer, gae


# # -----------------------------------------------------------------------------
# # 日志：同时输出到终端和文件 save_dir/train.log
# # -----------------------------------------------------------------------------
# def get_logger(save_dir: str) -> logging.Logger:
#     os.makedirs(save_dir, exist_ok=True)

#     logger = logging.getLogger("marl")
#     logger.handlers.clear()
#     logger.setLevel(logging.INFO)

#     fmt = logging.Formatter(
#         "%(asctime)s [%(levelname)s] %(message)s",
#         datefmt="%Y-%m-%d %H:%M:%S",
#     )

#     sh = logging.StreamHandler(sys.stdout)
#     sh.setFormatter(fmt)
#     logger.addHandler(sh)

#     fh = logging.FileHandler(os.path.join(save_dir, "train.log"), encoding="utf-8")
#     fh.setFormatter(fmt)
#     logger.addHandler(fh)

#     return logger


# # -----------------------------------------------------------------------------
# # 按 agent 分块跑 policy，避免一次性太大；采样阶段包一层 no_grad 防止显存爆炸
# # -----------------------------------------------------------------------------
# def run_policy_batched(obs_list, policy, device, max_agents_per_batch: int):
#     """
#     obs_list: list[dict]，每个元素包含 'X_seq', 'stats', 'ms'
#     返回:
#         logits: [N, A]
#         h:      [N, d_ms]
#         ms_emb: [N, d_ms]
#     """
#     N = len(obs_list)
#     all_logits = []
#     all_h = []
#     all_ms_emb = []

#     # 采样阶段不需要梯度，防止 LSTM 计算图堆积
#     with torch.no_grad():
#         for start in range(0, N, max_agents_per_batch):
#             end = min(start + max_agents_per_batch, N)
#             batch = obs_list[start:end]

#             X_batch = torch.stack([o["X_seq"] for o in batch], 0).to(device)
#             st_batch = torch.stack([o["stats"] for o in batch], 0).to(device)
#             ms_batch = [o["ms"] for o in batch]

#             logits_b, h_b, ms_emb_b = policy(
#                 X_batch,
#                 ms_batch,
#                 st_batch,
#                 edge_index=None,
#                 edge_weight=None,
#             )
#             all_logits.append(logits_b)
#             all_h.append(h_b)
#             all_ms_emb.append(ms_emb_b)

#     logits = torch.cat(all_logits, dim=0)
#     h = torch.cat(all_h, dim=0)
#     ms_emb = torch.cat(all_ms_emb, dim=0)
#     return logits, h, ms_emb


# def main():
#     ap = argparse.ArgumentParser()
#     ap.add_argument("--cfg", required=True)
#     args = ap.parse_args()

#     # -------------------- 读取配置 --------------------
#     cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
#     device = torch.device(cfg.get("device", "cpu"))

#     save_dir = cfg.get("save_dir", "outputs1126/marl_strong")
#     logger = get_logger(save_dir)

#     logger.info(f"Loaded config from {args.cfg}")
#     logger.info(f"Using device: {device}")

#     # 每次 policy 前向最多同时处理多少个 agent（防止 OOM）
#     max_agents_per_batch = cfg.get("mappo", {}).get("max_agents_per_batch", 128)
#     logger.info(f"max_agents_per_batch={max_agents_per_batch}")

#     # -------------------- 数据索引 & 输入维度 --------------------
#     idx = discover_index(cfg["data"]["raw_sliced_root"])
#     tr = idx[
#         (idx["TradingDate"] >= cfg["data"]["train_date_start"])
#         & (idx["TradingDate"] <= cfg["data"]["train_date_end"])
#     ].copy()

#     if tr.empty:
#         logger.error("Train index is empty. Please check date range and raw_sliced_root.")
#         return

#     tmp_ds = DailyTickDataset(tr.head(1), cfg)
#     tmp = tmp_ds[0]
#     in_dim = tmp["X_seq"].shape[-1]
#     logger.info(f"in_dim = {in_dim}")

#     # -------------------- Policy & Critic --------------------
#     d_ms = cfg.get("model", {}).get("d_ms", 16)
#     policy = SharedPolicy(
#         in_dim,
#         action_dim=3,
#         d_ms=d_ms,
#         use_graph=False,
#     ).to(device)

#     init_policy_path = cfg.get("init_policy", "")
#     if init_policy_path and os.path.exists(init_policy_path):
#         ckpt = torch.load(init_policy_path, map_location=device, weights_only=False)
#         policy.load_state_dict(ckpt["state_dict"], strict=False)
#         logger.info(f"Loaded init policy from {init_policy_path}")
#     else:
#         logger.warning(f"No init policy found at {init_policy_path}, training from scratch.")

#     first_day = int(tr["TradingDate"].min())
#     n_agents = int((tr["TradingDate"] == first_day).sum())
#     critic = CentralCritic(n_agents=n_agents).to(device)
#     logger.info(f"n_agents for critic = {n_agents}")

#     opt_pi = torch.optim.Adam(policy.parameters(), lr=cfg["mappo"]["lr_actor"])
#     opt_v = torch.optim.Adam(critic.parameters(), lr=cfg["mappo"]["lr_critic"])

#     env = DailyReplayEnv(tr, cfg, cfg["data"]["feature_exclude"])

#     # -------------------- MARL 训练循环 --------------------
#     for epoch in range(cfg["mappo"]["epochs"]):
#         rb = RolloutBuffer()
#         obs = env.reset()
#         done = False
#         ep_rewards = []
#         steps = 0

#         # --------- 采样 rollout ---------
#         while (not done) and (steps < cfg["mappo"]["rollout_steps"]):
#             date, obs_list = obs

#             logits, h, ms_emb = run_policy_batched(
#                 obs_list, policy, device, max_agents_per_batch
#             )

#             probs = torch.softmax(logits, dim=-1)
#             actions = torch.distributions.Categorical(probs).sample()
#             logp = compute_logprob(logits, actions)

#             act_map = {
#                 obs_list[i]["stock_id"]: int(actions[i].item())
#                 for i in range(len(obs_list))
#             }

#             next_obs, rewards, done, infos = env.step(act_map)

#             st = torch.stack([o["stats"] for o in obs_list], 0).to(device)
#             feats = torch.cat([h, ms_emb, st], dim=-1).view(1, -1).to(device)
#             value = critic(feats).view(-1)

#             rew_vec = torch.tensor(
#                 [rewards[o["stock_id"]] for o in obs_list],
#                 dtype=torch.float32,
#                 device=device,
#             )

#             rb.add(
#                 date=date,
#                 actions=actions.detach(),
#                 logp=logp.detach(),
#                 value=value.detach(),
#                 reward=rew_vec.mean().detach(),
#                 done=torch.tensor(float(done), device=device),
#                 feats=feats.detach(),
#             )

#             ep_rewards.append(rew_vec.mean().item())
#             obs = next_obs
#             steps += 1

#         if len(rb.data) == 0:
#             logger.warning(f"Epoch {epoch+1}: rollout buffer is empty, skipping.")
#             continue

#         # --------- GAE & 目标值 ---------
#         rewards = torch.stack([x["reward"] for x in rb.data], 0).to(device)
#         values = torch.stack([x["value"] for x in rb.data], 0).to(device).squeeze(-1)
#         dones = torch.stack([x["done"] for x in rb.data], 0).to(device)

#         adv, ret = gae(
#             rewards,
#             values,
#             dones,
#             cfg["mappo"]["gamma"],
#             cfg["mappo"]["lam"],
#         )
#         adv = (adv - adv.mean()) / (adv.std() + 1e-8)

#         # --------- 更新 Policy & Critic ---------
#         loss_pi_tot = 0.0
#         loss_v_tot = 0.0

#         for t, x in enumerate(rb.data):
#             # 简化版 PPO：ratio 固定 1，不重算 logits
#             ratio = torch.ones_like(x["logp"])
#             surr1 = ratio * adv[t]
#             surr2 = torch.clamp(
#                 ratio,
#                 1.0 - cfg["mappo"]["clip_ratio"],
#                 1.0 + cfg["mappo"]["clip_ratio"],
#             ) * adv[t]
#             loss_pi = -torch.min(surr1, surr2) - cfg["mappo"]["ent_coef"] * 0.0

#             v = critic(x["feats"]).view(-1)
#             loss_v = F.mse_loss(v, ret[t].view_as(v)) * cfg["mappo"]["vf_coef"]

#             opt_pi.zero_grad()
#             loss_pi.backward()   # loss_pi 与 policy 几乎无关，这里梯度基本为 0，但没关系
#             opt_pi.step()

#             opt_v.zero_grad()
#             loss_v.backward()
#             opt_v.step()

#             loss_pi_tot += float(loss_pi.item())
#             loss_v_tot += float(loss_v.item())

#         logger.info(
#             f"[MARL] epoch {epoch+1} "
#             f"ep_return={sum(ep_rewards):.6f} "
#             f"steps={steps} "
#             f"loss_pi={loss_pi_tot:.4f} "
#             f"loss_v={loss_v_tot:.4f}"
#         )

#         # 每个 epoch 结束清一下 cache，防止碎片
#         torch.cuda.empty_cache()

#     # -------------------- 保存最终策略 --------------------
#     os.makedirs(save_dir, exist_ok=True)
#     out_path = os.path.join(save_dir, "policy_marl.ckpt")
#     torch.save(
#         {"state_dict": policy.state_dict(), "in_dim": in_dim, "cfg": cfg},
#         out_path,
#     )
#     logger.info(f"Saved MARL policy to {out_path}")


# if __name__ == "__main__":
#     main()











# src/train/train_marl.py

import argparse
import yaml
import os
import sys
import logging

import torch
import torch.nn.functional as F

from ..dataio.dataset import discover_index, DailyTickDataset
from ..models.policy import SharedPolicy
from ..models.critic import CentralCritic
from ..env.market_env import DailyReplayEnv
from .rollout import compute_logprob, RolloutBuffer, gae


# -----------------------------------------------------------------------------
# 日志：同时输出到终端和文件 save_dir/train.log
# -----------------------------------------------------------------------------
def get_logger(save_dir: str) -> logging.Logger:
    os.makedirs(save_dir, exist_ok=True)

    logger = logging.getLogger("marl")
    logger.handlers.clear()
    logger.setLevel(logging.INFO)

    fmt = logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )

    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(sh)

    fh = logging.FileHandler(os.path.join(save_dir, "train.log"), encoding="utf-8")
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    return logger


# -----------------------------------------------------------------------------
# 按 agent 分块跑 policy，避免一次性太大；采样阶段包一层 no_grad 防止显存爆炸
# -----------------------------------------------------------------------------
def run_policy_batched(obs_list, policy, device, max_agents_per_batch: int):
    """
    obs_list: list[dict]，每个元素包含 'X_seq', 'stats', 'ms'
    返回:
        logits: [N, A]
        h:      [N, d_ms]
        ms_emb: [N, d_ms]
    """
    N = len(obs_list)
    all_logits = []
    all_h = []
    all_ms_emb = []

    # 采样阶段不需要梯度，防止 LSTM 计算图堆积
    with torch.no_grad():
        for start in range(0, N, max_agents_per_batch):
            end = min(start + max_agents_per_batch, N)
            batch = obs_list[start:end]

            X_batch = torch.stack([o["X_seq"] for o in batch], 0).to(device)
            st_batch = torch.stack([o["stats"] for o in batch], 0).to(device)
            ms_batch = [o["ms"] for o in batch]

            logits_b, h_b, ms_emb_b = policy(
                X_batch,
                ms_batch,
                st_batch,
                edge_index=None,
                edge_weight=None,
            )
            all_logits.append(logits_b)
            all_h.append(h_b)
            all_ms_emb.append(ms_emb_b)

    logits = torch.cat(all_logits, dim=0)
    h = torch.cat(all_h, dim=0)
    ms_emb = torch.cat(all_ms_emb, dim=0)
    return logits, h, ms_emb


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cfg", required=True)
    args = ap.parse_args()

    # -------------------- 读取配置 --------------------
    cfg = yaml.safe_load(open(args.cfg, "r", encoding="utf-8"))
    device = torch.device(cfg.get("device", "cpu"))

    save_dir = cfg.get("save_dir", "outputs1126/marl_strong")
    logger = get_logger(save_dir)

    logger.info(f"Loaded config from {args.cfg}")
    logger.info(f"Using device: {device}")

    # 每次 policy 前向最多同时处理多少个 agent（防止 OOM）
    max_agents_per_batch = cfg.get("mappo", {}).get("max_agents_per_batch", 128)
    logger.info(f"max_agents_per_batch={max_agents_per_batch}")

    # -------------------- 数据索引 & 输入维度 --------------------
    idx = discover_index(cfg["data"]["raw_sliced_root"])
    tr = idx[
        (idx["TradingDate"] >= cfg["data"]["train_date_start"])
        & (idx["TradingDate"] <= cfg["data"]["train_date_end"])
    ].copy()

    if tr.empty:
        logger.error("Train index is empty. Please check date range and raw_sliced_root.")
        return

    tmp_ds = DailyTickDataset(tr.head(1), cfg)
    tmp = tmp_ds[0]
    in_dim = tmp["X_seq"].shape[-1]
    logger.info(f"in_dim = {in_dim}")

    # -------------------- Policy --------------------
    d_ms = cfg.get("model", {}).get("d_ms", 16)
    policy = SharedPolicy(
        in_dim,
        action_dim=3,
        d_ms=d_ms,
        use_graph=False,
    ).to(device)

    init_policy_path = cfg.get("init_policy", "")
    if init_policy_path and os.path.exists(init_policy_path):
        ckpt = torch.load(init_policy_path, map_location=device, weights_only=False)
        policy.load_state_dict(ckpt["state_dict"], strict=False)
        logger.info(f"Loaded init policy from {init_policy_path}")
    else:
        logger.warning(f"No init policy found at {init_policy_path}, training from scratch.")

    # critic 延迟初始化：等第一次算出 feats 时再定 in_dim
    critic = None
    opt_pi = torch.optim.Adam(policy.parameters(), lr=cfg["mappo"]["lr_actor"])
    opt_v = None

    env = DailyReplayEnv(tr, cfg, cfg["data"]["feature_exclude"])

    # -------------------- MARL 训练循环 --------------------
    for epoch in range(cfg["mappo"]["epochs"]):
        rb = RolloutBuffer()
        obs = env.reset()
        done = False
        ep_rewards = []
        steps = 0

        # --------- 采样 rollout ---------
        while (not done) and (steps < cfg["mappo"]["rollout_steps"]):
            date, obs_list = obs

            logits, h, ms_emb = run_policy_batched(
                obs_list, policy, device, max_agents_per_batch
            )

            probs = torch.softmax(logits, dim=-1)
            actions = torch.distributions.Categorical(probs).sample()
            logp = compute_logprob(logits, actions)

            act_map = {
                obs_list[i]["stock_id"]: int(actions[i].item())
                for i in range(len(obs_list))
            }

            next_obs, rewards, done, infos = env.step(act_map)

            # ---- 这里改成对所有 agent 特征做 mean pooling，得到固定维度 ----
            st = torch.stack([o["stats"] for o in obs_list], 0).to(device)    # [N, S]
            per_agent_feats = torch.cat([h, ms_emb, st], dim=-1)              # [N, D0]
            feats = per_agent_feats.mean(dim=0, keepdim=True)                 # [1, D0]

            # 第一次看到 feats 时初始化 critic 和它的优化器
            if critic is None:
                critic_in_dim = feats.size(-1)
                critic = CentralCritic(in_dim=critic_in_dim).to(device)
                opt_v = torch.optim.Adam(critic.parameters(), lr=cfg["mappo"]["lr_critic"])
                logger.info(f"Initialized CentralCritic with in_dim={critic_in_dim}")

            value = critic(feats).view(-1)

            rew_vec = torch.tensor(
                [rewards[o["stock_id"]] for o in obs_list],
                dtype=torch.float32,
                device=device,
            )

            rb.add(
                date=date,
                actions=actions.detach(),
                logp=logp.detach(),
                value=value.detach(),
                reward=rew_vec.mean().detach(),
                done=torch.tensor(float(done), device=device),
                feats=feats.detach(),
            )

            ep_rewards.append(rew_vec.mean().item())
            obs = next_obs
            steps += 1

        if len(rb.data) == 0:
            logger.warning(f"Epoch {epoch+1}: rollout buffer is empty, skipping.")
            continue

        # --------- GAE & 目标值 ---------
        rewards = torch.stack([x["reward"] for x in rb.data], 0).to(device)
        values = torch.stack([x["value"] for x in rb.data], 0).to(device).squeeze(-1)
        dones = torch.stack([x["done"] for x in rb.data], 0).to(device)

        adv, ret = gae(
            rewards,
            values,
            dones,
            cfg["mappo"]["gamma"],
            cfg["mappo"]["lam"],
        )
        adv = (adv - adv.mean()) / (adv.std() + 1e-8)

        # --------- 更新 Policy & Critic ---------
        loss_pi_tot = 0.0
        loss_v_tot = 0.0

        for t, x in enumerate(rb.data):
            # 简化版 PPO：ratio 固定 1，不重算 logits
            ratio = torch.ones_like(x["logp"])
            surr1 = ratio * adv[t]
            surr2 = torch.clamp(
                ratio,
                1.0 - cfg["mappo"]["clip_ratio"],
                1.0 + cfg["mappo"]["clip_ratio"],
            ) * adv[t]
            loss_pi = -torch.min(surr1, surr2) - cfg["mappo"]["ent_coef"] * 0.0

            v = critic(x["feats"]).view(-1)
            loss_v = F.mse_loss(v, ret[t].view_as(v)) * cfg["mappo"]["vf_coef"]

            opt_pi.zero_grad()
            loss_pi.backward()
            opt_pi.step()

            opt_v.zero_grad()
            loss_v.backward()
            opt_v.step()

            loss_pi_tot += float(loss_pi.item())
            loss_v_tot += float(loss_v.item())

        logger.info(
            f"[MARL] epoch {epoch+1} "
            f"ep_return={sum(ep_rewards):.6f} "
            f"steps={steps} "
            f"loss_pi={loss_pi_tot:.4f} "
            f"loss_v={loss_v_tot:.4f}"
        )

        torch.cuda.empty_cache()

    # -------------------- 保存最终策略 --------------------
    os.makedirs(save_dir, exist_ok=True)
    out_path = os.path.join(save_dir, "policy_marl.ckpt")
    torch.save(
        {"state_dict": policy.state_dict(), "in_dim": in_dim, "cfg": cfg},
        out_path,
    )
    logger.info(f"Saved MARL policy to {out_path}")


if __name__ == "__main__":
    main()
