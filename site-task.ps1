param(
    [ValidateSet('Install','Start','Status','Disable','Enable','Remove')]
    [string] $Action = 'Status'
)
$ErrorActionPreference = 'Stop'
$taskName = 'SafetyWorkbench-LocalSite-18080'
$pythonPath = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
$watchScript = Join-Path $PSScriptRoot 'site_guard.py'
$watchArgs = '-B "' + $watchScript + '" watch'
$service = New-Object -ComObject Schedule.Service
$service.Connect()
$folder = $service.GetFolder('\')
function Get-SiteTask {
    try { $folder.GetTask($taskName) } catch {
        if ($_.Exception.HResult -ne -2147024894) { throw }
    }
}
$task = Get-SiteTask
if ($task -and ($task.Definition.Actions.Count -ne 1 -or
    $task.Definition.Actions.Item(1).Path -ne $pythonPath -or
    $task.Definition.Actions.Item(1).Arguments -ne $watchArgs)) {
    throw 'A different task already uses this task name.'
}
if ($Action -eq 'Install') {
    if (!(Test-Path -LiteralPath $pythonPath) -or !(Test-Path -LiteralPath $watchScript)) {
        throw 'Missing project interpreter or supervisor.'
    }
    $account = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    $def = $service.NewTask(0)
    $def.RegistrationInfo.Description = 'Keep the local AnquanJianguan site on 127.0.0.1:18080 available while signed in.'
    $def.Principal.UserId = $account
    $def.Principal.LogonType = 3 # interactive token, no stored password
    $def.Principal.RunLevel = 0
    $def.Settings.MultipleInstances = 2 # IgnoreNew
    $def.Settings.DisallowStartIfOnBatteries = $false
    $def.Settings.StopIfGoingOnBatteries = $false
    $def.Settings.ExecutionTimeLimit = 'PT0S'
    $def.Settings.StartWhenAvailable = $true
    $def.Settings.RestartInterval = 'PT1M'
    $def.Settings.RestartCount = 5
    $exec = $def.Actions.Create(0)
    $exec.Path = $pythonPath
    $exec.Arguments = $watchArgs
    $exec.WorkingDirectory = $PSScriptRoot
    $tick = $def.Triggers.Create(1)
    $tick.StartBoundary = (Get-Date).AddMinutes(1).ToString('yyyy-MM-ddTHH:mm:ss')
    $tick.Repetition.Interval = 'PT1M'
    $login = $def.Triggers.Create(9)
    $login.UserId = $account
    try {
        $task = $folder.RegisterTaskDefinition($taskName, $def, 6, $account, $null, 3)
    } catch [System.UnauthorizedAccessException] {
        # Standard users on some Windows builds cannot create a logon trigger.
        # The repeating time trigger still resumes on the next minute after login.
        $def.Triggers.Remove(2)
        $task = $folder.RegisterTaskDefinition($taskName, $def, 6, $account, $null, 3)
    }
}
if (!$task) { throw 'Local site task is not installed.' }
if ($Action -in 'Remove','Disable') {
    $task.Enabled = $false
    if ($task.State -eq 4) { $task.Stop(0) }
    if ($Action -eq 'Remove') {
        $folder.DeleteTask($taskName,0)
        return
    }
}
if ($Action -in 'Install','Start','Enable') {
    if ($Action -eq 'Enable') { $task.Enabled = $true }
    if (!$task.Enabled) { throw 'Task is disabled. Run Enable first.' }
    if ($task.State -ne 4) { $null = $task.Run($null) }
}
$task = Get-SiteTask
$listening = [Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners() |
    Where-Object { $_.Port -eq 18080 -and $_.Address.ToString() -in '127.0.0.1','0.0.0.0' }
[pscustomobject]@{
    Task = $taskName
    Enabled = $task.Enabled
    State = @('Unknown','Disabled','Queued','Ready','Running')[$task.State]
    AtLogon = $task.Definition.Triggers.Count -gt 1
    CheckInterval = $task.Definition.Triggers.Item(1).Repetition.Interval
    NextRun = $task.NextRunTime
    PortListening = [bool]$listening
    Address = 'http://127.0.0.1:18080/'
}
