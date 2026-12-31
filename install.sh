#!/bin/sh
# HoloBurn installer for Linux and macOS. Windows: install.ps1.
#
#   curl -fsSL https://holoburn.com/install.sh | sh
#   curl -fsSL https://holoburn.com/install.sh | sh -s -- --yes --lan
#
# It needs Docker with "docker compose" and does not install Docker. It makes one folder, writes
# docker-compose.yaml and .env there, downloads the image, starts HoloBurn and waits until it answers.
# Run it again to update. Your work (the "data" folder) and your settings are never deleted.
#
# Everything is inside functions and the last line starts it, so half a download does nothing.

usage() {
  cat <<'USAGE'
Usage: install.sh [options]

  --dir PATH     folder for HoloBurn (default: ~/holoburn)          HOLOBURN_DIR
  --port N       port to open in the browser (default: 8765)        HOLOBURN_PORT
  --lan          other devices on your network can open it          HOLOBURN_LAN=1
  --local        only this computer can open it (default)           HOLOBURN_LAN=0
  --drive PATH   Linux: disc drive to use, such as /dev/sr0         HOLOBURN_DRIVE
  --drive none   no disc drive
  -y, --yes      ask nothing, take the defaults                     HOLOBURN_YES=1
  -h, --help     show this
USAGE
}

say() { printf '%s\n' "$*"; }
fail() { printf '\nError: %s\n' "$*" >&2; exit 1; }

# ask QUESTION DEFAULT: the answer is left in $answer. With --yes it is the default.
ask() {
  answer=$2
  [ "$yes" = 1 ] && return 0
  printf '%s [%s]: ' "$1" "$2" >/dev/tty
  IFS= read -r reply <&3 || fail "no answer. Run again with --yes to take the defaults."
  [ -n "$reply" ] && answer=$reply
  return 0
}

# yes_no QUESTION y|n
yes_no() {
  while :; do
    ask "$1 (y/n)" "$2"
    case $answer in
      [Yy]|[Yy][Ee][Ss]) return 0 ;;
      [Nn]|[Nn][Oo]) return 1 ;;
    esac
    say "Please answer y or n."
  done
}

valid_port() {
  case $1 in ''|*[!0-9]*|??????*) return 1 ;; esac
  [ "$1" -ge 1 ] && [ "$1" -le 65535 ]
}

# http_answers URL: true when something answers there.
http_answers() {
  if command -v curl >/dev/null 2>&1; then
    curl --noproxy '*' -fs -o /dev/null --max-time 3 "$1" </dev/null
  elif command -v wget >/dev/null 2>&1; then
    wget -Y off -q -O /dev/null -T 3 -t 1 "$1" </dev/null
  else
    docker compose exec -T holoburn python3 -c 'import urllib.request; urllib.request.urlopen("http://127.0.0.1:8765/healthz")' </dev/null >/dev/null 2>&1
  fi
}

# port_busy N: true when a program already listens on the port. Without curl or wget it cannot tell.
port_busy() {
  if command -v curl >/dev/null 2>&1; then
    rc=0; curl --noproxy '*' -s -o /dev/null --max-time 2 "http://127.0.0.1:$1/" </dev/null || rc=$?
    [ "$rc" != 7 ]
  elif command -v wget >/dev/null 2>&1; then
    rc=0; wget -Y off -q -O /dev/null -T 2 -t 1 "http://127.0.0.1:$1/" </dev/null || rc=$?
    [ "$rc" != 4 ]
  else
    return 1
  fi
}

check_docker() {
  case $os in
    Darwin) get=https://docs.docker.com/desktop/setup/install/mac-install/ ;;
    *) get=https://docs.docker.com/engine/install/ ;;
  esac
  command -v docker >/dev/null 2>&1 || fail "Docker is not installed. Install it, then run this again:
  $get"
  docker compose version </dev/null >/dev/null 2>&1 || fail "\"docker compose\" is missing. Install the Compose plugin, then run this again:
  https://docs.docker.com/compose/install/"
  if ! out=$(docker version --format '{{.Server.Version}}' </dev/null 2>&1); then
    case $out in
      *"ermission denied"*) fail "your user may not use Docker. Add it to the docker group, log out and in, and run this again:
  https://docs.docker.com/engine/install/linux-postinstall/" ;;
      *) fail "Docker is installed but not running. Start it (Docker Desktop: open the app and wait), then run this again.
