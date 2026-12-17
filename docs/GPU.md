# GPU backends (CUDA / ROCm / Vulkan)

HoloIO Userland's shipped ISO is the CPU-first baseline: llama.cpp built with `GGML_NATIVE=OFF` inside Alpine, running offline on any x86_64 CPU with all runtime libraries and model baked in.

GPU acceleration is shipped as separate backend builds from GitHub Actions (`gpu.yml`, `scripts/build_gpu_backend.sh`):

| Backend | Build container | llama.cpp flags | Status |
|---|---|---|---|
| CUDA | `nvidia/cuda:12.4.1-devel-ubuntu22.04` | `GGML_CUDA=ON`, arch 75/80/86/89/90 | cloud build, needs NVIDIA GPU hardware validation |
| ROCm | `rocm/dev-ubuntu-22.04:latest` | `GGML_HIPBLAS=ON`, gfx1030/1100/1101/1151 | cloud build, needs AMD GPU hardware validation |
| Vulkan | Ubuntu 24.04 + glslang/Vulkan headers | `GGML_VULKAN=ON` | cloud build, needs GPU hardware validation |

The workflow uploads `holoio-userland-gpu-<backend>-<arch>.tar.gz` bundles (llama-completion + shared libs + backend manifest). GPU-enabled ISO variants additionally need the matching kernel drivers/firmware baked in; do not claim a GPU backend is validated until it has booted and run inference on real hardware. CPU ISO evidence remains 15/15 direct KVM, 15/15 GRUB ISO KVM, 15/15 offline container.

## GPU-enabled initramfs (2026-12-17, QEMU-validated; real hardware pending)
- Built on Alpine edge packages: `linux-lts 7.3.9-0-lts` (`amdgpu` + `mt7925e`), `linux-firmware-amdgpu` (gfx1151/gc_11_5_* blobs), `linux-firmware-mediatek` (MT7925), `mesa-vulkan-ati 26.3.2` (RADV), `vulkan-loader`, `llama.cpp-libs`/`llama-completion` built with Vulkan GPU acceleration (`libggml-vulkan.so`), `wpa_supplicant`.
- HoloIO init modprobes amdgpu/amdkfd/i915/xe/nvidia + mt7925e, starts wpa_supplicant for baked local Wi-Fi config, and agent detects GPU backend (`vulkan` if `/dev/dri/renderD*` + libggml-vulkan, else rocm/cuda/cpu) and passes `--gpu-layers 99 --fit on` with CPU retry; bubblewrap binds `/dev/dri` and `/dev/kfd`.
- Evidence: `results/gpu_vulkan_initramfs_uat.json` (QEMU oneshot 7.3.9-0-lts bwrap pass; QEMU OVMF GRUB install path pass). Real AMD Strix Halo hardware: installed HoloIO boots into autonomous agent loop (user-reported); Vulkan inference benchmark not yet recorded, so do not claim U25 GPU ISO validated yet.
