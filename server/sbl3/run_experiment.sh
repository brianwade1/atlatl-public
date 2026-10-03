#!/bin/bash
set -e -o pipefail

algos=("ppo" "dqn")
actions19=(true false)
buffer_sizes=(1_000_000 500_000 1_200_000 1_500_000)
scenario="lydian-republic"
timesteps=100_000
versus="pass-agg"

experiment_dir="/data2/theo/top_secret/atlat/server/experiments"


for algo in "${algos[@]}"; do
    
    for buffer_size in "${buffer_sizes[@]}"; do
        for action in "${actions19[@]}"; do
            # if [[ "$algo" == "dqn" && "$action" == true ]]; then
            #     echo "Skipping experiment with algo: $algo, action: $action, buffer_size: $buffer_size"
            #     continue
            # fi

            echo "Running experiment with algo: $algo, action: $action, buffer_size: $buffer_size"
            # Here you would call your experiment script or command, e.g.:
            # ./run_experiment.py --algo "$algo" --action "$action" --buffer_size "$buffer_size"

            action19_args=()
            if [[ "$action" == true ]]; then
                action19_args+=(--action19)
            fi
        
            if [[ ! -d "$experiment_dir" ]]; then
                mkdir -p -m 0750 -- "$experiment_dir"
            fi

            if [[ ! -d "$experiment_dir/${scenario}_${algo}_action19${action}_bufferSZ${buffer_size}" ]]; then
                mkdir -p -m 0750 -- "$experiment_dir/${scenario}_${algo}_action19${action}_bufferSZ${buffer_size}"
            fi

            CUDA_VISIBLE_DEVICES=0 python run_experiment.py \
            --algo "${algo}" \
            --scenario "${scenario}" \
            --buffer-size "${buffer_size}" \
            --timesteps "${timesteps}" \
            --versus "${versus}" \
            --seed 4025 \
            "${action19_args[@]}" \
            --exp-name "${scenario}_${algo}_action19${action}_bufferSZ${buffer_size}" \
            --log-dir "$experiment_dir" \
            2>&1 | tee "$experiment_dir/${scenario}_${algo}_action19${action}_bufferSZ${buffer_size}/output.log"

            


        done
    done
done