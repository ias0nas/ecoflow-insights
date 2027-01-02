# EcoFlow Insights

Records what your EcoFlow STREAM battery is doing and shows it on a dashboard, on your own computer. See when it runs out, where your electricity comes from, what it costs and what the battery saves you.

<img src="docs/dashboard-dark.png" alt="The dashboard: how full the battery is and when it runs out, what powers the home right now, and where the electricity of the day came from. The readings are made up.">

And where it all went, over a day, a week or longer:

<img src="docs/flow-dark.png" alt="A week as a flow: from the grid at the cheap and the higher rate, through the battery or straight to the home, with what the battery lost on the way. The readings are made up.">

- **Local.** It talks to the battery over your home network. It needs no EcoFlow account, API key or cloud. Backups in your own Google Drive and prices from Octopus Energy are optional. Once a day it asks GitHub whether there is a new version, which you can [turn off](#privacy).
- **Read-only.** It only ever sends Modbus "read" requests, so it cannot change your battery's settings.
- **Yours.** Your prices, currency and timezone are data you enter, and nothing about your home is in the code.

> **Status:** early. Recording, the dashboard, electricity prices, savings, payback and backups work.

This is an unofficial project, not affiliated with EcoFlow.

## Supported batteries

| Model | Status |
|---|---|
| STREAM 5000 | Tested with one unit, without solar, on firmware 1.1.7.34 |
| STREAM AC 5000, STREAM 3000 | Should work, as EcoFlow documents the same registers. Untested |
| Several units linked together | Untested |

## Install

You need a computer at home that stays on and awake: a Mac, or Linux with systemd, such as Ubuntu, Debian or a Raspberry Pi. Windows is not supported yet. Gaps in the recording cannot be filled in later, so a laptop that you take along is not a good choice.

**First, let the battery answer on your network.** In the EcoFlow app:

1. Update the battery's firmware.
2. In the battery's settings, open **Third-Party Control**, enable **Modbus TCP** and choose **View only**.

**Then install.** Open a terminal on the computer and run:

```sh
git clone https://github.com/ias0nas/ecoflow-insights.git
cd ecoflow-insights
./install.sh
```

On a Raspberry Pi or Debian, git may have to be added first, with `sudo apt install git`. On a computer with a browser you can also do without it: choose **Code > Download ZIP** at the top of this page, unpack it, and run `./install.sh` in that folder. Once it is installed, you can delete the folder.

The installer finds your battery, starts recording and opens the dashboard at http://localhost:8420. On a computer without a screen, see [From other devices](#from-other-devices). Both start again by themselves after a restart. If you want to see costs, enter your [electricity prices](#your-electricity-prices) next.

It can ask for your password once. On a Mac it adds two system services, because only those may reach devices on your network without a separate permission. On Linux it makes your own services run while you are not signed in. They run as you, not as an administrator. If [uv](https://docs.astral.sh/uv/), which manages Python, is not there yet, the installer downloads it.

| Option | What it does |
|---|---|
| `--no-recording` | Installs only the dashboard. `--recording` adds the recorder later |
| `--db FILE` | Keeps the recording somewhere else |
| `--port NUMBER` | Another port for the dashboard |
| `--force` | Also installs if another computer on your network is recording |

To change one of these later, run `~/.ecoflow-insights/app/bin/ecoflow-insights install` with it.

**One computer at a time.** The battery answers one program at a time, so two recorders would keep interrupting each other. The recorder says on your network that it is there, with the name of the computer, so that the installer can stop if you already have one. Not every network passes such messages on.

If the disk of a Mac is encrypted with FileVault, recording resumes after someone unlocks it.

### Update

When there is a new version, a blue dot in the menu of the dashboard says **Update available**. Choose it to read what is new, and then **Update now**. That button only works on the computer where it is installed. There you can also run this in a terminal:

```sh
~/.ecoflow-insights/app/bin/ecoflow-insights update
```

Recording pauses for a moment. Your recordings, your prices and the options you chose before stay. Some updates need your password. Then the dashboard says that it has to be done in the terminal.

If an update did not finish, or the command does not start or does not know `update`, download the newest version as under [Install](#install) and run `./install.sh` in its folder. If you still have that folder, run `git pull` in it instead of downloading it again. That repairs it.

### Remove

```sh
~/.ecoflow-insights/app/bin/ecoflow-insights uninstall
```

If that does not start, repair it first, as under [Update](#update). Your recordings stay in `~/.ecoflow-insights`, or where you put them with `--db`. If you do not want them any more either, delete `~/.ecoflow-insights` afterwards, and your own file if you chose one.

## The dashboard

The top shows how full the battery is, when it will run out or be full, and whether you are buying from the grid right now. The rest shows:

- **Where your electricity came from**: battery, solar and grid, for one day, 7, 30 or 90 days, or since you started recording. Choose a day to open it.
- **How much the battery covered**, as a share of what your home used outside the cheap rate, without what came straight from solar. The rest was bought at a higher price, so the closer to 100%, the better.
- **How long the battery was empty** while your home bought at a higher price. For several days, that is the average of the days that were recorded completely.
- **Where it went**, with the second of the three small buttons: how much went through the battery, what was lost on the way and what is kept for later. The third shows everything as a table.
- **What it cost**, in the same place, if you have entered your prices: the button with your currency shows money instead of energy, with the standing charge in the total.
- **What the battery saved**, next to the cost: what the same home use would have cost without it, minus what you paid. Everything lost on the way in and out is included, and so is what selling solar power would have brought in. Power still in the battery counts at what it cost to charge, so a day begins with hardly any loss. Charging that was not recorded is taken off as well, as far as the battery's charge shows it.
- **Battery charge**, continued to the time it is expected to run out. For several days, how it went up and down, and for longer times how many hours a day it was empty.

Orange is grid power your home used at a higher price. Blue is grid power you probably wanted: used at the day's lowest price, or stored in the battery.

The run-out time assumes that you keep using as much as in the last 30 minutes, so it moves when that changes. A second estimate assumes a typical day instead: your home use at each time of day, averaged over up to the last seven days. It appears once the hours it needs have been recorded on an earlier day. Both include the energy the battery itself loses, and the second also respects the battery's output limit, which is worked out from the recording. If a backup reserve is set, the battery is expected to stop there, unless it has recently gone below it. The "i" on each card explains its figures. After a week of recording, a hint points at the small buttons if you have not seen everything they can show together. It comes once in each browser.

## Payback

<img src="docs/payback-dark.png" alt="Payback: how much the battery has saved so far, in how many years it is paid back, what it saves on an average day, and a chart of what is saved over the years up to what it cost. The readings are made up.">

Enter under **Payback** what the battery cost in total, including delivery, an electrician and extra parts, and since when you have it. The page then shows how much of that it has saved, and when it is paid back. It goes by your average day. From the first complete day there is a first guess, which can be far off, and from 14 days on it is more reliable. In the first year it is a range, as not every season has been recorded yet, and with solar nothing at all, because summer and winter differ too much. After that it is a month. Days before the recording are estimated and shown apart.

If your setup file has other equipment you own, its cost is added. Solar panels are left out, because what they save is not counted either.

## Your electricity prices

Enter them under **Electricity prices** in the dashboard. When they change, choose **My prices have changed** instead of editing the old ones, so past days keep the price you paid at the time.

**With Octopus Energy** (Great Britain), choose **I'm with Octopus Energy** the first time, or **Connect Octopus** if there are prices already, and paste your API key. Your tariff, its prices and the standing charge are then filled in, and looked up again once a day. While you are connected, prices are only shown and cannot be changed, on the page or with a file. **Disconnect** to do that. Tariffs that ended before your recording began are left out. What you entered for the time before stays. Some things to know:

- It works for tariffs with one price, with set hours and with prices that change all the time, such as Go, Flexible, Cosy, Agile and Tracker. For Economy 7 you have to enter the prices yourself, because Octopus does not say when the night begins for your meter.
- With Intelligent Octopus Go, your home also gets the night price for every half-hour in which Octopus charges your car at another time. The app takes over which ones Octopus really billed that way, so a boost and the six hours a day are taken into account. They are known a day later: until then such a half-hour is shown at the day price. Octopus does not have this list for older versions of the tariff, and the app goes back 200 days at most.
- The key is in `~/.ecoflow-insights/insights-octopus.json`, which only your user account can read, and is never part of a backup. Treat it like a password. The app only uses it to read which tariffs you have, and which half-hours were billed at the night price. Disconnecting deletes it, and the prices stay.

You can also keep everything in a file, which is needed for dynamic prices and for what your equipment cost:

```sh
~/.ecoflow-insights/app/bin/ecoflow-insights export > my-home.toml   # save what you have entered
~/.ecoflow-insights/app/bin/ecoflow-insights setup my-home.toml      # load it again
```

A file replaces everything entered before. If it would remove something, you are asked first.

Copy an example to start with:

| Tariff type | Example |
|---|---|
| One price | [flat.toml](examples/flat.toml) |
| Cheap nights, peak hours, weekends, seasons | [time-of-use.toml](examples/time-of-use.toml) |
| Hourly or half-hourly prices | [dynamic.toml](examples/dynamic.toml), with prices from CSV. The file says how to load them |

Not supported yet: prices that depend on how much you have used, and charges based on peak demand.

## Backups

A gap in your recording cannot be filled in later, so keep a copy somewhere else. Under **Backups**, choose **Connect Google Drive**. It is off until you do. From then on there is one backup every night, or as soon as the computer is on again.

| Choice | Keeps the last | About, after a year |
|---|---|---|
| Maximum | 7 days, 4 weeks, 6 months and every year | 0.6 GB |
| Balanced | 5 days, 2 weeks, 3 months and every year | 0.4 GB |
| Minimal space | 2 days, 1 week and 1 month | 0.2 GB |

Every backup is the whole recording with your prices, checked before it is sent and after it arrived. Only then are older ones removed that you no longer need. If there are several from one day, only the newest stays. If a backup fails, nothing is removed. You can also delete backups in Google Drive yourself. If your recording ever has fewer readings than its last backup, new ones go to another folder and those from before stay.

**Restore** adds the readings of a backup that are missing here, and changes none that are there. If you have no electricity prices here, those of the backup come back too, with their currency and time zone. On another computer, install this first and connect the same Google account: its backups are in the list. You can also download a file from your Drive and run `~/.ecoflow-insights/app/bin/ecoflow-insights restore FILE`.

The app asks Google for access to the files it makes itself, not to the rest of your Drive. The key to that is in `~/.ecoflow-insights/insights-backup.json`, which only your user account can read, and is never part of a backup. The backups themselves are not encrypted, so do not share their folder. Before you uninstall, choose **Disconnect** if you want that key to be gone: like your recordings, the file stays.

If the page says that older readings are damaged, new readings are still saved, but there are no more backups. To repair it, choose **Disconnect** under **Electricity prices** if you use Octopus, run `~/.ecoflow-insights/app/bin/ecoflow-insights uninstall`, rename `insights.db` in `~/.ecoflow-insights` together with `insights.db-wal` if it is there, [install](#install) the newest version (with the same `--db` as before, if you chose one), and restore the newest backup from before the damage. Connect Octopus again after that.

<details>
<summary>If you publish your own version</summary>

Google wants every app to be registered. Make a project in the [Google Cloud console](https://console.cloud.google.com), enable the Google Drive API, set up the consent screen with the scope `drive.file` and the status "In production", and make an OAuth client of the type "Desktop app". Its two values go in [drive.py](src/ecoflow_insights/drive.py). They say which app is asking and [are not a secret](https://developers.google.com/identity/protocols/oauth2#installed).

New versions come from the project named in [update.py](src/ecoflow_insights/update.py). Put yours there, or your users get this one.

</details>

## From other devices

Your phone or any other device at home can look at everything: the installer tells you the address, such as http://192.168.1.50:8420. Changing something, such as your prices or backups, only works on the computer where it is installed, at http://localhost:8420.

If that computer is a Raspberry Pi or a server without a screen, make a tunnel from your own computer. As long as it is open, http://localhost:8420 there counts as the Raspberry Pi itself:

```sh
ssh -L 8420:localhost:8420 pi@raspberrypi.local
```

## If something does not work

- **No battery found.** Check that Modbus TCP is still on in the EcoFlow app, and that the battery and the computer are on the same network. Some networks block the way it is found. The recorder then keeps looking, and `~/.ecoflow-insights/app/bin/ecoflow-insights probe --host 192.168.1.50` shows whether the battery answers at its address.
- **"No route to host" in the terminal, while the dashboard keeps recording.** macOS is probably blocking your terminal app. Allow it under **System Settings > Privacy & Security > Local Network**. The installed services are not affected.
- **The recording stops now and then.** Something else may be reading the battery, such as Home Assistant. Only one program can.
- **Other devices get no answer.** The firewall of the computer may be keeping them out, or the address is missing its `:8420`.
- **Anything else.** The recorder writes what it does to `~/.ecoflow-insights/logs/logger.log`: when it found the battery, lost it or could not save something. It never gets larger than a few megabytes. If the recorder or the dashboard does not even start, the reason is in `log-errors.log` or `web-errors.log` beside it. With `--db`, the `logs` folder is next to that file.

## Moving to another computer

Only one computer can record at a time, so stop the old one first. Do this before you enter your prices on the new one, because then they come along.

1. On the old computer, choose **Disconnect** under **Backups** and **Electricity prices** if you use Google Drive or Octopus, and run `~/.ecoflow-insights/app/bin/ecoflow-insights uninstall`. Keep its recordings until step 4 has worked.
2. On the new computer, [install](#install) the newest version.
3. Copy `insights.db` from the old computer to the new one, for example to Downloads. It is in `~/.ecoflow-insights`, which is a hidden folder (in the Finder of a Mac, press Cmd+Shift+. to see it), or where you put it with `--db`. Do not copy it into that folder on the new computer: it would get mixed up with the recording that is already there.
4. On the new computer, add it to the new recording and then restart the dashboard:

   ```sh
   ~/.ecoflow-insights/app/bin/ecoflow-insights restore ~/Downloads/insights.db
   ~/.ecoflow-insights/app/bin/ecoflow-insights install
   ```

If there is an `insights.db-wal` beside the file on the old computer, not everything is in it yet. Install the newest version there and remove it once more.

If the old computer no longer works but you had backups, install this on the new one and connect the same Google account under **Backups**. Then restore the newest one that says **Earlier recording**, not the newest of all: that is the first backup of the new computer.

Backups start again on the new computer. Those of the old one stay in your Drive until you delete them there, and the choice of how many to keep is Balanced again.

## Commands

Run these in a terminal on the computer where it is installed, in any folder. `discover` and `probe` interrupt the recording for a moment.

```sh
~/.ecoflow-insights/app/bin/ecoflow-insights status      # summarise what has been recorded
~/.ecoflow-insights/app/bin/ecoflow-insights discover    # find the battery
~/.ecoflow-insights/app/bin/ecoflow-insights probe       # show every reading once
~/.ecoflow-insights/app/bin/ecoflow-insights update      # get the newest version
~/.ecoflow-insights/app/bin/ecoflow-insights --version   # which version this is
~/.ecoflow-insights/app/bin/ecoflow-insights --help      # all commands
```

### Notes

Some things affect your savings but cannot be read from the battery. Write them down when you start and whenever they change:

```sh
~/.ecoflow-insights/app/bin/ecoflow-insights note "mode: self-powered, charging 00:30-04:30, backup reserve off"
~/.ecoflow-insights/app/bin/ecoflow-insights note "electricity meter: 12345.6 kWh"
```

Two meter readings a few days apart let you check the recorded grid import.

## Settings

Each can be an option or an environment variable.

| Option | Variable | Default |
|---|---|---|
| `--db` | `ECOFLOW_DB` | the recording you installed with, or else `~/.ecoflow-insights/insights.db` |
| `--interval` | `ECOFLOW_INTERVAL` | 5 seconds, up to 15 |
| `--host`, `--port` | `ECOFLOW_HOST`, `ECOFLOW_PORT` | found automatically |
| `--serial` | `ECOFLOW_SERIAL` | only needed with several batteries. `probe` then lists their full serials, which `discover` hides |
| `--port` for `web` and `install` | `ECOFLOW_WEB_PORT` | 8420 |

The installed services do not read these variables. Choosing a battery by serial or address is not supported there yet.

## How data is stored

Everything is in one SQLite file, described in [migrations](src/ecoflow_insights/migrations). It grows by about 235 MB a year. Installing an update upgrades it, after making a backup beside it.

- `system_sample`: home, grid, solar, battery, inverter and socket power, and charge level, at every interval.
- `measurement`: everything else, read once a minute and stored when it changes and at least hourly. For a few readings that never stand still, such as the mains frequency, small changes do not count. How small is the `deadband` in the [profile](src/ecoflow_insights/profiles).
- `event`: explains gaps and problems.
- `logger_state`: what the logger is doing, for the dashboard.
- `rejected_reading`: the raw value of every implausible reading.
- `home`, `tariff`, `tariff_rate`, `tariff_price`, `asset`: what you provide.

Only measurements and your own inputs are stored. Costs are calculated from them, so correcting a tariff corrects the past too.

If the file is ever damaged, the logger keeps it as `insights-damaged-DATE.db` and goes on in a new one, because a gap cannot be filled in later. Your prices come along if they can still be read. Most readings in a damaged file can often be saved into another one with `sqlite3 DAMAGED.db .recover | sqlite3 RECOVERED.db`.

### Known quirks

- The battery serves one Modbus client at a time. Running `probe`, or Home Assistant's EcoFlow integration, interrupts recording. The logger reconnects by itself, but two permanent clients will keep interrupting each other.
- Owners have reported the battery's lifetime energy counters [jumping backwards](https://github.com/ecoflow-oasis-official/ha-ecoflow-official/issues/24), so they are kept only as a cross-check.
- The firmware can report [impossible values](https://github.com/ecoflow-oasis-official/ha-ecoflow-official/issues/22). These are stored as missing, with the raw value kept in `rejected_reading`.
- `backup_reserve_pct` is only the configured level. Whether the reserve is switched on is not available locally, so the dashboard shows both possibilities until the battery goes below it.

## Privacy

The dashboard has no password. Everyone on your home network can see it, including your history. That is the network the computer is on, so this is meant for one that stays at home, not for a laptop you take along. Only programs and people on the computer itself can change something. Other websites can do neither. Visitors from the internet are refused, but do not make its port reachable from there, and do not put another web server such as nginx in front of it: everyone would then seem to be on the computer itself.

Your readings stay at home unless you connect Google Drive for backups. If you connect Octopus Energy, the app asks them for your tariffs and extra cheap half-hours with your key. They get none of your readings.

Once a day, the dashboard asks GitHub whether there is a new version. GitHub then sees your internet address and the name of this app, but not which version you have, and nothing about your home or battery. If GitHub does not answer, or after an update that failed, it asks again every hour. This is on for everyone. To turn it off, choose the version in the menu and switch off **Look for a new version once a day**. In a narrow window, the version is at the end of the page. Nothing is installed until you ask for it. An update then comes from GitHub, and the parts it is built with from the public places for Python software.

The database shows when people are home, and contains your battery's serial number. Do not share it publicly. Databases and `my-home.toml` are ignored by git, and `probe` hides most of the serial, unless it has to ask which of several batteries you mean.

## Questions and problems

Ask or report it under [Issues](https://github.com/ias0nas/ecoflow-insights/issues). They are public. It helps to say which battery and firmware you have, which computer, what you did and what you saw. The output of `probe` and the last lines of `logger.log` are useful too, but take out your name and any serial number first: `logger.log` can have both. Never attach your database or a backup: they show when you are at home.

If your battery is not in the list above, or you have solar panels or linked units, it is just as useful to hear that it works.

If you find a security problem, please do not describe it in an issue. Use **Report a vulnerability** on the [Security](https://github.com/ias0nas/ecoflow-insights/security) page.

## Adding a model

Register maps are data, in [profiles](src/ecoflow_insights/profiles). For a similar model, add its serial prefix to an existing file. Otherwise add a new TOML file using the offsets in [EcoFlow's Local API guide](https://developer.ecoflow.com/local-api/).

## Development

```sh
uv run pytest
```

This checks everything: the recorder with a battery that only exists in the test, the installer on a Mac and a Linux computer that do too, and the pages in a real browser. The page tests need [Node.js](https://nodejs.org) 22 or newer and Chrome, and are skipped without them. They also compare every text and figure with [what the pages should say](tests/page/said). After a change that was meant, run `uv run pytest tests/test_page.py --save-pages` and read the difference. Nothing touches your own recording. It takes about four minutes.

To try a change without installing it, serve the dashboard with `uv run ecoflow-insights web --port 8421`. It shows your recording, unless you choose another with `--db`.

The web page is plain HTML and JavaScript without a build step. Its charts use a copy of [Apache ECharts](src/ecoflow_insights/static/vendor) and its text a copy of the font [Oxanium](src/ecoflow_insights/static/vendor), so it works offline.

## Licence and credits

EcoFlow Insights is free to use, change and share under the [MIT licence](LICENSE).

It comes with copies of:

- [Apache ECharts](https://echarts.apache.org), which draws the charts: [Apache Licence 2.0](src/ecoflow_insights/static/vendor/LICENSE)
- [Oxanium](https://github.com/sevmeyer/oxanium) by the Oxanium Project Authors, the font of the pages: [SIL Open Font License 1.1](src/ecoflow_insights/static/vendor/oxanium/LICENSE)

The name beside the logo uses letter shapes of [Poppins](https://github.com/itfoundry/Poppins). The list of what the battery can report comes from EcoFlow's [Local API guide](https://developer.ecoflow.com/local-api/).

EcoFlow, Google Drive and Octopus Energy are trademarks of their owners. This project is not made, supported or endorsed by any of them, and only uses the names to say what it works with.
