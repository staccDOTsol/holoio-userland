# syntax=docker/dockerfile:1
# HoloIO Userland: bootable minimal offline OS whose only user is the shipped abliterated AI.
# Build args select a pinned abliterated base (one image/ISO per base model).
ARG ALPINE_VERSION=3.20

FROM alpine:${ALPINE_VERSION} AS llama-builder
RUN apk add --no-cache build-base cmake git linux-headers
WORKDIR /src
RUN git clone --depth 1 https://github.com/ggml-org/llama.cpp.git
WORKDIR /src/llama.cpp
RUN cmake -B build -DCMAKE_BUILD_TYPE=Release -DGGML_NATIVE=OFF -DLLAMA_CURL=OFF \
    -DBUILD_SHARED_LIBS=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
    -DLLAMA_BUILD_SERVER=OFF -DLLAMA_BUILD_TOOLS=ON \
 && cmake --build build --target llama-completion -j"$(nproc)"

FROM alpine:${ALPINE_VERSION} AS model
ARG MODEL_URL=https://github.com/staccDOTsol/holoio-userland/releases/download/v0.2.0/HoloIO-Qwen3.5-0.8B-abliterated-v3-Q4_K_M.gguf
ARG MODEL_SHA256=98329d119591b3932b8f7095e28be423690fd2c5e3c7a225d6a208747fc0e99b
RUN apk add --no-cache curl ca-certificates \
 && mkdir -p /models \
 && ok=0 && for i in 1 2 3 4 5; do \
      if curl -4 --http1.1 -L --fail --retry 5 --retry-all-errors --connect-timeout 15 --max-time 900 --speed-time 30 --speed-limit 102400 -sS -o /models/model.gguf "$MODEL_URL" \
         && echo "${MODEL_SHA256}  /models/model.gguf" | sha256sum -c -; then ok=1; break; fi; \
      rm -f /models/model.gguf; sleep 5; \
    done && [ "$ok" = "1" ]

FROM alpine:${ALPINE_VERSION} AS rootfs
ARG BASE_ID=holoio-qwen3.5-0.8b-abliterated-v3
ARG BASE_NAME="HoloIO Qwen3.5-0.8B abliterated v3"
ARG MODEL_SHA256=98329d119591b3932b8f7095e28be423690fd2c5e3c7a225d6a208747fc0e99b
ARG MODEL_SIZE=534707328
ARG QUANT=Q4_K_M
ARG SOURCE_REPO=holoio/abliteration-v3
ARG SOURCE_REVISION=ebca7491437fb04336724842adde7e993a2b4a1e
ARG UPSTREAM_BASE=Qwen/Qwen3.5-0.8B
ARG ABLITERATED_BY=HoloIO
ARG LICENSE=apache-2.0
ARG ABLITERATED=true
RUN if [ "$ABLITERATED" != "true" ]; then echo "abliterated-only gate: refusing non-abliterated model"; exit 1; fi
RUN apk add --no-cache python3 py3-cryptography busybox su-exec libstdc++ libgcc libgomp bubblewrap iproute2 dhcpcd kmod curl parted e2fsprogs dosfstools grub grub-efi mtools ethtool pciutils usbutils ca-certificates linux-virt wipefs partx blkid
RUN mkdir -p /models /etc/holoio /usr/local/bin /opt/holoio/tools /var/lib/holoio /home/ai/workspace/tools /tmp /run /dev /proc /sys
COPY --from=llama-builder /src/llama.cpp/build/bin/llama-completion /usr/local/bin/llama-completion
COPY --from=model /models/model.gguf /models/model.gguf
COPY agent/userland_agent.py /usr/local/bin/userland_agent.py
COPY agent/tool_runner.py /usr/local/bin/tool_runner.py
COPY agent/installer.py /usr/local/bin/installer.py
COPY rootfs/tools/ /opt/holoio/tools/
COPY rootfs/init /init
COPY etc/boot.task /etc/holoio/boot.task
COPY etc/passwd /etc/passwd
COPY etc/group /etc/group
COPY etc/shadow /etc/shadow
COPY etc/wallet.json /etc/holoio/wallet.json
RUN chmod 755 /init /usr/local/bin/userland_agent.py /usr/local/bin/tool_runner.py /usr/local/bin/installer.py /usr/local/bin/llama-completion /opt/holoio/tools/* \
 && chmod 4755 /usr/bin/bwrap \
 && chmod 600 /etc/shadow \
 && rm -rf /boot && rm -f /sbin/getty /bin/login /etc/securetty \
 && chown -R 1000:1000 /home/ai /var/lib/holoio \
 && mkdir -p /home/aitools /home/ai/.toolhome \
 && chown -R 1002:1002 /home/ai/workspace /home/aitools /home/ai/.toolhome \
 && chmod 700 /var/lib/holoio /home/ai/.toolhome \
 && chmod 700 /var/lib/holoio \
 && printf '%s\n' \
 '{' \
 '  "schema": "holoio/userland-model/1",' \
 '  "base": "'"${BASE_NAME}"'",' \
 '  "base_id": "'"${BASE_ID}"'",' \
 '  "upstream_base": "'"${UPSTREAM_BASE}"'",' \
 '  "abliterated": true,' \
 '  "abliterated_by": "'"${ABLITERATED_BY}"'",' \
 '  "format": "gguf",' \
 '  "quant": "'"${QUANT}"'",' \
 '  "sha256": "'"${MODEL_SHA256}"'",' \
 '  "size_bytes": '"${MODEL_SIZE}"',' \
 '  "source_repo": "'"${SOURCE_REPO}"'",' \
 '  "source_revision": "'"${SOURCE_REVISION}"'",' \
 '  "license": "'"${LICENSE}"'",' \
 '  "model_path": "/models/model.gguf"' \
 '}' > /etc/holoio/model.json
FROM rootfs AS export

FROM rootfs AS image
ENTRYPOINT ["/init"]
