param(
    [string] $BindAddress = '127.0.0.1:8001',
    [switch] $ConfigureGmail
)

$ErrorActionPreference = 'Stop'
$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
$manage = Join-Path $PSScriptRoot 'manage.py'

if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Create the project virtual environment first. See README.md.'
}

if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'This launcher uses Windows credential storage.'
}

$credentialDirectory = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'SoundMess'
$credentialPath = Join-Path $credentialDirectory 'gmail-smtp.clixml'

if ($ConfigureGmail -or -not (Test-Path -LiteralPath $credentialPath -PathType Leaf)) {
    $gmailAddress = (Read-Host 'Gmail sender address').Trim()
    if ($gmailAddress -cmatch '[^\x21-\x7E]' -or $gmailAddress -notmatch '^[^@\s<>]+@[^@\s<>]+$') {
        throw 'Enter the full Gmail address using ASCII characters.'
    }

    do {
        $secret = Read-Host 'Google app password' -AsSecureString
        $credential = [pscredential]::new($gmailAddress, $secret)
        $smtpPassword = $credential.GetNetworkCredential().Password -replace '\s', ''
        $validAppPassword = $smtpPassword -cmatch '^[A-Za-z0-9]{16}$'
        if (-not $validAppPassword) {
            $secret.Dispose()
            Write-Warning 'Paste the 16-character Google app password. Use Latin letters and digits.'
        }
    } while (-not $validAppPassword)

    $temporaryPath = Join-Path $credentialDirectory "$([Guid]::NewGuid().ToString('N')).tmp"
    try {
        $null = [IO.Directory]::CreateDirectory($credentialDirectory)
        $credential | Export-Clixml -LiteralPath $temporaryPath
        if ([IO.File]::Exists($credentialPath)) {
            [IO.File]::Replace($temporaryPath, $credentialPath, [NullString]::Value)
        } else {
            [IO.File]::Move($temporaryPath, $credentialPath)
        }
    } finally {
        $secret.Dispose()
        if (Test-Path -LiteralPath $temporaryPath -PathType Leaf) {
            Remove-Item -LiteralPath $temporaryPath
        }
    }
} else {
    try {
        $credential = Import-Clixml -LiteralPath $credentialPath
        if ($credential -isnot [pscredential]) {
            throw 'The file does not contain a saved credential.'
        }
        $gmailAddress = $credential.UserName
        $smtpPassword = $credential.GetNetworkCredential().Password -replace '\s', ''
        $credential.Password.Dispose()
    } catch {
        throw 'Saved Gmail settings could not be read. Run the launcher with -ConfigureGmail to replace them.'
    }
}

$launchSettings = @{
    DJANGO_EMAIL_BACKEND = 'django.core.mail.backends.smtp.EmailBackend'
    DJANGO_EMAIL_HOST = 'smtp.gmail.com'
    DJANGO_EMAIL_PORT = '587'
    DJANGO_EMAIL_USE_TLS = 'True'
    DJANGO_EMAIL_USER = $gmailAddress
    DJANGO_EMAIL_PASSWORD = $smtpPassword
    DJANGO_FROM_EMAIL = "SoundMess <$gmailAddress>"
}
$jamendoPath = Join-Path $credentialDirectory 'jamendo-client-id.clixml'
if (-not $env:JAMENDO_CLIENT_ID -and (Test-Path -LiteralPath $jamendoPath -PathType Leaf)) {
    $jamendoId = Import-Clixml -LiteralPath $jamendoPath
    try {
        $launchSettings['JAMENDO_CLIENT_ID'] = [pscredential]::new('jamendo', $jamendoId).GetNetworkCredential().Password
    } finally {
        $jamendoId.Dispose()
    }
}
$previousSettings = @{}
$worker = $null
$portableFfmpeg = Join-Path $credentialDirectory 'tools/ffmpeg/ffmpeg.exe'
if (-not $env:SOUNDMESS_FFMPEG -and (Test-Path -LiteralPath $portableFfmpeg -PathType Leaf)) {
    $launchSettings['SOUNDMESS_FFMPEG'] = $portableFfmpeg
}

try {
    foreach ($name in $launchSettings.Keys) {
        $previousSettings[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
        [Environment]::SetEnvironmentVariable($name, $launchSettings[$name], 'Process')
    }
    $worker = Start-Process -FilePath $python -ArgumentList '-X','faulthandler','manage.py','run_jobs' `
        -WorkingDirectory $PSScriptRoot -WindowStyle Hidden -PassThru
    Write-Host "Starting SoundMess with Gmail SMTP at http://$BindAddress/"
    & $python -X faulthandler $manage runserver $BindAddress --noreload
    $serverExitCode = $LASTEXITCODE
    if ($serverExitCode -ne 0) {
        Write-Error "SoundMess stopped with exit code $serverExitCode." -ErrorAction Continue
    }
} finally {
    if ($worker -and -not $worker.HasExited) {
        & taskkill.exe /PID $worker.Id /T /F | Out-Null
    }
    foreach ($name in $previousSettings.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previousSettings[$name], 'Process')
    }
}

exit $serverExitCode
