param(
    [string] $ApacheRoot = 'C:\xampp\apache',
    [Parameter(Mandatory = $true)] [string] $ServerName,
    [Parameter(Mandatory = $true)] [string] $CertificateFile,
    [Parameter(Mandatory = $true)] [string] $CertificateKeyFile,
    [ValidateRange(1024, 65535)] [int] $Port = 8444,
    [switch] $Apply,
    [switch] $AllowLocalNetwork,
    [switch] $Update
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

function Invoke-NativeCapture([string] $FilePath, [string[]] $ArgumentList) {
    # Windows PowerShell 5.1 can promote native stderr records to terminating
    # errors when ErrorActionPreference is Stop, even when the command exits 0.
    $previousPreference = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $lines = @(& $FilePath @ArgumentList 2>&1 | ForEach-Object { $_.ToString() })
        $exitCode = $LASTEXITCODE
        return [pscustomobject]@{ ExitCode = $exitCode; Output = ($lines -join "`r`n") }
    } finally {
        $ErrorActionPreference = $previousPreference
    }
}

function Assert-CertificateMatchesServerName([string] $Path, [string] $Name) {
    $certificate = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2($Path)
    $now = [DateTime]::UtcNow
    if ($now -lt $certificate.NotBefore.ToUniversalTime() -or $now -ge $certificate.NotAfter.ToUniversalTime()) {
        throw "O certificado está fora do período de validade: $Path"
    }

    $san = $certificate.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.17' } | Select-Object -First 1
    if (-not $san) { throw "O certificado não contém Subject Alternative Name (SAN): $Path" }
    $raw = $san.RawData
    $offset = 0
    if ($raw.Length -lt 2 -or $raw[$offset] -ne 0x30) { throw 'SAN inválido no certificado.' }
    $offset++
    $sequenceLengthByte = [int]$raw[$offset]
    $offset++
    if ($sequenceLengthByte -band 0x80) {
        $lengthBytes = $sequenceLengthByte -band 0x7f
        $sequenceLength = 0
        for ($i = 0; $i -lt $lengthBytes; $i++) {
            $sequenceLength = ($sequenceLength -shl 8) -bor [int]$raw[$offset]
            $offset++
        }
    } else { $sequenceLength = $sequenceLengthByte }
    $sequenceEnd = $offset + $sequenceLength
    $dnsNames = @()
    $ipAddresses = @()
    while ($offset -lt $sequenceEnd) {
        $tag = [int]$raw[$offset]
        $offset++
        $lengthByte = [int]$raw[$offset]
        $offset++
        if ($lengthByte -band 0x80) {
            $lengthBytes = $lengthByte -band 0x7f
            $length = 0
            for ($i = 0; $i -lt $lengthBytes; $i++) {
                $length = ($length -shl 8) -bor [int]$raw[$offset]
                $offset++
            }
        } else { $length = $lengthByte }
        if ($length -lt 1 -or $offset + $length -gt $sequenceEnd) { throw 'SAN inválido no certificado.' }
        if ($tag -eq 0x82) {
            $dnsNames += [System.Text.Encoding]::ASCII.GetString($raw, $offset, $length)
        } elseif ($tag -eq 0x87) {
            $addressBytes = [byte[]]$raw[$offset..($offset + $length - 1)]
            $ipAddresses += ([System.Net.IPAddress]::new($addressBytes)).ToString()
        }
        $offset += $length
    }

    $parsedAddress = $null
    $isAddress = [System.Net.IPAddress]::TryParse($Name, [ref]$parsedAddress)
    $matchesName = if ($isAddress) {
        $ipAddresses -contains $parsedAddress.ToString()
    } else {
        @($dnsNames | Where-Object { $Name -like $_ }).Count -gt 0
    }
    if (-not $matchesName) {
        throw "O certificado não cobre o ServerName '$Name'. SAN: $($dnsNames + $ipAddresses -join ', ')"
    }

    $openssl = Join-Path $ApacheRoot 'bin\openssl.exe'
    if (-not (Test-Path -LiteralPath $openssl -PathType Leaf)) {
        throw "O OpenSSL do XAMPP não foi encontrado para validar o par certificado/chave: $openssl"
    }
    $certificatePublicKey = Invoke-NativeCapture -FilePath $openssl -ArgumentList @('x509', '-in', $Path, '-pubkey', '-noout')
    if ($certificatePublicKey.ExitCode -ne 0) { throw "Não foi possível ler o certificado com OpenSSL: $($certificatePublicKey.Output)" }
    $privateKeyPublicKey = Invoke-NativeCapture -FilePath $openssl -ArgumentList @('pkey', '-in', $CertificateKeyFile, '-pubout')
    if ($privateKeyPublicKey.ExitCode -ne 0) { throw "Não foi possível ler a chave privada com OpenSSL: $($privateKeyPublicKey.Output)" }
    if ($certificatePublicKey.Output.Trim() -cne $privateKeyPublicKey.Output.Trim()) {
        throw 'O certificado não corresponde à chave privada informada.'
    }
}