$out" ;;
    esac
  fi
}

time_zone() {
  zone=${TZ:-}
  zone=${zone#:}
  if [ -z "$zone" ]; then
    link=$(readlink /etc/localtime 2>/dev/null || true)
    case $link in *zoneinfo/*) zone=${link#*zoneinfo/} ;; esac
  fi
  if [ -z "$zone" ] && [ -r /etc/timezone ]; then zone=$(head -n 1 /etc/timezone); fi
  case $zone in ''|/*|*[!A-Za-z0-9_+/-]*) zone=UTC ;; esac
  say "$zone"
}

env_get() {
  [ -f .env ] || return 0
  sed -n "s/^$1=//p" .env | tail -n 1 | tr -d '\r'
}

# env_set KEY VALUE: changes that line of .env and keeps every other line.
env_set() {
  [ -f .env ] || : >.env
  # Nothing to change: leave the file exactly as it is, line order included.
  if grep -q "^$1=" .env && [ "$(env_get "$1")" = "$2" ]; then return 0; fi
  { grep -v "^$1=" .env || true; printf '%s=%s\n' "$1" "$2"; } >.env.new
  cat .env.new >.env
  rm -f .env.new
}

write_compose() {
  cat >docker-compose.yaml <<'COMPOSE'
# Written by the HoloBurn installer. It never overwrites this file, so you can edit it.
# Port, time zone and drive are in .env next to it.
services:
  holoburn:
    image: ghcr.io/tymec/holoburn:latest
    container_name: holoburn
    restart: unless-stopped
    mem_limit: 1536m
    memswap_limit: 1536m  # disable container swap so OOM kills cleanly instead of livelocking the host
    cpus: 1.5
    pids_limit: 512
    logging:  # keep at most 30 MB of container log
      driver: json-file
      options:
        max-size: "10m"
        max-file: "3"
    ports:
      - "${HOLOBURN_PUBLISH:-8765}:8765"  # 127.0.0.1:8765 keeps it to this computer
    volumes:
      - ./data:/data
    environment:
      TZ: ${HOLOBURN_TZ:-UTC}
      # Do you open HoloBurn at a name of your own (not an IP address, "nas" or "nas.local") without a site password?
      # Then name it here. Separate several with commas.
      # HOLOBURN_ALLOWED_HOSTS: holoburn.example.org
      # Which render worker image the setup snippet names. Empty: this release. "edge": the newest build of main.
      HOLOBURN_WORKER_TAG: ${HOLOBURN_WORKER_TAG:-}
COMPOSE
}

DRIVE_MARK="# Disc drive, written by the HoloBurn installer."

write_drive() {
  cat >docker-compose.override.yaml <<DRIVE
$DRIVE_MARK The drive is HOLOBURN_DRIVE in .env.
# The container will not start if the drive is missing. Without a drive: run the installer with --drive none.
services:
  holoburn:
    devices:
      - "\${HOLOBURN_DRIVE:-/dev/sr0}:\${HOLOBURN_DRIVE:-/dev/sr0}"
      # Uncomment and match your burner's generic SCSI node (check with \`lsscsi -g\`) if required by disc-probe:
      # - /dev/sg1:/dev/sg1
    cap_add:
      - SYS_NICE
    environment:
      DISC_DEVICE: \${HOLOBURN_DRIVE:-/dev/sr0}
DRIVE
}

our_drive_file() {
  [ -f docker-compose.override.yaml ] && grep -qF "$DRIVE_MARK" docker-compose.override.yaml
}

# started_with FILES NAME: FILES is the container's list of compose files, NAME the file "docker compose" picks in
# this folder. Prints the list when "docker compose" alone would not use the same files (docker compose -f).
started_with() (
  case $1 in ''|'<no value>') exit 0 ;; esac
  IFS=,
  set -f
  own=
  first=1
  for f in $1; do
    name=${f##*/}
    if [ "$first" = 1 ]; then
      [ "$name" = "$2" ] || own=1
      first=0
    else
      case $name in compose.override.y*ml|docker-compose.override.y*ml) ;; *) own=1 ;; esac
    fi
  done
  [ -n "$own" ] || exit 0
  for f in $1; do [ -f "$f" ] || exit 0; done
  printf '%s' "$1"
)

