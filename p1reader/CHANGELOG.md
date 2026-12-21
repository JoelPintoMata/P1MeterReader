# Changelog

## 1.15.2 - 2026-12-21

- Plain words for electricity on the page: "Import" is now "From the grid" and "Export" is now "Sent back", in the totals, graphs, legends, tables, insights and help texts.

## 1.15.1 - 2026-12-20

- The app's files are now in the folder `p1reader`. Start it with `python3 p1reader/app.py`. Docker works as before.
- Tests, and checks on GitHub for every change.

## 1.15.0 - 2026-12-20

- "Insights": this year against last year, an average day per season, solar against consumption, gas against the weather, what always runs at night, and weekends against weekdays. Each says what it still needs when there is too little data.
- Compare years, seasons, months, weeks and days, in kWh, m³ or euros, as totals or per day.
- Older data: HomeWizard CSV exports in `~/.p1reader/import` are added to the history.
- Past temperatures and sunshine are fetched for the whole history, and at least three years back.
- `/days.csv` downloads the whole history, one line per day.
- The heating insight uses the whole history.
- The reading at midnight is now estimated for gaps of up to two hours. It was one hour, which a sleeping computer often just missed.

## 1.14.1 - 2026-12-05

- Days and periods count as complete when the reading at midnight falls in a gap of up to an hour, for example while the computer sleeps. The reading is then estimated from the readings either side. Before, a gap of more than 2 minutes around midnight meant the day did not count, so the heating insight kept saying it had 0 full days.

## 1.14.0 - 2026-12-04

- Reads a HomeKit thermostat, such as the Honeywell T6, directly over your home network: indoor temperature, setpoint and whether it is heating.
- A "Thermostat" graph, and indoor temperature and heating hours in the heating insight.
- The Docker image now includes the Python package `cryptography`, which HomeKit needs.

## 1.13.0 - 2026-12-03

- Less scrolling: power, electricity and gas share one panel with buttons on top, and so do the three graphs per phase. Your choice is remembered.

## 1.12.0 - 2026-12-03

- "How well does your home hold heat?": gas use per degree below 18 °C, with the trend, a monthly table and a plain explanation.
- Daily average temperatures are kept in `readings.db`, so the trend can span winters.

## 1.11.0 - 2026-12-03

- Daily and weekly summary, with euros, usage and the highest 15 minutes.
- Alerts for high usage and for a meter that stops answering, on the page and optionally sent to an address of your own.
- CSV download of the totals and of all readings.
- `/api/home-assistant` for Home Assistant.
- A plain explanation of the three phases.

## 1.10.0 - 2026-12-03

- "?" buttons explain the cards, values, graphs and controls. They work with mouse, keyboard and touch.
- The page fits phone screens again.
- `P1_BIND=0.0.0.0` opens the Docker version to your home network.

## 1.9.0 - 2026-12-03

- Graphs of power, voltage and current per phase.
- Import and export per tariff, with optional prices per tariff in `prices.json`.
- Highest 15 minutes of import in the totals, worked out from the readings.
- Power quality: failures, the log of long failures, voltage dips and voltage peaks.
- Existing readings are kept. Version 1.8.0 and older cannot add readings to the updated database.

## 1.8.0 - 2026-12-03

- The app can run in Docker, with a `Dockerfile` and `compose.yaml`.
- The meter address can also come from the environment variable `P1_METER`.

## 1.7.0 - 2026-12-03

- Settings and readings now live in `~/.p1reader`. Existing files are copied there on the first start.
- Changes for Windows: two copies can no longer share a port, and the README has Windows commands.

## 1.6.1 - 2026-12-03

- The meter hostname and weather location moved from the code to `config.json`.
- Without a `prices.json`, the prices in `prices.example.json` are used.

## 1.6.0 - 2026-12-03

- The totals cards also show today, in euros first and then kWh or m³.

## 1.5.0 - 2026-12-03

- The electricity and gas graphs can show euros instead of kWh and m³ ("Bars in").
- Tooltips show euros too. For power that is the cost per hour at that level.

## 1.4.0 - 2026-12-03

- Totals in euros, using the prices in `prices.json`.
- The totals for the selected period are always shown, not only when comparing.

## 1.3.1 - 2026-12-03

- The default weather location changed.

## 1.3.0 - 2026-12-03

- The page shows the app version, with a link to this changelog.

## 1.2.0 - 2026-12-03

- Current weather from Open-Meteo, with insights that relate it to power, gas and export.
- New option `--location` for the weather.

## 1.1.0 - 2026-12-03

- Compare the selected period with up to three earlier ones, in the graphs and as totals.

## 1.0.0 - 2026-12-03

- Reads the P1 meter, stores the readings and shows graphs of power, import, export and gas.
