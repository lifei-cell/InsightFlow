$ErrorActionPreference = "Stop"

if (-not $env:INSIGHTFLOW_DATABASE_DSN) {
    $env:INSIGHTFLOW_DATABASE_DSN = "postgresql://insightflow:insightflow@127.0.0.1:54329/insightflow"
}

python -m uvicorn insightflow_query.api:app --host 127.0.0.1 --port 8000
