import hashlib
import json
from pathlib import Path

import pytest

from scripts.archive_pre_neon_dashboard import FILES, archive_dashboard
from scripts.neon_preflight import validate_staging_url


def test_neon_requires_separate_tls_direct_endpoint():
    validate_staging_url("postgresql://user:p@ep-sandbox.us-east-2.aws.neon.tech/neondb?sslmode=require")
    for url in (
        "",
        "postgresql://user:p@db.example.supabase.co/db?sslmode=require",
        "postgresql://user:p@ep-sandbox-pooler.us-east-2.aws.neon.tech/db?sslmode=require",
        "postgresql://user:p@ep-sandbox.us-east-2.aws.neon.tech/db?sslmode=disable",
        "postgresql://user:p@ep-sandbox.us-east-2.aws.neon.tech/db?sslmode=require&hostaddr=127.0.0.1",
    ):
        with pytest.raises(ValueError):
            validate_staging_url(url)


def test_archive_is_immutable_and_only_contains_public_files(tmp_path):
    source = tmp_path / "dashboard"
    data = source / "data"
    data.mkdir(parents=True)
    datafile = data / "current_index.json"
    datafile.write_text('{"total":36}', encoding="utf-8")
    for file in FILES:
        (source / file).write_text(
            '<body class="page">data\n<script src="monitor-status.js"></script>\n</body>',
            encoding="utf-8",
        )
    (source / "config.js").write_text("secret", encoding="utf-8")
    destination = source / "archive/pre-neon"
    manifest = archive_dashboard(source, destination, "test-commit")
    assert manifest["source_commit"] == "test-commit"
    assert manifest["data_files"]["data/current_index.json"] == hashlib.sha256(
        datafile.read_bytes()
    ).hexdigest()
    assert manifest == json.loads((destination / "manifest.json").read_text())
    assert (destination / "data/current_index.json").read_bytes() == datafile.read_bytes()
    for html in ("index.html", "monthly.html"):
        content = (destination / html).read_text()
        assert "아카이브" in content
        assert "monitor-status.js" not in content
    assert "secret" not in (destination / "config.js").read_text()
    with pytest.raises(FileExistsError):
        archive_dashboard(source, destination, "different-commit")


def test_staging_workflow_does_not_publish_or_notify():
    workflow = Path(".github/workflows/neon-staging.yml").read_text()
    assert "NEON_STAGING_DATABASE_URL" in workflow
    assert "secrets.DATABASE_URL" not in workflow
    assert "contents: read" in workflow
    assert "run --baseline" in workflow
    assert "--output /tmp/neon-preview" in workflow
    assert "git push" not in workflow
    assert "SLACK_WEBHOOK_URL" not in workflow
    assert "TELEGRAM_BOT_TOKEN" not in workflow
