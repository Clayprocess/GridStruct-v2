# 仅在一次性的 GitHub Windows 托管 runner 运行；不修改开发机或企业终端。
param(
    [Parameter(Mandatory)][string] $Zip,
    [Parameter(Mandatory)][string] $Version,
    [Parameter(Mandatory)][string] $Repository
)
$ErrorActionPreference = 'Stop'
if ($env:GITHUB_ACTIONS -ne 'true' -or $env:RUNNER_ENVIRONMENT -ne 'github-hosted' -or $env:RUNNER_OS -ne 'Windows') {
    throw 'Defender 发布门禁只允许一次性 GitHub Windows 托管 runner'
}
$names = @('GridStruct-V2.exe', 'GridStruct-Doc.exe', 'GridStruct-Updater.exe')
$start = Get-Date
$root = Join-Path $env:RUNNER_TEMP 'gridstruct-release-gate'
New-Item -ItemType Directory -Path $root | Out-Null

function Assert-Protection {
    $s = Get-MpComputerStatus
    if (-not ($s.AMServiceEnabled -and $s.AntivirusEnabled -and $s.RealTimeProtectionEnabled -and $s.BehaviorMonitorEnabled) -or $s.AMRunningMode -ne 'Normal') {
        throw 'Defender 未处于主动防护模式，禁止把未检测当作通过'
    }
    if (-not $s.AntivirusSignatureVersion -or $s.AntivirusSignatureAge -gt 1 -or
        -not $s.AntivirusSignatureLastUpdated) {
        throw 'Defender 病毒库未确认在最近一天更新'
    }
    if ($s.AntivirusSignatureLastUpdated -lt (Get-Date).AddDays(-1)) {
        throw 'Defender 病毒库已超过 24 小时'
    }
    Write-Host "Defender engine=$($s.AMEngineVersion) signature=$($s.AntivirusSignatureVersion) updated=$($s.AntivirusSignatureLastUpdated.ToUniversalTime().ToString('o'))"
    "Defender engine: $($s.AMEngineVersion); signatures: $($s.AntivirusSignatureVersion)" >> $env:GITHUB_STEP_SUMMARY
}

function Assert-NoDetection {
    $hits = @(Get-MpThreatDetection | Where-Object { $_.InitialDetectionTime -ge $start })
    if ($hits.Count) {
        # 独立 runner 的新检测一律阻断。记录 ID 和识别出的程序名，不写入原始资源路径。
        $hits | ForEach-Object {
            $hit = $_
            $labels = @(Get-MpThreat | Where-Object ThreatID -eq $hit.ThreatID | ForEach-Object ThreatName)
            $affected = @($names | Where-Object { ($hit.Resources -join ' ') -match [regex]::Escape($_) })
            Write-Host "Defender report: ThreatID=$($hit.ThreatID) Name=$($labels -join ',') EXE=$($affected -join ',')"
        }
        throw 'Defender 出现新检测，请核对日志和对应发布样本后复核'
    }
}

function Expand-Portable([string] $archive, [string] $destination, [string] $label) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $expected = @{}
    $z = [IO.Compression.ZipFile]::OpenRead((Resolve-Path -LiteralPath $archive).Path)
    try {
        foreach ($name in $names) {
            $entry = $z.GetEntry("GridStruct-V2/$name")
            if ($null -eq $entry -or $entry.Length -le 0) { throw "ZIP 内缺少 $label $name" }
            $stream = $entry.Open()
            try { $expected[$name] = (Get-FileHash -InputStream $stream -Algorithm SHA256).Hash }
            finally { $stream.Dispose() }
            "$label $name SHA256: $($expected[$name])" | Tee-Object -FilePath $env:GITHUB_STEP_SUMMARY -Append | Write-Host
        }
    } finally { $z.Dispose() }
    Expand-Archive -LiteralPath $archive -DestinationPath $destination
    $bundle = Join-Path $destination 'GridStruct-V2'
    foreach ($name in $names) {
        $file = Join-Path $bundle $name
        if (-not (Test-Path -LiteralPath $file -PathType Leaf) -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $expected[$name]) {
            throw "$label $name 解压后缺失或摘要不符"
        }
    }
    return $bundle
}

