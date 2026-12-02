#!/usr/bin/env -S uv run
# /// script
# dependencies = ["requests"]
# ///

import json
import pathlib
import sys

import requests

# The shared root module holds config handling and the HTTP client. It lives
# at the plugin root so that every tool reuses it.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import _ship24
from _ship24 import ToolError


def remove(tracking_number: str, api_key: str, deadline: float) -> dict:
    # Searching is free and creates nothing, so a number Ship24 does not
    # track fails here without ever touching the quota.
    trackings = _ship24.search_trackings(tracking_number, api_key, deadline)
    if not trackings:
        raise ToolError(
            f"No tracker exists for {tracking_number}, so there was nothing "
            "to remove. This tool only removes packages Ship24 is already "
            "tracking; it never creates one."
        )

    removed = 0
    for tracking in trackings:
        tracker = tracking.get("tracker") or {}
        if not tracker.get("isSubscribed"):
            continue
        tracker_id = tracker.get("trackerId")
        if not tracker_id:
            raise ToolError(
                "Ship24 returned a tracker without an id, so it cannot be removed."
            )
        _ship24.unsubscribe_tracker(tracker_id, api_key, deadline)
        removed += 1

    result = {"tracking_number": tracking_number, "removed": removed}
    if removed == 0:
        # Not an error: the package is already gone from list_packages. Saying
        # so stops the assistant from retrying a removal that has happened.
        result["note"] = (
            "Every tracker for this number was already unsubscribed, so "
            "nothing changed."
        )
    return result


def main() -> None:
    params = json.load(sys.stdin)

    tracking_number = str(params.get("tracking_number") or "").strip()
    if not tracking_number:
        raise ToolError("Missing required parameter: tracking_number")

    config = _ship24.load_config()
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        raise ToolError("No api_key is set in config.json.")

    deadline = _ship24.api_deadline()

    try:
        result = remove(tracking_number, api_key, deadline)
    except requests.Timeout as error:
        raise ToolError(
            "Ship24 did not answer within 25 seconds, so the package may or "
            "may not have been removed. Run list_packages to check before "
            "trying again."
        ) from error

    json.dump(result, sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except ToolError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
