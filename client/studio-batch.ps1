<#
.SYNOPSIS
  Пакетная генерация картинок через API совместимого шлюза.

.DESCRIPTION
  Скрипт вызывает POST <Url>/images/generations напрямую. Задайте STUDIO_GATEWAY_URL,
  STUDIO_GATEWAY_TOKEN и STUDIO_IMAGE_MODEL. -ListModels читает каталог API.

  Промпты берутся из текстового файла в UTF-8: одна строка — один промпт. Пустые строки и
  строки, начинающиеся с #, пропускаются.

  Картинки ложатся в -OutDir под именами вида 003-02_<начало промпта>_s<seed>.png. К занятому
  имени добавляется -2, -3, … Рядом — manifest.tsv (номер, файл, seed, размер, модель, промпт),
  чтобы повторить удачную картинку тем же seed.

  Прерванный пакет (Ctrl+C, отказ шлюза) доделывает -Resume с той же -OutDir: пропускаются пары
  «промпт × вариант», уже записанные в manifest.tsv с той же моделью и размером, если файл на месте.
  «Лимит запросов» (429) и «карта или модель недоступна» (503) — повтор через 5 с, всего до 3 попыток.

  При необходимости соберите локальную копию с выбранным ключом из файла .env:
    powershell -File studio-batch.ps1 -MakeLocal -VaultPath vault.env -VaultKey MEDIA_API_KEY
  Рядом появится studio-batch.local.ps1 (в .gitignore) — дальше запускайте её; её можно
  переносить на другие компьютеры как есть. Ключ на один запуск — параметром -Token.

  При долгой загрузке модели задайте -Timeout. Если шлюз использует общий слот,
  -ReleaseModel задаёт его имя для освобождения. -KeepCard пропускает освобождение.

  Код выхода: 0 — все картинки готовы; 3 — хотя бы одна не вышла (отказ шлюза, промпт длиннее
  предела); 1 — скрипт остановился с ошибкой (нет ключа, файла промптов, фото) или неверные
  параметры.

.PARAMETER PromptsFile
  Файл с промптами, одна строка — один промпт.
.PARAMETER Model
  Точный идентификатор или алиас модели в API. Источник по умолчанию — STUDIO_IMAGE_MODEL.
.PARAMETER ImagePath
  Исходное фото PNG/JPEG/WebP до 10 МиБ. Одно фото для всех промптов; запрос /images/edits.
.PARAMETER Strength
  Сила изменения от 0.05 до 1 для моделей с поддержкой strength.
.PARAMETER OutDir
  Куда класть картинки. По умолчанию — новая папка studio-<дата-время> в текущем каталоге.
.PARAMETER Resume
  Пропустить пары «промпт × вариант», уже записанные в manifest.tsv папки -OutDir с той же моделью
  и размером, если файл на месте. Только с -OutDir.
.PARAMETER ResumeExact
  Возобновить с проверкой исходного фото, силы, заданного seed и точного текста. Только с -OutDir.
.PARAMETER Size
  portrait (832x1216), square (1024x1024) или landscape (1216x832).
.PARAMETER Count
  Сколько картинок на каждый промпт.
.PARAMETER Seed
  Начальный seed. Пусто — случайный у каждой картинки; задан — seed, seed+1, … для -Count
  картинок одного промпта (у всех промптов одинаковые — удобно сравнивать промпты).
.PARAMETER KeepCard
  Не освобождать карту в конце.
.PARAMETER Url
  База API картинок шлюза или STUDIO_GATEWAY_URL.
.PARAMETER Token
  Ключ шлюза. Можно передать его в STUDIO_GATEWAY_TOKEN.
.PARAMETER MakeLocal
  Собрать рядом studio-batch.local.ps1 с выбранным ключом из файла .env.
.PARAMETER VaultPath
  Файл vault для -MakeLocal.
.PARAMETER VaultKey
  Имя переменной ключа в файле vault.
.PARAMETER GatewayUrl
  Адрес шлюза (база API, как -Url): -MakeLocal впишет его в копию умолчанием -Url. Без него — нынешнее
  умолчание -Url этого скрипта.

.EXAMPLE
  powershell -File studio-batch.ps1 -ListModels
.EXAMPLE
  powershell -File studio-batch.ps1 -PromptsFile prompts.txt -Model image-model -Size square -Count 3 -OutDir .\images
