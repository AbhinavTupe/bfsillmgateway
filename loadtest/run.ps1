$ErrorActionPreference = 'Stop'

$script:ProjectRoot = Split-Path -Parent $PSScriptRoot
$script:ResultsDirectory = Join-Path $PSScriptRoot 'results'
$script:ComposeFile = Join-Path $script:ProjectRoot 'docker-compose.yml'
$script:K6Image = 'grafana/k6:0.55.0'
$script:K6BaseUrl = if ($env:LOADTEST_BASE_URL) { $env:LOADTEST_BASE_URL.TrimEnd('/') } else { 'http://host.docker.internal:8000' }
$script:AdminBaseUrl = if ($env:LOADTEST_ADMIN_BASE_URL) { $env:LOADTEST_ADMIN_BASE_URL.TrimEnd('/') } else { 'http://localhost:8000' }
$script:LoadtestDirectory = $PSScriptRoot
$script:RunResults = @()
$script:MetricRecords = @()
$script:AdminToken = $env:ADMIN_TOKEN

if ([string]::IsNullOrWhiteSpace($script:AdminToken)) {
  $dotenvPath = Join-Path $script:ProjectRoot '.env'
  if (Test-Path -LiteralPath $dotenvPath) {
    foreach ($line in [System.IO.File]::ReadAllLines($dotenvPath)) {
      if ($line -match '^\s*ADMIN_TOKEN\s*=\s*(.*?)\s*$') {
        $script:AdminToken = $Matches[1].Trim()
        if ($script:AdminToken.Length -ge 2) {
          $first = $script:AdminToken.Substring(0, 1)
          $last = $script:AdminToken.Substring($script:AdminToken.Length - 1, 1)
          if (($first -eq '"' -and $last -eq '"') -or ($first -eq "'" -and $last -eq "'")) {
            $script:AdminToken = $script:AdminToken.Substring(1, $script:AdminToken.Length - 2)
          }
        }
        break
      }
    }
  }
}

if ([string]::IsNullOrWhiteSpace($script:AdminToken)) {
  throw 'Set ADMIN_TOKEN in the process environment or project .env before running load tests.'
}

New-Item -ItemType Directory -Path $script:ResultsDirectory -Force | Out-Null

function Invoke-AdminApi {
  param(
    [Parameter(Mandatory = $true)][string]$Method,
    [Parameter(Mandatory = $true)][string]$Path,
    [object]$Body
  )

  $request = @{
    Uri = "$script:AdminBaseUrl$Path"
    Method = $Method
    Headers = @{ Authorization = "Bearer $script:AdminToken"; Accept = 'application/json' }
    TimeoutSec = 30
  }
  if ($null -ne $Body) {
    $request.ContentType = 'application/json'
    $request.Body = ConvertTo-Json -InputObject $Body -Depth 8 -Compress
  }
  try {
    return Invoke-RestMethod @request
  }
  catch {
    throw "Admin API request failed ($Method $Path). Check service readiness and ADMIN_TOKEN."
  }
}

function New-TestTeam {
  param([Parameter(Mandatory = $true)][string]$Name)

  $team = Invoke-AdminApi -Method Post -Path '/admin/teams' -Body @{
    name = $Name
    rpm = 100000
    burst = 100000
  }
  $issued = Invoke-AdminApi -Method Post -Path "/admin/teams/$($team.id)/keys"
  Invoke-AdminApi -Method Put -Path "/admin/teams/$($team.id)/limits" -Body @{
    rpm = 100000
    burst = 100000
    monthly_budget_usd = $null
  } | Out-Null
  return [pscustomobject]@{ TeamId = [string]$team.id; KeyId = [string]$issued.id; Key = [string]$issued.key }
}

function Set-TeamLimits {
  param(
    [Parameter(Mandatory = $true)][string]$TeamId,
    [Parameter(Mandatory = $true)][int]$Rpm,
    [Parameter(Mandatory = $true)][int]$Burst
  )
  Invoke-AdminApi -Method Put -Path "/admin/teams/$TeamId/limits" -Body @{
    rpm = $Rpm
    burst = $Burst
    monthly_budget_usd = $null
  } | Out-Null
}

