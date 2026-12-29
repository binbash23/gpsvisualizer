# GPS Visualizer

`gpsvisualizer.py` reads live position data from a `gpsd` server, displays the
current position and recorded track on an OpenStreetMap-based map, and saves
the track as a GPX file when you stop the program.

## Requirements

- Python 3.10 or newer
- A running `gpsd` server with a GPS receiver
- The Python package `folium`
- Firefox (optional; the default browser is used if Firefox is unavailable)
- An internet connection to load map tiles

Install the Python dependency:

```bash
python3 -m pip install folium
```

Make sure `gpsd` is running and providing position data. By default, the
program connects to `127.0.0.1` on port `2947`.

## Usage

Run from the repository directory:

```bash
python3 gpsvisualizer.py
```

You can optionally specify a different gpsd host:

```bash
python3 gpsvisualizer.py 192.168.1.20
```

Available options:

| Option | Default | Description |
| --- | --- | --- |
| `host` | `127.0.0.1` | gpsd server hostname or IP address |
| `-p`, `--port` | `2947` | gpsd TCP port |
| `-i`, `--interval` | `5` | Update interval in seconds |
| `-z`, `--zoom` | `16` | Initial map zoom level (1 to 19) |
| `-t`, `--tiles` | OpenStreetMap Germany | Map tile URL template |
| `-o`, `--output` | `gpsd_spur.gpx` | GPX export destination |
| `-h`, `--help` | — | Show help |

Example with a different host, update interval, and GPX output file:

```bash
python3 gpsvisualizer.py gpsd.local --port 2947 --interval 2 --output track.gpx
```

## Map and output files

When gpsd provides a valid position fix, the program creates `gpsd_karte.html`
in the current directory and opens it in a browser. The map polls the local
`gpsd_status.json` file and displays the position, elevation, speed, estimated
accuracy, and track points. Use the center button to recenter the map manually,
or enable the auto-follow checkbox to keep the current position in view.

Stop the program with `Ctrl+C` to save the recorded track as a GPX file at the
configured output path. When available, elevation and UTC timestamps are
included for each point. The map and status files are created in the current
directory; the GPX output path can be configured separately.

## Map tiles

The default tile source is
[OpenStreetMap Germany](https://tile.openstreetmap.de/). Specify another tile
source with `--tiles`, using a URL template with `{z}`, `{x}`, and `{y}`, for
example:

```bash
python3 gpsvisualizer.py --tiles "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
```

Follow the usage terms and attribution requirements of your chosen tile
provider.