# "docker compose" with -f for every file in $files (commas between them).
dc() (
  n=$#
  IFS=,
  set -f
  for f in ${files:-}; do set -- "$@" -f "$f"; done
  while [ "$n" -gt 0 ]; do
    set -- "$@" "$1"
    shift
    n=$((n - 1))
  done
  exec docker compose "$@"
)

# Sets $drive to a device path or "none".
choose_drive() {
  [ "$os" = Linux ] || { drive=none; return 0; }
  found=
  for d in "${HOLOBURN_DEV_DIR:-/dev}"/sr[0-9]*; do
    if [ -e "$d" ]; then found="$found $d"; fi
  done
  found=${found# }
  first=${found%% *}
  case $(docker info --format '{{.OperatingSystem}}' </dev/null 2>/dev/null || true) in
    *"Docker Desktop"*)
      [ -z "$first" ] || say "Docker Desktop cannot reach a disc drive. Use Docker Engine if you want to burn from HoloBurn."
      drive=none; return 0 ;;
  esac
  if [ -z "$first" ]; then
    say "No disc drive found. You can still make discs. To add a drive later, run this again with --drive /dev/sr0."
    drive=none
  elif [ "$found" = "$first" ]; then
    if yes_no "Use the disc drive $first to burn and calibrate?" y; then drive=$first; else drive=none; fi
  else
    say "Disc drives found: $found"
    while :; do
      ask "Which drive should HoloBurn use? (a path, or none)" "$first"
      drive=$answer
      if [ "$drive" = none ] || [ -e "$drive" ]; then return 0; fi
      say "$drive does not exist."
    done
  fi
}

main() {
  set -eu

  dir=${HOLOBURN_DIR:-}
  port=${HOLOBURN_PORT:-}
  lan=${HOLOBURN_LAN:-}
  drive=${HOLOBURN_DRIVE:-}
  yes=${HOLOBURN_YES:-0}
  while [ $# -gt 0 ]; do
    case $1 in
      --dir|--port|--drive)
        [ $# -ge 2 ] || fail "$1 needs a value"
        case $1 in --dir) dir=$2 ;; --port) port=$2 ;; --drive) drive=$2 ;; esac
        shift ;;
      --lan) lan=1 ;;
      --local) lan=0 ;;
      -y|--yes) yes=1 ;;
      -h|--help) usage; return 0 ;;
      *) usage >&2; fail "unknown option: $1" ;;
    esac
    shift
  done
  case $lan in ''|0|1) ;; *) fail "HOLOBURN_LAN must be 0 or 1" ;; esac
  [ -z "$port" ] || valid_port "$port" || fail "not a port number: $port"

  os=$(uname -s)
  case $os in
    Linux|Darwin) ;;
    MINGW*|MSYS*|CYGWIN*) fail "on Windows, run this in PowerShell instead:
  irm https://holoburn.com/install.ps1 | iex" ;;
    *) fail "this installer runs on Linux and macOS, not on $os" ;;
  esac

  say "HoloBurn installer"
  check_docker

  # Piped into sh, stdin is the script itself, so the answers come from the terminal.
  if [ "$yes" != 1 ]; then
    (exec </dev/tty) 2>/dev/null || fail "there is no terminal to ask questions on. Run again with --yes (see --help)."
    exec 3</dev/tty
  fi

  # A HoloBurn container may exist already. Then its folder is the one to update.
  there=
  if docker container inspect holoburn </dev/null >/dev/null 2>&1; then
    there=$(docker container inspect --format '{{index .Config.Labels `com.docker.compose.project.working_dir`}}' holoburn </dev/null 2>/dev/null || true)
    case $there in
      ''|'<no value>') fail "a container named holoburn exists already and Docker Compose did not make it.
