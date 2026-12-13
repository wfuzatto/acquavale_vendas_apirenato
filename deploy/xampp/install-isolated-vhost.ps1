param(
    [string] $ApacheRoot = 'C:\xampp\apache',
    [Parameter(Mandatory = $true)] [string] $ServerName,
    [Parameter(Mandatory = $true)] [string] $CertificateFile,
    [Parameter(Mandatory = $true)] [string] $CertificateKeyFile,
    [ValidateRange(1024, 65535)] [int] $Port = 8443,
    [switch] $Apply,
    [switch] $AllowLocalNetwork
)

$ErrorActionPreference = 'Stop'

function Assert-Admin {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Execute este script em um PowerShell aberto como Administrador.'
    }
}

function Write-Utf8NoBom([string] $Path, [string] $Content) {
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($Path, $Content, $encoding)
}

if ($ServerName -notmatch '^[A-Za-z0-9.-]+$') {
    throw 'ServerName deve ser um nome DNS ou endereço IPv4, sem protocolo ou porta.'
}

$ApacheRoot = (Resolve-Path -LiteralPath $ApacheRoot).Path
$httpd = Join-Path $ApacheRoot 'bin\httpd.exe'
$mainConfig = Join-Path $ApacheRoot 'conf\httpd.conf'
$includeName = 'conf/extra/httpd-apirenato.conf'
$includeFile = Join-Path $ApacheRoot 'conf\extra\httpd-apirenato.conf'
$template = Join-Path $PSScriptRoot 'apirenato-isolated-port.conf.example'
$serviceName = 'Apache2.4'
$firewallRule = "AcquaVale APIRenato HTTPS $Port"

foreach ($path in @($httpd, $mainConfig, $template, $CertificateFile, $CertificateKeyFile)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Arquivo não encontrado: $path" }
}

$modules = (& $httpd -M 2>&1 | Out-String)
if ($LASTEXITCODE -ne 0) { throw "Não foi possível consultar os módulos do Apache: $modules" }
foreach ($module in @('proxy_module', 'proxy_http_module', 'headers_module', 'ssl_module')) {
    if ($modules -notmatch "(?m)^\s*$([regex]::Escape($module))\s") {
        throw "O módulo $module não está carregado no Apache XAMPP."
    }
}

$certPath = (Resolve-Path -LiteralPath $CertificateFile).Path.Replace('\', '/')
$keyPath = (Resolve-Path -LiteralPath $CertificateKeyFile).Path.Replace('\', '/')
$vhost = (Get-Content -LiteralPath $template -Raw -Encoding UTF8)
$vhost = $vhost.Replace('8443', $Port.ToString())
$vhost = $vhost.Replace('catraca.exemplo.interno', $ServerName)
$vhost = $vhost.Replace('C:/caminho/certificado.crt', $certPath)
$vhost = $vhost.Replace('C:/caminho/chave-privada.key', $keyPath)
$includeText = (Get-Content -LiteralPath $mainConfig -Raw -Encoding Default)
$includePattern = '(?im)^\s*Include\s+"?' + [regex]::Escape($includeName) + '"?\s*$'
if ($includeText -match $includePattern) {
    throw "$includeName já está incluído no httpd.conf. Remova-o antes de reinstalar."
}
if (Test-Path -LiteralPath $includeFile) {
    throw "$includeFile já existe; confira manualmente para preservar alterações existentes."
}

$listener = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
if ($listener) { throw "A porta $Port já está em uso; nenhuma configuração foi alterada." }
$service = Get-Service -Name $serviceName -ErrorAction Stop
if ($service.Status -ne 'Running') { throw "O serviço $serviceName não está em execução." }

$newMainConfig = $includeText.TrimEnd() + "`r`n`r`nInclude $includeName`r`n"
Write-Host "Plano de instalação APIRenato:"
Write-Host "  URL HTTPS: https://$ServerName`:$Port/"
Write-Host "  Configuração nova: $includeFile"
Write-Host "  Configuração principal: $mainConfig"
Write-Host '  Os sites existentes em 80/443 e o DocumentRoot não serão substituídos.'
if ($AllowLocalNetwork) { Write-Host '  Regra de firewall: somente perfil Domain/Private e endereço LocalSubnet.' }
else { Write-Host '  Firewall: nenhuma regra será criada; inclua -AllowLocalNetwork para permitir estações da LAN.' }

if (-not $Apply) {
    Write-Host 'Prévia concluída. Para aplicar, repita o comando com -Apply (e, se necessário, -AllowLocalNetwork).'
    exit 0
}

Assert-Admin
$health = Invoke-RestMethod -Uri 'http://127.0.0.1:8080/health' -TimeoutSec 5
if (-not $health.ok -or $health.service -ne 'apirenato-web') {
    throw 'O FastAPI não respondeu em 127.0.0.1:8080/health; inicie e valide o serviço antes de instalar o proxy.'
}

$confirmation = Read-Host "O Apache será reiniciado; os sites atuais terão uma breve interrupção. Digite APLICAR para continuar"
if ($confirmation -cne 'APLICAR') { throw 'Instalação cancelada; nenhuma alteração foi feita.' }

$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backupDir = Join-Path (Split-Path $mainConfig -Parent) "apirenato-backup-$stamp"
New-Item -ItemType Directory -Path $backupDir | Out-Null
$mainBackup = Join-Path $backupDir 'httpd.conf'
Copy-Item -LiteralPath $mainConfig -Destination $mainBackup
$includeBackup = Join-Path $backupDir 'httpd-apirenato.conf'
$includeCreated = $false
try {
    Write-Utf8NoBom -Path $includeFile -Content $vhost
    $includeCreated = $true
    Write-Utf8NoBom -Path $mainConfig -Content $newMainConfig
    $syntax = (& $httpd -t 2>&1 | Out-String)
    if ($LASTEXITCODE -ne 0 -or $syntax -notmatch 'Syntax OK') {
        throw "A configuração Apache não passou em httpd.exe -t: $syntax"
    }
    Restart-Service -Name $serviceName -Force
    (Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
    if ($AllowLocalNetwork -and -not (Get-NetFirewallRule -DisplayName $firewallRule -ErrorAction SilentlyContinue)) {
        New-NetFirewallRule -DisplayName $firewallRule -Direction Inbound -Action Allow `
            -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet -Profile Domain,Private | Out-Null
    }
    Write-Host "APIRenato configurado em https://$ServerName`:$Port/"
    Write-Host "Backup das configurações: $backupDir"
    Write-Host 'Valide a URL e os sites anteriores; use o script de smoke test do repositório.'
}
catch {
    if (Test-Path -LiteralPath $mainBackup) { Copy-Item -LiteralPath $mainBackup -Destination $mainConfig -Force }
    if ($includeCreated -and (Test-Path -LiteralPath $includeFile)) {
        Copy-Item -LiteralPath $includeFile -Destination $includeBackup -Force
        Remove-Item -LiteralPath $includeFile -Force
    }
    $restoreCheck = (& $httpd -t 2>&1 | Out-String)
    if ($LASTEXITCODE -eq 0) {
        Restart-Service -Name $serviceName -Force
        (Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
    }
    throw "Falha; a configuração anterior foi restaurada. Backup: $backupDir. Detalhe: $($_.Exception.Message)"
}

