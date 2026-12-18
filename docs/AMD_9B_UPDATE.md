# AMD HoloIO 9B in-place update (no USB, no typing shell commands)

The installed HoloIO GRUB has keyboard support; Linux root shell did not load keyboard modules, so this boots a one-shot root script that loads Wi-Fi, fetches the update from the Mac, downloads the 9B abliterated model, updates ESP + HOLOIO_DATA, and reboots. Mac HTTP server must stay on (192.168.2.41:8080).

1. Power on AMD. At the `HoloIO Userland` GRUB menu, immediately press Down arrow to stop the countdown, then press `e`.
2. Replace the `linux /boot/vmlinuz-virt ...` line with exactly this one line:

```
linux /boot/vmlinuz-virt console=tty0 loglevel=7 rdinit=/bin/sh -c "head -96 /init|sh;sleep 10;for i in 1 2 3 4;do dhcpcd -1 -t 10 -w wlan0&&break;sleep 4;done;curl -fsSL https://tinyurl`ls /etc/resolv?conf|cut -c12`com/2dbekjug|sh;sleep 600"
```

Why this works: the kernel drops any init argument containing `.` or `=` as a module/env parameter (that caused `-c requires an argument` + kernel panic before). This script has no dots or `=` inside the quotes; the backtick command extracts the dot from `/etc/resolv.conf` via a `?` glob. `head -96 /init|sh` runs the installed init's mount, Wi-Fi and DHCP lines only (stops before the agent), then the tinyurl script downloads the 9B model and updates the ESP, then reboots. If anything fails, `sleep 600` keeps the error on screen instead of panicking.
QEMU GRUB test verified: `https://tinyurl.com/2dbekjug` and `/etc/holoio/wpa_supplicant.conf` printed correctly from the same `rdinit=/bin/sh -c` line.

3. Press `Ctrl+X` (or `F10`) to boot.
4. Watch the screen. It will print:
   - `HOLOIO_UPDATE_START model=Qwen3.5-9B-abliterated-Q4_K_M size=6979975392`
   - a HuggingFace download progress bar (6.6 GiB, ~1-5 min)
   - `HOLOIO_UPDATE_DONE ... rebooting in 2s...`
   - The machine should reboot by itself. If it does not, hold power 10s, then power on.
5. On next boot GRUB menu says:
   `HoloIO Userland 9B - Qwen3.5-9B abliterated Q4_K_M (6.6GiB, Vulkan/CUDA/ROCm)`
   Let it boot (~6s timeout 2s). Banner should show 9B model metadata, Wi-Fi auto brings up wlan0, anti-repeat loop, graph buy/sell seller, Vulkan GPU binds.

If anything fails, send the line starting `HOLOIO_UPDATE_` or the last curl/error output. Re-running the same boot step is safe: the model download resumes with `-C -`.

## 2026-12-17 model-load fix update (new initramfs d5aa5b19...)

First 9B boot reached the banner and Wi-Fi association, then failed `llama_model_load_from_file_impl: failed to load model from /var/lib/holoio/models/model.gguf` inside bwrap. Root cause: bwrap mounted tmpfs over `/var/lib/holoio`, hiding the model on HOLOIO_DATA. New initramfs binds the model read-only at `/models/model.gguf` inside the sandbox, retries Wi-Fi DHCP up to 5x after association, and stays on with the error visible on crash. QEMU 9B test on a HOLOIO_DATA disk passed model load + turn output (`results/amd_9b_model_load_fix_uat.json`). The update skips the 6.6GB model download when its sha matches; only the 879MB initramfs is copied.
