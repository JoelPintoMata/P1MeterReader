# P1MeterReader

A small web dashboard for the [HomeWizard P1 meter](https://www.homewizard.com/p1-meter/). It reads the meter over your own network, stores the readings on your computer and shows:

- current power, meter totals and today's totals, in euros and in kWh or m³
- graphs of net power, electricity from the grid and sent back, and gas for the last hour, 24 hours, 7 days or 30 days
- a comparison with up to three earlier periods
- graphs of power, voltage and current per phase
- the highest 15 minutes of use from the grid, worked out from the readings
- a daily and weekly summary, alerts, and CSV download
- power quality: failures, the log of long failures, voltage dips and voltage peaks
- how well your home holds heat: gas use per degree below 18 °C
- your thermostat's indoor temperature, setpoint and heating, read over HomeKit
- insights, and comparisons per year, season, month, week and day
- the current weather, and how it relates to your gas use and the electricity you send back

It is written in Python with the standard library only, so there is nothing to install besides Python 3.9 or newer. It is written for macOS, Windows and Linux, but has only been tested on macOS.

## Find your meter's API URL

The address the app reads is `http://<meter>/api/v1/data`, where `<meter>` is the meter's hostname or IP address. It only works on the network the meter is connected to.

### 1. Turn on the local API

In the HomeWizard app, go to **Settings → Meters → your meter** and turn on **Local API**.

### 2. Find the hostname or IP address

Use whichever is easiest:

- **Network discovery on a Mac.** Run this and stop it with Ctrl+C. The last column shows the name, such as `p1meter-AABBCC`.

  ```bash
  dns-sd -B _hwenergy._tcp local
  ```

- **Network discovery on Linux**, with Avahi installed:

  ```bash
  avahi-browse -rt _hwenergy._tcp
  ```

- **Windows** has no built-in discovery command. Use your router, below.
- **Your router.** Look for a device called `p1meter-…` in its list of connected devices and note the IP address.

The hostname is the name with `.local` added: `p1meter-AABBCC.local`. An IP address can change. If you use one, reserve it for the meter in your router.

### 3. Test it

```bash
curl http://p1meter-AABBCC.local/api/v1/data
```

In Windows PowerShell, type `curl.exe` instead of `curl`. Opening the address in a browser works too.

You should get one line of JSON that includes `active_power_w` and `total_power_import_kwh`.

| Problem | Likely cause |
|---|---|
| The meter answers, but with an error | Local API is still off (step 1) |
| The host cannot be found | Wrong name, or your system does not resolve `.local` names (older Windows versions do not). Try the IP address |
| No answer at all | Your computer is on another network, such as guest Wi-Fi or a VPN |

This app uses version 1 of the HomeWizard API. HomeWizard recommends version 2 and plans to phase out version 1 at some point. See the [HomeWizard API documentation](https://api-documentation.homewizard.com/docs/getting-started/).

## Set up

On macOS or Linux:

```bash
git clone https://github.com/JoelPintoMata/P1MeterReader.git
cd P1MeterReader
mkdir -p ~/.p1reader
cp p1reader/config.example.json ~/.p1reader/config.json
cp p1reader/prices.example.json ~/.p1reader/prices.json
```

On Windows, in PowerShell:

```powershell
git clone https://github.com/JoelPintoMata/P1MeterReader.git
cd P1MeterReader
mkdir $HOME\.p1reader
copy p1reader\config.example.json $HOME\.p1reader\config.json
copy p1reader\prices.example.json $HOME\.p1reader\prices.json
```

`~` below means your home folder, such as `C:\Users\you` on Windows.

In `~/.p1reader/config.json`, set:

- `meter`: the hostname or IP address from above, without `http://`
- `alerts` (optional): see [Alerts](#alerts)
- `location`: your latitude and longitude for the weather, such as `"52.10,5.18"`, or `"off"`

In `~/.p1reader/prices.json`, fill in the rates from your contract (see [Prices](#prices)).

Your settings and readings (`readings.db`) stay in `~/.p1reader`, outside the repository. Versions before 1.7.0 kept them beside the code: the first start copies them over and leaves the old files in place.

## Start

```bash
python3 p1reader/app.py
```

On Windows, use `py p1reader\app.py`.

Open http://localhost:8321. Stop the app with Ctrl+C. Restart it after changing `config.json` or any file in `p1reader`.

On a Mac, if `python3` cannot find the `.local` name, try `/usr/bin/python3 p1reader/app.py` or use the IP address.

## Run in Docker

Do the [set up](#set-up) first: the container uses the same `~/.p1reader` folder for settings and readings. Stop the app if it is already running, because the two must not write to the same readings. Then:

```bash
docker compose up -d --build
```

Open http://localhost:8321. The container starts again by itself when Docker starts. After an update, run the same command again.

| Task | Command |
|---|---|
| See the log | `docker compose logs -f` |
| Stop | `docker compose down` |

Containers often cannot look up `.local` names. It worked in Docker Desktop on a Mac, but if the log says the meter cannot be read, copy `.env.example` to `.env` and set `P1_METER` to the meter's IP address. You can also set these in `.env`:

| Variable | Default | Meaning |
|---|---|---|
| `P1_METER` | from `config.json` | Meter hostname or IP address |
| `TZ` | `Europe/Amsterdam` | Time zone, which decides when a day starts |
| `P1_PORT` | `8321` | Port on your computer |
| `P1_BIND` | `127.0.0.1` | `0.0.0.0` opens the dashboard to your [home network](#open-it-on-your-phone) |
| `P1_DATA` | `~/.p1reader` | Folder with settings and readings |

### Without compose

Build the image, then start the container:

```bash
docker build -t p1reader .
docker run -d --name p1reader --restart unless-stopped \
  -p 127.0.0.1:8321:8321 \
  -e TZ=Europe/Amsterdam \
  -v ~/.p1reader:/data/.p1reader \
  p1reader
```

- To set the meter's address, add `-e P1_METER=192.168.x.x` before the image name.
- In Windows PowerShell, put the command on one line and use `$HOME\.p1reader:/data/.p1reader` for the volume.
- Options such as `--interval 30` go after the image name.
- Stop and remove it with `docker rm -f p1reader`. Your data stays in `~/.p1reader`.

### What is stored where

The image only holds the code. Settings and readings stay in the mounted folder, so you can rebuild or remove the container without losing them. Edits to `prices.json` show up at once. After editing `config.json`, restart the container with `docker compose restart` or `docker restart p1reader`.

On Linux the container runs as root, so the readings file will belong to root. Add `user: "1000:1000"` (your own ids) to the service in `compose.yaml` to avoid that.

## Open it on your phone

By default only your own computer can open the dashboard. To open it to the other devices on your home network:

- **Docker with compose:** put `P1_BIND=0.0.0.0` in `.env` and run `docker compose up -d --build`.
- **Docker without compose:** use `-p 8321:8321` instead of `-p 127.0.0.1:8321:8321`.
- **Without Docker:** start with `python3 p1reader/app.py --host 0.0.0.0`.

Then open `http://<your computer's IP address>:8321` on the other device. To find the address, run `ipconfig getifaddr en0` on a Mac with Wi-Fi, `ipconfig` on Windows or `hostname -I` on Linux. On a Mac, `http://<computer name>.local:8321` usually works too. The computer has to be on and awake.

If your firewall asks whether to allow incoming connections, allow them for Docker or Python. On Windows, allow private networks only.

**There is no login.** Everyone on the network can see your usage, which also shows when you are home. Only do this on a network you trust, and never forward the port in your router to the internet.

## History, comparisons and insights

Every reading is kept in `readings.db`; nothing is ever deleted. At one reading per 10 seconds that is roughly 400 MB a year. Back up `~/.p1reader` if you do not want to lose it.

The meter's local API only gives the current readings, so there is nothing older to fetch from it. HomeWizard does keep older readings in its own app. To add those:

1. With Energy+, open **Settings → Graphs → your graph → Export graph data** in the HomeWizard app ([HomeWizard's explanation](https://helpdesk.homewizard.com/en/articles/6664029-how-to-export-and-use-csv-files)).
2. Choose the daily interval, which has no limit on the range. The 15-minute interval goes up to 365 days. Export electricity and gas separately.
3. Put the CSV files in `~/.p1reader/import`. They are read within a minute, also while the app is running, and the page shows the result under "Add older data from HomeWizard".

- The app's own readings win over imported ones, and importing a file twice changes nothing.
- A file whose meter readings do not fit your meter is refused.
- Imported readings count for the comparisons, the insights and the heating insight. The graphs of up to 30 days only use the app's own readings.
- Comparisons use finished days. Changes against a year earlier only use days known in both years.
- A month or year stays right when the app missed some days in the middle, because the meter keeps counting. Missing days at its start or end are left out, and the page says how many days are known.
- With a `location`, daily temperature and sunshine come from Open-Meteo's archive, for your whole history and at least the last three years.
- `/days.csv` has the whole history, one line per day.

## Heating insight

For each full day, the app takes the average outdoor temperature from Open-Meteo for your `location`, and counts how many degrees it was below 18 °C. Gas used divided by those degrees gives the gas per degree (per degree-day). A lower number means less gas for the same cold.

- The number for the last 7 days needs at least 3 full days of gas readings, with an average temperature of about 15 °C or lower.
- After 14 days with enough variation in temperature, the app also tries to separate heating from hot water and cooking, and estimates how much more heat your home needs per degree. That estimate assumes 8.8 kWh of useful heat per m³ of gas.
- Wind, sun, absence and the thermostat also move the number, so compare weeks and months, not single days.
- If you change `location`, the app starts a new series.

## Thermostat

The app can read a HomeKit thermostat, such as the Honeywell T6, directly over your home network. It reads the indoor temperature, the setpoint and whether the thermostat is heating, every minute. It only reads; it never changes settings.

HomeKit allows one owner, so the thermostat cannot stay in Apple Home. The Resideo app keeps working.

1. Remove the thermostat from Apple Home, if it is there.
2. Find its name: on a Mac, `dns-sd -B _hap._tcp local` lists something like `Tstat-XXXXXX`.
3. On the thermostat, reset HomeKit. On a T6 that is in the advanced menu, under RESET, HomeKit. It only resets HomeKit, not your other settings. The pairing window then stays open for a limited time.
4. Start pairing. With Docker, first update the container (`docker compose up -d --build`), then run:

   ```bash
   docker compose exec -it -e HOMEKIT_FF=1 p1reader python thermostat.py pair Tstat-XXXXXX.local
   ```

   Without Docker, install the package first with `pip install cryptography`, then run `python3 p1reader/thermostat.py pair Tstat-XXXXXX.local`.
5. Type the 8 digits that the thermostat shows on its display. The code changes with every attempt, and the code on the sticker does not work.
6. Restart the app (`docker compose restart`).

The pairing is saved in `~/.p1reader/thermostat.json`, readable only by you. To undo it, run `python thermostat.py unpair` the same way (`python3 p1reader/thermostat.py unpair` without Docker).

## Alerts

The page shows an alert, and keeps a list of them, when:

- you use `high_power_w` watts from the grid or more on average over 5 minutes (default 5000), or
- the meter has not answered for `offline_minutes` minutes (default 5).

Set either to `0` to turn it off. The settings are in `alerts` in `~/.p1reader/config.json`; restart the app after a change. The app can only notice things while it is running, so it cannot warn you that the computer itself is off.

To get alerts on your phone, put an address in `url`. Each alert is sent there as a plain text POST. For example, with the free [ntfy](https://ntfy.sh/) app, choose a topic name that nobody can guess and use `https://ntfy.sh/<your topic>`. Anyone who knows the topic can read the alerts. Without `url`, nothing is sent.

## CSV download

Use "Download" next to the filters on the page, or open these addresses. `range` is `1h`, `24h`, `7d` or `30d`.

- `/usage.csv?range=30d`: one line per 5 minutes, hour or day, with kWh, m³ and estimated euros
- `/readings.csv?range=24h`: every stored reading with all columns

## Home Assistant

Home Assistant has its own [HomeWizard integration](https://www.home-assistant.io/integrations/homewizard/) that reads the meter directly. Use that for the energy dashboard. To also get this app's euro estimates and alerts, [open the app to your network](#open-it-on-your-phone) and add this to `configuration.yaml`, with your computer's IP address:

```yaml
rest:
  - resource: http://192.168.x.x:8321/api/home-assistant
    scan_interval: 30
    sensor:
      - name: "P1 power"
        value_template: "{{ value_json.power_w }}"
        unit_of_measurement: "W"
        device_class: power
      - name: "P1 net cost today"
        value_template: "{{ value_json.today_net_cost_eur }}"
        unit_of_measurement: "EUR"
      - name: "P1 alert"
        value_template: "{{ value_json.alert }}"
```

The address also gives `online`, the meter totals, and today's import, export and gas. This example has not been tested in a running Home Assistant.

## Options

Options on the command line win over `config.json`. For the meter, the environment variable `P1_METER` sits in between.

| Option | Default | Meaning |
|---|---|---|
| `--meter` | from `config.json` | Meter hostname or IP address |
| `--interval` | `10` | Seconds between readings |
| `--port` | `8321` | Dashboard port |
| `--host` | `127.0.0.1` | `0.0.0.0` opens the dashboard to your whole network, without a login |
| `--location` | from `config.json` | Latitude,longitude for the weather, or `off` |
| `--db` | `~/.p1reader/readings.db` | Where readings are stored |

## Prices

The meter sends usage but no prices, so the euro amounts use `prices.json`. Fill in all-in rates, with energy tax and VAT. Changes show up without a restart.

- The example values are the average offers [energievergelijk.nl](https://www.energievergelijk.nl/energieprijzen) listed on 3 December 2026.
- Export has the same price as import because of Dutch net metering (salderen), which ends on 1 January 2027. Lower `export_per_kwh` then.
- If your contract has separate rates, add `import_t1_per_kwh` and `import_t2_per_kwh` (and the same for `export`) to `prices.json`. Both of a pair are needed. On Dutch meters, T1 is the low rate and T2 the normal rate. `import_per_kwh` stays as the price for readings from before version 1.9.0, which have no split.
- Feed-in fees and fixed costs are not included.
- The euro amounts for the meter totals apply today's price to everything since the meter started. They are not what you paid.

## Working on the code

The app is in `p1reader/`. Everything else at the top level is for developing it: `tests/`, `.claude/`, `.github/` and `docs/`.

Run the tests with `python3 -m unittest discover -s tests`. They use a fake meter and a temporary folder, so they need no meter and never touch `~/.p1reader`.

The repository is set up for [Claude Code](https://claude.com/claude-code) as a team of five agents: developer, QA, UX, security and ops. [docs/harness.md](docs/harness.md) explains how that works.

## Good to know

- The meter keeps no history, so the graphs only cover the time the app was running. Keep the computer from sleeping, or run the app on one that is always on, such as a Raspberry Pi or NAS. On a Mac, use System Settings, Energy (or Battery, Power adapter): "Prevent automatic sleeping when the display is off". Gaps of up to two hours around midnight are bridged by estimating the reading at midnight.
- After a break, the first bar also includes what was used during the break. Its tooltip and the table say so.
- Earlier periods in a comparison stop at the same point as the current one, so the totals cover equal time.
- "Today" counts from midnight. If the app was not running then, it counts from the first reading and says since when.
- The highest 15 minutes is the highest average use from the grid over a clock quarter. Quarters with under 13 minutes of readings do not count, so it is not the meter's own peak demand figure.
- Voltage, current and the split per tariff are recorded from version 1.9.0. The power per phase was already stored before that.
- The failure log comes from the meter's raw telegram, which the app reads once an hour. The counts run since the meter was installed.
- Version 1.9.0 adds columns to `readings.db` on its first start. Older versions cannot add readings to it afterwards, so back up the file first if you may want to go back.
- The buttons above a graph switch between power, electricity and gas, and between power, voltage and current per phase. Your browser remembers the choice.
- The "?" buttons on the page explain what each value, graph and control means.
- Power is the net flow at the grid connection. Negative means you send power back to the grid.
- The weather comes from [Open-Meteo](https://open-meteo.com/). Only your coordinates, rounded to two decimals, are sent. Links between weather and daily gas or electricity sent back need 7 full days of readings.
- The version on the page is the newest entry in [CHANGELOG.md](p1reader/CHANGELOG.md).