function Scan-Portable([string] $bundle, [string] $label) {
    foreach ($name in $names) {
        $file = Join-Path $bundle $name
        Write-Host "Scanning $label $name"
        $before = (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash
        # 0 也可能表示已清除威胁，故同时检查检测记录及扫描前后摘要。
        & $mp -Scan -ScanType 3 -File $file
        if ($LASTEXITCODE -ne 0) { throw "Defender 扫描 $name 失败（退出码 $LASTEXITCODE）" }
        Assert-NoDetection
        if (-not (Test-Path -LiteralPath $file -PathType Leaf) -or (Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $before) {
            throw "Defender 扫描后 $name 缺失或改变"
        }
        Write-Host "PASS $name $before"
    }
}

try {
    # GitHub Windows Server 镜像默认关闭实时保护并排除 C:/D:；只在此隔离 runner 恢复扫描。
    $prefs = Get-MpPreference
    foreach ($path in @($prefs.ExclusionPath)) {
        if ($path -match '^[CD]:[\\/]?$') { Remove-MpPreference -ExclusionPath $path }
    }
    # 云端特征查询可参与判定，但不自动上传未公开的构建文件。
    Set-MpPreference -DisableRealtimeMonitoring $false -DisableBehaviorMonitoring $false -DisableIOAVProtection $false -MAPSReporting Advanced -SubmitSamplesConsent NeverSend
    $prefs = Get-MpPreference
    if (@($prefs.ExclusionPath | Where-Object { $_ }).Count -or
        @($prefs.ExclusionExtension | Where-Object { $_ }).Count -or
        @($prefs.ExclusionProcess | Where-Object { $_ }).Count) {
        throw 'Defender 仍存在显式排除项，无法证明样本或运行路径受检'
    }
    if ([int]$prefs.MAPSReporting -ne 2 -or [int]$prefs.SubmitSamplesConsent -ne 2) {
        throw '未能确认启用云端查询且不自动上传文件'
    }
    Write-Host "Cloud reporting=$($prefs.MAPSReporting); sample submission=$($prefs.SubmitSamplesConsent)"
    Update-MpSignature
    Assert-Protection
    $platform = Get-ChildItem "$env:ProgramData\Microsoft\Windows Defender\Platform" -Directory |
        Sort-Object LastWriteTime -Descending | ForEach-Object { Join-Path $_.FullName 'MpCmdRun.exe' } |
        Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | Select-Object -First 1
    $mp = if ($platform) { $platform } else { Join-Path $env:ProgramFiles 'Windows Defender\MpCmdRun.exe' }
    if (-not (Test-Path -LiteralPath $mp -PathType Leaf)) { throw '未找到 Defender 扫描命令' }

    & $mp -ValidateMapsConnection
    if ($LASTEXITCODE -ne 0) { throw 'Defender 云端连接未通过，禁止将有限扫描标记为通过' }

    $candidateHash = (Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash
    "Candidate ZIP SHA256: $candidateHash" >> $env:GITHUB_STEP_SUMMARY
    $candidate = Expand-Portable $Zip (Join-Path $root 'candidate') "v$Version"
    Scan-Portable $candidate "v$Version (candidate)"

    # 只使用 GitHub 正式发布、版本低于候选的最高稳定版；PR 同版本也可验证上一版升级。
    $raw = gh api "repos/$Repository/releases?per_page=100"
    if ($LASTEXITCODE -ne 0) { throw '无法读取 GitHub 正式发行记录' }
    $release = $raw | ConvertFrom-Json | Where-Object {
        -not $_.draft -and -not $_.prerelease -and $_.tag_name -match '^v\d+\.\d+\.\d+$' -and
        [version]$_.tag_name.Substring(1) -lt [version]$Version
    } | Sort-Object { [version]$_.tag_name.Substring(1) } -Descending | Select-Object -First 1
    if (-not $release) { throw '未找到可核验的上一正式版本' }
    $filename = "GridStruct-V2-$($release.tag_name)-portable.zip"
    $asset = @($release.assets | Where-Object name -eq $filename)
    if ($asset.Count -ne 1 -or $asset[0].digest -notmatch '^sha256:[A-Fa-f0-9]{64}$') {
        throw '上一正式版缺少唯一便携 ZIP 或 GitHub SHA-256'
    }
    gh release download $release.tag_name --repo $Repository --pattern $filename --dir $root
    if ($LASTEXITCODE -ne 0) { throw '上一正式版下载失败' }
    $previousZip = Join-Path $root $filename
    if ((Get-FileHash -LiteralPath $previousZip -Algorithm SHA256).Hash -ne $asset[0].digest.Substring(7)) {
        throw '上一正式版 ZIP SHA-256 不符'
    }
    $installed = Expand-Portable $previousZip (Join-Path $root 'previous') $release.tag_name
    Scan-Portable $installed "$($release.tag_name) (previous)"
    $oldVersion = $release.tag_name.Substring(1)
    python tools/check_release_upgrade.py $candidate $installed $oldVersion $Version
    if ($LASTEXITCODE -ne 0) { throw '真实便携包增量升级验证失败' }
    Assert-Protection
    Assert-NoDetection
    foreach ($name in $names) {
        if ((Get-FileHash -LiteralPath (Join-Path $candidate $name) -Algorithm SHA256).Hash -ne
            (Get-FileHash -LiteralPath (Join-Path $installed $name) -Algorithm SHA256).Hash) {
            throw "升级后 $name 与候选发布文件不一致"
        }
    }
    if ((Get-FileHash -LiteralPath $Zip -Algorithm SHA256).Hash -ne $candidateHash) {
        throw '原发布 ZIP 在门禁期间发生变化'
    }
    'PASS: Defender three EXEs and previous-to-candidate upgrade' >> $env:GITHUB_STEP_SUMMARY
} catch {
    # 避免只有红灯没有诊断依据；失败仍阻断 GitHub Release 及 R2。
    try { Assert-NoDetection } catch { Write-Host $_.Exception.Message }
    throw
}
