#!/usr/bin/env bash
set -e
python -m src.train.train_marl --cfg configs/config_marl.yaml
