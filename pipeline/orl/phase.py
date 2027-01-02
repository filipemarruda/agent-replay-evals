"""Declared orchestration phase: what is being prepared off-bench.

The status panel sees trial containers and finished-run evidence.
Preparation that happens elsewhere — freezing a snapshot, building
a variant, preparing a pilot, syncing evidence, publishing
aggregates — produces neither, so the panel used to read "idle"
while work was moving. Orchestration declares its phase instead:

    orl phase "preparing: freezing the snapshot"
    orl phase --heartbeat          # still on it; refresh expiry
    orl phase "running the clean row"
    orl phase --clear              # done; back to derived state

The marker is one small file, ``phase.json``, at the root of the
evidence directory (next to the per-task run folders; the evidence
loader only reads ``*/*/*/run.json``, so it never collides). It
carries a plain-language label, when the phase started, the last
heartbeat and an expiry. A marker past its expiry is stale: the
panel says the last declared phase expired instead of pretending
work is still happening. Keep labels free of secrets and private
detail — the panel shows the label on the owner's private screen,
and ``--anonymize`` hides it, but the file itself is plain text.
"""

import argparse
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from orl import evidence

MARKER = "phase.json"
DEFAULT_TTL_MINUTES = 30.0
MAX_LABEL = 200


def marker_path(evidence_dir: Path) -> Path:
    return Path(evidence_dir) / MARKER


def _now(now: datetime | None) -> datetime:
    return now or datetime.now(UTC)


def _parse(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def read_marker(evidence_dir: Path) -> dict | None:
    """The raw marker, or None when absent/unreadable/malformed."""
    try:
        data = json.loads(marker_path(evidence_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    label = data.get("label")
    if not isinstance(label, str) or not label.strip():
        return None
    if _parse(data.get("started_at")) is None:
        return None
    if _parse(data.get("expires_at")) is None:
        return None
    return data


def load_phase(evidence_dir: Path, now: datetime | None = None) -> dict | None:
    """Declared phase for the panel: label, age, and honest expiry.

    Returns None with no valid marker (the panel then derives its
    state from containers and evidence, as before). An expired
    marker is returned with ``expired: True`` so the panel can say
    the declaration went stale rather than fake ongoing work.
    """
    data = read_marker(evidence_dir)
    if data is None:
        return None
    moment = _now(now)
    started = _parse(data["started_at"])
    expires = _parse(data["expires_at"])
    heartbeat = _parse(data.get("heartbeat_at")) or started
    return {
        "label": " ".join(data["label"].split())[:MAX_LABEL],
        "started_at": started.isoformat(timespec="seconds"),
        "heartbeat_at": heartbeat.isoformat(timespec="seconds"),
        "expires_at": expires.isoformat(timespec="seconds"),
        "seconds": max(0, int((moment - started).total_seconds())),
        "expired": moment > expires,
        "expired_seconds_ago": (max(0, int((moment - expires).total_seconds()))
                                if moment > expires else None),
    }


def declare(evidence_dir: Path, label: str,
            ttl_minutes: float = DEFAULT_TTL_MINUTES,
            now: datetime | None = None) -> dict:
    """Write (or refresh) the marker. Same label keeps its start."""
    label = " ".join(label.split())[:MAX_LABEL]
    if not label:
        raise ValueError("phase label must not be empty")
    if ttl_minutes <= 0:
        raise ValueError("ttl must be positive")
    moment = _now(now)
    existing = read_marker(evidence_dir)
    started = moment
    if existing and " ".join(existing["label"].split())[:MAX_LABEL] == label:
        # A heartbeat for the same phase: elapsed time keeps counting
        # from when the phase actually began.
        started = _parse(existing["started_at"]) or moment
    data = {
        "label": label,
        "started_at": started.isoformat(timespec="seconds"),
        "heartbeat_at": moment.isoformat(timespec="seconds"),
        "expires_at": (moment + timedelta(minutes=ttl_minutes)
                       ).isoformat(timespec="seconds"),
    }
    path = marker_path(evidence_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Atomic replace: the panel reads per request and must never see
    # a half-written marker.
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".phase-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, indent=2)
            handle.write("\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return data


def heartbeat(evidence_dir: Path,
              ttl_minutes: float = DEFAULT_TTL_MINUTES,
              now: datetime | None = None) -> dict | None:
    """Refresh the current marker's expiry; None when none declared."""
    existing = read_marker(evidence_dir)
    if existing is None:
        return None
    return declare(evidence_dir, existing["label"], ttl_minutes, now)


def clear(evidence_dir: Path) -> bool:
    try:
        marker_path(evidence_dir).unlink()
        return True
    except FileNotFoundError:
        return False


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="orl phase",
        description="Declare the orchestration phase the status panel "
                    "shows while work happens off-bench (preparing, "
                    "syncing, publishing). Expires without a heartbeat.")
    parser.add_argument("label", nargs="*",
                        help='plain-language phase, e.g. '
                             '"preparing: freezing the snapshot"')
    parser.add_argument("--evidence", type=Path, default=evidence.EVIDENCE,
                        help="evidence directory holding phase.json "
                             "(default: %(default)s)")
    parser.add_argument("--ttl-minutes", type=float,
                        default=DEFAULT_TTL_MINUTES,
                        help="marker expiry without a heartbeat "
                             "(default: %(default)s)")
    parser.add_argument("--heartbeat", action="store_true",
                        help="refresh the declared phase's expiry, "
                             "keeping its start time")
    parser.add_argument("--clear", action="store_true",
                        help="remove the marker; the panel returns to "
                             "its derived idle/running state")
    parser.add_argument("--show", action="store_true",
                        help="print the current declared phase, if any")
    args = parser.parse_args(argv)
    if args.clear:
        print("phase cleared" if clear(args.evidence)
              else "no phase declared")
        return
    if args.show or (not args.label and not args.heartbeat):
        current = load_phase(args.evidence)
        if current is None:
            print("no phase declared")
        elif current["expired"]:
            print(f"expired {current['expired_seconds_ago']}s ago: "
                  f"{current['label']}")
        else:
            print(f"{current['label']} (for {current['seconds']}s, "
                  f"expires {current['expires_at']})")
        return
    if args.heartbeat and not args.label:
        try:
            refreshed = heartbeat(args.evidence, args.ttl_minutes)
        except ValueError as error:
            parser.exit(2, f"orl phase: {error}\n")
        if refreshed is None:
            parser.exit(2, "orl phase: no phase declared to heartbeat\n")
        print(f"heartbeat: {refreshed['label']} "
              f"(expires {refreshed['expires_at']})")
        return
    try:
        data = declare(args.evidence, " ".join(args.label),
                       args.ttl_minutes)
    except ValueError as error:
        parser.exit(2, f"orl phase: {error}\n")
    print(f"declared: {data['label']} (expires {data['expires_at']}; "
          "refresh with `orl phase --heartbeat`, end with `--clear`)")


if __name__ == "__main__":
    main()
