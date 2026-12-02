FROM restic/restic:0.20.0@sha256:93999df80d4ac6cb148e82d2ef1fe6a81996f17ff535e772723538211b31555a AS certificates
FROM ubuntu:26.04@sha256:2431ef40ba297198424288808116592542a461063c4abe97e2bbe048582b8d49
COPY --from=certificates --chmod=0644 /etc/ssl/certs/ca-certificates.crt /tmp/ubuntu-snapshot-ca.crt

# Snapshot repositories keep rebuilds independent of GitHub and package churn.
ARG UBUNTU_SNAPSHOT=20261030T000000Z
ARG NODE_VERSION=24.21.0
ARG SDL_URL=https://codeload.github.com/libsdl-org/SDL/tar.gz/7f3ae3d57459e59943a4ecfefc8f6277ec6bf540
ENV DEBIAN_FRONTEND=noninteractive
SHELL ["/bin/bash", "-euxo", "pipefail", "-c"]
RUN sed -i -E "s@https?://(archive|security).ubuntu.com/ubuntu/?@https://snapshot.ubuntu.com/ubuntu/${UBUNTU_SNAPSHOT}/@g" /etc/apt/sources.list.d/ubuntu.sources \
    && printf '%s\n' 'Acquire::https::snapshot.ubuntu.com::CAInfo "/tmp/ubuntu-snapshot-ca.crt";' > /etc/apt/apt.conf.d/99snapshot-tls \
    && apt-get -o APT::Update::Error-Mode=any update \
    && apt-get install -y --no-install-recommends \
       ca-certificates curl xz-utils bash coreutils tar git git-lfs openssh-client \
       python3 python3-venv build-essential clang-18 libclang-rt-18-dev \
       cmake ninja-build pkg-config jq zip unzip file \
       libsdl2-dev libwayland-dev wayland-protocols libxkbcommon-dev libdecor-0-dev \
       libegl-dev libgles-dev libgbm-dev libx11-dev libxext-dev libxrandr-dev \
       libxcursor-dev libxfixes-dev libxi-dev libxss-dev libgl-dev \
       libgl1-mesa-dri mesa-utils xvfb xauth \
    && ln -s /usr/bin/clang-18 /usr/local/bin/clang \
    && ln -s /usr/bin/clang++-18 /usr/local/bin/clang++ \
    && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/node-v${NODE_VERSION}-linux-x64.tar.xz" -o /tmp/node.tar.xz \
    && curl -fsSL "https://nodejs.org/dist/v${NODE_VERSION}/SHASUMS256.txt" -o /tmp/node-sums \
    && expected="$(awk -v name="node-v${NODE_VERSION}-linux-x64.tar.xz" '$2 == name {print $1}' /tmp/node-sums)" \
    && test "${#expected}" = 64 \
    && echo "$expected  /tmp/node.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/node.tar.xz -C /usr/local --strip-components=1 \
    && dpkg-query -W > /usr/local/share/toolchain-packages.txt \
    && mkdir -p /opt/dependencies/sdl3 \
    && curl -fsSL "$SDL_URL" -o /opt/dependencies/sdl3.tar.gz \
    && echo '7a8347c770b90b33daac2352858ca03f9c9a2ccc8ce711054870361d1a6b32e5  /opt/dependencies/sdl3.tar.gz' | sha256sum -c - \
    && tar -xzf /opt/dependencies/sdl3.tar.gz -C /opt/dependencies/sdl3 --strip-components=1 \
    && rm /etc/apt/apt.conf.d/99snapshot-tls /tmp/ubuntu-snapshot-ca.crt \
    && rm -rf /var/lib/apt/lists/* /tmp/node* \
    && mkdir -p /workspace /home/ubuntu \
    && chown -R 1000:1000 /workspace /home/ubuntu

# Builds have no sudo, service account token, Docker socket or host mounts.
USER 1000:1000
COPY recovery-toolchain.cmake /opt/recovery-toolchain.cmake
ENV HOME=/home/ubuntu LIBGL_ALWAYS_SOFTWARE=1 CMAKE_TOOLCHAIN_FILE=/opt/recovery-toolchain.cmake
WORKDIR /workspace
CMD ["bash"]
