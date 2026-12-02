#!/usr/bin/env -S uv run
# /// script
# dependencies = ["requests"]
# ///

import json
import pathlib
import sys
from concurrent.futures import ThreadPoolExecutor

import requests

# The shared root module holds config handling, the HTTP client and result
# formatting. It lives at the plugin root so that every tool reuses it.
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

import _ship24
from _ship24 import ToolError

PAGE_SIZE = 100

# Ship24 rate-limits tracking-results calls to roughly ten per second, so a
# small pool keeps an account-wide sweep fast without tripping that limit.
MAX_WORKERS = 4


def list_active_trackers(api_key: str, deadline: float) -> list[dict]:
    """Page through the trackers oldest first and keep the active ones.

    sort=1 is Ship24's documented default and the order its pagination was
    designed around: ascending stays stable while new trackers are appended,
    whereas newest-first shifts every later item when a tracker is created
    between two page requests. A page shorter than the limit is the last
    page, as the endpoint reports no total count.
    """
    trackers = []
    page = 1
    while True:
        status, body = _ship24.api_request(
            "GET",
            f"/trackers?sort=1&limit={PAGE_SIZE}&page={page}",
            api_key,
            deadline,
        )
        _ship24.require_success(status, body)
        page_trackers = (body.get("data") or {}).get("trackers")
        if not isinstance(page_trackers, list):
            raise ToolError("Ship24 returned an unexpected tracker list.")
        trackers.extend(page_trackers)
        if len(page_trackers) < PAGE_SIZE:
            break
        page += 1

    # Delivered shipments and trackers Ship24 has stopped searching drop off
    # on their own, so filtering on these two flags is enough to hide them.
    return [
        tracker
        for tracker in trackers
        if tracker.get("isSubscribed") and tracker.get("isTracked")
    ]


def fetch_summary(tracker: dict, api_key: str, deadline: float) -> dict:
    return _ship24.format_tracking_summary(
        _ship24.tracker_results(tracker["trackerId"], api_key, deadline)
    )


def main() -> None:
    config = _ship24.load_config()
    api_key = str(config.get("api_key") or "").strip()
    if not api_key:
        raise ToolError("No api_key is set in config.json.")

    deadline = _ship24.api_deadline()

    try:
        trackers = list_active_trackers(api_key, deadline)
        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = [
                executor.submit(fetch_summary, tracker, api_key, deadline)
                for tracker in trackers
            ]
            # Results are read in submission order so they line up with the
            # ascending tracker list; the list is reversed below to return the
            # newest package first.
            packages = [future.result() for future in futures]
    except requests.Timeout as error:
        # A partial list would read as "this is everything you track", which
        # is the one wrong answer this tool can give, so a timeout fails.
        raise ToolError(
            "Ship24 did not answer within 25 seconds, so the package list "
            "would be incomplete. Try again shortly."
        ) from error

    packages.reverse()
    json.dump({"packages": packages}, sys.stdout)


if __name__ == "__main__":
    try:
        main()
    except ToolError as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