if ($ServerName -notmatch '^[A-Za-z0-9.-]+$') {
    throw 'ServerName deve ser um nome DNS ou endereço IPv4, sem protocolo ou porta.'
}

$ApacheRoot = (Resolve-Path -LiteralPath $ApacheRoot).Path
$httpd = Join-Path $ApacheRoot 'bin\httpd.exe'
$mainConfig = Join-Path $ApacheRoot 'conf\httpd.conf'
$proxyConfig = Join-Path $ApacheRoot 'conf\extra\httpd-proxy.conf'
$includeName = 'conf/extra/httpd-apirenato.conf'
$includeFile = Join-Path $ApacheRoot 'conf\extra\httpd-apirenato.conf'
$template = Join-Path $PSScriptRoot 'apirenato-isolated-port.conf.example'
$serviceName = 'Apache2.4'
$firewallRule = "AcquaVale APIRenato HTTPS $Port"

foreach ($path in @($httpd, $mainConfig, $proxyConfig, $template, $CertificateFile, $CertificateKeyFile)) {
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { throw "Arquivo não encontrado: $path" }
}
Assert-CertificateMatchesServerName -Path $CertificateFile -Name $ServerName

$currentSyntax = Invoke-NativeCapture -FilePath $httpd -ArgumentList @('-t')
if ($currentSyntax.ExitCode -ne 0 -or $currentSyntax.Output -notmatch 'Syntax OK') {
    throw "A configuração Apache existente não passou em httpd.exe -t: $($currentSyntax.Output)"
}

