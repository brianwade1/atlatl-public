"""
Production Training & Benchmarking Script for Atlatl
Usage:
    python run_experiment.py --algo dqn --scenario city-inf-5 --buffer-size 200000 --timesteps 200000
"""
import argparse
import os
import sys
import json
from pathlib import Path
import torch

# Force unbuffered output so print statements flush immediately to log files / tee
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(line_buffering=True)
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(line_buffering=True)

# Atlatl uses flat internal imports (e.g. `import server`, `import map`, `from gameserver import GameServer`).
# Ensure `server/` is explicitly on sys.path and set as CWD so all modules and relative scenario paths resolve.
SERVER_DIR = Path(__file__).resolve().parents[1] if Path(__file__).resolve().parent.name == "sbl3" else Path(__file__).resolve().parent / "server"
REPO_ROOT = SERVER_DIR.parent

if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
os.chdir(SERVER_DIR)

from stable_baselines3 import DQN, PPO
from stable_baselines3.common.callbacks import EvalCallback, CheckpointCallback
from gym_interface import GymEnvironment
from sbl3.hex_cnn import MyCNN


def parse_args():
    parser = argparse.ArgumentParser(description="Atlatl SBL3 RL Experiment Runner")
    parser.add_argument("--algo", type=str, default="dqn", choices=["dqn", "ppo"])
    parser.add_argument("--scenario", type=str, default="city-inf-5")
    parser.add_argument("--versus", type=str, default="pass-agg")
    parser.add_argument("--buffer-size", type=int, default=100000, help="DQN Replay Buffer Size")
    parser.add_argument("--timesteps", type=int, default=200000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--action19", action="store_true", help="Use 19 discrete actions instead of 9")
    parser.add_argument("--exp-name", type=str, default="experiment_1")
    parser.add_argument("--log-dir", type=str, default=str(REPO_ROOT / "experiments"), help="Directory for logs and checkpoints")
    return parser.parse_args()


def save_hyperparameters_json(hyper_params, log_dir):
    """
    Saves the experiment configuration and hyperparameters dictionary to a clean,
    human-readable JSON file (`hyperparameters.json`).
    Safely sanitizes non-serializable objects (Python classes, Gym environments, Paths).
    """
    def sanitize(item):
        if isinstance(item, dict):
            return {k: sanitize(v) for k, v in item.items()}
        elif isinstance(item, (list, tuple)):
            return [sanitize(v) for v in item]
        elif isinstance(item, type):
            return item.__name__
        elif isinstance(item, Path):
            return str(item)
        elif hasattr(item, "__class__") and not isinstance(item, (int, float, str, bool, type(None))):
            return item.__class__.__name__
        return item

    serializable = sanitize(hyper_params)
    out_file = Path(log_dir) / "hyperparameters.json"
    with open(out_file, "w", encoding="utf-8") as f:
        json.dump(serializable, f, indent=4)
    print(f"[*] Hyperparameters successfully saved to: {out_file}", flush=True)
    return out_file


def main(args, all_hyper_params, log_dir):
    torch.manual_seed(args.seed)
    
    # Save hyperparameter dictionary to JSON before training begins
    save_hyperparameters_json(all_hyper_params, log_dir)
    
    algo_args = all_hyper_params["algo_args"]
    algo_kwargs = all_hyper_params["algo_kwargs"]
    eval_cb_args = all_hyper_params["eval_cb_args"]
    eval_cb_kwargs = all_hyper_params["eval_cb_kwargs"]
    ckpt_cb_args = all_hyper_params.get("ckpt_cb_args", [])
    ckpt_cb_kwargs = all_hyper_params["ckpt_cb_kwargs"]
    
    if args.algo == "dqn":
        model = DQN(
            *algo_args,
            **algo_kwargs
        )
    else:
        model = PPO(
            *algo_args,
            **algo_kwargs
        )
        
    eval_cb = EvalCallback(
        *eval_cb_args,
        **eval_cb_kwargs
    )
    
    ckpt_cb = CheckpointCallback(
        *ckpt_cb_args,
        **ckpt_cb_kwargs
    )
    
    print(f"[*] Starting {args.algo.upper()} training on {args.scenario} for {args.timesteps} timesteps...", flush=True)
    model.learn(total_timesteps=args.timesteps, callback=[eval_cb, ckpt_cb])
    
    model_save_path = Path(log_dir) / "final_model"
    model.save(str(model_save_path))
    print(f"[+] Final model saved to: {model_save_path}", flush=True)
    print(f"[+] Experiment {args.exp_name} completed successfully!", flush=True)

    # Auto-generate presentation-quality Matplotlib figures and CSV summary
    try:
        from sbl3.plot_experiment import plot_single_experiment
        plot_single_experiment(log_dir)
        print(f"[+] Publication-ready plots and CSV metrics saved to: {log_dir}", flush=True)
    except Exception as e:
        print(f"[!] Warning: Could not auto-generate plots: {e}", flush=True)


if __name__ == "__main__":
    print(f"[*] Starting Atlatl SBL3 Experiment Runner in server directory: {SERVER_DIR}", flush=True)
    args = parse_args()
    
    # Establish root-anchored experiment directory
    log_dir = Path(args.log_dir).resolve() / args.exp_name
    log_dir.mkdir(parents=True, exist_ok=True, mode=0o750)
    print(f"[*] Logging experiment to: {log_dir}", flush=True)
    env_kwargs = dict(role="blue", versusAI=args.versus, 
            versusNeuralNet=None, scenario=args.scenario, 
            saveReplay=False, actions19=args.action19, 
            ai="gym18", verbose=False, 
            scenarioSeed=args.seed, scenarioCycle=1)

    
    train_env = GymEnvironment(**env_kwargs)
    eval_env = GymEnvironment(**env_kwargs)

    policy_kwargs = dict(
        features_extractor_class=MyCNN,
        features_extractor_kwargs=dict(features_dim=512),
        net_arch=[256, 128],
        normalize_images=False
    )

    if args.algo == "dqn":
        algo_kwargs = dict(
            learning_rate=1e-4,
            buffer_size=args.buffer_size,
            batch_size=64,
            gamma=0.99,
            exploration_fraction=0.3,
            target_update_interval=1500,
            policy_kwargs=policy_kwargs,
            tensorboard_log=str(log_dir / "tb"),
            verbose=1,
            seed=args.seed
        )
    else:
        algo_kwargs = dict(
            learning_rate=3e-4,
            n_steps=2048,
            batch_size=64,
            gamma=0.99,
            clip_range=0.2,
            ent_coef=0.01,
            policy_kwargs=policy_kwargs,
            tensorboard_log=str(log_dir / "tb"),
            verbose=1,
            seed=args.seed
        )

    eval_cb_kwargs = dict(
        best_model_save_path=str(log_dir / "best_model"),
        log_path=str(log_dir / "eval"),
        eval_freq=5000,
        n_eval_episodes=20,
        deterministic=True
    )

    ckpt_cb_kwargs = dict(
        save_freq=25000,
        save_path=str(log_dir / "checkpoints"),
        name_prefix=f"{args.algo}_{args.scenario}"
    )

    all_hyper_params = dict(
        cli_args=vars(args),
        algo=args.algo,
        algo_args=["CnnPolicy", train_env],
        algo_kwargs=algo_kwargs,
        eval_cb_args=[eval_env],
        eval_cb_kwargs=eval_cb_kwargs,
        ckpt_cb_args=[],
        ckpt_cb_kwargs=ckpt_cb_kwargs,
        env_kwargs=env_kwargs
    )

    main(args, all_hyper_params, log_dir)