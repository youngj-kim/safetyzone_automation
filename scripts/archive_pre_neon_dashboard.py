"""Preserve a read-only public dashboard snapshot before the database cutover."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

FILES = ("index.html", "monthly.html", "app.js", "monthly.js", "styles.css", "monitor-status.js")


def archive_dashboard(source: Path, destination: Path, source_commit: str) -> dict:
    if destination.exists():
        raise FileExistsError("Never overwrite an existing dashboard archive.")
    if not (source / "data/current_index.json").is_file():
        raise ValueError("Invalid dashboard source.")
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Build before making the archive visible; no source changes, no runtime credentials.
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        stage = Path(temporary) / "archive"
        stage.mkdir()
        for name in FILES:
            shutil.copy2(source / name, stage / name)
        shutil.copytree(source / "data", stage / "data")
        # The frozen archive must not read live status or assume production credentials.
        (stage / "config.js").write_text(
            "window.SAFETYZONE_CONFIG = {kakaoJavascriptKey: ''};\n", encoding="utf-8"
        )
        for name in ("index.html", "monthly.html"):
            path = stage / name
            html = path.read_text(encoding="utf-8")
            banner = (
                '<div style="padding:12px;background:#fff4cc;color:#201000;">'
                '기존 Supabase 공개 데이터 아카이브 · 과거 기록이며 실시간 수집 상태가 아닙니다. '
                '<a href="../../">현재 대시보드</a></div>'
            )
            if name == "index.html" and '<header class="panel-header">' in html:
                html = html.replace('<header class="panel-header">',
                                    '<header class="panel-header">' + banner, 1)
            elif name == "monthly.html" and '<header class="monthly-header">' in html:
                html = html.replace('<header class="monthly-header">',
                                    banner + '<header class="monthly-header">', 1)
            else:
                html = re.sub(
                    r"<body(?:\s[^>]*)?>",
                    lambda m, text=banner: m.group(0) + text,
                    html, count=1,
                )
            # Remove live-status client; the archive's last successful DB timestamp remains.
            html = "\n".join(line for line in html.splitlines() if "monitor-status.js" not in line)
            path.write_text(html + "\n", encoding="utf-8")
        manifest = {
            "source_commit": source_commit,
            "kind": "public_dashboard_export_not_database_backup",
            "data_files": {
                file.relative_to(stage).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
                for file in sorted((stage / "data").rglob("*"))
                if file.is_file()
            },
        }
        (stage / "manifest.json").write_text(
            json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        stage.rename(destination)
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("dashboard"))
    parser.add_argument(
        "--destination", type=Path, default=Path("dashboard/archive/pre-neon")
    )
    args = parser.parse_args()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    # Do not mislabel modified data as a commit snapshot.
    dirty = subprocess.check_output(
        ["git", "status", "--porcelain", "--", str(args.source / "data")], text=True
    )
    if dirty:
        raise SystemExit("Archive requires committed dashboard source data.")
    manifest = archive_dashboard(args.source, args.destination, commit)
    print(json.dumps({"source_commit": commit, "files": len(manifest["data_files"])}))


if __name__ == "__main__":
    main()