.EXAMPLE
  powershell -File studio-batch.ps1 -PromptsFile prompts.txt -Model image-model -Size square -Count 3 -OutDir .\images -Resume
#>
[CmdletBinding(DefaultParameterSetName = 'Run')]
param(
    [Parameter(ParameterSetName = 'Run', Mandatory = $true)][string]$PromptsFile,
    [Parameter(ParameterSetName = 'Run')][string]$Model = $env:STUDIO_IMAGE_MODEL,
    [Parameter(ParameterSetName = 'Run')][string]$ReleaseModel = '',
    [Parameter(ParameterSetName = 'Run')][string]$ImagePath = '',
    [Parameter(ParameterSetName = 'Run')][ValidateRange(0.05, 1.0)][Nullable[double]]$Strength = $null,
    [Parameter(ParameterSetName = 'Run')]
    [string]$OutDir = (Join-Path (Get-Location) ('studio-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))),
    [Parameter(ParameterSetName = 'Run')][ValidateSet('portrait', 'square', 'landscape')][string]$Size = 'portrait',
    [Parameter(ParameterSetName = 'Run')][switch]$Resume,
    [Parameter(ParameterSetName = 'Run')][switch]$Plan,
    [Parameter(ParameterSetName = 'Run')][switch]$PlanJson,
    [Parameter(ParameterSetName = 'Run')][switch]$ResumeExact,
    [Parameter(ParameterSetName = 'Run')][ValidateRange(1, 100)][int]$Count = 1,
    [Parameter(ParameterSetName = 'Run')][Nullable[long]]$Seed = $null,
    [Parameter(ParameterSetName = 'Run')][switch]$KeepCard,
    [Parameter(ParameterSetName = 'ListModels')][Parameter(ParameterSetName = 'Run')]
    [ValidateRange(1, 3600)][int]$Timeout = 1900,
    [Parameter(ParameterSetName = 'ListModels', Mandatory = $true)][switch]$ListModels,
    [Parameter(ParameterSetName = 'ListModels')]
    [Parameter(ParameterSetName = 'Run')][string]$Url = '',
    [Parameter(ParameterSetName = 'ListModels')]
    [Parameter(ParameterSetName = 'Run')][string]$Token = '',
    [Parameter(ParameterSetName = 'MakeLocal', Mandatory = $true)][switch]$MakeLocal,
    [Parameter(ParameterSetName = 'MakeLocal')][string]$VaultPath = $env:STUDIO_GATEWAY_VAULT_PATH,
    [Parameter(ParameterSetName = 'MakeLocal')][string]$VaultKey = $env:STUDIO_GATEWAY_VAULT_KEY,
    [Parameter(ParameterSetName = 'MakeLocal')][string]$GatewayUrl = ''
)
# Строка-заглушка ключа: в репозитории пусто, -MakeLocal вписывает ключ в локальную копию.
$EmbeddedKey = ''
$ErrorActionPreference = 'Stop'
if ([int][Net.ServicePointManager]::SecurityProtocol -ne 0) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
}
$Sizes = @{ portrait = '832x1216'; square = '1024x1024'; landscape = '1216x832' }
$Mime = @{ '.jpg' = 'image/jpeg'; '.jpeg' = 'image/jpeg'; '.png' = 'image/png'; '.webp' = 'image/webp' }
$SendTries = 3                         # попыток запроса, на которые шлюз отвечает 429 или 503
$PauseSec = 5                          # пауза перед повтором после 429 и 503, с
$MaxPrompt = 24000                     # предел API картинок
$MaxSeed = 4294967295
$Plan = $Plan -or $PlanJson
if ($PlanJson) { $WarningPreference = 'SilentlyContinue' }

if ($MakeLocal) {
    if ($VaultKey -notmatch '^[A-Za-z_][A-Za-z0-9_]*\z') { throw 'Укажите имя переменной ключа через -VaultKey' }
    if (-not $VaultPath -or -not (Test-Path -LiteralPath $VaultPath -PathType Leaf)) {
        throw "Нет файла vault: $VaultPath (путь — параметром -VaultPath)"
    }
    $line = Select-String -LiteralPath $VaultPath -Pattern "^$VaultKey=" -CaseSensitive -Encoding UTF8 | Select-Object -First 1
    $key = if ($line) { $line.Line.Substring($VaultKey.Length + 1).Trim().Trim('"', "'") } else { '' }
    if (-not $key) { throw "В $VaultPath нет заполненной переменной $VaultKey" }
    $source = [IO.File]::ReadAllText($PSCommandPath)
    $slot = [Regex]::Matches($source, "(?m)^\`$EmbeddedKey = '(?:[^']|'')*'")
    if ($slot.Count -ne 1) { throw "В $PSCommandPath не найдена строка-заглушка ключа (`$EmbeddedKey = '')" }
    $text = $source.Substring(0, $slot[0].Index) + "`$EmbeddedKey = '" + $key.Replace("'", "''") + "'" +
        $source.Substring($slot[0].Index + $slot[0].Length)
    $what = 'ключ вписан'
    if ($GatewayUrl) {
        if ($GatewayUrl -notmatch '^https?://[^\s''"`?#]+\z') {
            throw "Адрес шлюза — http(s)://хост[:порт]/путь без пробелов и кавычек: $GatewayUrl"
        }
        $GatewayUrl = $GatewayUrl.TrimEnd('/')
        $urlSlot = [Regex]::Matches($text, "(?m)^(\s*\[Parameter\(ParameterSetName = 'Run'\)\]\[string\]\`$Url = )'(?:[^']|'')*'")
        if ($urlSlot.Count -ne 1) { throw "В $PSCommandPath не найдена строка умолчания -Url" }
        $text = $text.Substring(0, $urlSlot[0].Index) + $urlSlot[0].Groups[1].Value + "'" + $GatewayUrl + "'" +
            $text.Substring($urlSlot[0].Index + $urlSlot[0].Length)
        $what = "ключ и адрес шлюза $GatewayUrl вписаны"
    }
    $target = Join-Path $PSScriptRoot 'studio-batch.local.ps1'
    $existing = Get-Item -LiteralPath $target -Force -ErrorAction SilentlyContinue
    if ($existing -and ($existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Локальная копия не должна быть ссылкой'
    }
    $temp = Join-Path $PSScriptRoot (([Guid]::NewGuid().ToString('N')) + '.local.ps1')
    $windowsHost = [Environment]::OSVersion.Platform -eq [PlatformID]::Win32NT
    $created = $false
    try {
        if ($windowsHost) {
            $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
            $acl = New-Object Security.AccessControl.FileSecurity
            $acl.SetAccessRuleProtection($true, $false)
            $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid, 'FullControl', 'Allow')))
            if ($PSVersionTable.PSEdition -eq 'Core') {
                $stream = [IO.FileSystemAclExtensions]::Create([IO.FileInfo]::new($temp), 'CreateNew', 'Write', 'None', 4096, 'None', $acl)
            } else {
                $stream = [IO.FileStream]::new($temp, 'CreateNew', [Security.AccessControl.FileSystemRights]::Write, 'None', 4096, 'None', $acl)
            }
        } else {
            $stream = [IO.File]::Open($temp, 'CreateNew', 'Write', 'None')
        }
        $created = $true
        try {
            if (-not $windowsHost) {
                chmod 600 -- $temp
                if ($LASTEXITCODE -ne 0) { throw 'Не удалось ограничить права файла' }
            }
            $encoding = New-Object Text.UTF8Encoding $true
            $prefix = $encoding.GetPreamble()
            $bytes = $encoding.GetBytes($text)
            $stream.Write($prefix, 0, $prefix.Length)
            $stream.Write($bytes, 0, $bytes.Length)
            $stream.Flush($true)
        } finally { $stream.Dispose() }
        if ($windowsHost) {
            if (-not ('StudioClient.StudioLocalFile' -as [type])) {
                Add-Type -Name StudioLocalFile -Namespace StudioClient -MemberDefinition @'
[System.Runtime.InteropServices.DllImport("kernel32.dll", CharSet=System.Runtime.InteropServices.CharSet.Unicode, SetLastError=true)]
public static extern bool MoveFileEx(string source, string destination, uint flags);
'@
            }
            if (-not [StudioClient.StudioLocalFile]::MoveFileEx($temp, $target, 9)) {
                throw (New-Object ComponentModel.Win32Exception([Runtime.InteropServices.Marshal]::GetLastWin32Error()))
            }
        } else {
            [IO.File]::Move($temp, $target, $true)
        }
    } finally { if ($created -and [IO.File]::Exists($temp)) { [IO.File]::Delete($temp) } }
    Write-Host "Готово: $target — $what (файл в .gitignore). Дальше запускайте его."
    return
}

