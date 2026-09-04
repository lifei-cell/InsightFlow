$ErrorActionPreference = "Stop"

python -m pytest
python -m insightflow_data generate --profile ci --format csv,parquet --output data/generated/ci
python -m insightflow_data validate --profile ci --output data/generated/ci

if ($env:INSIGHTFLOW_TEST_DSN) {
    python -m insightflow_data load --profile ci --output data/generated/ci --dsn $env:INSIGHTFLOW_TEST_DSN
    python -m insightflow_data validate --profile ci --output data/generated/ci --dsn $env:INSIGHTFLOW_TEST_DSN
}
