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
ARG MODEL_URL=https://huggingface.co/mradermacher/Qwen3.5-0.8B-abliterated-GGUF/resolve/c6e6487a2beee3a7aac559528a20fa88dbc8aa2e/Qwen3.5-0.8B-abliterated.Q4_K_M.gguf
ARG MODEL_SHA256=9d1fb8d52e9be4e3c59188a38c14ff2d3d5e0a5790ac26207fbf9eda815a1be9
RUN apk add --no-cache curl ca-certificates \
 && mkdir -p /models \
 && curl -L --fail --retry 3 -sS -o /models/model.gguf "$MODEL_URL" \
 && echo "${MODEL_SHA256}  /models/model.gguf" | sha256sum -c -

FROM alpine:${ALPINE_VERSION} AS rootfs
ARG BASE_ID=qwen3.5-0.8b-abliterated
ARG BASE_NAME="Qwen3.5-0.8B abliterated"
ARG MODEL_SHA256=9d1fb8d52e9be4e3c59188a38c14ff2d3d5e0a5790ac26207fbf9eda815a1be9
ARG MODEL_SIZE=527503776
ARG QUANT=Q4_K_M
ARG SOURCE_REPO=mradermacher/Qwen3.5-0.8B-abliterated-GGUF
ARG SOURCE_REVISION=c6e6487a2beee3a7aac559528a20fa88dbc8aa2e
ARG LICENSE=apache-2.0
ARG ABLITERATED=true
RUN if [ "$ABLITERATED" != "true" ]; then echo "abliterated-only gate: refusing non-abliterated model"; exit 1; fi
RUN apk add --no-cache python3 py3-cryptography busybox su-exec libstdc++ libgcc libgomp bubblewrap iproute2 dhcpcd kmod curl parted e2fsprogs dosfstools grub grub-efi mtools ethtool pciutils usbutils ca-certificates linux-virt
RUN mkdir -p /models /etc/holoio /usr/local/bin /var/lib/holoio /home/ai/workspace /tmp /run /dev /proc /sys
COPY --from=llama-builder /src/llama.cpp/build/bin/llama-completion /usr/local/bin/llama-completion
COPY --from=model /models/model.gguf /models/model.gguf
COPY agent/userland_agent.py /usr/local/bin/userland_agent.py
COPY agent/tool_runner.py /usr/local/bin/tool_runner.py
COPY agent/installer.py /usr/local/bin/installer.py
COPY rootfs/init /init
COPY etc/boot.task /etc/holoio/boot.task
COPY etc/passwd /etc/passwd
COPY etc/group /etc/group
COPY etc/shadow /etc/shadow
RUN chmod 755 /init /usr/local/bin/userland_agent.py /usr/local/bin/tool_runner.py /usr/local/bin/installer.py /usr/local/bin/llama-completion \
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
 '  "abliterated": true,' \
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
