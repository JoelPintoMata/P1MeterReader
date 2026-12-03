# P1 meter dashboard

Reads a HomeWizard P1 meter every 10 seconds, stores the readings in `readings.db` and shows graphs of power, electricity import/export and gas. Nothing needs installing.

## Set up

1. Turn on the local API for the meter in the HomeWizard app.
2. Copy `config.example.json` to `config.json` and fill in your meter's hostname or IP address and, for the weather, your latitude and longitude.
3. Copy `prices.example.json` to `prices.json` and fill in your rates.

`config.json`, `prices.json` and `readings.db` are ignored by git.

## Start

```bash
/usr/bin/python3 app.py
```

Open http://localhost:8321. Stop with Ctrl+C.

Plain `python3` should work too. If it cannot find the meter's `.local` name, use `/usr/bin/python3`, or pass the meter's IP address with `--meter`.

Restart the app after changing `app.py` or `weather.py`.

## Options

| Option | Default | |
|---|---|---|
| `--meter` | from `config.json` | Meter hostname or IP address |
| `--interval` | `10` | Seconds between readings |
| `--port` | `8321` | Dashboard port |
| `--host` | `127.0.0.1` | `0.0.0.0` opens the dashboard to your whole network, without a login |
| `--location` | from `config.json` | Latitude,longitude for the weather, or `off` |
| `--db` | `readings.db` | Where readings are stored |

## Prices

The meter sends usage but no prices, so the euro amounts use `prices.json`. Replace the numbers with the all-in rates (with energy tax and VAT) from your contract. The page picks them up without a restart.

- The starting values are the average offers energievergelijk.nl listed on 3 December 2026, not your contract.
- Export is valued the same as import because of net metering (salderen), which ends on 1 January 2027. Lower `export_per_kwh` then. Feed-in fees and fixed costs are not included.
- "Bars in" switches the electricity and gas graphs to euros. Power stays in watts, with the cost per hour in its tooltip.
- There is one import price, with no separate peak and off-peak rates.
- The euro amounts for the meter totals apply today's price to everything since the meter started. They are not what you paid.

## Good to know

- The meter keeps no history, so graphs only cover the time the app was running.
- After a break, the first bar also includes what was used during the break. It is marked in its tooltip and in the table.
- "Compare with" shows up to three earlier periods. They stop at the same point as the current one, so the totals cover equal time.
- The weather comes from Open-Meteo.com. Only the coordinates in `--location`, rounded to two decimals, are sent. Links between weather and daily gas or export appear after 7 full days of readings.
- "Today" counts from midnight. If the app was not running at midnight, it counts from the first reading and the card says since when.
- Power is the net flow at the grid connection. Negative means export.
- The version shown on the page is the newest entry in `CHANGELOG.md`. Add an entry at the top to raise it.