if (($Resume -or $ResumeExact) -and -not $PSBoundParameters.ContainsKey('OutDir')) { throw '-Resume — только с -OutDir прежнего запуска' }
if (-not $Token) { $Token = $env:STUDIO_GATEWAY_TOKEN }
if (-not $Token) { $Token = $EmbeddedKey }
if (-not $Token -and -not $Plan) {
    throw 'Нет ключа шлюза. Задайте STUDIO_GATEWAY_TOKEN, -Token или соберите копию через -MakeLocal'
}
if (-not $Url) { $Url = $env:STUDIO_GATEWAY_URL }
if (-not $Plan -and $Url -notmatch '^https?://[^\s''"`?#]+\z') { throw 'Укажите базу API через -Url или STUDIO_GATEWAY_URL' }
$Url = ([string]$Url).TrimEnd('/')
# Относительный путь — от текущей папки PowerShell: .NET-вызовы ниже разрешили бы его от каталога процесса
$OutDir = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($OutDir)
Add-Type -AssemblyName System.Net.Http
$modelId = $Model
$releaseId = if ($ReleaseModel) { $ReleaseModel } else { $modelId }
if (-not $ListModels) {
    if ([string]::IsNullOrWhiteSpace($Model)) {
        throw 'Укажите -Model или STUDIO_IMAGE_MODEL. Каталог доступен через -ListModels'
    }
    if ($Model -match '[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]') {
        throw 'Идентификатор модели должен помещаться в одну строку журнала'
    }
    if ($ImagePath) {
        $imageInfo = Get-Item -LiteralPath $ImagePath
        if ($imageInfo.PSIsContainer -or $imageInfo.Length -eq 0 -or $imageInfo.Length -gt 10MB) {
            throw 'Фото должно быть непустым файлом до 10 МиБ'
        }
        $ImagePath = $imageInfo.FullName
        $imageBytes = [IO.File]::ReadAllBytes($ImagePath)
    }

    $prompts = @(Get-Content -LiteralPath $PromptsFile -Encoding UTF8 |
        ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith('#') })
    if ($prompts.Count -eq 0) { throw "В файле $PromptsFile нет промптов" }
    if ($null -ne $Seed -and ($Seed -lt 0 -or $Seed + $Count - 1 -gt $MaxSeed)) { throw "Seed — от 0 до $MaxSeed" }
}

