#!/usr/bin/env bash
# Download the Q4_K_M quant of Dory2.0 4B and print what landed.
#
# The BF16 GGUF NVIDIA publishes is 8.24 GB and does not fit in 7.7 GB of RAM
# alongside an OS. Q4_K_M is 2.69 GB and does. Nothing else in this repo depends
# on the file name, only on MODEL pointing at a working .gguf.
set -euo pipefail

MODEL_DIR="${MODEL_DIR:-$HOME/src/models}"
REPO="maternion/Nemotron-Labs-Dory2.0-4B-GGUF"
FILE="NVIDIA-Nemotron-Labs-Dory2.0-4B-Q4_K_M.gguf"

mkdir -p "$MODEL_DIR"
cd "$MODEL_DIR"

if [[ -f "$FILE" ]]; then
  echo "already present: $MODEL_DIR/$FILE"
else
  echo "downloading $FILE (2.69 GB) from $REPO"
  curl -fSL -o "$FILE.part" "https://huggingface.co/$REPO/resolve/main/$FILE"
  mv "$FILE.part" "$FILE"
fi

ls -lh "$FILE"
echo
echo "export MODEL=$MODEL_DIR/$FILE"
