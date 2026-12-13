<#
AgentBox setup for a new PC, started by SETUP.bat from the extracted AgentBox_Clean folder.

Unblocks the downloaded files, prepares the chosen tunnel (installs Tailscale and opens its sign-in and
Funnel approval pages, or asks for an ngrok token), downloads Chromium for the browser tools, installs the
Blender MCP add-on with the AgentBox transport fix, creates shortcuts and opens AgentBox. The first-launch
window still asks for the workspace: this script only pre-selects the tunnel.

Every step can be repeated: finished parts are detected and skipped. Saved as UTF-8 with BOM so that
Windows PowerShell 5.1 reads the Russian messages.

  -Tunnel tailscale|cloudflare|ngrok|none   skip the question
  -SkipBrowser -SkipBlender -NoShortcuts -NoLaunch -Unattended (no questions, defaults, no final pause)
#>
param(
  [ValidateSet('', 'tailscale', 'cloudflare', 'ngrok', 'none')][string]$Tunnel = '',
  [switch]$SkipBrowser,
  [switch]$SkipBlender,
  [switch]$NoShortcuts,
  [switch]$NoLaunch,
  [switch]$Unattended
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$app = Join-Path $root 'AgentBox.exe'
$backend = Join-Path $root 'resources\backend\AgentBoxServer.exe'
$data = Join-Path $root 'data'
$configPath = Join-Path $data 'config.json'
$temp = Join-Path $env:TEMP 'AgentBoxSetup'
$results = New-Object System.Collections.ArrayList
$Host.UI.RawUI.WindowTitle = 'Установка AgentBox'

function Title([string]$text) { Write-Host ''; Write-Host "=== $text ===" -ForegroundColor Cyan }
function Info([string]$text) { Write-Host "  $text" }
function Good([string]$text) { Write-Host "  [OK] $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "  [!] $text" -ForegroundColor Yellow }
function Result([string]$name, [bool]$ok, [string]$text) { [void]$results.Add([pscustomobject]@{ Name = $name; Ok = $ok; Text = $text }) }

# Enter keeps the default. On the Russian layout the Y key types "н", which reads as "нет" here.
function Ask([string]$question, [bool]$default) {
  if ($Unattended) { return $default }
  $hint = if ($default) { '[Enter = да, н = нет]' } else { '[Enter = нет, д = да]' }
  $answer = (Read-Host "  $question $hint").Trim().ToLower()
  if (-not $answer) { return $default }
  if ($answer -in 'д', 'да', 'y', 'yes', 'l', '1') { return $true }
  return $false
}
function Open-Page([string]$url) { try { Start-Process $url } catch { Warn "Откройте вручную: $url" } }

# Start-Process joins arguments without quoting, so callers quote paths themselves.
function Run([string]$file, [string]$arguments, [string]$stdout = '', [string]$stdin = '') {
  $options = @{ FilePath = $file; ArgumentList = $arguments; NoNewWindow = $true; PassThru = $true }
  if ($stdout) { $options.RedirectStandardOutput = $stdout; $options.RedirectStandardError = "$stdout.err" }
  if ($stdin) { $options.RedirectStandardInput = $stdin }
  $process = Start-Process @options
  $null = $process.Handle  # keeps ExitCode available after the wait in Windows PowerShell 5.1
  $process.WaitForExit()
  return $process.ExitCode
}
# A long-running CLI in a hidden window with its output in a file that can be read while it runs.
function Start-Logged([string]$file, [string]$arguments, [string]$log) {
  Remove-Item $log -ErrorAction SilentlyContinue
  Start-Process cmd.exe -ArgumentList "/d /c `"`"$file`" $arguments > `"$log`" 2>&1`"" -WindowStyle Hidden -PassThru
}
# The writer keeps the file open: File.ReadAllText would be refused, so share ReadWrite explicitly.
function Read-Log([string]$log) {
  try {
    $stream = New-Object IO.FileStream($log, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::ReadWrite)
    try { (New-Object IO.StreamReader($stream, [Text.Encoding]::UTF8)).ReadToEnd() } finally { $stream.Dispose() }
  } catch { '' }
}
function Stop-Tree([int]$id) {
  Get-CimInstance Win32_Process -Filter "ParentProcessId=$id" -ErrorAction SilentlyContinue | ForEach-Object { Stop-Tree ([int]$_.ProcessId) }
  Stop-Process -Id $id -Force -ErrorAction SilentlyContinue
}
function Download([string]$url, [string]$file) {
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  Remove-Item $file -ErrorAction SilentlyContinue
  try { Start-BitsTransfer -Source $url -Destination $file -DisplayName 'AgentBox' -Description $url -ErrorAction Stop }
  catch { Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing }
  if (-not (Test-Path $file) -or (Get-Item $file).Length -eq 0) { throw "не удалось скачать $url" }
}

function Read-Config {
  if (Test-Path $configPath) { return Get-Content $configPath -Raw -Encoding UTF8 | ConvertFrom-Json }
  return $null
}
# Python's json reader rejects a BOM, so the file is written as UTF-8 without one.
function Save-Config([hashtable]$values) {
  $config = Read-Config
  if (-not $config) {
    $bytes = New-Object byte[] 32; [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    $token = 'mcp_sec_' + ([Convert]::ToBase64String($bytes).TrimEnd('=').Replace('+', '-').Replace('/', '_'))
    $config = [pscustomobject]@{ version = 3; setup_complete = $false; workspace = (Join-Path $root 'Workspace'); bearer_token = $token }
    New-Item -ItemType Directory -Force (Join-Path $root 'Workspace') | Out-Null
  }
  foreach ($key in $values.Keys) { $config | Add-Member -NotePropertyName $key -NotePropertyValue $values[$key] -Force }
  New-Item -ItemType Directory -Force $data | Out-Null
  [IO.File]::WriteAllText($configPath, ($config | ConvertTo-Json -Depth 10), (New-Object Text.UTF8Encoding $false))
}
function Config-Port { $config = Read-Config; if ($config -and $config.port) { [int]$config.port } else { 8765 } }

# ---------------------------------------------------------------- checks
function Step-Checks {
  Title 'Проверка папки'
  if (-not (Test-Path $app) -or -not (Test-Path $backend)) {
    throw 'Не найдены файлы программы. Распакуйте весь архив AgentBox_Clean.zip и запустите SETUP.bat из распакованной папки.'
  }
  if ($root -like "$env:TEMP*" -or $root -match '\\AppData\\Local\\Temp\\') {
    throw 'Похоже, SETUP.bat открыт прямо из архива. Нажмите на архив правой кнопкой → «Извлечь всё», затем запустите SETUP.bat из новой папки.'
  }
  # The owner's reference copy next to AgentBox_App must stay without data, so it is never set up in place.
  if ((Test-Path (Join-Path (Split-Path -Parent $root) 'AgentBox_App')) -and (Test-Path (Join-Path (Split-Path -Parent $root) 'source\build_electron.py'))) {
    throw 'Это эталонная чистая копия рядом с исходниками. Распакуйте AgentBox_Clean.zip в другую папку и запустите установку там.'
  }
  if (-not [Environment]::Is64BitOperatingSystem) { throw 'AgentBox работает только на 64-битной Windows 10 или 11.' }
  $running = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase) }
  if ($running) { throw 'AgentBox из этой папки уже открыт. Закройте его и запустите SETUP.bat снова.' }
  Info "Папка программы: $root"
  # Files from a downloaded zip carry the internet mark: SmartScreen would stop AgentBox.exe and its DLLs.
  Get-ChildItem $root -Recurse -File -Force | Unblock-File -ErrorAction SilentlyContinue
  Good 'Файлы разблокированы (без предупреждений SmartScreen)'
  New-Item -ItemType Directory -Force $temp, (Join-Path $data 'logs') | Out-Null
}

# ---------------------------------------------------------------- tunnel
function Choose-Tunnel {
  if ($Tunnel) { return $Tunnel }
  $current = (Read-Config).tunnel
  Title 'Внешнее подключение (для Claude в облаке)'
  Info '1 — Tailscale Funnel: постоянная бесплатная ссылка. Нужен вход в аккаунт (Google, Microsoft, GitHub…). Рекомендуется.'
  Info '2 — Cloudflare: без аккаунта и установки, но ссылка меняется при каждом запуске.'
  Info '3 — ngrok: нужен свой токен ngrok (бесплатный аккаунт, лимит трафика).'
  Info '4 — Только локально: без внешней ссылки.'
  if ($current) { Info "Сейчас выбрано: $current" }
  if ($Unattended) { return 'tailscale' }
  $answer = (Read-Host '  Ваш выбор [Enter = 1]').Trim()
  switch ($answer) { '2' { 'cloudflare' } '3' { 'ngrok' } '4' { 'none' } default { 'tailscale' } }
}

function Find-Tailscale {
  $command = Get-Command tailscale.exe -ErrorAction SilentlyContinue
  if ($command) { return $command.Source }
  $default = Join-Path $env:ProgramFiles 'Tailscale\tailscale.exe'
  if (Test-Path $default) { return $default }
  return $null
}
function Tailscale-State([string]$binary) {
  $log = Join-Path $temp 'ts-status.json'
  try {
    [void](Run $binary 'status --json' $log)
    $status = (Read-Log $log) | ConvertFrom-Json
    return [pscustomobject]@{ State = "$($status.BackendState)"; Host = ("$($status.Self.DNSName)").TrimEnd('.').ToLower() }
  } catch { return [pscustomobject]@{ State = ''; Host = '' } }
}

function Setup-Tailscale {
  Title 'Tailscale'
  $binary = Find-Tailscale
  if (-not $binary) {
    $arch = if ($env:PROCESSOR_ARCHITECTURE -eq 'ARM64') { 'arm64' } else { 'amd64' }
    $msi = Join-Path $temp "tailscale-$arch.msi"
    Info 'Скачиваю установщик Tailscale…'
    Download "https://pkgs.tailscale.com/stable/tailscale-setup-latest-$arch.msi" $msi
    Info 'Устанавливаю. Windows спросит разрешение администратора — нажмите «Да».'
    try { $process = Start-Process msiexec.exe -ArgumentList "/i `"$msi`" /passive /norestart" -Verb RunAs -PassThru -Wait }
    catch { throw 'установка Tailscale отменена (нужно разрешение администратора)' }
    if ($process.ExitCode -notin 0, 3010) { throw "установщик Tailscale завершился с кодом $($process.ExitCode)" }
    $binary = Find-Tailscale
    if (-not $binary) { throw 'Tailscale установлен, но tailscale.exe не найден' }
    Good 'Tailscale установлен'
  } else { Good "Tailscale уже установлен" }

  # The service needs a few seconds after installation before the CLI answers.
  $deadline = (Get-Date).AddSeconds(60)
  do { $status = Tailscale-State $binary; if ($status.State) { break }; Start-Sleep -Seconds 2 } while ((Get-Date) -lt $deadline)
  if (-not $status.State) { throw 'служба Tailscale не отвечает. Перезагрузите ПК и запустите SETUP.bat снова' }

  if ($status.State -ne 'Running') {
    Info 'Нужен вход в Tailscale. Сейчас откроется браузер: войдите (Google, Microsoft, GitHub, Apple или почта)'
    Info 'и подтвердите это устройство. Новый аккаунт создаётся там же, бесплатно.'
    $log = Join-Path $temp 'ts-up.log'
    $up = Start-Logged $binary 'up' $log
    $opened = $false
    $deadline = (Get-Date).AddMinutes(15)
    try {
      while ((Get-Date) -lt $deadline) {
        Start-Sleep -Seconds 2
        $link = [regex]::Match((Read-Log $log), 'https://login\.tailscale\.com/\S+')
        if ($link.Success -and -not $opened) { Open-Page $link.Value; Info "Если браузер не открылся: $($link.Value)"; $opened = $true }
        $status = Tailscale-State $binary
        if ($status.State -eq 'Running') { break }
        if ($up.HasExited -and -not $opened -and $status.State -ne 'Running') {
          $text = (Read-Log $log).Trim()
          throw "tailscale up завершился: $text"
        }
        Write-Host '.' -NoNewline
      }
    } finally { Write-Host ''; if (-not $up.HasExited) { Stop-Tree $up.Id } }
    if ($status.State -ne 'Running') { throw 'вход в Tailscale не завершён за 15 минут. Запустите SETUP.bat снова' }
  }
  Good "Tailscale подключён: $($status.Host)"

  # The first Funnel use on a tailnet waits for the owner to allow Funnel and HTTPS on a login.tailscale.com page.
  # Doing it here means the first server start in AgentBox works without that pause.
  $port = Config-Port
  $busy = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.Name -like 'tailscale*' -and $_.CommandLine -match '\sfunnel\s' }
  if ($busy) { Good 'Funnel уже работает на этом ПК'; return "https://$($status.Host)" }
  Info 'Проверяю Funnel (публичную ссылку)…'
  $log = Join-Path $temp 'ts-funnel.log'
  $funnel = Start-Logged $binary "funnel $port" $log
  $opened = $false; $url = ''
  $deadline = (Get-Date).AddMinutes(10)
  try {
    while ((Get-Date) -lt $deadline) {
      Start-Sleep -Seconds 2
      $text = Read-Log $log
      $consent = [regex]::Match($text, 'https://login\.tailscale\.com/\S+')
      if ($consent.Success -and -not $opened) {
        Info 'Tailscale просит включить Funnel. В открывшемся браузере нажмите Enable (Включить).'
        Open-Page $consent.Value; Info "Если браузер не открылся: $($consent.Value)"; $opened = $true
      }
      $found = [regex]::Match($text, 'https://[a-z0-9-]+(\.[a-z0-9-]+)*\.ts\.net', 'IgnoreCase')
      if ($found.Success -and $text -match 'available on the internet') { $url = $found.Value.ToLower(); break }
      if ($funnel.HasExited) { throw "Funnel не запустился: $($text.Trim())" }
      Write-Host '.' -NoNewline
    }
  } finally { Write-Host ''; if (-not $funnel.HasExited) { Stop-Tree $funnel.Id } }
  if (-not $url) { throw 'Funnel не подтверждён за 10 минут. Запустите SETUP.bat снова' }
  Good "Funnel включён. Постоянная ссылка: $url"
  return $url
}

function Setup-Ngrok {
  Title 'ngrok'
  $config = Read-Config
  if ($config -and $config.ngrok_token -and -not (Ask 'Токен ngrok уже сохранён. Ввести новый?' $false)) { return }
  if ($Unattended) { throw 'для ngrok нужен токен: запустите SETUP.bat без -Unattended' }
  Info 'Откроется страница ngrok: войдите или зарегистрируйтесь и скопируйте Authtoken.'
  Open-Page 'https://dashboard.ngrok.com/get-started/your-authtoken'
  $secure = Read-Host '  Вставьте токен ngrok (символы не отображаются) и нажмите Enter' -AsSecureString
  $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)).Trim()
  if (-not $token) { throw 'токен ngrok не введён' }
  Info 'Бесплатный статический домен ngrok даёт постоянную ссылку: https://dashboard.ngrok.com/domains'
  $domain = (Read-Host '  Домен ngrok (например name.ngrok-free.app) или Enter, чтобы пропустить').Trim() -replace '^https?://', '' -replace '/.*$', ''
  Save-Config @{ tunnel = 'ngrok'; ngrok_token = $token; ngrok_domain = $domain }
  Good 'Токен ngrok сохранён в настройках AgentBox'
}

function Step-Tunnel {
  $choice = Choose-Tunnel
  switch ($choice) {
    'tailscale' {
      # Saved first: if sign-in is left unfinished, the app still shows what Tailscale is waiting for.
      Save-Config @{ tunnel = 'tailscale' }
      $url = Setup-Tailscale
      Result 'Tailscale Funnel' $true "постоянная ссылка $url (заработает после «Запустить» в AgentBox)"
    }
    'ngrok' { Setup-Ngrok; Save-Config @{ tunnel = 'ngrok' }; Result 'ngrok' $true 'токен сохранён' }
    'cloudflare' {
      if (-not (Test-Path (Join-Path $root 'resources\backend\bin\cloudflared.exe'))) { throw 'в сборке нет cloudflared.exe' }
      Save-Config @{ tunnel = 'cloudflare' }
      Result 'Cloudflare' $true 'встроен, ссылка появится после запуска сервера'
    }
    default { Save-Config @{ tunnel = 'none' }; Result 'Подключение' $true 'только локально' }
  }
}

# ---------------------------------------------------------------- Chromium
function Step-Browser {
  Title 'Chromium для браузерных инструментов'
  if (Get-ChildItem (Join-Path $data 'browsers') -Recurse -Filter 'chrome*.exe' -ErrorAction SilentlyContinue | Where-Object { $_.FullName -match '\\chromium' } | Select-Object -First 1) {
    Good 'Chromium уже установлен'; Result 'Chromium' $true 'уже был'; return
  }
  Info 'Скачиваю Chromium (около 150 МБ), прогресс ниже…'
  $env:AGENTBOX_DATA_DIR = $data
  $code = Run $backend '--install-browser'
  Remove-Item Env:AGENTBOX_DATA_DIR -ErrorAction SilentlyContinue
  if ($code -ne 0) { throw "загрузка Chromium завершилась с кодом $code. Её можно повторить кнопкой в AgentBox" }
  Good 'Chromium установлен'; Result 'Chromium' $true 'установлен'
}

# ---------------------------------------------------------------- Blender
function Find-Blender {
  $found = @()
  foreach ($base in @($env:ProgramFiles, ${env:ProgramFiles(x86)}, (Join-Path $env:LOCALAPPDATA 'Programs')) | Where-Object { $_ }) {
    $found += Get-ChildItem (Join-Path $base 'Blender Foundation\*\blender.exe') -ErrorAction SilentlyContinue
  }
  foreach ($steam in @("${env:ProgramFiles(x86)}\Steam\steamapps\common\Blender\blender.exe", "$env:ProgramFiles\Steam\steamapps\common\Blender\blender.exe")) {
    if (Test-Path $steam) { $found += Get-Item $steam }
  }
  $command = Get-Command blender.exe -ErrorAction SilentlyContinue
  if ($command) { $found += Get-Item $command.Source }
  $found | Sort-Object { try { [version]$_.VersionInfo.FileVersion } catch { [version]'0.0' } } -Descending | Select-Object -First 1
}

function Step-Blender {
  Title 'Blender'
  $blender = Find-Blender
  if (-not $blender) {
    Info 'Blender не найден. Он нужен только для работы агента с 3D-сценами.'
    if (-not (Ask 'Установить Blender (около 400 МБ)?' $false)) { Result 'Blender' $true 'пропущен (можно запустить SETUP.bat позже)'; return }
    if (Get-Command winget.exe -ErrorAction SilentlyContinue) {
      Info 'Устанавливаю Blender через winget…'
      [void](Run 'winget.exe' 'install -e --id BlenderFoundation.Blender --accept-package-agreements --accept-source-agreements')
      $blender = Find-Blender
    }
    if (-not $blender) {
      Open-Page 'https://www.blender.org/download/'
      throw 'установите Blender со страницы загрузки и запустите SETUP.bat снова, чтобы поставить аддон'
    }
  }
  $version = $blender.VersionInfo.FileVersion
  Good "Blender $version : $($blender.FullName)"
  # A running Blender writes its own preferences on exit and would drop the enabled add-on.
  while (Get-Process blender -ErrorAction SilentlyContinue) {
    if ($Unattended) { throw 'закройте Blender и запустите SETUP.bat снова' }
    Read-Host '  Закройте Blender (сохраните работу) и нажмите Enter' | Out-Null
  }

  # Blender installs and enables the add-on itself, so the right version folder and preferences are used.
  $installed = Get-ChildItem (Join-Path $env:APPDATA 'Blender Foundation\Blender\*\scripts\addons\*.py') -ErrorAction SilentlyContinue |
    Where-Object { Select-String -Path $_.FullName -Pattern 'class BlenderMCPServer' -SimpleMatch -Quiet }
  $addon = ''
  if (-not $installed) {
    Info 'Скачиваю аддон Blender MCP (github.com/ahujasid/blender-mcp)…'
    $addon = Join-Path $temp 'addon.py'
    Download 'https://raw.githubusercontent.com/ahujasid/blender-mcp/main/addon.py' $addon
  }
  $script = Join-Path $temp 'enable_addon.py'
  @'
import os, addon_utils, bpy
module = None
for candidate in addon_utils.modules():
    try:
        with open(candidate.__file__, encoding="utf-8", errors="ignore") as handle:
            if "class BlenderMCPServer" in handle.read():
                module = candidate.__name__
                break
    except OSError:
        pass
path = os.environ.get("AGENTBOX_ADDON_FILE", "")
if module is None and path:
    bpy.ops.preferences.addon_install(filepath=path, overwrite=True)
    module = os.path.splitext(os.path.basename(path))[0]
if module is None:
    raise SystemExit("Blender MCP add-on not found")
addon_utils.enable(module, default_set=True, persistent=True)
bpy.ops.wm.save_userpref()
print("AGENTBOX_ADDON_OK", module)
'@ | Set-Content -Path $script -Encoding ASCII
  $env:AGENTBOX_ADDON_FILE = $addon
  $log = Join-Path $temp 'blender.log'
  $code = Run $blender.FullName "-b --python-exit-code 1 --python `"$script`"" $log
  Remove-Item Env:AGENTBOX_ADDON_FILE -ErrorAction SilentlyContinue
  if ($code -ne 0 -or (Read-Log $log) -notmatch 'AGENTBOX_ADDON_OK') {
    $tail = ((Read-Log $log) + (Read-Log "$log.err")).Trim() -split "`n" | Select-Object -Last 5
    throw "Blender не смог включить аддон: $($tail -join ' | ')"
  }
  Good 'Аддон Blender MCP установлен и включён (сервер стартует вместе с Blender)'

  # The AgentBox patch moves the add-on's socket work to Blender's main thread (same as the button in the app).
  $request = Join-Path $temp 'bridge-request.json'
  '{"id":1,"action":"install-blender-fix"}' | Set-Content -Path $request -Encoding ASCII
  $env:AGENTBOX_DATA_DIR = $data
  $log = Join-Path $temp 'bridge.log'
  [void](Run $backend '--bridge' $log $request)
  Remove-Item Env:AGENTBOX_DATA_DIR -ErrorAction SilentlyContinue
  $answer = (Read-Log $log) -split "`n" | Where-Object { $_ -match '^\{' } | Select-Object -Last 1
  $reply = if ($answer) { $answer | ConvertFrom-Json } else { $null }
  if ($reply -and $reply.ok) { Good 'Защита транспорта AgentBox для аддона установлена'; Result 'Blender' $true "Blender $version, аддон включён" }
  else { Warn "Защиту аддона поставить не удалось: $(if ($reply) { $reply.error } else { 'нет ответа' }). Её можно поставить кнопкой в AgentBox."; Result 'Blender' $true 'аддон включён, защиту поставьте кнопкой в AgentBox' }
}

# ---------------------------------------------------------------- shortcuts
function Step-Shortcuts {
  Title 'Ярлыки'
  $shell = New-Object -ComObject WScript.Shell
  foreach ($folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    $link = $shell.CreateShortcut((Join-Path $folder 'AgentBox.lnk'))
    $link.TargetPath = $app; $link.WorkingDirectory = $root; $link.IconLocation = "$app,0"; $link.Description = 'AgentBox'
    $link.Save()
  }
  Good 'Ярлык AgentBox добавлен на рабочий стол и в меню «Пуск»'
  Result 'Ярлыки' $true 'рабочий стол и «Пуск»'
}

# ---------------------------------------------------------------- main
function Step([string]$name, [scriptblock]$action) {
  try { & $action }
  catch { Warn "$name : $($_.Exception.Message)"; Result $name $false $_.Exception.Message }
}

Write-Host ''
Write-Host '  AgentBox — установка на этот компьютер' -ForegroundColor White
Write-Host '  Всё, что уже готово, будет пропущено. Установку можно запускать повторно.'
try {
  Step-Checks
} catch {
  Write-Host ''; Write-Host "  $($_.Exception.Message)" -ForegroundColor Red
  if (-not $Unattended) { Read-Host '  Нажмите Enter, чтобы закрыть' | Out-Null }
  exit 1
}
try { Start-Transcript -Path (Join-Path $data 'logs\setup.log') -Append | Out-Null } catch {}

Step 'Подключение' { Step-Tunnel }
if (-not $SkipBrowser) { Step 'Chromium' { Step-Browser } }
if (-not $SkipBlender) {
  Write-Host ''
  if (Ask 'Подготовить Blender для агента (аддон MCP)?' $true) { Step 'Blender' { Step-Blender } }
  else { Result 'Blender' $true 'пропущен' }
}
if (-not $NoShortcuts) { Step 'Ярлыки' { Step-Shortcuts } }

Title 'Итог'
foreach ($item in $results) {
  $color = if ($item.Ok) { 'Green' } else { 'Yellow' }
  Write-Host ("  {0} {1}: {2}" -f $(if ($item.Ok) { '[OK]' } else { '[!] ' }), $item.Name, $item.Text) -ForegroundColor $color
}
Write-Host ''
Info 'Дальше в окне AgentBox: выберите рабочую папку → «Настроить и начать» → «Запустить».'
Info 'Ссылку и токен для Claude возьмите на странице «Подключение».'
if (@($results | Where-Object { -not $_.Ok }).Count) { Info 'Пункты с [!] можно повторить: просто запустите SETUP.bat ещё раз.' }
Info "Журнал установки: $(Join-Path $data 'logs\setup.log')"
try { Stop-Transcript | Out-Null } catch {}
Remove-Item $temp -Recurse -Force -ErrorAction SilentlyContinue
if (-not $NoLaunch) { Start-Process -FilePath $app -WorkingDirectory $root }
if (-not $Unattended) { Read-Host '  Нажмите Enter, чтобы закрыть это окно' | Out-Null }
exit 0
