#!/usr/bin/env bash
set -e
python -m src.dataio.preprocess --cfg configs/config_bc.yaml
python -m src.utils.graph_builder --cfg configs/config_bc.yaml
