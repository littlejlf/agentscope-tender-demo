param([string]$Source, [string]$Destination, [Parameter(Mandatory=$true)][string]$OwnerFile,
      [ValidateRange(1,86400)][int]$LockTimeoutSeconds=90, [switch]$Cleanup)
$ErrorActionPreference = 'Stop'
if ($Cleanup) {
    # 只清理本轮记录的Word实例，校验名称及启动时间以防PID复用。
    if (Test-Path -LiteralPath $OwnerFile) {
        $owner = Get-Content -LiteralPath $OwnerFile -Raw | ConvertFrom-Json
        $owned = Get-Process -Id ([int]$owner.process_id) -ErrorAction SilentlyContinue
        if ($owned -and $owned.ProcessName -eq 'WINWORD' -and $owned.StartTime.ToUniversalTime().Ticks -eq [long]$owner.start_ticks) {
            Stop-Process -Id $owned.Id -Force
        }
    }
    exit 0
}
$word = $null; $document = $null; $stage = 'validate'; $locked = $false
$mutex = New-Object Threading.Mutex($false, 'Local\TenderContractWordConversion')
try {
    $inputFile = (Resolve-Path -LiteralPath $Source).Path
    $targetFile = [IO.Path]::GetFullPath($Destination)
    if ($inputFile -eq $targetFile -or (Test-Path -LiteralPath $targetFile)) { throw '目标必须是新的转换文件' }
    # 串行创建备用Word实例，避免批量并发时将另一组新进程误判为本轮所有者。
    $stage = 'lock'
    try { $locked = $mutex.WaitOne($LockTimeoutSeconds * 1000) } catch [Threading.AbandonedMutexException] { $locked = $true }
    if (-not $locked) { throw '等待独立Word转换锁超时' }
    $existingWordIds = @(Get-Process WINWORD -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
    $stage = 'create'; $word = New-Object -ComObject Word.Application
    $stage = 'owner'
    $newInstances = @(Get-Process WINWORD -ErrorAction SilentlyContinue | Where-Object { $existingWordIds -notcontains $_.Id })
    if ($newInstances.Count -ne 1) {
        [void][Runtime.InteropServices.Marshal]::ReleaseComObject($word); $word = $null
        throw '无法确认独立Word实例，停止以保护已有窗口'
    }
    $owned = $newInstances[0]
    @{process_id=$owned.Id; start_ticks=$owned.StartTime.ToUniversalTime().Ticks} | ConvertTo-Json | Set-Content -LiteralPath $OwnerFile -Encoding utf8
    $stage = 'configure'; $word.Visible = $false; $word.DisplayAlerts = 0; $word.AutomationSecurity = 3
    # 只读打开原件、不加入最近文件；只向调用方创建的临时目录保存DOCX。
    $stage = 'open'; $document = $word.Documents.Open([string]$inputFile, $false, $true, $false)
    $stage = 'save'; $document.SaveAs2([string]$targetFile, 16)
    Write-Output 'Word临时转换完成'
} catch {
    # COM异常可能包含原文或路径，父进程仅根据退出码输出安全摘要。
    [Console]::Error.WriteLine("word_com_failed stage=$stage hresult=$($_.Exception.HResult) type=$($_.Exception.GetType().Name) line=$($_.InvocationInfo.ScriptLineNumber)")
    exit 1
} finally {
    try {
        if ($document) { $document.Close(0); [void][Runtime.InteropServices.Marshal]::ReleaseComObject($document) }
        if ($word) { $word.Quit(); [void][Runtime.InteropServices.Marshal]::ReleaseComObject($word) }
    } finally {
        if ($locked) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}