Remove it first (its data volume stays): docker rm -f holoburn" ;;
    esac
  fi

  if [ -z "$dir" ]; then
    ask "Folder for HoloBurn and your work" "${there:-$HOME/holoburn}"
    dir=$answer
  fi
  case $dir in
    "~") dir=$HOME ;;
    "~/"*) dir=$HOME/${dir#??} ;;
  esac
  mkdir -p "$dir" || fail "cannot make the folder $dir"
  cd "$dir" || fail "cannot open the folder $dir"
  dir=$(pwd -P)
  if [ -n "$there" ] && [ -d "$there" ] && [ "$(cd "$there" && pwd -P)" != "$dir" ]; then
    fail "HoloBurn is installed in $there already. Run this again with --dir \"$there\",
or remove that container first: cd \"$there\" && docker compose down"
  fi
  [ -w . ] || fail "you cannot write to $dir"

  # The same order in which Docker Compose looks for its file.
  compose=
  for f in compose.yaml compose.yml docker-compose.yaml docker-compose.yml; do
    if [ -f "$f" ]; then compose=$f; break; fi
  done

  # A container started with "docker compose -f ..." is updated with the same files.
  files=
  if [ -n "$there" ]; then
    label=$(docker container inspect --format '{{index .Config.Labels `com.docker.compose.project.config_files`}}' holoburn </dev/null 2>/dev/null || true)
    files=$(started_with "$label" "$compose")
  fi
  # The guide of 1.8.0 had people download only this file and start it with -f.
  if [ -z "$files$compose" ] && [ -f docker-compose.nodrive.yaml ]; then files=$dir/docker-compose.nodrive.yaml; fi

  managed=1
  names=$compose
  run="docker compose"
  if [ -n "$files" ]; then
    names=
    old_ifs=$IFS
    IFS=,
    set -f
    for f in $files; do
      names="$names ${f#"$dir/"}"
      run="$run -f \"${f#"$dir/"}\""
    done
    set +f
    IFS=$old_ifs
    names=${names# }
    compose=$names
    managed=0
  elif [ -n "$compose" ] && ! grep -q "Written by the HoloBurn installer" "$compose"; then
    managed=0
  fi
  if [ "$managed" = 0 ]; then
    say "Found your own $names here. It stays as it is; only the image is updated."
    [ -z "$port$lan$drive" ] || say "Port, network and drive options are ignored: change $names by hand."
  fi
  if [ -n "$compose" ]; then
    services=$(dc config --services </dev/null) || fail "docker compose cannot read $names. Read the message above."
    printf '%s\n' "$services" | grep -qx holoburn || fail "there is no service named holoburn in $names, so there is nothing to update.
Name the service holoburn, or choose another folder with --dir."
  fi

  running=$(dc ps -q holoburn </dev/null 2>/dev/null || true)

  if [ "$managed" = 1 ]; then
    # The published address may be quoted, or name one address of this machine (100.64.0.5:8765, [::1]:8765).
    old=$(env_get HOLOBURN_PUBLISH | tr -d "\"'")
    old_port=${old##*:}
    case $old in *:*) old_host=${old%:*} ;; *) old_host= ;; esac
    case $old in
      '') old_lan= ;;
      127.0.0.1:*) old_lan=0 ;;
      *) old_lan=1 ;;
    esac
    asked_port=$port
    asked_lan=$lan

    if [ -z "$compose" ]; then
      # A new install: ask.
      if [ -z "$port" ]; then ask "Port" "${old_port:-8765}"; port=$answer; fi
      while :; do
        if ! valid_port "$port"; then why="$port is not a port number."
        elif [ -z "$running" ] && port_busy "$port"; then why="Port $port is taken by another program."
        else break; fi
        if [ "$yes" = 1 ] || [ -n "$asked_port" ]; then fail "$why Choose another with --port."; fi
        say "$why"
        ask "Port" 8766; port=$answer
      done
      if [ -z "$lan" ]; then
        lan=$old_lan
        if [ -z "$lan" ]; then
          if [ "$yes" != 1 ]; then
            say "Should other devices on your network be able to open HoloBurn? Say y on a server or NAS."
            say "It has no password until you set one in Settings."
          fi
          if yes_no "Open to your network?" n; then lan=1; else lan=0; fi
        fi
      fi
      if [ -z "$drive" ]; then
        drive=$(env_get HOLOBURN_DRIVE)
        [ -n "$drive" ] || choose_drive
      fi
    else
      say "HoloBurn is set up here already. Keeping your settings and updating."
      port=${port:-${old_port:-8765}}
    fi

    if [ -n "$drive" ] && [ "$drive" != none ]; then
      [ "$os" = Linux ] || fail "a disc drive can only be used on Linux"
      [ -e "$drive" ] || fail "there is no drive at $drive"
      case $drive in *[!A-Za-z0-9_./-]*) fail "unusual drive path: $drive" ;; esac
      if [ -f docker-compose.override.yaml ] && ! our_drive_file; then
        say "You have your own docker-compose.override.yaml, so the drive is not added. Put it in there by hand."
      else
        write_drive
        env_set HOLOBURN_DRIVE "$drive"
      fi
    elif [ "$drive" = none ] && our_drive_file; then
      rm -f docker-compose.override.yaml
      env_set HOLOBURN_DRIVE none
    fi

    # An update leaves the address alone unless you give a port or network option.
    if [ -z "$compose" ] || [ -n "$asked_port$asked_lan" ]; then
      if [ -z "$asked_lan" ] && [ -n "$old" ]; then host=$old_host
      elif [ "$lan" = 0 ]; then host=127.0.0.1
      else host=
      fi
      env_set HOLOBURN_PUBLISH "${host:+$host:}$port"
    fi
    [ -n "$(env_get HOLOBURN_TZ)" ] || env_set HOLOBURN_TZ "$(time_zone)"
    [ -n "$compose" ] || write_compose
    # Variables of this shell would win over .env, and .env is what the next "docker compose up" reads.
    unset HOLOBURN_DRIVE
  fi

  say ""
  say "Downloading HoloBurn (a few minutes the first time)..."
  dc pull holoburn </dev/null || fail "the download failed. Check your internet connection and run this again."
  say "Starting..."
  dc up -d holoburn </dev/null || fail "HoloBurn did not start. Read the message above.
