#!/bin/bash
# Build a GPU-backend llama.cpp bundle for HoloIO Userland.
# BACKEND=cuda | rocm | vulkan. Runs inside the matching build container.
set -euo pipefail
BACKEND="${BACKEND:?set BACKEND=cuda|rocm|vulkan}"
OUT="${OUT:-dist-gpu}"
mkdir -p "$OUT"
if [ ! -d /tmp/llama.cpp ]; then
  git clone --depth 1 -q https://github.com/ggml-org/llama.cpp.git /tmp/llama.cpp
fi
cd /tmp/llama.cpp
CMAKE_FLAGS=(-DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_TOOLS=ON)
case "$BACKEND" in
  cuda)
    CMAKE_FLAGS+=(-DGGML_CUDA=ON -DCMAKE_CUDA_ARCHITECTURES="75;80;86;89;90")
    ;;
  rocm)
    CMAKE_FLAGS+=(-DGGML_HIPBLAS=ON -DAMDGPU_TARGETS="gfx1030;gfx1100;gfx1101;gfx1151")
    ;;
  vulkan)
    CMAKE_FLAGS+=(-DGGML_VULKAN=ON)
    ;;
  *) echo "unknown BACKEND=$BACKEND"; exit 1 ;;
esac
cmake -B build "${CMAKE_FLAGS[@]}"
cmake --build build --target llama-completion -j"$(nproc)"
mkdir -p "$OUT/$BACKEND"
cp build/bin/llama-completion "$OUT/$BACKEND/llama-completion"
ldd build/bin/llama-completion 2>/dev/null | awk '/=> \// {print $3}' | while read -r lib; do cp -L "$lib" "$OUT/$BACKEND/" 2>/dev/null || true; done || true
cat > "$OUT/$BACKEND/backend.json" <<EOF
{"schema":"holoio/userland-gpu-backend/1","backend":"$BACKEND","built_unix":$(date +%s),"binary":"llama-completion","note":"GPU backend bundle built in CI; requires matching GPU driver/firmware on target hardware. CPU baseline is shipped in the main ISO."}
EOF
tar -C "$OUT" -czf "$OUT/holoio-userland-gpu-$BACKEND-$(uname -m).tar.gz" "$BACKEND"
ls -lh "$OUT/holoio-userland-gpu-$BACKEND-$(uname -m).tar.gz"
