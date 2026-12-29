#!/usr/bin/env bash
# Build the Dory2.0-capable llama.cpp fork, CPU only.
#
# Dory 2.0 is not in a llama.cpp release yet: ggml-org/llama.cpp#32766 is open.
# The pinned commit below is the one NVIDIA's own model card points at, so the
# build is reproducible even while the PR moves underneath it.
set -euo pipefail

SRC="${SRC:-$HOME/src/llama.cpp-dory}"
REPO="https://github.com/shan18/llama.cpp.git"
BRANCH="nemotron-academia"
PIN="c7a2009584dce855eb7dece379010e89f1ceb521"

if [[ ! -d "$SRC/.git" ]]; then
  git clone --filter=blob:none --no-checkout --branch "$BRANCH" "$REPO" "$SRC"
fi
git -C "$SRC" fetch --depth 1 origin "$PIN" 2>/dev/null || true
git -C "$SRC" checkout --detach "$PIN"

CMAKE="${CMAKE:-$(command -v cmake || echo "$HOME/opt/cmake/bin/cmake")}"
[[ -x "$CMAKE" ]] || { echo "cmake not found; install it or set CMAKE=" >&2; exit 1; }

cd "$SRC"
"$CMAKE" -S . -B build \
  -DCMAKE_BUILD_TYPE=Release \
  -DGGML_NATIVE=ON \
  -DLLAMA_CURL=OFF \
  -DLLAMA_BUILD_TESTS=OFF \
  -DLLAMA_BUILD_EXAMPLES=OFF \
  -DLLAMA_BUILD_APP=OFF \
  -DLLAMA_BUILD_UI=OFF \
  -DLLAMA_USE_PREBUILT_UI=ON \
  -DLLAMA_BUILD_SERVER=ON
"$CMAKE" --build build --target llama-cli llama-server --parallel "$(nproc)"

ls -lh build/bin/llama-cli build/bin/llama-server
echo
echo "export BIN=$SRC/build/bin/llama-server"
