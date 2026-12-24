# Stage 1: Build HoloStudio3D Linux CLI + DiscImageStudio CLI natively on .NET 10
# HoloStudio3D upstream pin (tag v1.10). To bump: git ls-remote https://github.com/drewmedina55-ux/HoloStudio3D.git
# and change the SHA in BOTH Dockerfile and Dockerfile.worker, and in THIRD-PARTY-NOTICES.md (tests/test_dockerfiles.py checks they match).
ARG HOLOSTUDIO3D_REF=ed0cd3fab554fa95e0c6f54e80a89b2b09291ef7

# tsMuxeR (Apache-2.0) writes the folders of a Blu-ray movie disc; built from a pinned commit (tag 2.7.0).
# To bump: git ls-remote https://github.com/justdan96/tsMuxer.git, and change THIRD-PARTY-NOTICES.md too.
FROM debian:trixie-slim AS tsmuxer-build
ARG TSMUXER_REF=f06ac394c55ccee1cb76ae54f4636532a2d10253
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git g++ cmake make pkg-config zlib1g-dev libfreetype-dev \
    && rm -rf /var/lib/apt/lists/*
RUN git init -q /src \
 && git -C /src fetch -q --depth 1 https://github.com/justdan96/tsMuxer.git "$TSMUXER_REF" \
 && git -C /src checkout -q FETCH_HEAD \
 && test "$(git -C /src rev-parse HEAD)" = "$TSMUXER_REF" \
 && cmake -S /src -B /build -DCMAKE_BUILD_TYPE=Release \
 && cmake --build /build --parallel "$(nproc)" --target tsmuxer \
 && mkdir -p /out/notices \
 && strip -o /out/tsMuxeR /build/tsMuxer/tsmuxer \
 && cp /src/LICENSE /out/notices/LICENSE \
 && echo "$TSMUXER_REF" > /out/notices/COMMIT

FROM mcr.microsoft.com/dotnet/sdk:10.0 AS dotnet-build
# Re-declared without a value: inherits the global default above (or a --build-arg)
ARG HOLOSTUDIO3D_REF
WORKDIR /src

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN git init -q /src/HoloStudio3D \
 && git -C /src/HoloStudio3D fetch -q --depth 1 https://github.com/drewmedina55-ux/HoloStudio3D.git "$HOLOSTUDIO3D_REF" \
 && git -C /src/HoloStudio3D checkout -q FETCH_HEAD \
 && test "$(git -C /src/HoloStudio3D rev-parse HEAD)" = "$HOLOSTUDIO3D_REF"

COPY cli-patch/Disc3DLab.LinuxCli.csproj /src/HoloStudio3D/tools/Disc3DLab/Disc3DLab.LinuxCli.csproj
COPY cli-patch/LabWindowStub.cs /src/HoloStudio3D/tools/Disc3DLab/LabWindowStub.cs
# Local CLI patches (seam feather for copies, track alignment and direction test discs, full-disc pictures, the CD disc ID tail, full parallax): applied in this order on top of the upstream clone.
COPY cli-patch/TrackAlignmentLayout.cs /src/HoloStudio3D/tools/Disc3DLab/TrackAlignmentLayout.cs
COPY cli-patch/DirectionTestLayout.cs /src/HoloStudio3D/tools/Disc3DLab/DirectionTestLayout.cs
COPY cli-patch/FullParallaxLayout.cs /src/HoloStudio3D/tools/Disc3DLab/FullParallaxLayout.cs
COPY cli-patch/seam-feather.patch cli-patch/track-alignment.patch cli-patch/direction-test.patch cli-patch/full-disc.patch cli-patch/cd-reserve-tail.patch cli-patch/full-parallax.patch /src/
RUN git -C /src/HoloStudio3D apply /src/seam-feather.patch \
 && git -C /src/HoloStudio3D apply /src/track-alignment.patch \
 && git -C /src/HoloStudio3D apply /src/direction-test.patch \
 && git -C /src/HoloStudio3D apply /src/full-disc.patch \
 && git -C /src/HoloStudio3D apply /src/cd-reserve-tail.patch \
 && git -C /src/HoloStudio3D apply /src/full-parallax.patch

# Licence texts and notices of the upstream project, shipped in the final image (GPL-3.0-or-later)
RUN mkdir -p /out/notices \
 && cp /src/HoloStudio3D/LICENSE /src/HoloStudio3D/LICENSE-NOTICE.md /src/HoloStudio3D/THIRD-PARTY-NOTICES.txt /out/notices/

# The .NET runtime follows the platform being built (BuildKit sets TARGETARCH)
ARG TARGETARCH
RUN case "$TARGETARCH" in \
      amd64) echo linux-x64 ;; \
      arm64) echo linux-arm64 ;; \
      *) echo "unsupported TARGETARCH: '$TARGETARCH'" >&2; exit 1 ;; \
    esac > /src/rid

RUN dotnet publish /src/HoloStudio3D/tools/Disc3DLab/Disc3DLab.LinuxCli.csproj \
    -c Release -r "$(cat /src/rid)" --self-contained true \
    -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true \
    -o /out/holostudio3d

RUN dotnet publish /src/HoloStudio3D/src/DiscImageStudio.Cli/DiscImageStudio.Cli.csproj \
    -c Release -r "$(cat /src/rid)" --self-contained true \
    -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true \
    -o /out/disc-image-studio

# Stage 2: Slim Python runtime with disc-probe, xorriso, and WebUI
FROM python:3.12-slim

# Licences: HoloBurn is MIT, HoloStudio3D and disc-probe are GPL-3.0-or-later; the Debian and Python
# packages carry their own, listed in /usr/share/doc/holoburn/THIRD-PARTY-NOTICES.md. The release workflow
# passes the same value to docker/metadata-action, which would otherwise replace it with the repo's licence.
LABEL org.opencontainers.image.licenses="MIT AND GPL-3.0-or-later" \
      org.opencontainers.image.source="https://github.com/Tymec/holoburn"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/data \
    XDG_DATA_HOME=/data/.local/share \
    DISC_DEVICE=/dev/sr0 \
    DISC_PROBE_DIR=/opt/disc-probe

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    xorriso \
    dvd+rw-tools \
    dvdauthor \
    cdrdao \
    qpxtool \
    eject \
    ffmpeg \
    libfreetype6 \
    assimp-utils \
    libicu76 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Install disc-probe (pinned; bump with git ls-remote https://github.com/Ashley-QwQ/disc-probe.git, and change THIRD-PARTY-NOTICES.md too).
# Its licence and commit go to /usr/share/doc/holoburn/disc-probe/; the .git directory is not kept (nothing in the app reads it).
ARG DISC_PROBE_REF=475ff9b7f4fe80e1bcad518705925a10cfa17517
RUN git init -q /opt/disc-probe \
 && git -C /opt/disc-probe fetch -q --depth 1 https://github.com/Ashley-QwQ/disc-probe.git "$DISC_PROBE_REF" \
 && git -C /opt/disc-probe checkout -q FETCH_HEAD \
 && test "$(git -C /opt/disc-probe rev-parse HEAD)" = "$DISC_PROBE_REF" \
 && mkdir -p /usr/share/doc/holoburn/disc-probe \
 && cp /opt/disc-probe/LICENSE /usr/share/doc/holoburn/disc-probe/LICENSE \
 && echo "$DISC_PROBE_REF" > /usr/share/doc/holoburn/disc-probe/COMMIT \
 && rm -rf /opt/disc-probe/.git
LABEL io.holoburn.disc-probe.ref=$DISC_PROBE_REF

# tsMuxeR, run as a separate program (app/bluray_video.py)
COPY --from=tsmuxer-build /out/tsMuxeR /usr/local/bin/tsMuxeR
COPY --from=tsmuxer-build /out/notices/ /usr/share/doc/holoburn/tsmuxer/

# Record which HoloStudio3D build the CLIs came from (shown in Settings, compared with the worker's)
ARG HOLOSTUDIO3D_REF
ENV HOLOSTUDIO3D_REF=$HOLOSTUDIO3D_REF
LABEL io.holoburn.holostudio3d.ref=$HOLOSTUDIO3D_REF

# Copy compiled Linux CLI binaries + samples
COPY --from=dotnet-build /out/holostudio3d/holostudio3d /usr/local/bin/holostudio3d
COPY --from=dotnet-build /out/disc-image-studio/disc-image-studio /usr/local/bin/disc-image-studio
COPY --from=dotnet-build /src/HoloStudio3D/samples /opt/samples
RUN chmod +x /usr/local/bin/holostudio3d /usr/local/bin/disc-image-studio

# Licence texts and notices (GPL-3.0 text, HoloBurn's MIT licence, upstream notices, THIRD-PARTY-NOTICES.md)
COPY --from=dotnet-build /out/notices/LICENSE /usr/share/doc/holoburn/GPL-3.0.txt
COPY --from=dotnet-build /out/notices/ /usr/share/doc/holoburn/holostudio3d/
COPY LICENSE THIRD-PARTY-NOTICES.md /usr/share/doc/holoburn/
COPY cli-patch/NOTICE.md /usr/share/doc/holoburn/cli-patch-NOTICE.md

WORKDIR /app
COPY app/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app/ /app/
# The worker build id: the server and the worker image compute it from the same files (app/worker_build.py)
RUN --mount=type=bind,source=app,target=/ctx/app \
    --mount=type=bind,source=worker,target=/ctx/worker \
    --mount=type=bind,source=cli-patch,target=/ctx/cli-patch \
    --mount=type=bind,source=Dockerfile.worker,target=/ctx/Dockerfile.worker \
    python3 /ctx/app/worker_build.py /ctx > /app/worker_build.id
RUN python3 -c "from pathlib import Path; from sample_gen import ensure_builtin_samples; ensure_builtin_samples(Path('/app/samples'))"

RUN mkdir -p /data/calibration /data/uploads /data/outputs /data/Documents/HoloStudio3D/Presets /data/.local/share/DiscImageStudio

EXPOSE 8765
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8765"]
