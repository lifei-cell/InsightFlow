from __future__ import annotations

from insightflow_data import cli


def test_migrate_command_reports_applied_versions(monkeypatch, capsys):
    monkeypatch.setattr(cli, "migrate_postgres", lambda dsn: (1, 2))

    assert cli.main(["migrate", "--dsn", "postgresql://test"]) == 0
    assert capsys.readouterr().out.strip() == "Applied PostgreSQL migrations: V001, V002"


def test_render_metrics_command_uses_requested_output(monkeypatch, artifact_dir, capsys):
    output = artifact_dir / "metrics.md"
    captured = []
    monkeypatch.setattr(cli, "write_metric_document", captured.append)

    assert cli.main(["render-metrics", "--output", str(output)]) == 0
    assert captured == [output]
    assert str(output) in capsys.readouterr().out


def test_validate_command_surfaces_errors(monkeypatch, artifact_dir, capsys):
    monkeypatch.setattr(cli, "validate_artifacts", lambda output: ["broken fixture"])

    assert cli.main(["validate", "--profile", "ci", "--output", str(artifact_dir)]) == 1
    assert "broken fixture" in capsys.readouterr().err


def test_validate_command_combines_database_checks(monkeypatch, artifact_dir, capsys):
    monkeypatch.setattr(cli, "validate_artifacts", lambda output: [])
    monkeypatch.setattr(cli, "validate_postgres", lambda output, dsn: [])

    assert (
        cli.main(
            [
                "validate",
                "--profile",
                "ci",
                "--output",
                str(artifact_dir),
                "--dsn",
                "postgresql://test",
            ]
        )
        == 0
    )
    assert "Validation passed" in capsys.readouterr().out