# Запрос к шлюзу: код ответа и тело текстом. HttpClient ведёт себя одинаково в Windows
# PowerShell 5.1 и pwsh 7 (Invoke-WebRequest на кодах HTTP бросает там разные исключения);
# тело — UTF-8 сами: ответ без charset Windows PowerShell прочёл бы как Latin-1.
# Ждём ответ кусочками по 250 мс: так Ctrl+C прерывает и долгий запрос.
function Invoke-Gateway([string]$Path, $Body, [int]$Timeout, [string]$ImageFile = '') {
    $handler = [Net.Http.HttpClientHandler]::new()
    $handler.AllowAutoRedirect = $false
    $client = [Net.Http.HttpClient]::new($handler)
    $content = $null
    $response = $null
    try {
        $client.Timeout = [TimeSpan]::FromSeconds($Timeout)
        $client.DefaultRequestHeaders.Authorization = New-Object Net.Http.Headers.AuthenticationHeaderValue('Bearer', $Token)
        if ($ImageFile) {
            $content = New-Object Net.Http.MultipartFormDataContent
            foreach ($entry in $Body.GetEnumerator()) {
                $value = [Convert]::ToString($entry.Value, [Globalization.CultureInfo]::InvariantCulture)
                $content.Add((New-Object Net.Http.StringContent($value, [Text.Encoding]::UTF8)), $entry.Key)
            }
            $ext = [IO.Path]::GetExtension($ImageFile).ToLowerInvariant()
            $type = if ($Mime.ContainsKey($ext)) { $Mime[$ext] } else { 'application/octet-stream' }
            $part = New-Object Net.Http.ByteArrayContent -ArgumentList (,$imageBytes)
            $part.Headers.ContentType = New-Object Net.Http.Headers.MediaTypeHeaderValue($type)
            # Имя файла — своё, не владельца: в журналы службы оно попадать не должно
            $content.Add($part, 'image', "input$ext")
        } elseif ($null -ne $Body) {
            $content = New-Object Net.Http.StringContent(($Body | ConvertTo-Json -Compress),
                [Text.Encoding]::UTF8, 'application/json')
        }
        $task = if ($content) { $client.PostAsync("$Url$Path", $content) } else { $client.GetAsync("$Url$Path") }
        while (-not $task.Wait(250)) { }
        $response = $task.Result
        $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
        return [pscustomobject]@{ Status = [int]$response.StatusCode; Text = [Text.Encoding]::UTF8.GetString($bytes) }
    } catch {
        $e = $_.Exception
        while ($e.InnerException -and ($e -is [Management.Automation.MethodInvocationException] -or
                $e -is [AggregateException] -or $e -is [Net.Http.HttpRequestException])) { $e = $e.InnerException }
        if ($e -is [Threading.Tasks.TaskCanceledException]) { throw "шлюз не ответил за $Timeout с" }
        throw "шлюз недоступен ($Url): $($e.Message)"
    } finally {
        if ($response) { $response.Dispose() }
        if ($content) { $content.Dispose() }
        $client.Dispose()
    }
}

