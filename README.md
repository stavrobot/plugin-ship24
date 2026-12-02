# plugin-ship24

Track packages from hundreds of couriers with [Ship24](https://www.ship24.com/). Ship24 detects the courier from the tracking number, so you usually only need the number.

## What you need

A Ship24 account with a plan and an API key. The free plan covers 10 new shipments a month. Each new tracking number uses one. Checking a number again is free.

## Installation

Tell Stavrobot to install `https://github.com/stavrobot/plugin-ship24`.

## Configuration

- `api_key` (required): your Ship24 API key. Sign up at [dashboard.ship24.com](https://dashboard.ship24.com), choose a plan, then copy a key from the [API keys page](https://dashboard.ship24.com/integrations/api-keys).

## Tools

- `track_package`: shows the status, courier, origin and destination countries, estimated delivery date and full event history for a tracking number. It starts tracking the number if Ship24 does not track it yet. You can name the courier, either at the first lookup or later, to correct a wrong detection. Ship24 accepts a courier change only before it finds the shipment. The first lookup can take a while. If it takes too long, the tool asks you to try again in a minute.
- `list_packages`: lists the packages Ship24 is still tracking, with the status and latest event of each. Delivered and inactive packages drop off the list on their own.
- `remove_package`: stops tracking a package and removes it from the list. It does not give back the shipment from your monthly allowance.