function Set-MockControl {
  param(
    [Parameter(Mandatory = $true)][ValidateSet('mock-cloud', 'mock-local')][string]$Provider,
    [int]$LatencyMs = 0,
    [bool]$Down = $false,
    [bool]$FailAlways = $false,
    [bool]$ResetBreaker = $true,
    [int]$StreamFirstChunkDelayMs = 0,
    [int]$StreamChunkDelayMs = 0
  )
  Invoke-AdminApi -Method Post -Path '/mock/control' -Body @{
    provider = $Provider
    latency_ms = $LatencyMs
    error_rate = 0
    down = $Down
    fail_count = 0
    fail_always = $FailAlways
    reset_breaker = $ResetBreaker
    stream_first_chunk_delay_ms = $StreamFirstChunkDelayMs
    stream_chunk_delay_ms = $StreamChunkDelayMs
  } | Out-Null
}

function Wait-ForReady {
  $deadline = (Get-Date).AddSeconds(90)
  do {
    try {
      $health = Invoke-RestMethod "$script:AdminBaseUrl/health/ready" -TimeoutSec 3
      if ($health.status -eq 'ok') { return }
    }
    catch {
      Start-Sleep -Seconds 2
    }
  } while ((Get-Date) -lt $deadline)
  throw 'Gateway did not become ready after the provider-order restart.'
}

function Start-ProviderOrder {
  param([Parameter(Mandatory = $true)][string]$Preference)
  $env:PROVIDER_PREFERENCE = $Preference
  & docker compose -f $script:ComposeFile up -d --force-recreate app | Out-Null
  if ($LASTEXITCODE -ne 0) { throw 'Could not recreate the app with the requested test provider order.' }
  Wait-ForReady
  $script:ActiveProviderPreference = $Preference
}

function Get-K6Metric {
  param(
    [Parameter(Mandatory = $true)][object]$Summary,
    [Parameter(Mandatory = $true)][string]$Name
  )
  $property = $Summary.metrics.PSObject.Properties[$Name]
  if ($null -eq $property) { return $null }
  return $property.Value
}

function Get-K6Value {
  param(
    [Parameter(Mandatory = $true)][object]$Summary,
    [Parameter(Mandatory = $true)][string]$Name
  )
  $metric = Get-K6Metric -Summary $Summary -Name $Name
  if ($null -eq $metric) { return 0.0 }
  if ($null -ne $metric.PSObject.Properties['value']) { return [double]$metric.value }
  if ($null -ne $metric.PSObject.Properties['count']) { return [double]$metric.count }
  return 0.0
}

function Get-K6Percentile {
  param(
    [Parameter(Mandatory = $true)][object]$Summary,
    [Parameter(Mandatory = $true)][string]$Name,
    [Parameter(Mandatory = $true)][string]$Percentile
  )
  $metric = Get-K6Metric -Summary $Summary -Name $Name
  if ($null -eq $metric) { return 0.0 }
  $property = $metric.PSObject.Properties[$Percentile]
  if ($null -eq $property) { return 0.0 }
  return [double]$property.Value
}

