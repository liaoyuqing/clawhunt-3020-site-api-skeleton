"""Verify that the repository is anonymously readable and byte identical.

The script downloads the branch tarball from codeload (no credentials), lists
every git-tracked file, and compares size and SHA-256 against the archive.  It
writes a manifest style report; the report file itself is excluded so the
check can be re-run after the report is committed.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import subprocess
import sys
import tarfile
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = "liaoyuqing/clawhunt-3020-site-api-skeleton"
USER_AGENT = "site-api-anonymous-check/1.0"


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tracked_files() -> list[str]:
    output = subprocess.check_output(["git", "ls-files", "-z"], cwd=ROOT)
    return [item.decode("utf-8") for item in output.split(b"\0") if item]


def local_head() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, stderr=subprocess.DEVNULL
        ).decode().strip()
    except subprocess.CalledProcessError:
        return "unknown"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", default=DEFAULT_REPO)
    parser.add_argument("--ref", default="main")
    parser.add_argument("--out", default="docs/checks/anon-readability.log")
    args = parser.parse_args()

    out_path = (ROOT / args.out).resolve()
    try:
        out_relative = out_path.relative_to(ROOT).as_posix()
    except ValueError:
        out_relative = args.out

    url = f"https://codeload.github.com/{args.repo}/tar.gz/refs/heads/{args.ref}"
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    lines: list[str] = []
    status = "FAIL"
    mismatches = 0
    compared = 0
    total_bytes = 0

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            http_status = response.status
            archive = response.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        http_status = 0
        archive = b""
        lines.append(f"download_error: {exc.__class__.__name__}")

    if archive:
        with tarfile.open(fileobj=io.BytesIO(archive), mode="r:gz") as tar:
            members: dict[str, tarfile.TarInfo] = {}
            for member in tar.getmembers():
                if not member.isfile():
                    continue
                parts = member.name.split("/", 1)
                if len(parts) != 2:
                    continue
                members[parts[1]] = member

            files = tracked_files()
            for relative in files:
                if relative == out_relative:
                    continue
                if relative not in members:
                    mismatches += 1
                    lines.append(f"missing_in_archive: {relative}")
                    continue
                handle = tar.extractfile(members[relative])
                blob = handle.read() if handle else b""
                local = (ROOT / relative).read_bytes()
                compared += 1
                total_bytes += len(blob)
                if len(blob) != len(local) or sha256_hex(blob) != sha256_hex(local):
                    mismatches += 1
                    lines.append(
                        f"mismatch: {relative} local={len(local)}/{sha256_hex(local)[:16]} "
                        f"archive={len(blob)}/{sha256_hex(blob)[:16]}"
                    )

            status = "PASS" if http_status == 200 and mismatches == 0 else "FAIL"
            report = [
                "anonymous readability check",
                f"checked_at: {datetime.now(timezone.utc).isoformat(timespec='seconds')}",
                f"repo: {args.repo}",
                f"ref: {args.ref}",
                f"url: {url}",
                f"http_status: {http_status}",
                f"archive_bytes: {len(archive)}",
                f"archive_sha256: {sha256_hex(archive)}",
                f"local_head: {local_head()}",
                f"files_in_archive: {len(members)}",
                f"files_compared: {compared}",
                f"files_total_bytes: {total_bytes}",
                f"mismatches: {mismatches}",
                f"result: {status}",
                "",
                "path,bytes,sha256_16",
            ]
            for relative in sorted(files):
                if relative == out_relative:
                    continue
                local = ROOT / relative
                if not local.is_file():
                    continue
                blob = local.read_bytes()
                report.append(f"{relative},{len(blob)},{sha256_hex(blob)[:16]}")
            report.extend(["", *lines])
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text("\n".join(report) + "\n", encoding="utf-8")

            print(
                f"http_status={http_status} files={compared} total_bytes={total_bytes} "
                f"mismatches={mismatches} result={status}"
            )
            print(f"report={out_relative} archive_sha256={sha256_hex(archive)}")
    else:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text("\n".join(["anonymous readability check", "result: FAIL", *lines]) + "\n", encoding="utf-8")
        print("download failed; report written")

    return 0 if status == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
