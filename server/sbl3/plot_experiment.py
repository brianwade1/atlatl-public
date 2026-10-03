"""
Publication-Quality Reinforcement Learning Plotting Utility for Atlatl
Extracts evaluation metrics and TensorBoard events to generate high-resolution
matplotlib figures (PNG, PDF) and CSV data tables for papers and presentations.
"""

import os
import sys
import csv
import argparse
from pathlib import Path
import numpy as np

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt


def _apply_clean_style():
    """Applies clean, publication-ready styling to matplotlib figures."""
    available_styles = plt.style.available
    if "seaborn-v0_8-whitegrid" in available_styles:
        plt.style.use("seaborn-v0_8-whitegrid")
    elif "seaborn-whitegrid" in available_styles:
        plt.style.use("seaborn-whitegrid")
    else:
        plt.rcParams.update({
            "axes.grid": True,
            "grid.linestyle": "--",
            "grid.alpha": 0.6,
            "font.size": 11,
            "axes.titlesize": 13,
            "axes.labelsize": 12,
            "xtick.labelsize": 10,
            "ytick.labelsize": 10,
            "legend.fontsize": 10,
            "figure.titlesize": 14
        })


def find_evaluations_file(exp_dir: Path) -> Path:
    """Recursively searches for evaluations.npz in the experiment directory."""
    candidates = [
        exp_dir / "eval" / "evaluations.npz",
        exp_dir / "eval_logs" / "evaluations.npz",
        exp_dir / "evaluations.npz"
    ]
    for c in candidates:
        if c.is_file():
            return c
    
    # Fallback recursive search
    found = list(exp_dir.glob("**/evaluations.npz"))
    if found:
        return found[0]
    return None


def extract_tensorboard_scalars(tb_dir: Path):
    """
    Attempts to extract scalar logs from TensorBoard event files if tensorboard is installed.
    Returns dict mapping tag name -> (steps, values).
    """
    try:
        from tensorboard.backend.event_processing.event_accumulator import EventAccumulator
        event_files = list(tb_dir.glob("**/events.out.tfevents.*"))
        if not event_files:
            return {}
        
        # Sort by mtime to get latest if multiple
        event_files.sort(key=lambda p: p.stat().st_mtime)
        ea = EventAccumulator(str(event_files[-1].parent))
        ea.Reload()
        
        scalars = {}
        for tag in ea.Tags().get("scalars", []):
            events = ea.Scalars(tag)
            steps = np.array([e.step for e in events])
            values = np.array([e.value for e in events])
            scalars[tag] = (steps, values)
        return scalars
    except Exception:
        return {}