function Invoke-K6 {
  param(
    [Parameter(Mandatory = $true)][string]$Scenario,
    [Parameter(Mandatory = $true)][string]$ScriptName,
    [Parameter(Mandatory = $true)][string]$RunName,
    [hashtable]$ExtraEnvironment = @{}
  )

  $summaryName = "$RunName.json"
  $summaryPath = Join-Path $script:ResultsDirectory $summaryName
  if (Test-Path -LiteralPath $summaryPath) {
    Remove-Item -LiteralPath $summaryPath -Force
  }

  $loadtestMount = "$($script:LoadtestDirectory):/loadtest:ro"
  $resultsMount = "$($script:ResultsDirectory):/results"
  $dockerArgs = @(
    'run', '--rm', '--add-host', 'host.docker.internal:host-gateway',
    '-e', "BASE_URL=$script:K6BaseUrl",
    '-e', "GATEWAY_API_KEY=$($script:MainTeam.Key)",
    '-e', "RESULT_FILE=$summaryName",
    '-v', $loadtestMount,
    '-v', $resultsMount,
    $script:K6Image, 'run', '--summary-export', "/results/$summaryName",
    "/loadtest/$ScriptName"
  )
  if ($script:IsolationTeam) {
    $dockerArgs += @('-e', "ISOLATION_API_KEY=$($script:IsolationTeam.Key)")
  }
  foreach ($name in $ExtraEnvironment.Keys) {
    $dockerArgs += @('-e', "$name=$($ExtraEnvironment[$name])")
  }

  Write-Host "Running $Scenario ($RunName)"
  & docker @dockerArgs
  $exitCode = $LASTEXITCODE
  if (-not (Test-Path -LiteralPath $summaryPath)) {
    throw "k6 did not create an aggregate summary for $RunName (exit code $exitCode)."
  }

  $summary = Get-Content -LiteralPath $summaryPath -Raw | ConvertFrom-Json
  $duration = $summary.metrics.PSObject.Properties['http_req_duration'].Value
  $requests = $summary.metrics.PSObject.Properties['http_reqs'].Value
  $failures = $summary.metrics.PSObject.Properties['http_req_failed'].Value
  $record = [pscustomobject]@{
    Scenario = $Scenario
    Run = $RunName
    Script = $ScriptName
    ExitCode = $exitCode
    Rps = [double]$requests.rate
    P50Ms = [double]$duration.med
    P95Ms = [double]$duration.PSObject.Properties['p(95)'].Value
    P99Ms = [double]$duration.PSObject.Properties['p(99)'].Value
    ErrorPercent = [double]$failures.value * 100
    LocalProviderRate = Get-K6Value -Summary $summary -Name 'local_provider'
    UnexpectedRate = Get-K6Value -Summary $summary -Name 'unexpected_responses'
    CleanP95Ms = Get-K6Percentile -Summary $summary -Name 'clean_request_duration' -Percentile 'p(95)'
    PanP95Ms = Get-K6Percentile -Summary $summary -Name 'pan_request_duration' -Percentile 'p(95)'
    StreamTtfbP95Ms = Get-K6Percentile -Summary $summary -Name 'stream_ttfb' -Percentile 'p(95)'
    StreamCompletionP95Ms = Get-K6Percentile -Summary $summary -Name 'stream_completion' -Percentile 'p(95)'
    RateLimitedRate = Get-K6Value -Summary $summary -Name 'rate_limited_responses'
    IsolationSuccessRate = Get-K6Value -Summary $summary -Name 'isolation_team_success'
    RetryAfterRate = Get-K6Value -Summary $summary -Name 'retry_after_present'
    StandardFailoverRate = Get-K6Value -Summary $summary -Name 'standard_failover_to_local'
    SensitiveNoEligibleRate = Get-K6Value -Summary $summary -Name 'sensitive_no_eligible_provider'
    StandardRecoveredRate = Get-K6Value -Summary $summary -Name 'standard_recovered'
    CleanSamples = Get-K6Value -Summary $summary -Name 'mixed_clean_samples'
    PanSamples = Get-K6Value -Summary $summary -Name 'mixed_pan_samples'
    InjectionSamples = Get-K6Value -Summary $summary -Name 'mixed_injection_samples'
    SummaryFile = $summaryName
  }
  $script:RunResults += $record
  return $summary
}

function Get-MetricSum {
  param(
    [Parameter(Mandatory = $true)][string]$MetricsText,
    [Parameter(Mandatory = $true)][string]$Name,
    [string[]]$RequiredLabels = @()
  )
  $total = 0.0
  foreach ($line in ($MetricsText -split "`n")) {
    if ($line -match "^$([regex]::Escape($Name))(?:\{([^}]*)\})?\s+([0-9.eE+-]+)") {
      $labels = $Matches[1]
      $matchesLabels = $true
      foreach ($required in $RequiredLabels) {
        if ($labels -notlike "*$required*") { $matchesLabels = $false; break }
      }
      if ($matchesLabels) { $total += [double]::Parse($Matches[2], [Globalization.CultureInfo]::InvariantCulture) }
    }
  }
  return $total
}

function Get-MetricSnapshot {
  $response = Invoke-WebRequest "$script:AdminBaseUrl/metrics" -UseBasicParsing -TimeoutSec 30
  $text = [string]$response.Content
  return [pscustomobject]@{
    Failovers = Get-MetricSum -MetricsText $text -Name 'gateway_failovers_total'
    BreakerTransitions = Get-MetricSum -MetricsText $text -Name 'gateway_breaker_transitions_total'
    SensitiveMockCloud = Get-MetricSum -MetricsText $text -Name 'gateway_requests_total' -RequiredLabels @('sensitivity="sensitive"', 'provider="mock-cloud"')
  }
}

function Add-FailureMetrics {
  param(
    [int]$Iteration,
    [string]$Phase,
    [object]$Before,
    [object]$After
  )
  $script:MetricRecords += [pscustomobject]@{
    Scenario = 'failure'
    Iteration = $Iteration
    Phase = $Phase
    Failovers = $After.Failovers - $Before.Failovers
    BreakerTransitions = $After.BreakerTransitions - $Before.BreakerTransitions
    SensitiveMockCloudTotal = $After.SensitiveMockCloud
    SensitiveMockCloudIncrease = $After.SensitiveMockCloud - $Before.SensitiveMockCloud
  }
}

