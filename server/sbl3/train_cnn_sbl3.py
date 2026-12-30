import os
import sys
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
os.chdir(SERVER_DIR)

# import sys
# sys.path.append("..")

from stable_baselines3 import PPO, DQN
from stable_baselines3.common.evaluation import evaluate_policy
from stable_baselines3.common.policies import ActorCriticCnnPolicy
from stable_baselines3.common.torch_layers import BaseFeaturesExtractor, NatureCNN
from stable_baselines3.common.utils import get_schedule_fn

from stable_baselines3.dqn.policies import CnnPolicy
from stable_baselines3.common.callbacks import EvalCallback

import gymnasium as gym
import torch as th
from torch import nn as nn
import gym_interface

import hexagdly

from collections import OrderedDict

class HexBlock(nn.Module):
    def __init__(self, in_channels, out_channels, residual=True):
        super().__init__()
        self.in_channels, self.out_channels = in_channels, out_channels
        self.hexConv2d = hexagdly.Conv2d(in_channels, out_channels, kernel_size=1, stride=1)
        self.relu = nn.ReLU()
        self.residual = residual

    def forward(self, x):
        residual = x
        x = self.hexConv2d(x)
        if self.residual:
            x += residual
        x = self.relu(x)
        return x

class MyCNN(BaseFeaturesExtractor):
    def __init__(self, observation_space: gym.spaces.Box, features_dim: int = 512, n_residual_layers = 7, use_residual = False):
        super(MyCNN, self).__init__(observation_space, features_dim)
        # We assume CxHxW images (channels first)
        n_input_channels = observation_space.shape[0]
        convs_per_layer = 64
        self.layers = OrderedDict()
        self.layers.update( {'conv': HexBlock(n_input_channels, convs_per_layer, residual=False)} )
        for i in range(n_residual_layers):
            layer_name = "resid"+str(i+1)
            self.layers.update( {layer_name: HexBlock(convs_per_layer, convs_per_layer, residual=use_residual)} ) 
        self.layers.update( {'flatten': nn.Flatten()})
        self.cnn = nn.Sequential(self.layers)
        model = self.cnn
        pytorch_total_params = sum(p.numel() for p in model.parameters() if p.requires_grad)
        #print(f"Parameter count {pytorch_total_params}")
        self.print_toggle = False

        # Compute shape by doing one forward pass
        with th.no_grad():
            n_flatten = self.cnn(th.as_tensor(observation_space.sample()[None]).float()).shape[1]

        self.linear = nn.Sequential(nn.Linear(n_flatten, features_dim), nn.ReLU())

    def forward(self, observations: th.Tensor) -> th.Tensor:
        if self.print_toggle:
            #print(observations)
            self.print_toggle = False
        return self.linear(self.cnn(observations))


# Comment out to use an automatically selected seed
# Uncomment for reproducible runs
# seed = 12345
# random.seed(seed)
# np.random.seed(seed)
# th.manual_seed(seed)

env = gym_interface.GymEnvironment(role="blue", versusAI="pass-agg", versusNeuralNet=None, scenario="city-inf-5", saveReplay=False, actions19=False, ai="gym18", verbose=False, scenarioSeed=4025, scenarioCycle=1)

policy_kwargs = { "features_extractor_class" : MyCNN, "normalize_images" : False }
#policy = ActorCriticCnnPolicy # for PPO
policy = CnnPolicy # for DQN

#model = PPO(policy, env, clip_range=0.2, policy_kwargs=policy_kwargs, verbose=1)
model = DQN(policy, env, policy_kwargs=policy_kwargs, verbose=1)

# If doing additional training on an existing model, load here
#   using the appropriate model type and file name
#model = PPO.load("ppo_save.zip")  

eval_env = env
eval_callback = EvalCallback(eval_env, best_model_save_path="./cnn_sbl3_logs/",
                             log_path="./cnn_sbl3_logs/", eval_freq=10000, n_eval_episodes=3,
                             deterministic=True, render=False)

model.set_env(env)
# n_eval_episodes should be as large as you can stand for scenarioCycle of 0, and at least the cycle length otherwise
model.learn(total_timesteps=100000, callback=eval_callback) 

model.save("./cnn_sbl3_model_save/model_save")

reward_stats = {"steps": 0, "zeros": 0, "run": 0, "longest": 0}

def reward_diagnostics(local_vars, _global_vars):
    reward = float(local_vars["reward"])
    is_zero = abs(reward) <= 1e-12

    reward_stats["steps"] += 1
    reward_stats["zeros"] += int(is_zero)
    reward_stats["run"] = reward_stats["run"] + 1 if is_zero else 0
    reward_stats["longest"] = max(
        reward_stats["longest"], reward_stats["run"]
    )

    if local_vars["done"]:
        raw_score = float(local_vars["info"]["score"])
        print(
            f"Zero-reward decisions: "
            f"{reward_stats['zeros'] / reward_stats['steps']:.1%} | "
            f"Longest zero-reward sequence: "
            f"{reward_stats['longest']} decisions | "
            f"Final raw score: {raw_score:.2f}"
        )
        reward_stats.update(steps=0, zeros=0, run=0, longest=0)

# "deterministic" means using the maximum probability action always, as opposed to sampling from the distribution
# print(f'eval results: {evaluate_policy(model, model.get_env(), n_eval_episodes=10, deterministic=False)}')

eval_results = evaluate_policy(
    model,
    model.get_env(),
    n_eval_episodes=10,
    deterministic=False,
    callback=reward_diagnostics,
)
print(f"eval results: {eval_results}")


