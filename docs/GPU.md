# GPU backends (CUDA / ROCm / Vulkan)

HoloIO Userland's shipped ISO is the CPU-first baseline: llama.cpp built with `GGML_NATIVE=OFF` inside Alpine, running offline on any x86_64 CPU with all runtime libraries and model baked in.

GPU acceleration is shipped as separate backend builds from GitHub Actions (`gpu.yml`, `scripts/build_gpu_backend.sh`):

| Backend | Build container | llama.cpp flags | Status |
|---|---|---|---|
| CUDA | `nvidia/cuda:12.4.1-devel-ubuntu22.04` | `GGML_CUDA=ON`, arch 75/80/86/89/90 | cloud build, needs NVIDIA GPU hardware validation |
| ROCm | `rocm/dev-ubuntu-22.04:latest` | `GGML_HIPBLAS=ON`, gfx1030/1100/1101/1151 | cloud build, needs AMD GPU hardware validation |
| Vulkan | Ubuntu 24.04 + glslang/Vulkan headers | `GGML_VULKAN=ON` | cloud build, needs GPU hardware validation |

The workflow uploads `holoio-userland-gpu-<backend>-<arch>.tar.gz` bundles (llama-completion + shared libs + backend manifest). GPU-enabled ISO variants additionally need the matching kernel drivers/firmware baked in; do not claim a GPU backend is validated until it has booted and run inference on real hardware. CPU ISO evidence remains 15/15 direct KVM, 15/15 GRUB ISO KVM, 15/15 offline container.
