import types
import torch
import numpy as np
from ai.gym_ai_surrogate import AI


def extract_action_mask_from_obs(
    obs: torch.Tensor,
    n_actions: int = 19,
    mover_channel: int = 0,
    legal_hex_channel: int = 13,
) -> torch.Tensor:
    """
    Vectorized extraction of the (B, n_actions) boolean action mask directly from
    a batch of 18-channel observation tensors `obs` of shape (B, C, H, W).
    """
    device = obs.device
    B, C, H, W = obs.shape
    mask = torch.zeros((B, n_actions), dtype=torch.bool, device=device)
    mask[:, 0] = True  # Action 0 (Wait / Hold) is always legal

    # 1. Find active unit coordinates (y_b, x_b) from Channel 0 (moverFeature)
    mover_flat = obs[:, mover_channel, :, :].reshape(B, -1)
    max_vals, flat_idx = mover_flat.max(dim=1)
    has_mover = max_vals > 1e-6
    if not has_mover.any():
        return mask

    y_b = (flat_idx // W).long()  # shape: (B,)
    x_b = (flat_idx % W).long()   # shape: (B,)
    is_odd_x = (x_b % 2) == 1     # shape: (B,)

    # 2. Load hex offset tables for actions 1..n_actions-1 (shape: (n_actions-1, 2))
    #    First 6 entries of oddXOffsets18/evenXOffsets18 are 1-ring neighbors (7-action mode); all 18 are 2-ring (19-action mode)
    odd_offsets = torch.tensor(AI.oddXOffsets18[: n_actions - 1], dtype=torch.long, device=device)
    even_offsets = torch.tensor(AI.evenXOffsets18[: n_actions - 1], dtype=torch.long, device=device)

    # Select odd or even offsets per batch item -> shape: (B, n_actions-1, 2)
    offsets = torch.where(is_odd_x[:, None, None], odd_offsets[None, :, :], even_offsets[None, :, :])
    tx = x_b[:, None] + offsets[:, :, 0]  # shape: (B, n_actions-1)
    ty = y_b[:, None] + offsets[:, :, 1]  # shape: (B, n_actions-1)

    # 3. Check map boundaries and look up Channel 13 (legalMoveFeature)
    in_bounds = (tx >= 0) & (tx < W) & (ty >= 0) & (ty < H) & has_mover[:, None]
    tx_safe = tx.clamp(0, W - 1)
    ty_safe = ty.clamp(0, H - 1)
    batch_idx = torch.arange(B, device=device)[:, None].expand_as(tx_safe)

    is_legal_hex = obs[batch_idx, legal_hex_channel, ty_safe, tx_safe] > 0.5
    mask[:, 1:] = in_bounds & is_legal_hex
    return mask




def attach_universal_action_masking(model, n_actions: int = 19) -> None:
    """
    Attaches universal action masking to any SB3 model (PPO, A2C, DQN, or QRDQN).
    - At B == 1 (evaluation time in `evaluate_policy` and live rollout steps): queries
      `server.getGymAI().get_action_mask()` directly if available, so it works at evaluation
      time EVEN ON OLD LEGACY `AI18` CHECKPOINTS (where Channel 13 in `obs` was all zeros)!
    - At B > 1 (minibatch SGD updates in `train()` on `AI18Fixed`): uses the `(B, n_actions)`
      mask reconstructed from Channel 0 and Channel 13 of `obs_tensor`.
    """
    MASK_VALUE = -1e8

    def _get_live_or_obs_mask(obs_tensor: torch.Tensor) -> torch.Tensor:
        if obs_tensor.shape[0] == 1:
            try:
                import server
                gym_ai = server.getGymAI()
                if gym_ai is not None and hasattr(gym_ai, "get_action_mask"):
                    mask_np = gym_ai.get_action_mask(n_actions=n_actions)
                    return torch.as_tensor(mask_np, dtype=torch.bool, device=obs_tensor.device).unsqueeze(0)
            except Exception:
                pass
        return extract_action_mask_from_obs(obs_tensor, n_actions=n_actions)

    def _hook_extractor_and_head(extractor_module, head_module, is_qrdqn: bool = False):
        # 1. Pre-hook on MyCNN: cache the (B, n_actions) mask (from live engine if B==1, else from obs)
        def cnn_pre_hook(module, inputs):
            obs_tensor = inputs[0]
            module._last_action_mask = _get_live_or_obs_mask(obs_tensor)

        # 2. Forward hook on action_net / q_net / quantile_net: mask invalid outputs to -1e8
        def head_forward_hook(module, inputs, output):
            if getattr(model, "_masking_disabled", False):
                return output
            B = output.shape[0]
            mask = getattr(extractor_module, "_last_action_mask", None)
            if mask is None or mask.shape[0] != B:
                return output
            if is_qrdqn:
                # QRDQN quantile_net outputs (B, n_quantiles * n_actions)
                reshaped = output.view(B, -1, n_actions)
                reshaped = reshaped.masked_fill(~mask[:, None, :], MASK_VALUE)
                return reshaped.view(B, -1)
            return output.masked_fill(~mask, MASK_VALUE)

        extractor_module.register_forward_pre_hook(cnn_pre_hook)
        head_module.register_forward_hook(head_forward_hook)

    # Case 1: Actor-Critic (PPO and A2C)
    if hasattr(model.policy, "action_net"):
        extractor = getattr(model.policy, "pi_features_extractor", None) or model.policy.features_extractor
        _hook_extractor_and_head(extractor, model.policy.action_net, is_qrdqn=False)

    # Case 2: Standard DQN (online q_net and target q_net_target)
    elif hasattr(model, "q_net"):
        _hook_extractor_and_head(model.q_net.features_extractor, model.q_net.q_net, is_qrdqn=False)
        _hook_extractor_and_head(model.q_net_target.features_extractor, model.q_net_target.q_net, is_qrdqn=False)

    # Case 3: Distributional QRDQN (online quantile_net and target quantile_net_target)
    elif hasattr(model, "quantile_net"):
        _hook_extractor_and_head(
            model.quantile_net.features_extractor, model.quantile_net.quantile_net, is_qrdqn=True
        )
        _hook_extractor_and_head(
            model.quantile_net_target.features_extractor, model.quantile_net_target.quantile_net, is_qrdqn=True
        )

        # Case 2 & 3 extra step: mask epsilon-greedy random exploration in DQN / QRDQN
    if hasattr(model, "exploration_rate"):
        orig_predict = model.predict

        def masked_predict(self, observation, state=None, episode_start=None, deterministic: bool = False):
            if not deterministic and np.random.rand() < self.exploration_rate:
                obs_t, _ = self.policy.obs_to_tensor(observation)
                masks = _get_live_or_obs_mask(obs_t).cpu().numpy()
                if self.policy.is_vectorized_observation(observation):
                    action = np.array([np.random.choice(np.flatnonzero(m)) for m in masks])
                else:
                    action = np.array(np.random.choice(np.flatnonzero(masks[0])))
                return action, state
            return orig_predict(observation, state, episode_start, deterministic=True)

        model.predict = types.MethodType(masked_predict, model)

        def masked_sample_action(self, learning_starts: int, action_noise=None, n_envs: int = 1):
            if self.num_timesteps < learning_starts or np.random.rand() < self.exploration_rate:
                obs_t, _ = self.policy.obs_to_tensor(self._last_obs)
                mask = _get_live_or_obs_mask(obs_t)[0].cpu().numpy()
                legal_actions = np.flatnonzero(mask)
                unscaled_action = np.array([np.random.choice(legal_actions)])
            else:
                unscaled_action, _ = self.predict(self._last_obs, deterministic=True)
            return unscaled_action, unscaled_action

        model._sample_action = types.MethodType(masked_sample_action, model)

    # Exclude runtime-attached masking methods/flag from SB3 model.save()
    orig_excluded = type(model)._excluded_save_params

    def _masked_excluded_save_params(self):
        return list(orig_excluded(self)) + [
            "predict",
            "_sample_action",
            "_excluded_save_params",
            "_masking_disabled",
        ]

    model._excluded_save_params = types.MethodType(_masked_excluded_save_params, model)