# Причина отказа: error.message (формат OpenAI), error строкой или detail; иначе — начало тела.
function Get-Reason([string]$Text) {
    try {
        $j = $Text | ConvertFrom-Json
        if ($j.error.message) { return "$($j.error.message)" }
        if ($j.error) { return "$($j.error)" }
        if ($j.detail) { return "$($j.detail)" }
    } catch { }
    if ($Text.Length -gt 300) { return $Text.Substring(0, 300) + '…' }
    return $Text
}

function Get-FailText($Response) {
    $reason = Get-Reason $Response.Text
    switch ($Response.Status) {
        400 { return "запрос отклонён (400): $reason" }
        401 { return "шлюз не принял ключ (401): ключ неверный или отозван — пересоберите копию через -MakeLocal" }
        403 { return "ключу не разрешена эта модель или маршрут (403): $reason" }
        429 { return "превышен лимит запросов ключа (429): $reason" }
        503 { return "карта или модель недоступна (503): $reason" }
        default { return "шлюз ответил $($Response.Status): $reason" }
    }
}

$rng = [Security.Cryptography.RandomNumberGenerator]::Create()    # один на скрипт: Fill в .NET Framework нет
if ($ListModels) {
    $r = Invoke-Gateway '/models' $null $Timeout
    if ($r.Status -ne 200) { throw (Get-FailText $r) }
    Write-Output $r.Text
    return
}

function New-Seed {
    $bytes = New-Object byte[] 4
    $rng.GetBytes($bytes)
    return [long][BitConverter]::ToUInt32($bytes, 0)
}

function Get-CodePointCount([string]$Text) {
    return $Text.Length - [Regex]::Matches($Text, '[\uD800-\uDBFF][\uDC00-\uDFFF]').Count
}

function Limit-CodePoints([string]$Text, [int]$Count) {
    return [Regex]::Match($Text, "^([\uD800-\uDBFF][\uDC00-\uDFFF]|[\s\S]){0,$Count}").Value
}

function Get-Slug([string]$Text) {
    $bad = [Regex]::Escape(-join [IO.Path]::GetInvalidFileNameChars())
    $slug = ($Text -replace "[$bad]", '' -replace '\s+', '_').Trim('_', '.')
    $slug = (Limit-CodePoints $slug 40).TrimEnd('_', '.')
    if (-not $slug) { $slug = 'prompt' }
    return $slug
}

