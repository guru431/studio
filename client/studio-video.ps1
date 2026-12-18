<#
.SYNOPSIS
  Пакетное оживление картинок папки через API совместимого шлюза.

.DESCRIPTION
  Скрипт вызывает POST <Url>/videos (формат OpenAI Videos) напрямую. Задайте STUDIO_GATEWAY_URL,
  STUDIO_GATEWAY_TOKEN и STUDIO_VIDEO_MODEL. -ListModels читает каталог API.

  Берутся картинки .jpg .jpeg .png .webp прямо в -Folder (без подпапок), по имени; файлы
  больше 20 МБ пропускаются с предупреждением. Ролики ложатся рядом с картинкой под именами
  <имя>_<N>s_s<seed>_<отпечаток>.mp4 (занятое имя не перезаписывается — к нему добавляется
  -2, -3, …), рядом — журнал video-manifest.tsv (картинка, ролик, seed, длительность, качество,
  дорисовка, вариант, откуда промпт, промпт, модель, отпечаток).

  Промпт картинки: <имя>.txt рядом (UTF-8, целиком) → иначе -Prompt → иначе сохранённый авто-
  промпт в .studio-video-prompts/<SHA-256 картинки>/<имя с расширением>.txt → иначе служба придумает.
  -ReuseAutoPrompt разрешает повторно использовать промпт по имени после замены картинки,
  в том числе старый <имя>.auto.txt при единственной картинке с таким именем без расширения.

  Задания уходят очередью: скрипт шлёт все, пока служба принимает; «очередь полна» (429) —
  ждёт, пока выйдут отправленные, и досылает; «карта или служба недоступна» (503) — задание
  уходит в конец очереди и повторяется через 5 с, всего до 3 попыток. Сетевой сбой при отправке
  не повторяется: запрос мог дойти и начать рендер, повтор сделал бы ролик дважды, — несделанное
  доделает повторный запуск по журналу. Повторный запуск пропускает ролик, если в журнале
  есть ролик для того же имени исходника с тем же отпечатком и его файл на месте. Переименование
  исходника создаёт новое задание. Отпечаток — sha256 содержимого картинки,
  модели, seed (если задан -Seed), длительности, качества, дорисовки, номера варианта и своего
  промпта (<имя>.txt или -Prompt; сохранённый автопромпт в него не входит): смена
  любого из них — новый ролик. Строки журнала прежней версии (без отпечатка) сверяются только
  по имени картинки, длительности, качеству, дорисовке и варианту — смены промпта, seed, модели
  и содержимого картинки по ним не видно, скрипт об этом предупреждает. -Redo — сделать заново.

  Принятые задания записываются в .studio-video-pending и опрашиваются при запуске с тем же
  шлюзом и отпечатком. Окончательный отказ и три временных сбоя прерывают опрос.
  Если готовый ролик не удалось скачать или записать, задание остаётся у шлюза до истечения
  срока хранения (30 минут с готовности). Скрипт печатает URL для повторного GET с тем же ключом.

  Код выхода: 0 — все ролики готовы или уже были; 3 — хотя бы один не вышел (не отправлен,
  не сделан службой, не скачался, картинка больше 20 МБ или промпт длиннее предела); 1 — скрипт
  остановился с ошибкой (нет ключа, папки, картинок) или неверные параметры.

  При необходимости соберите локальную копию с выбранным ключом из файла .env:
    powershell -File studio-video.ps1 -MakeLocal -VaultPath vault.env -VaultKey MEDIA_API_KEY
  Рядом появится studio-video.local.ps1 (в .gitignore) — дальше запускайте её; её можно
  переносить на другие компьютеры как есть. Ключ на один запуск — параметром -Token.

  При долгой загрузке модели задайте -Timeout. Если шлюз использует общий слот,
  -ReleaseModel задаёт его имя для освобождения. -KeepCard пропускает освобождение.
  Ctrl+C прекращает опрос. Рендер может продолжиться. Для возобновления запустите клиент
  с тем же шлюзом, исходником и параметрами.

.PARAMETER Folder
  Папка с картинками; ролики и журнал ложатся туда же.
.PARAMETER Prompt
  Общий промпт для картинок без своего <имя>.txt.
.PARAMETER Seconds
  Длительность ролика, целые секунды от 1 до 30 (по умолчанию 5). Длиннее 5 с — склейка
  кусков по 5 с, она «уплывает».
.PARAMETER Quality
  fast, standard, high или native, если модель поддерживает этот режим.
.PARAMETER NoSmooth
  Без дорисовки кадров: 16 кадров/с вместо 32.
.PARAMETER Count
  Сколько вариантов на каждую картинку (1–20).
.PARAMETER Seed
  Начальный seed. Пусто — случайный у каждого ролика; задан — seed, seed+1, … для -Count
  вариантов одной картинки.
.PARAMETER Redo
  Делать заново и то, что уже есть в журнале.
.PARAMETER KeepCard
  Не освобождать карту в конце.
.PARAMETER Model
  Точный идентификатор или алиас модели в API. Источник по умолчанию — STUDIO_VIDEO_MODEL.
.PARAMETER Url
  База API видео шлюза или STUDIO_GATEWAY_URL.
.PARAMETER Token
  Ключ шлюза. Можно передать его в STUDIO_GATEWAY_TOKEN.
.PARAMETER MakeLocal
  Собрать рядом studio-video.local.ps1 с выбранным ключом из файла .env.
.PARAMETER VaultPath
  Файл vault для -MakeLocal.
.PARAMETER VaultKey
  Имя переменной ключа в файле vault.
.PARAMETER GatewayUrl
  Адрес шлюза (база API, как -Url): -MakeLocal впишет его в копию умолчанием -Url. Без него — нынешнее
  умолчание -Url этого скрипта.

.EXAMPLE
  powershell -File studio-video.ps1 -ListModels
