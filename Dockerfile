# Stage 1: Build HoloStudio3D Linux CLI + DiscImageStudio CLI natively on .NET 10
FROM mcr.microsoft.com/dotnet/sdk:10.0 AS dotnet-build
WORKDIR /src

RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 https://github.com/drewmedina55-ux/HoloStudio3D.git /src/HoloStudio3D

COPY cli-patch/Disc3DLab.LinuxCli.csproj /src/HoloStudio3D/tools/Disc3DLab/Disc3DLab.LinuxCli.csproj
COPY cli-patch/LabWindowStub.cs /src/HoloStudio3D/tools/Disc3DLab/LabWindowStub.cs
# Local CLI patches (seam feather for copies): applied on top of the upstream clone.
COPY cli-patch/seam-feather.patch /src/seam-feather.patch
RUN git -C /src/HoloStudio3D apply /src/seam-feather.patch

RUN dotnet publish /src/HoloStudio3D/tools/Disc3DLab/Disc3DLab.LinuxCli.csproj \
    -c Release -r linux-x64 --self-contained true \
    -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true \
    -o /out/holostudio3d

RUN dotnet publish /src/HoloStudio3D/src/DiscImageStudio.Cli/DiscImageStudio.Cli.csproj \
    -c Release -r linux-x64 --self-contained true \
    -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true \
    -o /out/disc-image-studio

# Stage 2: Slim Python runtime with disc-probe, xorriso, and WebUI
FROM python:3.12-slim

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
    eject \
    ffmpeg \
    assimp-utils \
    libicu76 \
    libgomp1 \
    && rm -rf /var/lib/apt/lists/*

# Install disc-probe
RUN git clone --depth 1 https://github.com/Ashley-QwQ/disc-probe.git /opt/disc-probe

# Copy compiled Linux CLI binaries + samples
COPY --from=dotnet-build /out/holostudio3d/holostudio3d /usr/local/bin/holostudio3d
COPY --from=dotnet-build /out/disc-image-studio/disc-image-studio /usr/local/bin/disc-image-studio
COPY --from=dotnet-build /src/HoloStudio3D/samples /opt/samples
RUN chmod +x /usr/local/bin/holostudio3d /usr/local/bin/disc-image-studio

WORKDIR /app
COPY app/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY app/ /app/
RUN python3 -c "from pathlib import Path; from sample_gen import ensure_builtin_samples; ensure_builtin_samples(Path('/app/samples'))"

RUN mkdir -p /data/calibration /data/uploads /data/outputs /data/Documents/HoloStudio3D/Presets /data/.local/share/DiscImageStudio

EXPOSE 8765
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8765"]