function Write-Picture([string]$Stem, [byte[]]$Bytes) {
    $part = Join-Path $OutDir ('.studio-batch-{0:N}.part' -f [Guid]::NewGuid())
    $stream = [IO.File]::Open($part, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
    try {
        try { $stream.Write($Bytes, 0, $Bytes.Length) } finally { $stream.Dispose() }
        $file = "$Stem.png"
        for ($n = 2; ; $n++) {
            $path = Join-Path $OutDir $file
            try { [IO.File]::Move($part, $path); return $file }
            catch {
                if (-not (Test-Path -LiteralPath $path)) { throw }
                $file = "$Stem-$n.png"
            }
        }
    } finally {
        [IO.File]::Delete($part)
    }
}

if (-not $Plan) { New-Item -ItemType Directory -Force -Path $OutDir | Out-Null }
$manifest = Join-Path $OutDir 'manifest.tsv'
$manifestEncoding = New-Object System.Text.UTF8Encoding($false)
$oldHeader = "n`tfile`tseed`tsize`tmodel`tprompt"
$column = "`trequest_sha256"
function Invoke-ManifestLock([scriptblock]$Action) {
    $file = [IO.Path]::ChangeExtension($manifest, '.lock')
    $lock = [IO.File]::Open($file, 'OpenOrCreate', 'ReadWrite', 'ReadWrite')
    try {
        for ($attempt = 0; ; $attempt++) {
            try { $lock.Lock(0, 1); break }
            catch [IO.IOException] {
                if ($attempt -ge 100) { throw }
                Start-Sleep -Milliseconds 100
            }
        }
        & $Action
    } finally { $lock.Dispose() }
}
if (-not $Plan) { Invoke-ManifestLock {
    $raw = if ([IO.File]::Exists($manifest)) { [IO.File]::ReadAllBytes($manifest) } else { @() }
    $bom = if ($raw.Length -ge 3 -and $raw[0] -eq 239 -and $raw[1] -eq 187 -and $raw[2] -eq 191) { 3 } else { 0 }
    $end = $bom + $oldHeader.Length
    $oldFormat = $raw.Length -ge $end -and ($raw.Length -eq $end -or $raw[$end] -in 10, 13) -and
        [Text.Encoding]::ASCII.GetString([byte[]]$raw, $bom, $oldHeader.Length) -ceq $oldHeader
    if ($oldFormat) {
        $part = Join-Path $OutDir ('.studio-batch-{0:N}.part' -f [Guid]::NewGuid())
        $stream = [IO.File]::Open($part, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        try {
            try {
                $stream.Write([byte[]]$raw, 0, $end)
                $suffix = $manifestEncoding.GetBytes($column)
                $stream.Write($suffix, 0, $suffix.Length)
                if ($raw.Length -eq $end) { $stream.WriteByte(10) }
                else { $stream.Write([byte[]]$raw, $end, $raw.Length - $end) }
            } finally { $stream.Dispose() }
            [IO.File]::Replace($part, $manifest, [NullString]::Value)
        } finally { [IO.File]::Delete($part) }
    } elseif ($raw.Length -eq $bom) {
        $stream = [IO.File]::Open($manifest, [IO.FileMode]::Append, [IO.FileAccess]::Write)
        try {
            if ($stream.Length -eq $bom) {
                $header = $manifestEncoding.GetBytes("$oldHeader$column`n")
                $stream.Write($header, 0, $header.Length)
            }
        } finally { $stream.Dispose() }
    }
    if ($raw.Length -gt $bom -and $raw[-1] -notin 10, 13 -and -not ($oldFormat -and $raw.Length -eq $end)) {
        [IO.File]::AppendAllText($manifest, "`n", $manifestEncoding)
    }
} }

$hash = [Security.Cryptography.SHA256]::Create()
function Get-RequestHash([byte[]]$Bytes) {
    return [BitConverter]::ToString($hash.ComputeHash($Bytes)).Replace('-', '').ToLowerInvariant()
}
$sourceDigest = if ($ImagePath) { Get-RequestHash $imageBytes } else { '' }
$strengthKey = if ($ImagePath -and $null -ne $Strength) {
    [BitConverter]::DoubleToInt64Bits($Strength).ToString('x16')
} else { '' }
function Get-RequestFingerprint([string]$Prompt, [int]$Variant) {
    $seedKey = if ($null -ne $Seed) { [string]($Seed + $Variant - 1) } else { '' }
    return Get-RequestHash ([Text.Encoding]::UTF8.GetBytes(@($sourceDigest, $strengthKey, $seedKey, $Prompt) -join "`n"))
}

# -Resume: готовые пары «промпт × вариант» той же модели и размера; счётчик — на повторы промпта.
# Словарь .NET, не @{}: ключи хеш-таблицы PowerShell не различают регистр, а промпты — различают
function Test-PngFormat([byte[]]$Data) {
    if ($Data.Length -lt 16 -or [BitConverter]::ToString($Data, 0, 16) -cne '89-50-4E-47-0D-0A-1A-0A-00-00-00-0D-49-48-44-52') {
        return $false
    }
    $offset = 8
    $hasData = $false
    while ($offset + 12 -le $Data.Length) {
        $size = [Net.IPAddress]::NetworkToHostOrder([BitConverter]::ToInt32($Data, $offset))
        if ($size -lt 0 -or $size -gt $Data.Length - $offset - 12) { return $false }
        $kind = [Text.Encoding]::ASCII.GetString($Data, $offset + 4, 4)
        $offset += $size + 12
        if ($kind -ceq 'IDAT' -and $size) { $hasData = $true }
        if ($kind -ceq 'IEND') { return $hasData -and $size -eq 0 -and $offset -eq $Data.Length }
    }
    return $false
}

$recorded = New-Object 'Collections.Generic.Dictionary[string,int]'
$legacy = 0
if (($Resume -or $ResumeExact) -and [IO.File]::Exists($manifest)) {
    $savedRows = if ($Plan) { [IO.File]::ReadAllLines($manifest, $manifestEncoding) }
                 else { Invoke-ManifestLock { [IO.File]::ReadAllLines($manifest, $manifestEncoding) } }
    foreach ($row in $savedRows) {
        $c = $row.Split("`t")
        if ($c.Count -lt 6 -or $c[0] -cnotmatch '^[0-9]+-[0-9]+$') { continue }
        try { $saved = New-Object IO.FileInfo ([IO.Path]::Combine($OutDir, $c[1])) } catch { continue }
        if (-not $saved.Exists) { continue }
        try { if (-not (Test-PngFormat ([IO.File]::ReadAllBytes($saved.FullName)))) { continue } } catch { continue }
        $request = ''
        if ($ResumeExact) {
            if ($c.Count -lt 7 -or $c[6] -cnotmatch '^[0-9a-f]{64}$') { $legacy++; continue }
            $request = $c[6]
        }
        $key = @($c[0].Substring($c[0].LastIndexOf('-') + 1), $c[3], $c[4], $c[5], $request) -join "`t"
        $have = 0
        [void]$recorded.TryGetValue($key, [ref]$have)
        $recorded[$key] = $have + 1
    }
}
if ($legacy) {
    Write-Warning "Записей без отпечатка запроса: $legacy. Исходное фото, силу и заданный seed по ним сверить нельзя."
}
$todo = @()                            # номер промпта (с 0) и варианты к работе (с 0)
$skipped = 0
$invalidPlan = 0
$actions = [Collections.Generic.List[object]]::new()
for ($p = 0; $p -lt $prompts.Count; $p++) {
    $clean = $prompts[$p] -replace '[\t\n\v\f\r\x1c-\x1e\x85  ]+', ' '
    $variants = @()
    $tooLong = (Get-CodePointCount $prompts[$p]) -gt $MaxPrompt
    for ($k = 0; $k -lt $Count; $k++) {
        $request = if ($ResumeExact) { Get-RequestFingerprint $prompts[$p] ($k + 1) } else { '' }
        $key = "$($k + 1)`t$Size`t$Model`t$clean`t$request"
        $have = 0
        if ($recorded.TryGetValue($key, [ref]$have) -and $have -gt 0) { $recorded[$key] = $have - 1; $skipped++ }
        else { $variants += $k }
        if ($Plan) {
            $reason = if ($have -gt 0) { 'пропустить — есть результат' }
                elseif ($tooLong) { $invalidPlan++; "ошибка — промпт длиннее $MaxPrompt символов" }
                else { 'создать — нет совпадения' }
            if ($PlanJson) {
                $action, $key = if ($have -gt 0) { 'skip', 'recorded' } elseif ($tooLong) { 'error', 'prompt_too_long' }
                    else { 'create', 'new' }
                $actions.Add([ordered]@{ input = $p + 1; variant = $k + 1; action = $action; reason = $key })
            } else { Write-Host "$($p+1)-$($k+1): $reason" }
        }
    }
    if ($variants.Count) { $todo += [pscustomobject]@{ P = $p; Variants = $variants } }
}

if ($Plan) {
    if ($PlanJson) { ConvertTo-Json -InputObject @{ actions = $actions.ToArray() } -Depth 4 -Compress }
    if ($invalidPlan) { exit 3 }
    return
}
$total = 0
foreach ($item in $todo) { $total += $item.Variants.Count }
$done = 0
$failed = 0
$requested = $false
$started = Get-Date
if ($skipped) { Write-Host "Уже в manifest.tsv — пропущено: $skipped" }
Write-Host "Шлюз: $total картинок ($($prompts.Count) промптов × $Count), $Model, размер $Size → $OutDir"
Write-Host 'Если карту держит другой потребитель, первая картинка ждёт её освобождения'
try {
    foreach ($item in $todo) {
        $p = $item.P
        $prompt = $prompts[$p]
        $length = Get-CodePointCount $prompt
        $preview = if ($length -gt 60) { (Limit-CodePoints $prompt 60) + '…' } else { $prompt }
        if ($length -gt $MaxPrompt) {
            Write-Warning "[$($p + 1)] промпт длиннее $MaxPrompt символов — пропущен: $preview"
            $failed += $item.Variants.Count
            continue
        }
        foreach ($k in $item.Variants) {
            $n = $done + $failed + 1
            Write-Host "[$n/$total] $preview"
            $seedValue = if ($null -ne $Seed) { $Seed + $k } else { New-Seed }
            $t0 = Get-Date
            try {
                $body = @{ model = $modelId; prompt = $prompt; size = $Sizes[$Size]; n = 1
                           seed = $seedValue; response_format = 'b64_json' }
                if ($ImagePath -and $null -ne $Strength) { $body.strength = $Strength }
                # 429 и 503 — шлюз запрос не выполнил: повтор безопасен, до $SendTries попыток
                $requested = $true
                for ($try = 1; ; $try++) {
                    if ($ImagePath) {
                        $r = Invoke-Gateway '/images/edits' $body $Timeout $ImagePath
                    } else {
                        $r = Invoke-Gateway '/images/generations' $body $Timeout
                    }
                    if (($r.Status -ne 429 -and $r.Status -ne 503) -or $try -ge $SendTries) { break }
                    Write-Host "  $(Get-FailText $r) — повторю через $PauseSec с"
                    Start-Sleep -Seconds $PauseSec
                }
                if ($r.Status -ne 200) { throw (Get-FailText $r) }
                $item = @(($r.Text | ConvertFrom-Json).data)[0]
                if (-not $item.b64_json) { throw 'в ответе шлюза нет картинки (data[0].b64_json)' }
                if ($item.b64_json -isnot [string] -or $item.b64_json -cmatch '[^A-Za-z0-9+/=]') {
                    throw 'некорректная кодировка картинки'
                }
                $picture = [Convert]::FromBase64String($item.b64_json)
                if (-not (Test-PngFormat $picture)) { throw 'шлюз вернул повреждённый или неподдерживаемый PNG' }
                # Если API не вернул seed, в manifest идёт запрошенный.
                $seedOut = if ($null -ne $item.seed) { [long]$item.seed } else { $seedValue }
                $stem = '{0:D3}-{1:D2}_{2}_s{3}' -f ($p + 1), ($k + 1), (Get-Slug $prompt), $seedOut
                $file = Write-Picture $stem $picture
                $manifestLine = "{0}-{1}`t{2}`t{3}`t{4}`t{5}`t{6}`t{7}`n" -f ($p + 1), ($k + 1), $file, $seedOut, $Size, $Model,
                    ($prompt -replace '[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]+', ' '), (Get-RequestFingerprint $prompt ($k + 1))
                Invoke-ManifestLock { [IO.File]::AppendAllText($manifest, $manifestLine, $manifestEncoding) }
                $done++
                Write-Host ("  готово за {0:N0} с → {1}" -f ((Get-Date) - $t0).TotalSeconds, $file)
            } catch {
                $failed++
                Write-Warning "  не вышло: $($_.Exception.Message)"
            }
        }
    }
} finally {
    # Освобождение — в своём try: сетевой сбой не должен затереть исходную ошибку и итог
    if ($requested -and -not $KeepCard) {
        try {
            $r = Invoke-Gateway '/images/release' @{ model = $releaseId } 60
            if ($r.Status -eq 200) { Write-Host 'Карта освобождена — вернётся gemma4' }
            elseif ($r.Status -eq 409) { Write-Warning 'Карта занята генерацией, освободится сама через 10 минут' }
            else { Write-Warning "Карту освободить не удалось: $(Get-FailText $r)" }
        } catch {
            Write-Warning "Карту освободить не удалось: $($_.Exception.Message)"
        }
    }
    Write-Host ("Итого: {0} готово, {1} не вышло, {2:N0} мин. Папка: {3}" -f $done, $failed,
        ((Get-Date) - $started).TotalMinutes, $OutDir)
}
if ($failed) { exit 3 }    # хотя бы одна картинка не вышла: внешний запуск должен это видеть
