<#
AgentBox from sources, started by INSTALL.bat in the repository folder.

Checks Python 3.12+ and Node.js 22.12+ (offers to install them with winget), creates .venv with the Python
packages, installs Electron and the TypeScript analyser, downloads cloudflared for the public link and
Chromium for the browser tools, creates shortcuts and opens AgentBox. Settings and tokens are created on the
first launch in the data folder, which .gitignore keeps out of git.

Every step can be repeated: finished parts are detected and skipped. The export adds a UTF-8 BOM so that
Windows PowerShell 5.1 reads the Russian messages.

  -SkipBrowser -SkipTunnel -NoShortcuts -NoLaunch -Unattended (no questions, defaults, no final pause)
#>
param(
  [switch]$SkipBrowser,
  [switch]$SkipTunnel,
  [switch]$NoShortcuts,
  [switch]$NoLaunch,
  [switch]$Unattended
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$root = Split-Path -Parent $PSScriptRoot
$source = Join-Path $root 'source'
$electronFolder = Join-Path $source 'electron'
$electron = Join-Path $electronFolder 'node_modules\electron\dist\electron.exe'
$venv = Join-Path $root '.venv'
$python = Join-Path $venv 'Scripts\python.exe'
$data = Join-Path $root 'data'
$temp = Join-Path $env:TEMP 'AgentBoxInstall'
$results = New-Object System.Collections.ArrayList
$script:node = ''
$script:npm = ''
$Host.UI.RawUI.WindowTitle = 'Установка AgentBox из исходников'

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
function Run([string]$file, [string]$arguments, [string]$stdout = '', [string]$folder = '') {
  $options = @{ FilePath = $file; ArgumentList = $arguments; NoNewWindow = $true; PassThru = $true }
  if ($stdout) { $options.RedirectStandardOutput = $stdout; $options.RedirectStandardError = "$stdout.err" }
  if ($folder) { $options.WorkingDirectory = $folder }
  $process = Start-Process @options
  $null = $process.Handle  # keeps ExitCode available after the wait in Windows PowerShell 5.1
  $process.WaitForExit()
  return $process.ExitCode
}
function Download([string]$url, [string]$file) {
  [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
  Remove-Item $file -ErrorAction SilentlyContinue
  try { Start-BitsTransfer -Source $url -Destination $file -DisplayName 'AgentBox' -Description $url -ErrorAction Stop }
  catch { Invoke-WebRequest -Uri $url -OutFile $file -UseBasicParsing }
  if (-not (Test-Path $file) -or (Get-Item $file).Length -eq 0) { throw "не удалось скачать $url" }
}
function Winget([string]$id, [string]$name, [string]$page) {
  if (-not (Get-Command winget.exe -ErrorAction SilentlyContinue)) {
    Open-Page $page
    throw "установите $name со страницы загрузки и запустите INSTALL.bat снова"
  }
  if (-not (Ask "Установить $name через winget?" $true)) { throw "без $name установка невозможна" }
  Info "Устанавливаю $name. Windows может спросить разрешение администратора."
  [void](Run 'winget.exe' "install -e --id $id --accept-package-agreements --accept-source-agreements")
}

# ---------------------------------------------------------------- checks
function Step-Checks {
  Title 'Проверка папки'
  if (-not (Test-Path (Join-Path $source 'electron_backend.py')) -or -not (Test-Path (Join-Path $electronFolder 'package.json'))) {
    throw 'Не найдены исходники. Распакуйте весь архив репозитория и запустите INSTALL.bat из распакованной папки.'
  }
  if ($root -like "$env:TEMP*" -or $root -match '\\AppData\\Local\\Temp\\') {
    throw 'Похоже, INSTALL.bat открыт прямо из архива. Нажмите на архив правой кнопкой → «Извлечь всё», затем запустите INSTALL.bat из новой папки.'
  }
  if (-not [Environment]::Is64BitOperatingSystem) { throw 'AgentBox работает только на 64-битной Windows 10 или 11.' }
  $running = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($root + '\', [StringComparison]::OrdinalIgnoreCase) }
  if ($running) { throw 'AgentBox из этой папки уже открыт. Закройте его и запустите INSTALL.bat снова.' }
  Info "Папка программы: $root"
  if (-not (Test-Path $venv)) {
    # Files from a downloaded zip carry the internet mark. Later runs skip the walk over installed packages.
    Get-ChildItem $root -Recurse -File -Force | Unblock-File -ErrorAction SilentlyContinue
    Good 'Файлы разблокированы'
  }
  New-Item -ItemType Directory -Force $temp, (Join-Path $data 'logs') | Out-Null
}

# ---------------------------------------------------------------- Python
# The Microsoft Store stub named python.exe prints nothing useful, so every candidate is really started.
function Python-Version([string]$file, [string]$prefix = '') {
  $log = Join-Path $temp 'python-version.txt'
  try {
    $code = Run $file ("$prefix -c `"import sys;print(sys.version_info[0]*100+sys.version_info[1])`"").Trim() $log
    if ($code -ne 0) { return 0 }
    return [int]("$(Get-Content $log -Raw)".Trim())
  } catch { return 0 }
}
function Find-Python {
  $candidates = New-Object System.Collections.ArrayList
  $launcher = Get-Command py.exe -ErrorAction SilentlyContinue
  if (-not $launcher -and (Test-Path (Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher\py.exe'))) {
    $launcher = [pscustomobject]@{ Source = (Join-Path $env:LOCALAPPDATA 'Programs\Python\Launcher\py.exe') }
  }
  # 3.12 first: it is the version AgentBox is tested with.
  if ($launcher) { foreach ($prefix in '-3.12', '-3.13', '-3') { [void]$candidates.Add(@{ File = $launcher.Source; Prefix = $prefix }) } }
  foreach ($command in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) { [void]$candidates.Add(@{ File = $command.Source; Prefix = '' }) }
  foreach ($pattern in @((Join-Path $env:LOCALAPPDATA 'Programs\Python\Python3*\python.exe'), (Join-Path $env:ProgramFiles 'Python3*\python.exe'))) {
    foreach ($file in @(Get-ChildItem $pattern -ErrorAction SilentlyContinue | Sort-Object FullName -Descending)) { [void]$candidates.Add(@{ File = $file.FullName; Prefix = '' }) }
  }
  foreach ($candidate in $candidates) {
    if ((Python-Version $candidate.File $candidate.Prefix) -ge 312) { return $candidate }
  }
  return $null
}

function Step-Python {
  Title 'Python'
  $found = Find-Python
  if (-not $found) {
    Info 'Нужен Python 3.12 или новее — на этом ПК он не найден.'
    Winget 'Python.Python.3.12' 'Python 3.12' 'https://www.python.org/downloads/windows/'
    $found = Find-Python
    if (-not $found) { throw 'Python установлен, но ещё не виден. Закройте это окно и запустите INSTALL.bat снова' }
  }
  Good "Python найден: $($found.File) $($found.Prefix)"
  if ((Test-Path $python) -and (Python-Version $python) -lt 312) {
    Info 'Пересоздаю .venv: окружение повреждено или создано старым Python.'
    Remove-Item $venv -Recurse -Force
  }
  if (-not (Test-Path $python)) {
    Info 'Создаю отдельное окружение .venv (системный Python не меняется)…'
    $code = Run $found.File ("$($found.Prefix) -m venv `"$venv`"").Trim()
    if ($code -ne 0 -or -not (Test-Path $python)) { throw "не удалось создать .venv (код $code)" }
  }
  $requirements = Join-Path $source 'requirements.txt'
  $stamp = Join-Path $venv 'agentbox-requirements.txt'
  if ((Test-Path $stamp) -and ("$(Get-Content $stamp -Raw)" -eq "$(Get-Content $requirements -Raw)")) { Good 'Пакеты Python уже установлены'; return }
  Info 'Устанавливаю пакеты Python (несколько минут), прогресс ниже…'
  $code = Run $python "-m pip install --disable-pip-version-check -r `"$requirements`""
  if ($code -ne 0) { throw "pip завершился с кодом $code. Проверьте интернет и запустите INSTALL.bat снова" }
  Copy-Item $requirements $stamp -Force
  Good 'Пакеты Python установлены'
}

# ---------------------------------------------------------------- Node.js
function Node-Version([string]$file) {
  $log = Join-Path $temp 'node-version.txt'
  try {
    if ((Run $file '--version' $log) -ne 0) { return [version]'0.0' }
    return [version]("$(Get-Content $log -Raw)".Trim().TrimStart('v'))
  } catch { return [version]'0.0' }
}
function Find-Node {
  $files = @()
  $command = Get-Command node.exe -ErrorAction SilentlyContinue
  if ($command) { $files += $command.Source }
  $files += (Join-Path $env:ProgramFiles 'nodejs\node.exe')
  foreach ($file in $files) {
    if ((Test-Path $file) -and (Node-Version $file) -ge [version]'22.12') { return $file }
  }
  return $null
}
function Npm([string]$arguments, [string]$folder) {
  return Run $env:ComSpec "/d /c `"`"$script:npm`" $arguments`"" '' $folder
}

function Step-Node {
  Title 'Node.js'
  $script:node = Find-Node
  if (-not $script:node) {
    Info 'Нужен Node.js 22.12 или новее — на этом ПК он не найден.'
    Winget 'OpenJS.NodeJS.LTS' 'Node.js LTS' 'https://nodejs.org/en/download'
    $script:node = Find-Node
    if (-not $script:node) { throw 'Node.js установлен, но ещё не виден. Закройте это окно и запустите INSTALL.bat снова' }
  }
  $script:npm = Join-Path (Split-Path -Parent $script:node) 'npm.cmd'
  if (-not (Test-Path $script:npm)) {
    $command = Get-Command npm.cmd -ErrorAction SilentlyContinue
    if (-not $command) { throw 'рядом с Node.js нет npm. Переустановите Node.js с nodejs.org' }
    $script:npm = $command.Source
  }
  # npm scripts start "node" by name; a fresh winget install is not on PATH of this window yet.
  $env:PATH = (Split-Path -Parent $script:node) + ';' + $env:PATH
  Good "Node.js $(Node-Version $script:node) : $script:node"
}

function Step-Electron {
  Title 'Окно программы (Electron)'
  $lock = Join-Path $electronFolder 'package-lock.json'
  $stamp = Join-Path $electronFolder 'node_modules\.package-lock.json'
  if ((Test-Path $electron) -and (Test-Path $stamp) -and ((Get-Item $stamp).LastWriteTimeUtc -ge (Get-Item $lock).LastWriteTimeUtc)) {
    Good 'Electron уже установлен'; return
  }
  Info 'Скачиваю Electron и зависимости (несколько сотен МБ, несколько минут)…'
  $code = Npm 'ci --no-audit --no-fund' $electronFolder
  if ($code -ne 0) { throw "npm завершился с кодом $code. Проверьте интернет и запустите INSTALL.bat снова" }
  if (-not (Test-Path $electron)) { [void](Run $script:node 'node_modules\electron\install.js' '' $electronFolder) }
  if (-not (Test-Path $electron)) { throw 'Electron не скачался. Проверьте интернет и запустите INSTALL.bat снова' }
  Good 'Electron установлен'
}

function Step-Analysis {
  Title 'Анализ кода TypeScript/JavaScript'
  $folder = Join-Path $source 'bin\code-intelligence'
  if (Test-Path (Join-Path $folder 'node_modules\typescript\lib\typescript.js')) { Good 'Уже установлен'; Result 'Анализ кода' $true 'уже был'; return }
  $code = Npm 'ci --no-audit --no-fund' $folder
  if ($code -ne 0) { throw "npm завершился с кодом $code. Инструмент inspect_code для TS/JS будет недоступен до повторной установки" }
  Good 'TypeScript установлен'; Result 'Анализ кода' $true 'установлен'
}

# ---------------------------------------------------------------- tunnel
function Step-Tunnel {
  Title 'Внешняя ссылка (для агента в облаке)'
  $bin = Join-Path $source 'bin'
  $cloudflared = Join-Path $bin 'cloudflared.exe'
  if (Test-Path $cloudflared) { Good 'cloudflared уже скачан' }
  else {
    Info 'Скачиваю cloudflared (около 60 МБ): ссылка Cloudflare без аккаунта…'
    $file = Join-Path $temp 'cloudflared.exe'
    Download 'https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe' $file
    Move-Item $file $cloudflared -Force
    Good 'cloudflared скачан'
  }
  Result 'Cloudflare' $true 'готов: выберите Cloudflare в настройках AgentBox, ссылка меняется при каждом запуске'
  Info 'Постоянная ссылка: установите Tailscale (tailscale.com/download), войдите в аккаунт'
  Info 'и выберите Tailscale в настройках AgentBox. Свой токен ngrok тоже вводится в настройках.'
  if (-not (Test-Path (Join-Path $bin 'ngrok.exe')) -and -not (Get-Command ngrok.exe -ErrorAction SilentlyContinue)) {
    if (Ask 'Скачать ngrok (нужен только если у вас есть токен ngrok)?' $false) {
      $archive = Join-Path $temp 'ngrok.zip'
      Download 'https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-windows-amd64.zip' $archive
      Expand-Archive -Path $archive -DestinationPath $bin -Force
      if (-not (Test-Path (Join-Path $bin 'ngrok.exe'))) { throw 'в архиве ngrok нет ngrok.exe. Скачайте его с ngrok.com/download в папку source\bin' }
      Good 'ngrok скачан'; Result 'ngrok' $true 'скачан, токен введите в настройках AgentBox'
    }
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
  $code = Run $python "-u `"$(Join-Path $source 'electron_backend.py')`" --install-browser" '' $source
  Remove-Item Env:AGENTBOX_DATA_DIR -ErrorAction SilentlyContinue
  if ($code -ne 0) { throw "загрузка Chromium завершилась с кодом $code. Её можно повторить кнопкой в AgentBox" }
  Good 'Chromium установлен'; Result 'Chromium' $true 'установлен'
}

# ---------------------------------------------------------------- shortcuts
function Step-Shortcuts {
  Title 'Ярлыки'
  $shell = New-Object -ComObject WScript.Shell
  foreach ($folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    $link = $shell.CreateShortcut((Join-Path $folder 'AgentBox.lnk'))
    $link.TargetPath = $electron; $link.Arguments = "`"$electronFolder`""; $link.WorkingDirectory = $electronFolder
    $link.IconLocation = "$(Join-Path $source 'assets\agentbox.ico'),0"; $link.Description = 'AgentBox'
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
Write-Host '  AgentBox — установка из исходников' -ForegroundColor White
Write-Host '  Автор: nixoryabuse · https://t.me/nixoryabuse' -ForegroundColor DarkCyan
Write-Host '  Всё, что уже готово, будет пропущено. Установку можно запускать повторно.'
# Without these four parts the window cannot open, so their failure stops the setup.
try {
  Step-Checks
  try { Start-Transcript -Path (Join-Path $data 'logs\setup.log') -Append | Out-Null } catch {}
  Step-Python
  Step-Node
  Step-Electron
} catch {
  Write-Host ''; Write-Host "  $($_.Exception.Message)" -ForegroundColor Red
  try { Stop-Transcript | Out-Null } catch {}
  if (-not $Unattended) { Read-Host '  Нажмите Enter, чтобы закрыть' | Out-Null }
  exit 1
}
Result 'Программа' $true 'Python, Node.js и Electron готовы'

Step 'Анализ кода' { Step-Analysis }
if (-not $SkipTunnel) { Step 'Внешняя ссылка' { Step-Tunnel } }
if (-not $SkipBrowser) { Step 'Chromium' { Step-Browser } }
if (-not $NoShortcuts) { Step 'Ярлыки' { Step-Shortcuts } }

Title 'Итог'
foreach ($item in $results) {
  $color = if ($item.Ok) { 'Green' } else { 'Yellow' }
  Write-Host ("  {0} {1}: {2}" -f $(if ($item.Ok) { '[OK]' } else { '[!] ' }), $item.Name, $item.Text) -ForegroundColor $color
}
Write-Host ''
Info 'Дальше в окне AgentBox: выберите рабочую папку → «Настроить и начать» → «Запустить».'
Info 'Ссылку и токен для подключения возьмите на странице «Подключение».'
Info 'В следующий раз открывайте AgentBox ярлыком или файлом START.bat.'
Info 'Для Blender отдельно включите аддон Blender MCP: см. README.'
if (@($results | Where-Object { -not $_.Ok }).Count) { Info 'Пункты с [!] можно повторить: просто запустите INSTALL.bat ещё раз.' }
Info "Журнал установки: $(Join-Path $data 'logs\setup.log')"
Info 'Новости и обновления AgentBox: https://t.me/nixoryabuse'
try { Stop-Transcript | Out-Null } catch {}
Remove-Item $temp -Recurse -Force -ErrorAction SilentlyContinue
if (-not $NoLaunch) { Start-Process -FilePath $electron -ArgumentList "`"$electronFolder`"" -WorkingDirectory $electronFolder }
if (-not $Unattended) { Read-Host '  Нажмите Enter, чтобы закрыть это окно' | Out-Null }
exit 0