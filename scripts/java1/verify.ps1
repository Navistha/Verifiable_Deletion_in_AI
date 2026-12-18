# Windows. Run from a clean checkout with JDK 25, Docker Desktop and network access.
# Testcontainers manages isolated fixtures. No shared Compose services are started.
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path
Push-Location $root
try {
    $server = docker version --format '{{.Server.Os}}'
    if ($LASTEXITCODE -ne 0 -or $server -ne 'linux') {
        throw 'Cannot reach a Linux Docker engine. Check Docker Desktop and docker version.'
    }
    docker compose --env-file infra/.env.example -f infra/base.yml config -q
    if ($LASTEXITCODE -ne 0) { throw 'Invalid Compose configuration.' }

    Set-Location platform
    & .\mvnw.cmd -B clean verify
    if ($LASTEXITCODE -ne 0) {
        # Spring may repeat one failed context across many tests. Show the underlying cause.
        $reports = Get-ChildItem -Recurse -File -Filter '*.txt' |
            Where-Object { $_.Directory.Name -eq 'surefire-reports' }
        foreach ($report in $reports) {
            $cause = Select-String -LiteralPath $report.FullName -Pattern '^Caused by:' |
                Select-Object -Last 1
            if ($cause) {
                Write-Output $report.FullName
                Write-Output $cause.Line
                break
            }
        }
        throw 'Maven failed. Check the first error above and target/surefire-reports.'
    }

    $reports = @(Get-ChildItem -Recurse -File -Filter 'TEST-*.xml' |
        Where-Object { $_.Directory.Name -eq 'surefire-reports' })
    $suites = @($reports | ForEach-Object { ([xml](Get-Content -Raw -LiteralPath $_.FullName)).testsuite })
    $required = 'LineageServiceTest','UploadDeletionRaceTest','OverlapTest','DeletionBoundaryTest','ResultHandlingTest',
        'RetentionFlowTest','UnlearningFlowTest','EndToEndTest','AdaptersTest','UploadFlowTest','MinioObjectStoreTest'
    foreach ($name in $required) {
        $matchesForSuite = @($suites | Where-Object { $_.name -like "*.$name" -and [int]$_.tests -gt 0 })
        if (!$matchesForSuite.Count) { throw "Missing required test suite $name" }
    }
    $total = 0
    foreach ($suite in $suites) {
        $total += [int]$suite.tests
        if ([int]$suite.skipped + [int]$suite.errors + [int]$suite.failures -gt 0) {
            throw "Incomplete suite $($suite.name)"
        }
    }
    Set-Location (Join-Path $root 'studies\fides-comparison')
    java score/Score.java --self-test
    if ($LASTEXITCODE -ne 0) { throw 'Scorer failed.' }
    Write-Output "Verified $total JUnit tests across $($suites.Count) suites, plus the scorer."
} finally {
    Pop-Location
}
