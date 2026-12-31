# HoloBurn installer for Windows (Windows PowerShell 5.1 and PowerShell 7). Linux and macOS: install.sh.
#
#   irm https://holoburn.com/install.ps1 | iex
#
# With options:
#   & ([scriptblock]::Create((irm https://holoburn.com/install.ps1))) -Yes -Lan
#
#   -Dir PATH   folder for HoloBurn (default: holoburn in your user folder)   HOLOBURN_DIR
#   -Port N     port to open in the browser (default: 8765)                   HOLOBURN_PORT
#   -Lan        other devices on your network can open it                     HOLOBURN_LAN=1
#   -Local      only this computer can open it (default)                      HOLOBURN_LAN=0
#   -Yes        ask nothing, take the defaults                                HOLOBURN_YES=1
#
# It needs Docker Desktop and does not install it. It makes one folder, writes docker-compose.yaml and
# .env there, downloads the image, starts HoloBurn and waits until it answers. Run it again to update.
# Your work (the "data" folder) and your settings are never deleted.
#
# Everything is inside one script block, so half a download does nothing, and "iex" leaves your
# PowerShell window and its variables alone. Keep this file plain ASCII: PowerShell 5.1 needs that.

& {
    # Native programs write progress to stderr, so errors are checked by exit code.
    $ErrorActionPreference = 'Continue'

    $compose = @'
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
'@

    function Test-Port([string]$p) {
        $n = 0
        return ($p -match '^\d{1,5}$') -and [int]::TryParse($p, [ref]$n) -and $n -ge 1 -and $n -le 65535
    }

    function Test-Busy([int]$p) {
        $client = New-Object System.Net.Sockets.TcpClient
        try { $client.Connect('127.0.0.1', $p); return $true }
        catch { return $false }
        finally { $client.Close() }
    }

    function Ask([string]$question, [string]$default) {
        if ($yes) { return $default }
        try { $reply = Read-Host "$question [$default]" }
        catch { throw 'Cannot ask questions here. Run again with -Yes.' }
        if ([string]::IsNullOrWhiteSpace($reply)) { return $default }
        return $reply.Trim().Trim('"')
    }

    function Read-Setting([string]$key) {
        if (-not (Test-Path -LiteralPath '.env')) { return '' }
        $line = Get-Content -LiteralPath '.env' -Encoding UTF8 | Where-Object { $_.StartsWith("$key=") } | Select-Object -Last 1
        if ($line) { return $line.Substring($key.Length + 1).Trim() }
        return ''
    }

    function Write-File([string]$name, [string]$text) {
        $path = Join-Path (Get-Location).ProviderPath $name
        [IO.File]::WriteAllText($path, $text.Replace("`r`n", "`n").TrimEnd("`n") + "`n")
    }

    # Changes one line of .env and keeps every other line.
    function Write-Setting([string]$key, [string]$value) {
        # Nothing to change: leave the file exactly as it is, line order included.
        if ($value -ne '' -and (Read-Setting $key) -ceq $value) { return }
        $lines = @()
        if (Test-Path -LiteralPath '.env') { $lines = @(Get-Content -LiteralPath '.env' -Encoding UTF8 | Where-Object { -not $_.StartsWith("$key=") }) }
        Write-File '.env' (($lines + "$key=$value") -join "`n")
    }

    function Get-TimeZoneName {
        if ($env:TZ) { return $env:TZ }
        $id = [TimeZoneInfo]::Local.Id
        if ($id -match '^[A-Za-z_]+/[A-Za-z0-9_+/-]+$') { return $id }
        try {  # PowerShell 7
            $iana = $null
            if ([TimeZoneInfo]::TryConvertWindowsIdToIanaId($id, [ref]$iana)) { return $iana }
        } catch { }
        try {  # Windows PowerShell 5.1
            $null = [Windows.Globalization.Calendar, Windows.Globalization, ContentType = WindowsRuntime]
            return (New-Object Windows.Globalization.Calendar).GetTimeZone()
        } catch { }
        return 'UTC'
    }

    # The container's list of compose files, when "docker compose" alone would not use the same ones (-f).
    function Get-StartedWith([string]$label, [string]$name) {
        if (-not $label -or $label -eq '<no value>') { return @() }
        $list = @($label -split ',')
        $own = (Split-Path -Leaf $list[0]) -ne $name
        foreach ($other in ($list | Select-Object -Skip 1)) {
            if ((Split-Path -Leaf $other) -notmatch '^(docker-)?compose\.override\.ya?ml$') { $own = $true }
        }
        if (-not $own -or ($list | Where-Object { -not (Test-Path -LiteralPath $_) })) { return @() }
        return $list
    }

    # True when HoloBurn answers. No proxy: this is our own machine.
    function Test-Answer([string]$uri) {
        try {
            $request = [Net.WebRequest]::Create($uri)
            $request.Proxy = $null
            $request.Timeout = 3000
            $request.GetResponse().Close()
            return $true
        }
        catch { return $false }
    }

    function Test-Docker {
        $get = 'https://docs.docker.com/desktop/setup/install/windows-install/'
        if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
            throw "Docker is not installed. Install Docker Desktop, start it, then run this again:`n  $get"
        }
        $null = docker compose version 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw "`"docker compose`" is missing. Update Docker Desktop, then run this again:`n  $get"
        }
        $null = docker version --format '{{.Server.Version}}' 2>&1
        if ($LASTEXITCODE -ne 0) {
            throw 'Docker is installed but not running. Open Docker Desktop, wait until it says it is running, then run this again.'
        }
        $type = docker info --format '{{.OSType}}' 2>$null
        if ("$type".Trim() -eq 'windows') {
            throw 'Docker is set to Windows containers. Right-click the Docker icon, choose "Switch to Linux containers", then run this again.'
        }
    }

    function Install-HoloBurn([object[]]$options) {
        $dir = $env:HOLOBURN_DIR
        $port = $env:HOLOBURN_PORT
        $lan = $env:HOLOBURN_LAN
        $yes = $env:HOLOBURN_YES -eq '1'
        for ($i = 0; $i -lt $options.Count; $i++) {
            $option = "$($options[$i])"
            if ($option -match '^--?(dir|port)$') {
                if ($i + 1 -ge $options.Count) { throw "$option needs a value" }
                $i++
                if ($option -match 'dir$') { $dir = "$($options[$i])" } else { $port = "$($options[$i])" }
            }
            elseif ($option -match '^--?lan$') { $lan = '1' }
            elseif ($option -match '^--?local$') { $lan = '0' }
            elseif ($option -match '^--?(y|yes)$') { $yes = $true }
            else { throw "unknown option: $option (use -Dir, -Port, -Lan, -Local, -Yes)" }
        }
        if ($lan -and $lan -ne '0' -and $lan -ne '1') { throw 'HOLOBURN_LAN must be 0 or 1' }
        if ($port -and -not (Test-Port $port)) { throw "not a port number: $port" }

        Write-Host 'HoloBurn installer'
        Test-Docker

        # A HoloBurn container may exist already. Then its folder is the one to update.
        $there = ''
        $null = docker container inspect holoburn 2>&1
        if ($LASTEXITCODE -eq 0) {
            $there = "$(docker container inspect --format '{{index .Config.Labels `com.docker.compose.project.working_dir`}}' holoburn 2>$null)".Trim()
            if (-not $there -or $there -eq '<no value>') {
                throw "a container named holoburn exists already and Docker Compose did not make it.`nRemove it first (its data volume stays): docker rm -f holoburn"
            }
        }

        if (-not $dir) {
            $default = Join-Path $HOME 'holoburn'
            if ($there) { $default = $there }
            $dir = Ask 'Folder for HoloBurn and your work' $default
        }
        if ($dir -eq '~') { $dir = $HOME }
        elseif ($dir -match '^~[\\/]') { $dir = Join-Path $HOME $dir.Substring(2) }
        try { $null = New-Item -ItemType Directory -Force -Path $dir -ErrorAction Stop }
        catch { throw "cannot make the folder $dir : $($_.Exception.Message)" }

        Push-Location -LiteralPath $dir
        try { Install-Here $port $lan $there }
        finally { Pop-Location }
    }

    function Install-Here([string]$port, [string]$lan, [string]$there) {
        $dir = (Get-Location).ProviderPath
        if ($there -and (Test-Path -LiteralPath $there) -and (Convert-Path -LiteralPath $there).TrimEnd('\', '/') -ne $dir.TrimEnd('\', '/')) {
            throw "HoloBurn is installed in $there already. Run this again with -Dir `"$there`",`nor remove that container first: cd `"$there`"; docker compose down"
        }

        # The same order in which Docker Compose looks for its file.
        $file = 'compose.yaml', 'compose.yml', 'docker-compose.yaml', 'docker-compose.yml' |
            Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1

        # A container started with "docker compose -f ..." is updated with the same files.
        $started = @()
        if ($there) {
            $label = "$(docker container inspect --format '{{index .Config.Labels `com.docker.compose.project.config_files`}}' holoburn 2>$null)".Trim()
            $started = @(Get-StartedWith $label "$file")
        }
        # The guide of 1.8.0 had people download only this file and start it with -f.
        if (-not $started -and -not $file -and (Test-Path -LiteralPath 'docker-compose.nodrive.yaml')) {
            $started = @(Join-Path $dir 'docker-compose.nodrive.yaml')
        }

        $managed = $true
        $names = $file
        $run = 'docker compose'
        $files = @()
        if ($started) {
            $short = @($started | ForEach-Object { if ((Split-Path -Parent $_) -eq $dir) { Split-Path -Leaf $_ } else { $_ } })
            foreach ($one in $started) { $files += '-f', $one }
            foreach ($one in $short) { $run += " -f `"$one`"" }
            $names = $short -join ' '
            $file = $names
            $managed = $false
        }
        elseif ($file -and -not (Select-String -LiteralPath $file -SimpleMatch 'Written by the HoloBurn installer' -Quiet)) {
            $managed = $false
        }
        if (-not $managed) {
            Write-Host "Found your own $names here. It stays as it is; only the image is updated."
            if ($port -or $lan) { Write-Host "Port and network options are ignored: change $names by hand." }
        }
        if ($file) {
            $services = @(docker compose @files config --services)
            if ($LASTEXITCODE -ne 0) { throw "docker compose cannot read $names. Read the message above." }
            if ($services -notcontains 'holoburn') {
                throw "there is no service named holoburn in $names, so there is nothing to update.`nName the service holoburn, or choose another folder with -Dir."
            }
        }

        $running = "$(docker compose @files ps -q holoburn 2>$null)".Trim()

        if ($managed) {
            # The published address may be quoted, or name one address of this machine (100.64.0.5:8765, [::1]:8765).
            $old = (Read-Setting 'HOLOBURN_PUBLISH').Trim('"', "'")
            $oldPort = ($old -split ':')[-1]
            $oldHost = ''
            if ($old.Contains(':')) { $oldHost = $old.Substring(0, $old.LastIndexOf(':')) }
            $oldLan = ''
            if ($old.StartsWith('127.0.0.1:')) { $oldLan = '0' }
            elseif ($old) { $oldLan = '1' }
            $askedPort = $port
            $askedLan = $lan

            if (-not $file) {
                # A new install: ask.
                if (-not $port) {
                    $default = '8765'
                    if ($oldPort) { $default = $oldPort }
                    $port = Ask 'Port' $default
                }
                while ($true) {
                    if (-not (Test-Port $port)) { $why = "$port is not a port number." }
                    elseif (-not $running -and (Test-Busy ([int]$port))) { $why = "Port $port is taken by another program." }
                    else { break }
                    if ($yes -or $askedPort) { throw "$why Choose another with -Port." }
                    Write-Host $why
                    $port = Ask 'Port' '8766'
                }
                if (-not $lan) { $lan = $oldLan }
                if (-not $lan) {
                    if (-not $yes) {
                        Write-Host 'Should other devices on your network be able to open HoloBurn?'
                        Write-Host 'It has no password until you set one in Settings.'
                    }
                    while (-not $lan) {
                        $reply = Ask 'Open to your network? (y/n)' 'n'
                        if ($reply -match '^(y|yes)$') { $lan = '1' }
                        elseif ($reply -match '^(n|no)$') { $lan = '0' }
                        else { Write-Host 'Please answer y or n.' }
                    }
                }
            }
            else {
                Write-Host 'HoloBurn is set up here already. Keeping your settings and updating.'
                if (-not $port) { $port = $oldPort }
                if (-not $port) { $port = '8765' }
            }

            # An update leaves the address alone unless you give a port or network option.
            if (-not $file -or $askedPort -or $askedLan) {
                $address = ''
                if (-not $askedLan -and $old) { $address = $oldHost }
                elseif ($lan -eq '0') { $address = '127.0.0.1' }
                if ($address) { Write-Setting 'HOLOBURN_PUBLISH' "${address}:$port" }
                else { Write-Setting 'HOLOBURN_PUBLISH' $port }
            }
            if (-not (Read-Setting 'HOLOBURN_TZ')) { Write-Setting 'HOLOBURN_TZ' (Get-TimeZoneName) }
            if (-not $file) { Write-File 'docker-compose.yaml' $compose }
        }

        Write-Host ''
        Write-Host 'Downloading HoloBurn (a few minutes the first time)...'
        docker compose @files pull holoburn
        if ($LASTEXITCODE -ne 0) { throw 'the download failed. Check your internet connection and run this again.' }
        Write-Host 'Starting...'
        docker compose @files up -d holoburn
        if ($LASTEXITCODE -ne 0) { throw 'HoloBurn did not start. Read the message above. If the port is taken, run this again with -Port.' }

        $published = "$(docker compose @files port holoburn 8765 2>$null | Select-Object -First 1)".Trim()
        $urlPort = ($published -split ':')[-1]
        if (-not (Test-Port $urlPort)) { $urlPort = $port }
        if (-not $urlPort) { $urlPort = '8765' }
        # Ask at the address HoloBurn is published on: it may be one address only.
        $ip = ''
        if ($published.Contains(':')) { $ip = $published.Substring(0, $published.LastIndexOf(':')).Trim('[', ']') }
        $everywhere = $ip -eq '' -or $ip -eq '0.0.0.0' -or $ip -eq '::'
        $reach = $ip
        if ($everywhere) { $reach = '127.0.0.1' }
        elseif ($ip.Contains(':')) { $reach = "[$ip]" }
        $shown = $reach
        if ($reach -eq '127.0.0.1') { $shown = 'localhost' }
        $url = "http://${shown}:$urlPort"

        Write-Host 'Waiting for HoloBurn to answer...'
        $limit = 90
        if ($env:HOLOBURN_WAIT) { $limit = [int]$env:HOLOBURN_WAIT }
        $ready = $false
        for ($i = 0; $i -lt $limit -and -not $ready; $i++) {
            if (Test-Answer "http://${reach}:$urlPort/healthz") { $ready = $true }
            else { Start-Sleep -Seconds 2 }
        }
        if (-not $ready) {
            docker compose @files logs --tail 30 holoburn
            throw "HoloBurn does not answer at $url yet. The log is above. Folder: $dir"
        }

        Write-Host ''
        Write-Host "HoloBurn is running: $url" -ForegroundColor Green
        if ($ip -ne '127.0.0.1' -and $ip -ne '::1') {
            if ($everywhere) { Write-Host "From other devices:  http://$([Net.Dns]::GetHostName()):$urlPort" }
            Write-Host 'It has no password until you set one in Settings > Security.'
        }
        Write-Host 'On Windows, HoloBurn makes the disc image and you burn it with another program.'
        Write-Host ''
        Write-Host "Folder:  $dir  (your work is in data)"
        Write-Host "Update:  run the installer again, or: cd `"$dir`"; $run pull holoburn; $run up -d holoburn"
        if ($managed) { Write-Host "Stop:    cd `"$dir`"; $run down" }
        else { Write-Host "Stop:    cd `"$dir`"; $run stop holoburn" }
        Write-Host 'Remove:  stop it, then delete the folder. That deletes your work too.'
    }

    try { Install-HoloBurn $args }
    catch {
        Write-Host ''
        Write-Host "Error: $($_.Exception.Message)" -ForegroundColor Red
        # Run as a file: report failure. Piped into iex, "exit" would close the window.
        if ($PSCommandPath) { exit 1 }
    }
} @args