function Get-Median {
  param([double[]]$Values)
  $ordered = @($Values | Sort-Object)
  if ($ordered.Count -eq 0) { return 0.0 }
  $middle = [int][Math]::Floor($ordered.Count / 2)
  if ($ordered.Count % 2) { return [double]$ordered[$middle] }
  return ([double]$ordered[$middle - 1] + [double]$ordered[$middle]) / 2
}

function Get-SystemInfo {
  $processor = Get-CimInstance Win32_Processor | Select-Object -First 1
  $computer = Get-CimInstance Win32_ComputerSystem
  $os = Get-CimInstance Win32_OperatingSystem
  $dockerVersion = (& docker version --format '{{.Server.Version}}' 2>$null | Select-Object -First 1)
  return [pscustomobject]@{
    Os = [string]$os.Caption
    Cpu = [string]$processor.Name
    LogicalProcessors = [int]$computer.NumberOfLogicalProcessors
    MemoryGiB = [Math]::Round([double]$computer.TotalPhysicalMemory / 1GB, 1)
    DockerEngine = [string]$dockerVersion
    DockerDesktop = $true
    UvicornWorkers = 1
  }
}

$script:MainTeam = $null
$script:IsolationTeam = $null
$preferenceBefore = [Environment]::GetEnvironmentVariable('PROVIDER_PREFERENCE', 'Process')

try {
  $suffix = [guid]::NewGuid().ToString('N').Substring(0, 10)
  $script:MainTeam = New-TestTeam -Name "loadtest-$suffix"
  $script:IsolationTeam = New-TestTeam -Name "loadtest-isolation-$suffix"

  Start-ProviderOrder -Preference 'mock-local,mock-cloud'
  for ($iteration = 1; $iteration -le 3; $iteration++) {
    Set-MockControl -Provider 'mock-local' -LatencyMs 100
    $null = Invoke-K6 -Scenario 'baseline' -ScriptName 'baseline.js' -RunName "baseline-$iteration"
  }

  Start-ProviderOrder -Preference 'mock-cloud,mock-local'

  for ($iteration = 1; $iteration -le 3; $iteration++) {
    Set-MockControl -Provider 'mock-cloud' -LatencyMs 100
    Set-MockControl -Provider 'mock-local' -LatencyMs 100
    $null = Invoke-K6 -Scenario 'mixed' -ScriptName 'mixed.js' -RunName "mixed-$iteration"
  }

  for ($iteration = 1; $iteration -le 3; $iteration++) {
    Set-MockControl -Provider 'mock-cloud' -LatencyMs 100 -StreamFirstChunkDelayMs 75 -StreamChunkDelayMs 25
    Set-MockControl -Provider 'mock-local' -LatencyMs 100 -StreamFirstChunkDelayMs 75 -StreamChunkDelayMs 25
    $null = Invoke-K6 -Scenario 'streaming' -ScriptName 'streaming.js' -RunName "streaming-$iteration"
  }

  for ($iteration = 1; $iteration -le 3; $iteration++) {
    Set-TeamLimits -TeamId $script:MainTeam.TeamId -Rpm 6 -Burst 2
    Set-TeamLimits -TeamId $script:IsolationTeam.TeamId -Rpm 600 -Burst 1000
    Set-MockControl -Provider 'mock-cloud'
    Set-MockControl -Provider 'mock-local'
    $null = Invoke-K6 -Scenario 'rate-limit' -ScriptName 'rate-limit.js' -RunName "rate-limit-$iteration"
    Set-TeamLimits -TeamId $script:MainTeam.TeamId -Rpm 100000 -Burst 100000
  }

  for ($iteration = 1; $iteration -le 3; $iteration++) {
    Set-MockControl -Provider 'mock-cloud' -ResetBreaker $true
    Set-MockControl -Provider 'mock-local' -ResetBreaker $true

    Set-MockControl -Provider 'mock-cloud' -FailAlways $true -ResetBreaker $true
    $before = Get-MetricSnapshot
    $null = Invoke-K6 -Scenario 'failure' -ScriptName 'failure.js' -RunName "failure-cloud-down-$iteration" -ExtraEnvironment @{ FAILURE_PHASE = 'cloud-down' }
    $after = Get-MetricSnapshot
    Add-FailureMetrics -Iteration $iteration -Phase 'cloud-down' -Before $before -After $after

    Set-MockControl -Provider 'mock-local' -Down $true -ResetBreaker $false
    $before = Get-MetricSnapshot
    $null = Invoke-K6 -Scenario 'failure' -ScriptName 'failure.js' -RunName "failure-local-down-$iteration" -ExtraEnvironment @{ FAILURE_PHASE = 'local-down' }
    $after = Get-MetricSnapshot
    Add-FailureMetrics -Iteration $iteration -Phase 'local-down' -Before $before -After $after

    Set-MockControl -Provider 'mock-cloud' -ResetBreaker $false
    Start-Sleep -Seconds 12
    $before = Get-MetricSnapshot
    $null = Invoke-K6 -Scenario 'failure' -ScriptName 'failure.js' -RunName "failure-recovery-$iteration" -ExtraEnvironment @{ FAILURE_PHASE = 'recovery' }
    $after = Get-MetricSnapshot
    Add-FailureMetrics -Iteration $iteration -Phase 'recovery' -Before $before -After $after

    Set-MockControl -Provider 'mock-cloud'
    Set-MockControl -Provider 'mock-local'
  }
}
finally {
  if ($null -ne $preferenceBefore) {
    $env:PROVIDER_PREFERENCE = $preferenceBefore
  }
  else {
    Remove-Item Env:PROVIDER_PREFERENCE -ErrorAction SilentlyContinue
  }
  if ($null -ne $script:MainTeam) {
    try { Invoke-AdminApi -Method Delete -Path "/admin/keys/$($script:MainTeam.KeyId)" | Out-Null } catch { Write-Warning 'Could not revoke the load-test key.' }
  }
  if ($null -ne $script:IsolationTeam) {
    try { Invoke-AdminApi -Method Delete -Path "/admin/keys/$($script:IsolationTeam.KeyId)" | Out-Null } catch { Write-Warning 'Could not revoke the isolation-test key.' }
  }
  try {
    Set-MockControl -Provider 'mock-cloud'
    Set-MockControl -Provider 'mock-local'
  }
  catch {
    Write-Warning 'Could not reset mock provider controls.'
  }
  if ($script:ActiveProviderPreference -and $script:ActiveProviderPreference -ne $preferenceBefore) {
    try {
      & docker compose -f $script:ComposeFile up -d --force-recreate app | Out-Null
      if ($LASTEXITCODE -ne 0) { throw 'Compose restart failed.' }
      Wait-ForReady
    }
    catch {
      Write-Warning 'Could not restore the app provider order after testing.'
    }
  }
}

