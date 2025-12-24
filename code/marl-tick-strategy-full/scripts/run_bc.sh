#!/usr/bin/env bash
set -e
python -m src.train.train_bc --cfg configs/config_bc.yaml
