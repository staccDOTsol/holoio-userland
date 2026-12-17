#!/bin/bash
# Build multiple HoloIO Userland ISO variants on the Linux builder (chi-1).
set -euo pipefail
B="${1:-/tmp/holoio-sole-build}"
OUT="${2:-/tmp/holoio-userland-variants}"
SRC="${3:-/tmp/holoio-userland-src}"
mkdir -p "$OUT" "$B/variants"
F16="$B/HoloIO-Qwen3.5-0.8B-abliterated-v3-f16.gguf"
[ -f "$F16" ] || { echo "missing f16 model $F16"; exit 1; }
for spec in "Q4_0 q4_0" "Q5_K_M q5_k_m" "Q8_0 q8_0"; do
  set -- $spec
  QUANT="$1"; LOW="$2"
  GGUF="$B/variants/HoloIO-Qwen3.5-0.8B-abliterated-v3-${QUANT}.gguf"
  if [ ! -f "$GGUF" ]; then
    echo "== quantize $QUANT"
    "$B/llama.cpp/build/bin/llama-quantize" "$F16" "$GGUF" "$QUANT" > "$B/variants/quant-${QUANT}.log" 2>&1
  fi
  SHA="$(sha256sum "$GGUF" | cut -d' ' -f1)"
  NAME="HoloIO Qwen3.5-0.8B abliterated v3 ${QUANT}"
  BASE_ID="holoio-qwen3.5-0.8b-abliterated-v3-${LOW}"
  echo "== variant $BASE_ID sha=$SHA"
  bash "$SRC/scripts/build_variant_iso.sh" "$B" "$OUT" "$GGUF" "$QUANT" "$BASE_ID" "$NAME" "$SHA"
done
echo "VARIANTS_BUILD_DONE"