If the port is taken, run this again with --port. If it is the drive, use --drive none."

  published=$(dc port holoburn 8765 </dev/null 2>/dev/null | head -n 1 || true)
  host_ip=${published%:*}
  url_port=${published##*:}
  valid_port "$url_port" || url_port=${port:-8765}
  # Ask at the address HoloBurn is published on: it may be one address only.
  host_ip=${host_ip#\[}
  host_ip=${host_ip%\]}
  case $host_ip in
    ''|0.0.0.0|::) reach=127.0.0.1; shown=localhost ;;
    127.0.0.1) reach=127.0.0.1; shown=localhost ;;
    *:*) reach="[$host_ip]"; shown=$reach ;;
    *) reach=$host_ip; shown=$host_ip ;;
  esac
  url=http://$shown:$url_port

  say "Waiting for HoloBurn to answer..."
  tries=0
  until http_answers "http://$reach:$url_port/healthz"; do
    tries=$((tries + 1))
    if [ "$tries" -ge "${HOLOBURN_WAIT:-90}" ]; then
      dc logs --tail 30 holoburn </dev/null >&2 || true
      fail "HoloBurn does not answer at $url yet. The log is above. Folder: $dir"
    fi
    sleep 2
  done

  say ""
  say "HoloBurn is running: $url"
  case $host_ip in
    127.0.0.1|::1) ;;
    *)
      case $host_ip in
        ''|0.0.0.0|::)
          addr=
          if [ "$os" = Darwin ]; then
            addr=$(ipconfig getifaddr en0 2>/dev/null || true)
          else
            addr=$(hostname -I 2>/dev/null | awk '{print $1}' || true)
          fi
          [ -z "$addr" ] || say "From other devices:  http://$addr:$url_port" ;;
      esac
      say "It has no password until you set one in Settings > Security." ;;
  esac
  [ "$os" != Darwin ] || say "On macOS, HoloBurn makes the disc image and you burn it with another program."
  say ""
  say "Folder:  $dir  (your work is in data/)"
  say "Update:  run the installer again, or: cd \"$dir\" && $run pull holoburn && $run up -d holoburn"
  if [ "$managed" = 1 ]; then say "Stop:    cd \"$dir\" && $run down"; else say "Stop:    cd \"$dir\" && $run stop holoburn"; fi
  say "Remove:  stop it, then delete the folder. That deletes your work too."
}

main "$@"