$moduleCheck = Invoke-NativeCapture -FilePath $httpd -ArgumentList @('-M')
if ($moduleCheck.ExitCode -ne 0) { throw "Não foi possível consultar os módulos do Apache: $($moduleCheck.Output)" }
$modules = $moduleCheck.Output
foreach ($module in @('proxy_module', 'proxy_http_module', 'headers_module', 'ssl_module', 'rewrite_module')) {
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
$proxyConfigText = (Get-Content -LiteralPath $proxyConfig -Raw -Encoding Default)
$prefixRule = '(?m)^([ \t]*RequestHeader set X-Forwarded-Prefix "/pms")(?: env=!APIRenato)?[ \t]*$'
$locationRule = '(?m)^([ \t]*Header edit Location "\^/\(\?!pms/\)\(\.\*\)\$" "/pms/\$1")(?: env=!APIRenato)?[ \t]*$'
if ([regex]::Matches($proxyConfigText, $prefixRule).Count -ne 1 -or
    [regex]::Matches($proxyConfigText, $locationRule).Count -ne 1) {
    throw 'Não foi possível localizar de forma única as duas regras globais de prefixo do PMS em httpd-proxy.conf; nenhuma alteração foi feita.'
}
$proxyConfigUpdated = [regex]::Replace($proxyConfigText, $prefixRule, '$1 env=!APIRenato')
$proxyConfigUpdated = [regex]::Replace($proxyConfigUpdated, $locationRule, '$1 env=!APIRenato')
$includePattern = '(?im)^\s*Include\s+"?' + [regex]::Escape($includeName) + '"?\s*$'
$includeIsConfigured = $includeText -match $includePattern
$includeAlreadyExists = Test-Path -LiteralPath $includeFile
if ($Update) {
    if (-not $includeIsConfigured -or -not $includeAlreadyExists) {
        throw 'Para atualizar, o include APIRenato precisa existir no httpd.conf e o arquivo httpd-apirenato.conf precisa estar presente.'
    }
} else {
    if ($includeIsConfigured) {
        throw "$includeName já está incluído no httpd.conf. Use -Update para atualizar o VirtualHost."
    }
    if ($includeAlreadyExists) {
        throw "$includeFile já existe; confira manualmente ou use -Update para atualizar a configuração."
    }
}

$listener = Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue
if ($listener -and -not $Update) { throw "A porta $Port já está em uso; nenhuma configuração foi alterada." }
$service = Get-Service -Name $serviceName -ErrorAction Stop
if ($service.Status -ne 'Running') { throw "O serviço $serviceName não está em execução." }

$firewallProfiles = @()
if ($AllowLocalNetwork) {
    $firewallProfiles = @(Get-NetConnectionProfile | ForEach-Object {
        switch ($_.NetworkCategory.ToString()) {
            'DomainAuthenticated' { 'Domain' }
            'Private' { 'Private' }
            'Public' { 'Public' }
        }
    } | Sort-Object -Unique)
    if ($firewallProfiles.Count -eq 0) {
        throw 'Não foi possível determinar o perfil de rede ativo; nenhuma alteração foi feita.'
    }
}

$newMainConfig = if ($Update) { $includeText } else { $includeText.TrimEnd() + "`r`n`r`nInclude $includeName`r`n" }
Write-Host "Plano de instalação APIRenato:"
Write-Host "  URL HTTPS: https://$ServerName`:$Port/"
Write-Host "  Configuração nova: $includeFile"
Write-Host "  Configuração principal: $mainConfig"
Write-Host '  Os sites existentes em 80/443 e o DocumentRoot não serão substituídos.'
if ($AllowLocalNetwork) { Write-Host "  Regra de firewall: perfil ativo $($firewallProfiles -join ', ') e endereço LocalSubnet." }
else { Write-Host '  Firewall: nenhuma regra será criada; inclua -AllowLocalNetwork para permitir estações da LAN.' }
if ($Update) { Write-Host '  Modo atualização: VirtualHost e exceção de redirecionamento APIRenato; regras do HUB permanecem ativas.' }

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
$proxyBackup = Join-Path $backupDir 'httpd-proxy.conf'
Copy-Item -LiteralPath $proxyConfig -Destination $proxyBackup
$includeBackup = Join-Path $backupDir 'httpd-apirenato.conf'
$includeCreated = $false
$includeUpdated = $false
$firewallCreated = $false
$oldFirewallProfiles = @()
try {
    if ($Update) {
        Copy-Item -LiteralPath $includeFile -Destination $includeBackup
        $includeUpdated = $true
    }
    Write-Utf8NoBom -Path $includeFile -Content $vhost
    Write-Utf8NoBom -Path $proxyConfig -Content $proxyConfigUpdated
    if (-not $Update) {
        $includeCreated = $true
        Write-Utf8NoBom -Path $mainConfig -Content $newMainConfig
    }
    $syntax = Invoke-NativeCapture -FilePath $httpd -ArgumentList @('-t')
    if ($syntax.ExitCode -ne 0 -or $syntax.Output -notmatch 'Syntax OK') {
        throw "A configuração Apache não passou em httpd.exe -t: $($syntax.Output)"
    }
    Restart-Service -Name $serviceName -Force
    (Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
    if ($AllowLocalNetwork) {
        $existingFirewallRule = Get-NetFirewallRule -DisplayName $firewallRule -ErrorAction SilentlyContinue
        if ($existingFirewallRule) {
            $oldFirewallProfiles = @($existingFirewallRule.Profile)
            Set-NetFirewallRule -InputObject $existingFirewallRule -Profile $firewallProfiles | Out-Null
        } else {
            New-NetFirewallRule -DisplayName $firewallRule -Direction Inbound -Action Allow `
                -Protocol TCP -LocalPort $Port -RemoteAddress LocalSubnet -Profile $firewallProfiles | Out-Null
            $firewallCreated = $true
        }
    }
    Write-Host "APIRenato configurado em https://$ServerName`:$Port/"
    Write-Host "Backup das configurações: $backupDir"
    Write-Host 'Valide a URL e os sites anteriores; use o script de smoke test do repositório.'
}
catch {
    if (Test-Path -LiteralPath $mainBackup) { Copy-Item -LiteralPath $mainBackup -Destination $mainConfig -Force }
    if (Test-Path -LiteralPath $proxyBackup) { Copy-Item -LiteralPath $proxyBackup -Destination $proxyConfig -Force }
    if ($includeUpdated -and (Test-Path -LiteralPath $includeBackup)) {
        Copy-Item -LiteralPath $includeBackup -Destination $includeFile -Force
    } elseif ($includeCreated -and (Test-Path -LiteralPath $includeFile)) {
        Copy-Item -LiteralPath $includeFile -Destination $includeBackup -Force
        Remove-Item -LiteralPath $includeFile -Force
    }
    if ($firewallCreated) {
        Remove-NetFirewallRule -DisplayName $firewallRule -ErrorAction SilentlyContinue
    } elseif ($oldFirewallProfiles.Count -gt 0) {
        Set-NetFirewallRule -DisplayName $firewallRule -Profile $oldFirewallProfiles -ErrorAction SilentlyContinue | Out-Null
    }
    $restoreCheck = Invoke-NativeCapture -FilePath $httpd -ArgumentList @('-t')
    if ($restoreCheck.ExitCode -eq 0) {
        Restart-Service -Name $serviceName -Force
        (Get-Service -Name $serviceName).WaitForStatus('Running', [TimeSpan]::FromSeconds(30))
    } else {
        Write-Warning "A configuração foi restaurada, mas a validação de rollback falhou: $($restoreCheck.Output)"
    }
    throw "Falha; a configuração anterior foi restaurada. Backup: $backupDir. Detalhe: $($_.Exception.Message)"
}

