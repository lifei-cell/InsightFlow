param(
    [string]$Dsn = $env:INSIGHTFLOW_TEST_DSN,
    [string]$PrivateAgentCases = $env:INSIGHTFLOW_AGENT_PRIVATE_EVAL,
    [switch]$RequireDatabase
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

function Invoke-Python {
    & python @args
    if ($LASTEXITCODE -ne 0) {
        throw "Python command failed with exit code ${LASTEXITCODE}: python $args"
    }
}

Invoke-Python -m ruff check .
Invoke-Python -m mypy
Invoke-Python -m insightflow_data generate --profile ci --format "csv,parquet" --output data/generated/ci
Invoke-Python -m insightflow_data validate --profile ci --output data/generated/ci

if ($Dsn) {
    $env:INSIGHTFLOW_TEST_DSN = $Dsn
    Invoke-Python -m insightflow_data load --profile ci --output data/generated/ci --dsn $Dsn
    Invoke-Python -m insightflow_data validate --profile ci --output data/generated/ci --dsn $Dsn
} elseif ($RequireDatabase) {
    throw "Database verification is required, but INSIGHTFLOW_TEST_DSN/-Dsn is not configured."
}

$catalogGovernanceArgs = @(
    "-m", "insightflow_data.catalog_governance",
    "--report-output", "artifacts/catalog-governance-report.json",
    "--lineage-output", "artifacts/semantic-catalog-lineage.md",
    "--golden-template-output", "artifacts/semantic-golden-templates.yaml",
    "--release-contract-output", "artifacts/catalog-baseline-candidate.yaml",
    "--check-lineage", "docs/semantic-catalog-lineage.md"
)
if ($Dsn) {
    $catalogGovernanceArgs += @("--dsn", $Dsn, "--require-schema")
}
Invoke-Python @catalogGovernanceArgs

Invoke-Python -m pytest --cov --cov-report=term-missing --cov-fail-under=80

if ($Dsn) {
    Invoke-Python -m insightflow_query.evaluation --dsn $Dsn
    $agentReport = "artifacts/agent-eval-report.json"
    $regressionReport = "artifacts/agent-regression-conclusion.json"
    if ($PrivateAgentCases) {
        Invoke-Python -m insightflow_agent.evaluation --dsn $Dsn --private-cases $PrivateAgentCases --output $agentReport
    } else {
        Invoke-Python -m insightflow_agent.evaluation --dsn $Dsn --output $agentReport
    }
    Invoke-Python -m insightflow_agent.quality compare --baseline config/agent_quality_baseline.json --candidate $agentReport --output $regressionReport
}
