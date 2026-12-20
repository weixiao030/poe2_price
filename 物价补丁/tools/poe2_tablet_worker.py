"""Run the optional tablet affix layer outside the main price build process."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

# The release's embedded Python omits the script directory from sys.path.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from price_sources.http_client import RetryingRequests


PATH_OPTIONS = (
    "template_it", "template_csd", "source_baseitems", "patched_baseitems",
    "output_zip", "resource_report", "english_baseitems", "template_map_csd",
    "template_global_csd", "tablet_mods", "tablet_stats", "tablet_tags", "cache_dir",
)
HTTP_OPTIONS = ("max_retries", "backoff", "timeout", "total_timeout", "user_agent")


class TabletWorkerAccessViolation(RuntimeError):
    """The isolated worker exited with Windows STATUS_ACCESS_VIOLATION."""


def child_python_command() -> list[str]:
    """Keep crash traces and the parent's isolated import cache in both children."""
    command = [sys.executable, "-X", "faulthandler"]
    if sys.dont_write_bytecode and sys.pycache_prefix:
        command += ["-B", "-X", f"pycache_prefix={sys.pycache_prefix}"]
    return command


def build_tablet_affix_resources_isolated(*, client, before_apply=None, **options):
    # The caller retains backups of the ZIP and DAT. Even a native crash after
    # the worker has written either file is handled by the caller's rollback.
    request = dict(options)
    for key in PATH_OPTIONS:
        if request.get(key) is not None:
            request[key] = str(Path(request[key]).resolve())
    request["display_rates"] = {
        key: str(value) for key, value in (request.get("display_rates") or {}).items()
    }
    http_options = {key: getattr(client, key) for key in HTTP_OPTIONS}
    with tempfile.TemporaryDirectory(prefix=".tablet-worker-", dir=options["output_zip"].parent) as work:
        request_path = Path(work) / "request.json"
        result_path = Path(work) / "result.json"
        request_path.write_text(json.dumps({"options": request, "http": http_options,
                                            "defer_apply": before_apply is not None},
                                          ensure_ascii=False), encoding="utf-8")
        command = [*child_python_command(), "-u", str(Path(__file__).resolve()),
                   str(request_path), str(result_path)]
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        if before_apply is None:
            exit_code = subprocess.run(command, creationflags=flags, check=False).returncode
        else:
            # Fetch and prepare descriptions while the ordinary price builder
            # runs. Only signal after its ZIP/DAT backups have been captured.
            with subprocess.Popen(command, stdin=subprocess.PIPE, creationflags=flags) as process:
                try:
                    if not before_apply():
                        raise RuntimeError("core price build cancelled")
                    process.communicate(input=b"apply\n")
                    exit_code = process.returncode
                finally:
                    if process.poll() is None:
                        process.terminate()
        # A native crash can leave a partial JSON result. Trust the exit
        # status before attempting to parse anything the crashed child wrote.
        if exit_code & 0xFFFFFFFF == 0xC0000005:
            raise TabletWorkerAccessViolation("tablet worker failed: exit code -1073741819 (0xC0000005)")
        result = {}
        if result_path.exists():
            try:
                parsed = json.loads(result_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    result = parsed
            except (OSError, json.JSONDecodeError):
                if not exit_code:
                    raise
        if exit_code:
            code = exit_code & 0xFFFFFFFF
            signed = code if code < 0x80000000 else code - 0x100000000
            raise RuntimeError(
                f"tablet worker failed: exit code {signed} (0x{code:08X})"
                + (f": {result['error']}" if result.get("error") else "")
            )
        report = result.get("report")
        if not isinstance(report, dict) or report.get("status") not in {"ok", "partial"}:
            raise RuntimeError("tablet worker returned no valid build report")
        return report


def main(argv):
    from decimal import Decimal
    from poe2_tablet_prices import build_tablet_affix_resources

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    request_path, result_path = map(Path, argv)
    request = json.loads(request_path.read_text(encoding="utf-8"))
    options = request["options"]
    for key in PATH_OPTIONS:
        if options.get(key) is not None:
            options[key] = Path(options[key])
    options["display_rates"] = {key: Decimal(value) for key, value in options["display_rates"].items()}
    if request.get("defer_apply"):
        options["before_apply"] = lambda: sys.stdin.buffer.readline() == b"apply\n"
    client = RetryingRequests(**request["http"])
    try:
        report = build_tablet_affix_resources(
            client=client,
            on_retry=lambda message: print(f"[进度] {message}", flush=True), **options,
        )
    except Exception as exc:
        result_path.write_text(json.dumps({"error": f"{type(exc).__name__}: {exc}"},
                                          ensure_ascii=False), encoding="utf-8")
        raise
    finally:
        client.close()
    result_path.write_text(json.dumps({"report": report}, ensure_ascii=False), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