$performanceRecords = @($script:RunResults | Where-Object { $_.Scenario -ne 'failure' -or $_.Run -like 'failure-cloud-down-*' })
$table = foreach ($scenario in @('baseline', 'mixed', 'streaming', 'rate-limit', 'failure')) {
  $samples = @($performanceRecords | Where-Object { $_.Scenario -eq $scenario })
  if ($samples.Count -gt 0) {
    [pscustomobject]@{
      Scenario = $scenario
      RPS = [Math]::Round((Get-Median -Values @($samples | ForEach-Object { $_.Rps })), 2)
      P50ms = [Math]::Round((Get-Median -Values @($samples | ForEach-Object { $_.P50Ms })), 1)
      P95ms = [Math]::Round((Get-Median -Values @($samples | ForEach-Object { $_.P95Ms })), 1)
      P99ms = [Math]::Round((Get-Median -Values @($samples | ForEach-Object { $_.P99Ms })), 1)
      ErrorPct = [Math]::Round((Get-Median -Values @($samples | ForEach-Object { $_.ErrorPercent })), 2)
      FailedRuns = @($samples | Where-Object { $_.ExitCode -ne 0 }).Count
    }
  }
}

$report = [pscustomobject]@{
  GeneratedAtUtc = [DateTime]::UtcNow.ToString('o')
  K6Image = $script:K6Image
  System = Get-SystemInfo
  Results = $script:RunResults
  FailureMetrics = $script:MetricRecords
  Summary = $table
}
$reportPath = Join-Path $script:ResultsDirectory 'report.json'
$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $reportPath -Encoding UTF8

Write-Host ''
Write-Host 'Median of three runs (failure timings use the cloud-down phase):'
$table | Format-Table -AutoSize | Out-Host
Write-Host "Aggregate report saved to loadtest/results/report.json. API keys were revoked; test teams remain in the database."
