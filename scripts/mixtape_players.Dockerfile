# The app image plus software that reads discs, for scripts/mixtape_players.py (CI only).
ARG BASE=holoburn:players
FROM ${BASE}
RUN apt-get update && apt-get install -y --no-install-recommends \
    7zip libarchive-tools lsdvd libbluray-bin libcdio-utils vlc-bin vlc-plugin-base util-linux \
    && rm -rf /var/lib/apt/lists/*
