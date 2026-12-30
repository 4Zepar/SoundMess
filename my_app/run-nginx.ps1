param(
    [ValidateRange(1024, 65535)][int] $Port = 8001,
    [ValidateRange(1024, 65535)][int] $BackendPort = 18001,
    [string] $NginxPath = (Join-Path $env:LOCALAPPDATA 'SoundMess/tools/nginx/nginx.exe'),
    [string] $FFmpegPath = (Join-Path $env:LOCALAPPDATA 'SoundMess/tools/ffmpeg/ffmpeg.exe'),
    [switch] $ConfigureGmail
)

$ErrorActionPreference = 'Stop'
foreach ($binary in $NginxPath, $FFmpegPath) {
    if (-not (Test-Path -LiteralPath $binary -PathType Leaf)) {
        throw "Missing executable: $binary"
    }
}
if ($Port -eq $BackendPort -or (Get-NetTCPConnection -State Listen -LocalPort $Port,$BackendPort -ErrorAction SilentlyContinue)) {
    throw "The proxy and Django need two free ports: $Port and $BackendPort."
}
$nginx = (Resolve-Path -LiteralPath $NginxPath).Path
$ffmpeg = (Resolve-Path -LiteralPath $FFmpegPath).Path
$mediaRoot = Join-Path $PSScriptRoot 'media'
if ($env:DJANGO_MEDIA_ROOT) {
    if (-not [IO.Path]::IsPathRooted($env:DJANGO_MEDIA_ROOT)) {
        throw 'DJANGO_MEDIA_ROOT must be an absolute path.'
    }
    $mediaRoot = [IO.Path]::GetFullPath($env:DJANGO_MEDIA_ROOT)
}
$musicPath = (Join-Path $mediaRoot 'music').Replace('\', '/') + '/'
if ($musicPath -match '["$\r\n]') { throw 'The Nginx media path contains unsupported characters.' }

$templates = Join-Path (Split-Path -Parent $PSScriptRoot) 'deploy/nginx'
$server = (Get-Content -LiteralPath (Join-Path $templates 'local.conf') -Raw -Encoding UTF8).
    Replace('@PORT@', [string] $Port).Replace('@BACKEND_PORT@', [string] $BackendPort)
$audio = (Get-Content -LiteralPath (Join-Path $templates 'soundmess-audio.conf') -Raw -Encoding UTF8).
    Replace('/srv/soundmess/media/music/', $musicPath)
$runtime = Join-Path $env:LOCALAPPDATA "SoundMess/nginx-$Port"
$null = [IO.Directory]::CreateDirectory((Join-Path $runtime 'logs'))
$null = [IO.Directory]::CreateDirectory((Join-Path $runtime 'temp'))
$utf8 = [Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText((Join-Path $runtime 'soundmess.conf'), $server, $utf8)
[IO.File]::WriteAllText((Join-Path $runtime 'soundmess-audio.conf'), $audio, $utf8)

$previousFfmpeg = $env:SOUNDMESS_FFMPEG
$previousNginxAudio = $env:SOUNDMESS_NGINX_AUDIO
$previousProxyIp = $env:SOUNDMESS_TRUST_PROXY_IP
$proxy = $null
Push-Location -LiteralPath $runtime
try {
    & $nginx -t -c soundmess.conf
    if ($LASTEXITCODE) { throw 'Nginx configuration validation failed.' }
    $proxy = Start-Process -FilePath $nginx -ArgumentList '-c','soundmess.conf' -WorkingDirectory $runtime -WindowStyle Hidden -PassThru
    if ($proxy.WaitForExit(400)) { throw 'Nginx could not start. See error.log in the Nginx working directory.' }
    $env:SOUNDMESS_FFMPEG = $ffmpeg
    $env:SOUNDMESS_NGINX_AUDIO = '1'
    $env:SOUNDMESS_TRUST_PROXY_IP = '1'
    Write-Host "SoundMess through Nginx: http://127.0.0.1:$Port/"
    Push-Location -LiteralPath $PSScriptRoot
    try {
        & (Join-Path $PSScriptRoot 'run-gmail.ps1') -BindAddress "127.0.0.1:$BackendPort" -ConfigureGmail:$ConfigureGmail
        if ($LASTEXITCODE) { throw "Django exited with code $LASTEXITCODE." }
    } finally {
        Pop-Location
    }
} finally {
    $env:SOUNDMESS_FFMPEG = $previousFfmpeg
    $env:SOUNDMESS_NGINX_AUDIO = $previousNginxAudio
    $env:SOUNDMESS_TRUST_PROXY_IP = $previousProxyIp
    if ($proxy -and -not $proxy.HasExited) {
        & $nginx -s quit -c soundmess.conf
    }
    Pop-Location
}