def plot_single_experiment(exp_dir: str | Path, out_dir: str | Path = None, dpi: int = 300):
    """
    Generates presentation-ready plots and CSV summary for a single experiment run.
    Outputs:
      - eval_reward_curve.png (.pdf)
      - eval_ep_length.png (.pdf)
      - training_dashboard.png (.pdf)
      - eval_metrics.csv
    """
    _apply_clean_style()
    exp_path = Path(exp_dir).resolve()
    target_out = Path(out_dir).resolve() if out_dir else exp_path
    target_out.mkdir(parents=True, exist_ok=True)
    
    exp_name = exp_path.name
    npz_path = find_evaluations_file(exp_path)
    
    if not npz_path:
        print(f"[!] Warning: No 'evaluations.npz' found in {exp_path}.")
        return None
    
    # Load evaluation data
    data = np.load(npz_path)
    timesteps = data["timesteps"]
    results = data["results"]          # shape: (n_evals, n_eval_episodes)
    ep_lengths = data["ep_lengths"]    # shape: (n_evals, n_eval_episodes)
    
    mean_rewards = np.mean(results, axis=1)
    std_rewards = np.std(results, axis=1)
    min_rewards = np.min(results, axis=1)
    max_rewards = np.max(results, axis=1)
    
    mean_lengths = np.mean(ep_lengths, axis=1)
    std_lengths = np.std(ep_lengths, axis=1)
    
    # Export clean CSV
    csv_file = target_out / "eval_metrics.csv"
    with open(csv_file, mode="w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["timestep", "mean_reward", "std_reward", "min_reward", "max_reward", "mean_ep_length", "std_ep_length"])
        for i in range(len(timesteps)):
            writer.writerow([
                int(timesteps[i]),
                f"{mean_rewards[i]:.4f}",
                f"{std_rewards[i]:.4f}",
                f"{min_rewards[i]:.4f}",
                f"{max_rewards[i]:.4f}",
                f"{mean_lengths[i]:.2f}",
                f"{std_lengths[i]:.2f}"
            ])
    print(f"[*] Exported evaluation CSV: {csv_file}")
    
    # 1. Standalone Evaluation Reward Curve
    fig, ax = plt.subplots(figsize=(8, 5), dpi=dpi)
    ax.plot(timesteps, mean_rewards, color="#1f77b4", linewidth=2.2, label=f"{exp_name} (Mean Reward)")
    ax.fill_between(
        timesteps,
        mean_rewards - std_rewards,
        mean_rewards + std_rewards,
        color="#1f77b4",
        alpha=0.22,
        label=r"$\pm 1\ \sigma$ Confidence Band"
    )
    ax.axhline(0, color="#d62728", linestyle="--", linewidth=1.2, alpha=0.75, label="Breakeven Win/Loss ($0.0$)")
    ax.set_title(f"Atlatl RL Policy Evaluation: {exp_name}", pad=12, fontweight="bold")
    ax.set_xlabel("Environment Timesteps")
    ax.set_ylabel("Mean Evaluation Score")
    ax.legend(loc="best", frameon=True)
    fig.tight_layout()
    
    reward_png = target_out / "eval_reward_curve.png"
    reward_pdf = target_out / "eval_reward_curve.pdf"
    fig.savefig(reward_png, dpi=dpi)
    fig.savefig(reward_pdf)
    plt.close(fig)
    print(f"[*] Saved reward curve: {reward_png} and {reward_pdf}")
    
    # 2. Standalone Episode Length Progression
    fig, ax = plt.subplots(figsize=(8, 5), dpi=dpi)
    ax.plot(timesteps, mean_lengths, color="#2ca02c", linewidth=2.2, label="Mean Episode Length (Actions)")
    ax.fill_between(
        timesteps,
        mean_lengths - std_lengths,
        mean_lengths + std_lengths,
        color="#2ca02c",
        alpha=0.22,
        label=r"$\pm 1\ \sigma$ Episode Length"
    )
    ax.set_title(f"Episode Duration: {exp_name}", pad=12, fontweight="bold")
    ax.set_xlabel("Environment Timesteps")
    ax.set_ylabel("Episode Action Count")
    ax.legend(loc="best", frameon=True)
    fig.tight_layout()
    
    length_png = target_out / "eval_ep_length.png"
    fig.savefig(length_png, dpi=dpi)
    plt.close(fig)
    print(f"[*] Saved episode length curve: {length_png}")
    
    # 3. Composite Training Dashboard (Reward, Length, and Optional Loss)
    tb_scalars = extract_tensorboard_scalars(exp_path / "tb")
    loss_tag = None
    for candidate in ["train/loss", "train/policy_gradient_loss", "train/value_loss"]:
        if candidate in tb_scalars:
            loss_tag = candidate
            break
            
    n_rows = 2 if loss_tag else 1
    fig, axes = plt.subplots(n_rows, 2, figsize=(14, 5 * n_rows), dpi=dpi)
    if n_rows == 1:
        axes = np.array([axes])
        
    # Top Left: Reward
    axes[0, 0].plot(timesteps, mean_rewards, color="#1f77b4", linewidth=2.0)
    axes[0, 0].fill_between(timesteps, mean_rewards - std_rewards, mean_rewards + std_rewards, color="#1f77b4", alpha=0.2)
    axes[0, 0].axhline(0, color="#d62728", linestyle="--", linewidth=1.0)
    axes[0, 0].set_title("Evaluation Return", fontweight="bold")
    axes[0, 0].set_xlabel("Timesteps")
    axes[0, 0].set_ylabel("Score")
    
    # Top Right: Episode Length
    axes[0, 1].plot(timesteps, mean_lengths, color="#2ca02c", linewidth=2.0)
    axes[0, 1].fill_between(timesteps, mean_lengths - std_lengths, mean_lengths + std_lengths, color="#2ca02c", alpha=0.2)
    axes[0, 1].set_title("Episode Length (Plys)", fontweight="bold")
    axes[0, 1].set_xlabel("Timesteps")
    axes[0, 1].set_ylabel("Micro-actions")
    
    # Bottom: Loss and FPS (if TensorBoard logged)
    if loss_tag:
        l_steps, l_vals = tb_scalars[loss_tag]
        axes[1, 0].plot(l_steps, l_vals, color="#e377c2", linewidth=1.5)
        axes[1, 0].set_title(f"Training Loss ({loss_tag})", fontweight="bold")
        axes[1, 0].set_xlabel("Timesteps")
        axes[1, 0].set_ylabel("Loss")
        
        if "time/fps" in tb_scalars:
            fps_steps, fps_vals = tb_scalars["time/fps"]
            axes[1, 1].plot(fps_steps, fps_vals, color="#ff7f0e", linewidth=1.5)
            axes[1, 1].set_title("Simulation Throughput (FPS)", fontweight="bold")
            axes[1, 1].set_xlabel("Timesteps")
            axes[1, 1].set_ylabel("Frames / Sec")
        else:
            axes[1, 1].axis("off")
            
    fig.suptitle(f"Atlatl Experiment Dashboard: {exp_name}", fontsize=15, fontweight="bold", y=0.99)
    fig.tight_layout()
    
    dash_png = target_out / "training_dashboard.png"
    fig.savefig(dash_png, dpi=dpi)
    plt.close(fig)
    print(f"[*] Saved complete dashboard: {dash_png}")
    return target_out


def plot_multiple_experiments(exp_dirs: list, labels: list = None, out_file: str = "experiment_comparison.png", dpi: int = 300):
    """
    Renders multiple experiments on the same plot for head-to-head comparison.
    Ideal for comparing DQN vs PPO or different buffer sizes.
    """
    _apply_clean_style()
    colors = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd", "#8c564b"]
    
    fig, ax = plt.subplots(figsize=(10, 6), dpi=dpi)
    
    for idx, exp_dir in enumerate(exp_dirs):
        exp_path = Path(exp_dir).resolve()
        npz_path = find_evaluations_file(exp_path)
        if not npz_path:
            print(f"[!] Warning: Skipping {exp_path}, no evaluations.npz found.")
            continue
            
        data = np.load(npz_path)
        timesteps = data["timesteps"]
        results = data["results"]
        mean_rewards = np.mean(results, axis=1)
        std_rewards = np.std(results, axis=1)
        
        color = colors[idx % len(colors)]
        label = labels[idx] if labels and idx < len(labels) else exp_path.name
        
        ax.plot(timesteps, mean_rewards, color=color, linewidth=2.2, label=label)
        ax.fill_between(
            timesteps,
            mean_rewards - std_rewards,
            mean_rewards + std_rewards,
            color=color,
            alpha=0.15
        )
        
    ax.axhline(0, color="#7f7f7f", linestyle="--", linewidth=1.2, alpha=0.75, label="Breakeven ($0.0$)")
    ax.set_title("Atlatl Algorithm Benchmark Comparison", pad=12, fontweight="bold", fontsize=14)
    ax.set_xlabel("Environment Timesteps", fontsize=12)
    ax.set_ylabel("Mean Evaluation Score", fontsize=12)
    ax.legend(loc="best", frameon=True, shadow=True)
    fig.tight_layout()
    
    out_path = Path(out_file).resolve()
    fig.savefig(out_path, dpi=dpi)
    pdf_path = out_path.with_suffix(".pdf")
    fig.savefig(pdf_path)
    plt.close(fig)
    print(f"[+] Saved benchmark comparison figure to {out_path} and {pdf_path}")


def main():
    parser = argparse.ArgumentParser(description="Atlatl Reinforcement Learning Matplotlib Plot Generator")
    parser.add_argument("exp_dirs", nargs="+", help="One or more experiment directories containing evaluations.npz")
    parser.add_argument("--labels", nargs="+", default=None, help="Custom labels for comparison plot")
    parser.add_argument("--out", type=str, default=None, help="Output directory or file path")
    parser.add_argument("--dpi", type=int, default=300, help="Resolution for generated figures (default 300 DPI)")
    args = parser.parse_args()
    
    if len(args.exp_dirs) == 1:
        plot_single_experiment(args.exp_dirs[0], out_dir=args.out, dpi=args.dpi)
    else:
        out_file = args.out if args.out else "experiment_comparison.png"
        plot_multiple_experiments(args.exp_dirs, labels=args.labels, out_file=out_file, dpi=args.dpi)


if __name__ == "__main__":
    main()