.EXAMPLE
  powershell -File studio-video.ps1 -Folder .\photos -Model video-model -Seconds 8 -Quality high -Count 2 -Seed 100
#>
[CmdletBinding(DefaultParameterSetName = 'Run')]
param(
    [Parameter(ParameterSetName = 'Run', Mandatory = $true)][string]$Folder,
    [Parameter(ParameterSetName = 'Run')][string]$Prompt = '',
    [Parameter(ParameterSetName = 'Run')][ValidateRange(1, 30)][int]$Seconds = 5,
    [Parameter(ParameterSetName = 'Run')][ValidateSet('fast', 'standard', 'high', 'native')][string]$Quality = 'standard',
    [Parameter(ParameterSetName = 'Run')][switch]$NoSmooth,
    [Parameter(ParameterSetName = 'Run')][ValidateRange(1, 20)][int]$Count = 1,
    [Parameter(ParameterSetName = 'Run')][Nullable[long]]$Seed = $null,
    [Parameter(ParameterSetName = 'Run')][switch]$Plan,
    [Parameter(ParameterSetName = 'Run')][switch]$PlanJson,
    [Parameter(ParameterSetName = 'Run')][switch]$Redo,
    [Parameter(ParameterSetName = 'Run')][switch]$ReuseAutoPrompt,
    [Parameter(ParameterSetName = 'Run')][switch]$KeepCard,
    [Parameter(ParameterSetName = 'Run')][string]$Model = $env:STUDIO_VIDEO_MODEL,
    [Parameter(ParameterSetName = 'Run')][string]$ReleaseModel = '',
    [Parameter(ParameterSetName = 'ListModels')][Parameter(ParameterSetName = 'Run')]
    [ValidateRange(1, 3600)][int]$Timeout = 300,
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
$ProgressPreference = 'SilentlyContinue'
if ([int][Net.ServicePointManager]::SecurityProtocol -ne 0) {
    [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
}
$PollSec = 5                           # опрос заданий и пауза перед повтором отправки после 503
$SendTries = 3                         # попыток отправки задания, на которые служба отвечает 503
$Plan = $Plan -or $PlanJson
if ($PlanJson) { $WarningPreference = 'SilentlyContinue' }
$MaxPrompt = 4000                      # предел API видео
$MaxImage = 20MB
$MaxSeed = 4294967295
$Mime = @{ '.jpg' = 'image/jpeg'; '.jpeg' = 'image/jpeg'; '.png' = 'image/png'; '.webp' = 'image/webp' }
$Utf8Bom = New-Object Text.UTF8Encoding $true
$Utf8NoBom = New-Object Text.UTF8Encoding $false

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
    $target = Join-Path $PSScriptRoot 'studio-video.local.ps1'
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

if (-not $Token) { $Token = $env:STUDIO_GATEWAY_TOKEN }
if (-not $Token) { $Token = $EmbeddedKey }
if (-not $Token -and -not $Plan) {
    throw 'Нет ключа шлюза. Задайте STUDIO_GATEWAY_TOKEN, -Token или соберите копию через -MakeLocal'
}
if (-not $Url) { $Url = $env:STUDIO_GATEWAY_URL }
if (-not $Plan -and $Url -notmatch '^https?://[^\s''"`?#]+\z') { throw 'Укажите базу API через -Url или STUDIO_GATEWAY_URL' }
$Url = ([string]$Url).TrimEnd('/')
function Get-CodePointCount([string]$Text) {
    return $Text.Length - [Regex]::Matches($Text, '[\uD800-\uDBFF][\uDC00-\uDFFF]').Count
}

if (-not $ListModels) {
    if ([string]::IsNullOrWhiteSpace($Model)) {
        throw 'Укажите -Model или STUDIO_VIDEO_MODEL. Каталог доступен через -ListModels'
    }
    if (-not (Test-Path -LiteralPath $Folder -PathType Container)) { throw "Нет папки: $Folder" }
    $Folder = (Resolve-Path -LiteralPath $Folder).ProviderPath
    $common = $Prompt.Trim()
    if ((Get-CodePointCount $common) -gt $MaxPrompt) { throw "Общий промпт длиннее $MaxPrompt символов" }
    if ($null -ne $Seed -and ($Seed -lt 0 -or $Seed + $Count - 1 -gt $MaxSeed)) { throw "Seed — от 0 до $MaxSeed" }
}
$releaseId = if ($ReleaseModel) { $ReleaseModel } else { $Model }
$smoothText = if ($NoSmooth) { 'false' } else { 'true' }

Add-Type -AssemblyName System.Net.Http
$handler = [Net.Http.HttpClientHandler]::new()
$handler.AllowAutoRedirect = $false
$Http = [Net.Http.HttpClient]::new($handler)
$Http.Timeout = [TimeSpan]::FromSeconds($Timeout)
if (-not $Plan) { $Http.DefaultRequestHeaders.Authorization = New-Object Net.Http.Headers.AuthenticationHeaderValue('Bearer', $Token) }

# Запрос к шлюзу: код ответа, тело байтами и текстом (UTF-8 — сами, без угадывания кодировки).
# Ждём ответ кусочками по 250 мс: так Ctrl+C прерывает и долгий запрос.
function Invoke-Gateway([string]$Method, [string]$Path, $Json = $null, $Form = $null, [string]$ImageFile = '',
                        [string]$Digest = '', [switch]$Binary) {
    # Картинка читается до запроса: сбой чтения — не «шлюз недоступен». Не через if-выражение:
    # оно развернуло бы массив байтов в object[]
    $imageBytes = $null
    if ($ImageFile) { $imageBytes = Read-SourceImage $ImageFile }
    if ($ImageFile -and ($imageBytes.Length -gt $MaxImage -or (Get-Sha256 $imageBytes) -ne $Digest)) {
        throw 'исходник изменился после планирования — запустите пакет заново'
    }
    $request = New-Object Net.Http.HttpRequestMessage -ArgumentList (New-Object Net.Http.HttpMethod $Method), "$Url$Path"
    $response = $null
    try {
        if ($ImageFile) {
            $content = New-Object Net.Http.MultipartFormDataContent
            foreach ($entry in $Form.GetEnumerator()) {
                $value = [Convert]::ToString($entry.Value, [Globalization.CultureInfo]::InvariantCulture)
                $content.Add((New-Object Net.Http.StringContent($value, [Text.Encoding]::UTF8)), $entry.Key)
            }
            $ext = [IO.Path]::GetExtension($ImageFile).ToLowerInvariant()
            $file = New-Object Net.Http.ByteArrayContent -ArgumentList (,$imageBytes)
            $file.Headers.ContentType = New-Object Net.Http.Headers.MediaTypeHeaderValue($Mime[$ext])
            # Имя файла — своё, не владельца: в журналы службы оно попадать не должно
            $content.Add($file, 'input_reference', "input$ext")
            $request.Content = $content
        } elseif ($null -ne $Json) {
            $request.Content = New-Object Net.Http.StringContent(($Json | ConvertTo-Json -Compress),
                [Text.Encoding]::UTF8, 'application/json')
        }
        $task = $Http.SendAsync($request)
        while (-not $task.Wait(250)) { }
        $response = $task.Result
        $bytes = $response.Content.ReadAsByteArrayAsync().GetAwaiter().GetResult()
        $status = [int]$response.StatusCode
        $text = if ($Binary -and $status -eq 200) { '' } else { [Text.Encoding]::UTF8.GetString($bytes) }
        return [pscustomobject]@{ Status = $status; Bytes = $bytes; Text = $text }
    } catch {
        $e = $_.Exception
        while ($e.InnerException -and ($e -is [Management.Automation.MethodInvocationException] -or
                $e -is [AggregateException] -or $e -is [Net.Http.HttpRequestException])) { $e = $e.InnerException }
        if ($e -is [Threading.Tasks.TaskCanceledException]) { throw "шлюз не ответил за $Timeout с" }
        throw "шлюз недоступен ($Url): $($e.Message)"
    } finally {
        if ($response) { $response.Dispose() }
        $request.Dispose()
    }
}

function Read-Json([string]$Text) {
    try { return $Text | ConvertFrom-Json } catch { return $null }
}

# Причина отказа: error.message (формат OpenAI), error строкой или detail; иначе — начало тела.
function Get-Reason([string]$Text) {
    $j = Read-Json $Text
    if ($j) {
        if ($j.error.message) { return "$($j.error.message)" }
        if ($j.error) { return "$($j.error)" }
        if ($j.detail) { return "$($j.detail)" }
    }
    if ($Text.Length -gt 300) { return $Text.Substring(0, 300) + '…' }
    return $Text
}

function Get-FailText($Response) {
    $reason = Get-Reason $Response.Text
    switch ($Response.Status) {
        400 { return "запрос отклонён (400): $reason" }
        401 { return "шлюз не принял ключ (401): ключ неверный или отозван — пересоберите копию через -MakeLocal" }
        403 { return "ключу не разрешён этот маршрут или модель (403): $reason" }
        404 { return "нет такого задания (404): $reason" }
        409 { return "не готово (409): $reason" }
        429 { return "очередь службы полна (429): $reason" }
        503 { return "карта или служба недоступна (503): $reason" }
        default { return "шлюз ответил $($Response.Status): $reason" }
    }
}

if ($ListModels) {
    try {
        $r = Invoke-Gateway 'GET' '/models'
        if ($r.Status -ne 200) { throw (Get-FailText $r) }
        Write-Output $r.Text
        return
    } finally { $Http.Dispose() }
}

$rng = [Security.Cryptography.RandomNumberGenerator]::Create()    # один на скрипт: Fill в .NET Framework нет
function New-Seed {
    $bytes = New-Object byte[] 4
    $rng.GetBytes($bytes)
    return [long][BitConverter]::ToUInt32($bytes, 0)
}

function Format-Span([TimeSpan]$Span) {
    if ($Span.TotalSeconds -lt 60) { return ('{0:N0} с' -f $Span.TotalSeconds) }
    return ('{0} мин {1} с' -f [int][Math]::Floor($Span.TotalMinutes), $Span.Seconds)
}

function Add-ManifestLine([string[]]$Cells) {
    # Ячейка — без табуляции и любых разделителей строк Unicode (тот же класс у Python-версии)
    $line = ($Cells | ForEach-Object { $_ -replace '[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]+', ' ' }) -join "`t"
    if ([IO.File]::Exists($manifest)) {
        $stream = [IO.File]::Open($manifest, 'Open', 'ReadWrite')
        try {
            if ($stream.Length) {
                $stream.Position = $stream.Length - 1
                if ($stream.ReadByte() -notin 10, 13) { $stream.WriteByte(10) }
            }
        } finally { $stream.Dispose() }
    }
    [IO.File]::AppendAllText($manifest, $line + "`r`n", $Utf8Bom)    # BOM — только в новом файле
}

function Get-Label($Job) { return "ролик $($Job.N)/$total $($Job.Image.Name)" }

function Show-Detail($Job, [string]$Text) {
    if ($Job.Detail -ne $Text) {
        $Job.Detail = $Text
        Write-Host "$(Get-Label $Job): $Text"
    }
}

function Remove-Video($Job) {
    try {
        $r = Invoke-Gateway 'DELETE' "/videos/$($Job.Id)"
        if ($r.Status -ne 200 -and $r.Status -ne 404) { Write-Warning "$(Get-Label $Job): задание не удалено — $(Get-FailText $r)" }
    } catch {
        Write-Warning "$(Get-Label $Job): задание не удалено — $($_.Exception.Message)"
    }
}

function Send-Video($Job) {
    $form = [ordered]@{ model = $Model; seconds = $Seconds; quality = $Quality; smooth = $smoothText; seed = $Job.Seed }
    if ($Job.Prompt) { $form.prompt = $Job.Prompt }
    return Invoke-Gateway 'POST' '/videos' -Form $form -ImageFile $Job.Image.FullName -Digest $Job.Digest
}

function Keep-CompletedVideo($Job, [string]$Why) {
    Write-Warning ("$(Get-Label $Job): $Why. До истечения срока хранения (30 мин с готовности) " +
        "скачайте повторно: GET $Url/videos/$($Job.Id)/content с тем же Bearer-ключом")
    $script:failed++
    return $true
}

# Список заданий службы одним запросом (id → объект): опрос по заданию упёрся бы в предел
# запросов ключа (rpm) уже на паре десятков роликов. $null — список не получен ($script:listError).
function Get-Listing {
    $script:listError = ''
    $script:listPermanent = $false
    try { $r = Invoke-Gateway 'GET' '/videos' }
    catch { $script:listError = "нет ответа: $($_.Exception.Message)"; return $null }
    if ($r.Status -ne 200) {
        $script:listError = Get-FailText $r
        $script:listPermanent = $r.Status -lt 500 -and $r.Status -notin @(408, 425, 429)
        return $null
    }
    $obj = if ($r.Text.TrimStart().StartsWith('{')) { Read-Json $r.Text } else { $null }
    if ($obj.data -isnot [array]) {
        $script:listError = 'служба вернула неверный список заданий — повторю'
        return $null
    }
    $map = [Collections.Generic.Dictionary[string, object]]::new([StringComparer]::Ordinal)
    foreach ($v in $obj.data) {
        if ($v -isnot [pscustomobject] -or $v.id -isnot [string] -or -not $v.id) {
            $script:listError = 'служба вернула неверный список заданий — повторю'
            return $null
        }
        $map[$v.id] = $v
    }
    return $map
}

function Test-VideoFormat([byte[]]$Data) {
    $boxes = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
    $offset = 0
    while ($offset + 8 -le $Data.Length) {
        $size = (([long]$Data[$offset] * 256 + $Data[$offset + 1]) * 256 + $Data[$offset + 2]) * 256 + $Data[$offset + 3]
        $kind = [Text.Encoding]::ASCII.GetString($Data, $offset + 4, 4)
        $header = 8
        if ($size -eq 1) {
            if ($offset + 16 -gt $Data.Length) { return $false }
            $header = 16
            $size = [Net.IPAddress]::NetworkToHostOrder([BitConverter]::ToInt64($Data, $offset + 8))
        }
        if ($size -lt $header -or $size -gt $Data.Length - $offset) { return $false }
        if ($size -gt $header) { [void]$boxes.Add($kind) }
        $offset += [int]$size
    }
    return $offset -eq $Data.Length -and $boxes.Contains('ftyp') -and $boxes.Contains('moov') -and $boxes.Contains('mdat')
}

# Ход одного задания по списку; $true — задание закончено (готово, не вышло или пропало у службы).
function Update-Video($Job, $Listing) {
    if ($null -eq $Listing) { Show-Detail $Job $script:listError; return $false }
    if (-not $Listing.ContainsKey($Job.Id)) {
        Write-Warning "$(Get-Label $Job): состояние задания $($Job.Id) неизвестно — служба его не вернула"
        $script:failed++
        return $true
    }
    $obj = $Listing[$Job.Id]
    if ($obj.status -cnotin @('queued', 'in_progress', 'completed', 'failed')) {
        $Job.InvalidStatus++
        if ($Job.InvalidStatus -lt 3) {
            Show-Detail $Job 'служба вернула неизвестный статус — повторю'
            return $false
        }
        Write-Warning "$(Get-Label $Job): опрос остановлен — служба вернула неизвестный статус"
        $script:failed++
        return $true
    }
    $Job.InvalidStatus = 0
    if ($obj.status -eq 'completed') { $Job.Completed = $true }
    if ($obj.detail) { Show-Detail $Job "$($obj.detail)" }
    if ($obj.status -eq 'in_progress' -and -not $Job.Running) { $Job.Running = Get-Date }
    # Автопромпт общий для вариантов одной картинки, полное имя включает расширение.
    if (-not $Job.Prompt -and "$($obj.prompt_source)" -eq 'auto' -and $obj.prompt -and
            $autoSaved.Add($Job.Image.Name)) {
        $autoFile = "$($Job.Image.Name).txt"
        try {
            [void][IO.Directory]::CreateDirectory($autoDir)
            $bound = Join-Path $autoDir $Job.Digest
            [void][IO.Directory]::CreateDirectory($bound)
            [IO.File]::WriteAllText((Join-Path $bound $autoFile), "$($obj.prompt)".Trim(), $Utf8NoBom)
            [IO.File]::WriteAllText((Join-Path $autoDir $autoFile), "$($obj.prompt)".Trim(), $Utf8NoBom)
            Write-Host "$(Get-Label $Job): промпт службы сохранён в .studio-video-prompts/$autoFile"
        } catch {
            Write-Warning "$(Get-Label $Job): промпт службы не записался — $($_.Exception.Message)"
        }
    }
    if ($obj.status -eq 'failed') {
        $why = if ($obj.error.message) { "$($obj.error.message)" } else { 'служба не назвала причину' }
        Write-Warning "$(Get-Label $Job): не вышел — $why"
        Remove-Video $Job
        Remove-Receipt $Job
        $script:failed++
        return $true
    }
    if ($obj.status -ne 'completed') { return $false }

    $why = ''
    try {
        $c = Invoke-Gateway 'GET' "/videos/$($Job.Id)/content" -Binary
        if ($c.Status -ne 200) { $why = Get-FailText $c }
        elseif (-not (Test-VideoFormat $c.Bytes)) { $why = 'шлюз вернул повреждённый или неподдерживаемый MP4' }
    } catch { $why = $_.Exception.Message }
    if ($why) {
        # Готовый ролик служба держит 30 минут: сетевой сбой не повод его терять
        $Job.Tries++
        if ($Job.Tries -lt 3) { Show-Detail $Job "не скачался ($why), повторю"; return $false }
        return (Keep-CompletedVideo $Job "не скачался — $why")
    }
    $seedOut = if ($null -ne $obj.seed) { [long]$obj.seed } else { $Job.Seed }
    # Отпечаток в имени разводит картинки с одним именем и разные запросы; занятое имя не
    # перезаписывается (-Redo с тем же seed), а недописанный файл не ляжет под именем ролика
    $stem = '{0}_{1}s_s{2}_{3}' -f $Job.Base, $Seconds, $seedOut, $Job.Key.Substring(0, 8)
    $file = "$stem.mp4"
    $part = Join-Path $Folder ('.studio-video-{0:N}.part' -f [Guid]::NewGuid())
    $ownPart = $false
    try {
        $stream = [IO.File]::Open($part, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write)
        $ownPart = $true
        try { $stream.Write($c.Bytes, 0, $c.Bytes.Length) } finally { $stream.Dispose() }
        for ($n = 2; ; $n++) {
            $path = Join-Path $Folder $file
            try { [IO.File]::Move($part, $path); break }
            catch {
                if (-not (Test-Path -LiteralPath $path)) { throw }
                $file = "$stem-$n.mp4"
            }
        }
        $promptOut = if ($Job.Prompt) { $Job.Prompt } else { "$($obj.prompt)" }
        $sourceOut = if ($Job.Source) { $Job.Source } elseif ($obj.prompt_source) { "$($obj.prompt_source)" } else { 'auto' }
        Add-ManifestLine @($Job.Image.Name, $file, "$seedOut", "$Seconds", $Quality, $smoothText, "$($Job.Variant)",
                           $sourceOut, $promptOut, $Model, $Job.Key, $Job.Id)
    } catch {
        $e = $_.Exception
        if ($e.InnerException) { $e = $e.InnerException }
        return (Keep-CompletedVideo $Job "не записался — $($e.Message)")
    } finally {
        if ($ownPart) { try { [IO.File]::Delete($part) } catch { } }
    }
    Remove-Video $Job
    Remove-Receipt $Job
    $script:done++
    $from = if ($Job.Running) { $Job.Running } else { $Job.Sent }
    Write-Host "$(Get-Label $Job): готово за $(Format-Span ((Get-Date) - $from)) → $file"
    return $true
}

$receipts = Join-Path $Folder '.studio-video-pending'
function Get-Receipt($Job, [switch]$Legacy) {
    $identity = $Url + [char]10 + $Job.Key
    if (-not $Legacy) { $identity = "$identity`n$($Job.Image.Name)" }
    $id = Get-Sha256 ([Text.Encoding]::UTF8.GetBytes($identity))
    return Join-Path $receipts "$id.json"
}

$folderLock = $null
$actions = [Collections.Generic.List[object]]::new()
$boundReceipts = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)

function Add-PlanAction($Number, $Variant, $Action, $Reason) {
    if ($Plan) { $actions.Add([pscustomobject]@{ input = $Number; variant = $Variant; action = $Action; reason = $Reason }) }
}

try {
if (-not $Plan) {
    $folderLock = [IO.File]::Open((Join-Path $Folder '.studio-video.lock'), 'OpenOrCreate', 'ReadWrite', 'ReadWrite')
    try { $folderLock.Lock(0, 1) } catch { throw 'папку уже обрабатывает другой видеоклиент' }
}
$manifest = Join-Path $Folder 'video-manifest.tsv'
$autoDir = Join-Path $Folder '.studio-video-prompts'
$header = @('image', 'video', 'seed', 'seconds', 'quality', 'smooth', 'variant', 'prompt_source', 'prompt', 'model',
            'fingerprint', 'job_id')
$recorded = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$completedJobs = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$legacy = @{}
$rows = @()
if (Test-Path -LiteralPath $manifest) {
    $rows = [IO.File]::ReadAllLines($manifest, [Text.Encoding]::UTF8)
    if (-not $Plan -and $rows.Count -gt 0 -and ($rows[0] -ceq ($header[0..8] -join "`t") -or $rows[0] -ceq ($header[0..10] -join "`t"))) {
        # Журнал прежней версии (без модели и отпечатка): шапку — с новыми столбцами, строки как есть
        $rows[0] = $header -join "`t"
        $part = Join-Path $Folder ('.studio-video-{0:N}.part' -f [Guid]::NewGuid())
        $stream = [IO.File]::Open($part, 'CreateNew', 'Write')
        try {
            try {
                $writer = [IO.StreamWriter]::new($stream, $Utf8Bom)
                try { foreach ($line in $rows) { $writer.WriteLine($line) } } finally { $writer.Dispose() }
            } finally { $stream.Dispose() }
            [IO.File]::Replace($part, $manifest, [NullString]::Value)
        } finally { [IO.File]::Delete($part) }
    }
    foreach ($row in $rows) {
        $c = $row.Split("`t")
        if ($c.Count -lt 9 -or $c[0] -eq 'image') { continue }
        $savedVideo = Get-Item -LiteralPath (Join-Path $Folder $c[1]) -ErrorAction SilentlyContinue
        if (-not $savedVideo -or $savedVideo.PSIsContainer -or -not $savedVideo.Length) { continue }
        if ($c.Count -ge 12) { [void]$completedJobs.Add("$($c[0])`t$($c[10])`t$($c[11])") }
        if ($c.Count -ge 11 -and $c[10]) { [void]$recorded.Add("$($c[0])`t$($c[10])") }
        else { $legacy[(@($c[0], $c[3], $c[4], $c[5], $c[6]) -join "`t")] = $true }
    }
}
if (-not $Plan -and -not @($rows | Where-Object { $_.Trim() }).Count) {
    # Журнала нет или в нём ни одной строки (пустой файл, один BOM) — начать с шапки
    [IO.File]::WriteAllText($manifest, '')
    Add-ManifestLine $header
}
$sha = [Security.Cryptography.SHA256]::Create()
function Read-SourceImage([string]$File) {
    $stream = [IO.File]::OpenRead($File)
    try {
        $reader = [IO.BinaryReader]::new($stream)
        return ,($reader.ReadBytes($MaxImage + 1))
    } finally { $stream.Dispose() }
}

function Get-Sha256([byte[]]$Bytes) { return ([BitConverter]::ToString($sha.ComputeHash($Bytes)) -replace '-', '').ToLowerInvariant() }

# Файлы с точкой в начале имени («._IMG.jpg» macOS с флешки) — не картинки, как у Python-версии
$images = @(Get-ChildItem -LiteralPath $Folder -File |
    Where-Object { $Mime.ContainsKey($_.Extension.ToLowerInvariant()) -and -not $_.Name.StartsWith('.') } |
    Sort-Object { $_.Name.ToLowerInvariant() })
if ($images.Count -eq 0 -and -not $Plan) { throw "В папке $Folder нет картинок (.jpg .jpeg .png .webp)" }
$byStem = @{}
foreach ($img in $images) { $byStem[[IO.Path]::GetFileNameWithoutExtension($img.Name)]++ }

$done = 0
$failed = 0
$skipped = 0
$legacySkipped = 0
$todo = New-Object Collections.ArrayList
$smoothLabel = if ($NoSmooth) { 'без дорисовки' } else { 'с дорисовкой' }
if (-not $PlanJson) { Write-Host "Папка $Folder`: картинок $($images.Count); $Seconds с, $Quality, $smoothLabel, вариантов $Count" }
$sourceNumber = 0
foreach ($img in $images) {
    $sourceNumber++
    if ($img.Name -match '[\t\n\v\f\r\x1c-\x1e\x85\u2028\u2029]') { throw 'Переименуйте файл с разделителем строк или столбцов' }
    if ($img.Length -gt $MaxImage) {
        for ($v = 1; $v -le $Count; $v++) { Add-PlanAction $sourceNumber $v 'error' 'source_too_large' }
        Write-Warning "$($img.Name): больше 20 МБ — пропущена"
        $failed += $Count
        continue
    }
    try { $imageBytes = Read-SourceImage $img.FullName }
    catch {
        for ($v = 1; $v -le $Count; $v++) { Add-PlanAction $sourceNumber $v 'error' 'unreadable_source' }
        Write-Warning "$($img.Name): не удалось прочитать исходник — $($_.Exception.Message)"
        $failed += $Count
        continue
    }
    if ($imageBytes.Length -gt $MaxImage) {
        for ($v = 1; $v -le $Count; $v++) { Add-PlanAction $sourceNumber $v 'error' 'source_too_large' }
        Write-Warning "$($img.Name): больше 20 МБ — пропущена"
        $failed += $Count
        continue
    }
    $digest = Get-Sha256 $imageBytes
    $base = [IO.Path]::GetFileNameWithoutExtension($img.Name)
    $own = Join-Path $Folder "$base.txt"
    $saved = Join-Path $autoDir "$($img.Name).txt"
    if (-not $ReuseAutoPrompt) { $saved = Join-Path (Join-Path $autoDir $digest) "$($img.Name).txt" }
    if ($ReuseAutoPrompt -and -not (Test-Path -LiteralPath $saved -PathType Leaf) -and $byStem[$base] -eq 1) {
        $saved = Join-Path $Folder "$base.auto.txt"
    }
    $text = ''
    $source = ''
    if (Test-Path -LiteralPath $own -PathType Leaf) { $text = [IO.File]::ReadAllText($own, [Text.Encoding]::UTF8).Trim() }
    if ($text) { $source = 'file'; $label = "свой ($base.txt)" }
    elseif ($common) { $text = $common; $source = 'common'; $label = 'общий' }
    else {
        if (Test-Path -LiteralPath $saved -PathType Leaf) { $text = [IO.File]::ReadAllText($saved, [Text.Encoding]::UTF8).Trim() }
        if ($text) { $source = 'auto'; $label = 'авто (сохранён)' } else { $label = 'придумает служба' }
    }
    if ((Get-CodePointCount $text) -gt $MaxPrompt) {
        for ($v = 1; $v -le $Count; $v++) { Add-PlanAction $sourceNumber $v 'error' 'prompt_too_long' }
        Write-Warning "$($img.Name): промпт длиннее $MaxPrompt символов — пропущена"
        $failed += $Count
        continue
    }
    # Отпечаток запроса (тот же у Python-версии): промпт — только свой; придуманный
    # службой и сохранённый автопромпт не входят, иначе повтор переделывал бы готовое
    $ownPrompt = if ($source -eq 'file' -or $source -eq 'common') { $text -replace "\r\n?", "`n" } else { '' }
    $added = 0
    for ($k = 1; $k -le $Count; $k++) {
        $seedValue = if ($null -ne $Seed) { [long]$Seed + $k - 1 } else { New-Seed }
        $seedKey = if ($null -ne $Seed) { "$seedValue" } else { '' }
        $key = Get-Sha256 ([Text.Encoding]::UTF8.GetBytes((@($digest, $Model, $seedKey, "$Seconds", $Quality,
            $smoothText, "$k", $ownPrompt) -join "`n")))
        $job = [pscustomobject]@{ N = $todo.Count + 1; Image = $img; Base = $base; Variant = $k; InputNumber = $sourceNumber
                                Seed = $seedValue; Prompt = $text; Source = $source; Key = $key; Digest = $digest
                                Id = ''; Detail = ''; Sent = $null; Running = $null; Tries = 0
                                Unavailable = 0; InvalidStatus = 0; Completed = $false; RestoredReceipt = '' }
        $hasReceipt = (Test-Path -LiteralPath (Get-Receipt $job)) -or (Test-Path -LiteralPath (Get-Receipt $job -Legacy))
        if (-not $Redo -and -not $hasReceipt -and $recorded.Contains("$($img.Name)`t$key")) {
            Add-PlanAction $sourceNumber $k 'skip' 'recorded'
            if ($Plan -and -not $PlanJson) { Write-Host "$(Get-Label $job): пропустить — совпал отпечаток" }
            $skipped++
            continue
        }
        if (-not $Redo -and -not $hasReceipt -and $legacy.ContainsKey((@($img.Name, "$Seconds", $Quality, $smoothText, "$k") -join "`t"))) {
            $skipped++
            Add-PlanAction $sourceNumber $k 'skip' 'legacy_record'
            if ($Plan -and -not $PlanJson) { Write-Host "$(Get-Label $job): пропустить — старая строка без отпечатка" }
            $legacySkipped++
            continue
        }
        [void]$todo.Add($job)
        $added++
    }
    if ($added -and -not $PlanJson) { Write-Host "  $($img.Name): роликов $added, промпт — $label" }
}
$total = $todo.Count
if ($skipped -and -not $PlanJson) { Write-Host "Уже в журнале — пропущено: $skipped (-Redo — сделать заново)" }
if ($legacySkipped) {
    Write-Warning ("из них $legacySkipped — по строкам журнала прежней версии без отпечатка: смена промпта, " +
        'seed, модели или содержимого картинки по ним не видна; -Redo — сделать заново')
}

function Save-Receipt($Job) {
    [void][IO.Directory]::CreateDirectory($receipts)
    $target = Get-Receipt $Job
    $temp = Join-Path $receipts ([Guid]::NewGuid().ToString('N') + '.part')
    try {
        $entry = @{ id = $Job.Id; fingerprint = $Job.Key; gateway = $Url; seed = $Job.Seed
                    created = [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
        [IO.File]::WriteAllText($temp, ($entry | ConvertTo-Json -Compress), [Text.UTF8Encoding]::new($false))
        [IO.File]::Move($temp, $target)
        $Job.RestoredReceipt = $target
    } finally { [IO.File]::Delete($temp) }
}

function Remove-Receipt($Job) {
    if ($Plan) { return }
    try {
        $path = if ($Job.RestoredReceipt) { $Job.RestoredReceipt } else { Get-Receipt $Job }
        [IO.File]::Delete($path)
    }
    catch { Write-Warning "$(Get-Label $Job): не удалось убрать квитанцию — $($_.Exception.Message)" }
}

$active = New-Object Collections.ArrayList
$pending = New-Object Collections.ArrayList
$legacyReceipts = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
foreach ($job in $todo) {
    $receipt = Get-Receipt $job
    if (-not (Test-Path -LiteralPath $receipt)) {
        $old = Get-Receipt $job -Legacy
        if (-not (Test-Path -LiteralPath $old) -or -not $legacyReceipts.Add($old)) {
            [void]$pending.Add($job)
            continue
        }
        $receipt = $old
    }
    $job.RestoredReceipt = $receipt
    [void]$boundReceipts.Add($receipt)
    try { $entry = Read-Json ([IO.File]::ReadAllText($receipt)) } catch { $entry = $null }
    if ($entry.fingerprint -cne $job.Key -or $entry.gateway -cne $Url -or
        $entry.id -isnot [string] -or $entry.id -cnotmatch '^[A-Za-z0-9_-]{1,128}$' -or
        ($entry.created -isnot [int] -and $entry.created -isnot [long] -and $entry.created -isnot [double])) {
        Add-PlanAction $job.InputNumber $job.Variant 'error' 'invalid_receipt'
        Write-Warning "$(Get-Label $job): состояние принятого задания неизвестно, квитанция не читается"
    } elseif ($completedJobs.Contains("$($job.Image.Name)`t$($job.Key)`t$($entry.id)")) {
        Remove-Receipt $job
        if ($Redo) {
            $job.RestoredReceipt = ''
            [void]$pending.Add($job)
        } else {
            $skipped++
            Add-PlanAction $job.InputNumber $job.Variant 'skip' 'completed_receipt'
            if ($Plan -and -not $PlanJson) { Write-Host "$(Get-Label $job): пропустить — уже готово" }
        }
        continue
    } elseif ([DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - $entry.created -lt 86400) {
        $job.Id = $entry.id
        if ($null -ne $entry.seed) { $job.Seed = $entry.seed }
        elseif ($null -eq $Seed) { $job.Seed = 'unknown' }
        $job.Sent = Get-Date
        [void]$active.Add($job)
        Add-PlanAction $job.InputNumber $job.Variant 'resume' 'receipt'
        if (-not $PlanJson) { Write-Host "$(Get-Label $job): продолжаю опрос задания $($job.Id)" }
        continue
    } else {
        Add-PlanAction $job.InputNumber $job.Variant 'error' 'expired_receipt'
        Write-Warning "$(Get-Label $job): истёк срок проверки задания $($entry.id)"
        Remove-Receipt $job
    }
    $failed++
}
if ($Plan) {
    foreach ($job in $pending) {
        Add-PlanAction $job.InputNumber $job.Variant 'create' $(if ($Redo) { 'redo' } else { 'new' })
        if (-not $PlanJson) { Write-Host "$(Get-Label $job): создать — новый вариант или явный повтор" }
    }
    $orphans = @(
        if ([IO.Directory]::Exists($receipts)) {
            foreach ($path in (Get-ChildItem -LiteralPath $receipts -File -Filter '*.json' | Sort-Object Name)) {
                if ($boundReceipts.Contains($path.FullName)) { continue }
                try { $entry = Read-Json ([IO.File]::ReadAllText($path.FullName)) } catch { $entry = $null }
                $item = [ordered]@{ receipt = $path.Name; status = 'invalid'; reason = 'invalid_receipt'; age_seconds = $null }
                if ($entry.id -is [string] -and $entry.id -cmatch '^[A-Za-z0-9_-]{1,128}$' -and
                        ($entry.created -is [int] -or $entry.created -is [long] -or $entry.created -is [double]) -and
                        $entry.created -ge 0 -and $entry.created -le [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() + 86400) {
                    $item.age_seconds = [long][Math]::Max(0, [DateTimeOffset]::UtcNow.ToUnixTimeSeconds() - [long]$entry.created)
                    $item.status = if ($item.age_seconds -ge 86400) { 'expired' } else { 'active' }
                    $item.reason = if ($entry.gateway -cne $Url) { 'different_gateway' } else { 'source_or_request_changed' }
                }
                $item
            }
        }
    )
    if ($PlanJson) {
        ConvertTo-Json -InputObject @{ actions = @($actions | Sort-Object input, variant); receipts = $orphans } -Depth 4 -Compress
    } else {
        foreach ($item in $orphans) {
            Write-Host "Квитанция $($item.receipt): $($item.status), $($item.reason), возраст (с): $($item.age_seconds)"
        }
    }
    if ($failed) { exit 3 }
    return
}
$planned = $todo
$todo = $pending
$autoSaved = [Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$next = 0
$sent = $active.Count
$full = $active.Count -gt 0
$script:listPermanent = $false
$listFailures = 0
$started = Get-Date
try {
    while ($next -lt $todo.Count -or $active.Count -gt 0) {
        $moved = $false
        $wait = $false
        if ($active.Count -eq 0) { $full = $false }    # своих в очереди нет — пробуем снова после паузы
        $before = $sent
        while ($next -lt $todo.Count -and -not $full) {
            $job = $todo[$next]
            $r = $null
            $why = ''
            # Сетевой сбой не повторяется: запрос мог дойти, повтор сделал бы ролик дважды
            try { $r = Send-Video $job } catch { $why = $_.Exception.Message }
            if ($r -and $r.Status -eq 429) {
                $full = $true
                Write-Host "Очередь службы полна: жду, пока выйдут отправленные (отправлено $sent из $total)"
                break
            }
            # 503 — служба задание не приняла, повтор безопасен: задание — в конец очереди, и
            # остальные ждут паузу вместе с ним (карта недоступна — не примут и их)
            if ($r -and $r.Status -eq 503 -and $job.Unavailable + 1 -lt $SendTries) {
                $job.Unavailable++
                Write-Host "$(Get-Label $job): $(Get-FailText $r) — повторю через $PollSec с"
                $todo.RemoveAt($next)
                [void]$todo.Add($job)
                $wait = $true
                break
            }
            $next++
            $moved = $true
            $obj = if ($r -and $r.Status -ge 200 -and $r.Status -lt 300) { Read-Json $r.Text } else { $null }
            if ($obj -and $obj.id -is [string] -and $obj.id -cmatch '^[A-Za-z0-9_-]{1,128}$') {
                $job.Id = "$($obj.id)"
                $job.Sent = Get-Date
                [void]$active.Add($job)
                $sent++
                try { Save-Receipt $job } catch { throw "квитанция задания $($job.Id) не записалась: $($_.Exception.Message)" }
            } else {
                if (-not $why) { $why = if ($r.Status -ge 300) { Get-FailText $r } else { 'в ответе службы нет id задания' } }
                Write-Warning "$(Get-Label $job): не отправлен — $why"
                $failed++
            }
        }
        if ($sent -ne $before) { Write-Host "Отправлено $sent из $total" }
        $listing = if ($active.Count -gt 0) { Get-Listing } else { $null }
        if ($active.Count -gt 0 -and $null -eq $listing) { $listFailures++ } else { $listFailures = 0 }
        if ($script:listPermanent -or $listFailures -ge 3) {
            Write-Warning "Опрос остановлен — $script:listError"
            $failed += $active.Count + $todo.Count - $next
            break
        }
        foreach ($job in @($active)) {
            if (Update-Video $job $listing) {
                [void]$active.Remove($job)
                $full = $false
                $moved = $true
            }
        }
        if ($wait -or (-not $moved -and ($active.Count -gt 0 -or $full))) { Start-Sleep -Seconds $PollSec }
    }
} finally {
    foreach ($job in $active) {
        if ($job.RestoredReceipt) {
            Write-Warning "$(Get-Label $job): задание $($job.Id) сохранено для повторного опроса"
        }
    }
    $unresolved = @($planned | Where-Object { $_.Id -and -not $_.Completed -and $_.RestoredReceipt -and (Test-Path -LiteralPath $_.RestoredReceipt) })
    if ($KeepCard -or $active.Count -gt 0 -or $unresolved.Count -gt 0) { }
    elseif ($sent -eq 0) { Write-Host 'Ничего не отправлено — карту не трогаю' }
    else {
        try {
            $r = Invoke-Gateway 'POST' '/images/release' -Json @{ model = $releaseId }
            if ($r.Status -eq 200) { Write-Host 'Карта освобождена — вернётся gemma4' }
            elseif ($r.Status -eq 409) { Write-Host "Карта занята: $(Get-Reason $r.Text)" }
            else { Write-Warning "Карту освободить не удалось: $(Get-FailText $r)" }
        } catch {
            Write-Warning "Карту освободить не удалось: $($_.Exception.Message)"
        }
    }
    $Http.Dispose()
    Write-Host ("Итого: готово {0}, не вышло {1}, пропущено {2}, {3:N0} мин. Папка: {4}" -f $done, $failed,
        $skipped, ((Get-Date) - $started).TotalMinutes, $Folder)
}
if ($failed) { exit 3 }    # хотя бы один ролик не вышел: внешний запуск должен это видеть
} finally { if ($folderLock) { $folderLock.Dispose() } }
