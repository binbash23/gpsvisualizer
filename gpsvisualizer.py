import argparse
import functools
import html
import http.server
import json
import shutil
import socket
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
import folium

OUTPUT_FILE = Path("gpsd_map.html")
STATUS_FILE = Path("gpsd_status.json")
DEFAULT_GPX_FILE = Path("gpsd_track.gpx")
DEFAULT_TILE_URL = "https://tile.openstreetmap.de/{z}/{x}/{y}.png"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reads live data from gpsd and updates an OSM map in Firefox using JSON polling."
    )
    parser.add_argument(
        "host",
        nargs="?",
        default="localhost",
        help="Hostname or IP address of the gpsd server (default: localhost)",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=2947,
        help="gpsd TCP port (default: 2947)",
    )
    parser.add_argument(
        "-i",
        "--interval",
        type=float,
        default=5.0,
        help="Update interval in seconds (default: 5)",
    )
    parser.add_argument(
        "-z",
        "--zoom",
        type=int,
        default=16,
        help="Initial map zoom level from 1 to 19 (default: 16)",
    )
    parser.add_argument(
        "-t",
        "--tiles",
        default=DEFAULT_TILE_URL,
        help=f"Tile URL template (default: {DEFAULT_TILE_URL})",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=DEFAULT_GPX_FILE,
        help=f"GPX export destination (default: {DEFAULT_GPX_FILE})",
    )
    return parser.parse_args()


class QuietHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def end_headers(self) -> None:
        if self.path.split("?", 1)[0].endswith(".json"):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()


def start_local_server(directory: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    handler = functools.partial(QuietHTTPHandler, directory=str(directory.resolve()))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def connect_gpsd(host: str, port: int) -> socket.socket:
    sock = socket.create_connection((host, port), timeout=10)
    sock.sendall(b'?WATCH={"enable":true,"json":true};\n')
    return sock


def open_in_firefox(url: str) -> None:
    firefox = shutil.which("firefox")
    if firefox:
        subprocess.Popen(
            [firefox, url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    webbrowser.open(url)


def save_gpx(
    gpx_points: list[tuple[float, float, float | None, str | None]],
    file: Path,
) -> None:
    if not gpx_points:
        return

    file.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="gpsvisualizer.py" xmlns="http://www.topografix.com/GPX/1/1">',
        "  <trk>",
        "    <name>gpsd Track</name>",
        "    <trkseg>",
    ]
    for lat, lon, elevation, timestamp in gpx_points:
        lines.append(f'      <trkpt lat="{lat:.8f}" lon="{lon:.8f}">')
        if isinstance(elevation, (int, float)):
            lines.append(f"        <ele>{elevation:.2f}</ele>")
        if timestamp:
            lines.append(f"        <time>{html.escape(timestamp)}</time>")
        lines.append("      </trkpt>")

    lines.extend(
        [
            "    </trkseg>",
            "  </trk>",
            "</gpx>",
            "",
        ]
    )
    file.write_text("\n".join(lines), encoding="utf-8")


def write_status(track: list[tuple[float, float]], data: dict) -> None:
    lat, lon = track[-1]
    epx = data.get("epx")
    epy = data.get("epy")
    radius = (
        float(max(epx, epy))
        if isinstance(epx, (int, float)) and isinstance(epy, (int, float))
        else None
    )
    elevation_raw = data.get("altMSL", data.get("alt"))
    elevation = float(elevation_raw) if isinstance(elevation_raw, (int, float)) else None
    speed_raw = data.get("speed")
    speed_kmh = (
        float(speed_raw) * 3.6 if isinstance(speed_raw, (int, float)) else None
    )
    timestamp = str(data.get("time", "n/a"))

    payload = {
        "lat": lat,
        "lon": lon,
        "radius": radius,
        "elevation": elevation,
        "speed_kmh": speed_kmh,
        "time": timestamp,
        "point_count": len(track),
        "track": [[p[0], p[1]] for p in track],
    }
    tmp_file = STATUS_FILE.with_suffix(".json.tmp")
    tmp_file.write_text(json.dumps(payload), encoding="utf-8")
    tmp_file.replace(STATUS_FILE)


def create_homepage(
    lat: float,
    lon: float,
    update_sekunden: float,
    zoom: int,
    tile_url: str,
) -> None:
    safe_zoom = max(1, min(19, zoom))
    poll_ms = max(250, int(round(update_sekunden * 1000)))
    map = folium.Map(
        location=[lat, lon],
        zoom_start=safe_zoom,
        tiles=None,
        control_scale=True,
        scrollWheelZoom=True,
    )

    folium.TileLayer(
        tiles=tile_url,
        attr='&copy; <a href="https://openstreetmap.org">OpenStreetMap</a> contributors',
        name="OpenStreetMap",
        max_zoom=19,
        referrerPolicy="strict-origin-when-cross-origin",
    ).add_to(map)

    info_box = """
    <div id="gpsd-info-box" style="
      position: fixed;
      bottom: 32px;
      left: 12px;
      z-index: 1000;
      background: rgba(255, 255, 255, 0.94);
      color: #111827;
      border: 1px solid #d1d5db;
      border-radius: 6px;
      padding: 8px 12px;
      font: 13px/1.45 system-ui, sans-serif;
      box-shadow: 0 2px 6px rgba(0, 0, 0, 0.15);
    ">
      <div><b>Position:</b> <span id="gpsd-pos">loading...</span></div>
      <div><b>Elevation:</b> <span id="gpsd-ele">n/a</span> &nbsp;|&nbsp; <b>Speed:</b> <span id="gpsd-speed">n/a</span></div>
      <div><b>Accuracy:</b> <span id="gpsd-acc">n/a</span> &nbsp;|&nbsp; <b>Points:</b> <span id="gpsd-count">0</span></div>
      <div><b>Time (UTC):</b> <span id="gpsd-time">n/a</span></div>
      <div style="margin-top: 6px; display: flex; align-items: center; gap: 10px;">
        <button id="gpsd-follow-btn" type="button" style="
          padding: 3px 8px;
          border: 1px solid #d1d5db;
          border-radius: 4px;
          background: #f3f4f6;
          color: #111827;
          font: 12px system-ui, sans-serif;
          cursor: pointer;
        ">Center on position</button>
        <label style="font: 12px system-ui, sans-serif; cursor: pointer; display: flex; align-items: center; gap: 4px;">
          <input id="gpsd-autofollow" type="checkbox">
          Auto-follow
        </label>
      </div>
    </div>
    """
    map.get_root().html.add_child(folium.Element(info_box))

    map_var = map.get_name()
    polling_js = f"""
    <script>
      (function () {{
        var lastPosition = [{lat:.8f}, {lon:.8f}];
        var initialized = false;
        var map = null;
        var trackLine = null;
        var accuracyCircle = null;
        var marker = null;

        function escapeHtml(value) {{
          return String(value)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
        }}

        function setText(id, text) {{
          var el = document.getElementById(id);
          if (el) el.textContent = text;
        }}

        function findMap() {{
          var candidate = window["{map_var}"];
          if (candidate && typeof candidate.setView === "function") {{
            return candidate;
          }}
          for (var key in window) {{
            if (key.indexOf("map_") === 0) {{
              var obj = window[key];
              if (obj && typeof obj.setView === "function") {{
                return obj;
              }}
            }}
          }}
          return null;
        }}

        function centerOnPosition() {{
          if (!map) map = findMap();
          if (!map) return;
          map.stop();
          map.setView(lastPosition, map.getZoom(), {{ animate: false }});
        }}

        function init() {{
          if (initialized) return;
          map = findMap();
          if (!map) return;
          initialized = true;

          var infoBox = document.getElementById("gpsd-info-box");
          if (infoBox && window.L && L.DomEvent) {{
            L.DomEvent.disableClickPropagation(infoBox);
            L.DomEvent.disableScrollPropagation(infoBox);
          }}

          var autoFollow = document.getElementById("gpsd-autofollow");
          trackLine = L.polyline([], {{
            color: "#2563eb",
            weight: 3.5,
            opacity: 0.85
          }}).addTo(map);

          marker = L.circleMarker(lastPosition, {{
            radius: 7,
            color: "#ffffff",
            weight: 2,
            fill: true,
            fillColor: "#dc2626",
            fillOpacity: 1.0
          }}).addTo(map);

          map.on("dragstart", function () {{
            if (autoFollow && autoFollow.checked) {{
              autoFollow.checked = false;
            }}
          }});

          var btn = document.getElementById("gpsd-follow-btn");
          if (btn) {{
            btn.addEventListener("click", function (ev) {{
              ev.stopPropagation();
              centerOnPosition();
            }});
          }}

          update();
          setInterval(update, {poll_ms});
        }}

        async function update() {{
          if (!map) return;
          try {{
            var resp = await fetch("gpsd_status.json?_=" + Date.now(), {{
              cache: "no-store"
            }});
            if (!resp.ok) return;
            var d = await resp.json();
            if (typeof d.lat !== "number" || typeof d.lon !== "number") return;

            lastPosition = [d.lat, d.lon];
            marker.setLatLng(lastPosition);

            var autoFollow = document.getElementById("gpsd-autofollow");
            if (autoFollow && autoFollow.checked) {{
              map.panTo(lastPosition, {{ animate: true }});
            }}

            if (Array.isArray(d.track)) {{
              trackLine.setLatLngs(d.track);
            }}

            var accText = typeof d.radius === "number"
              ? "±" + d.radius.toFixed(1) + " m"
              : "n/a";
            if (typeof d.radius === "number") {{
              if (!accuracyCircle) {{
                accuracyCircle = L.circle(lastPosition, {{
                  radius: d.radius,
                  color: "#d97706",
                  weight: 1.5,
                  fill: true,
                  fillColor: "#f59e0b",
                  fillOpacity: 0.15
                }}).addTo(map);
              }} else {{
                accuracyCircle.setLatLng(lastPosition);
                accuracyCircle.setRadius(d.radius);
              }}
              accuracyCircle.bindTooltip("Estimated deviation: " + accText);
            }} else if (accuracyCircle) {{
              map.removeLayer(accuracyCircle);
              accuracyCircle = null;
            }}

            var posText = d.lat.toFixed(6) + ", " + d.lon.toFixed(6);
            var elevationText = typeof d.elevation === "number"
              ? d.elevation.toFixed(1) + " m"
              : "n/a";
            var speedText = typeof d.speed_kmh === "number"
              ? d.speed_kmh.toFixed(2) + " km/h"
              : "n/a";
            var timeText = d.time ? String(d.time) : "n/a";

            setText("gpsd-pos", posText);
            setText("gpsd-ele", elevationText);
            setText("gpsd-speed", speedText);
            setText("gpsd-acc", accText);
            setText("gpsd-count", String(d.point_count || 0));
            setText("gpsd-time", timeText);

            marker.bindPopup(
              "<b>Position:</b> " + escapeHtml(posText) + "<br>" +
              "<b>Elevation:</b> " + escapeHtml(elevationText) + "<br>" +
              "<b>Speed:</b> " + escapeHtml(speedText) + "<br>" +
              "<b>Time (UTC):</b> " + escapeHtml(timeText),
              {{ maxWidth: 280 }}
            );
          }} catch (e) {{}}
        }}

        if (document.readyState === "complete") {{
          init();
        }} else {{
          window.addEventListener("load", init);
        }}
      }})();
    </script>
    """
    map.get_root().html.add_child(folium.Element(polling_js))
    map.get_root().header.add_child(
        folium.Element('<meta name="referrer" content="strict-origin-when-cross-origin">')
    )
    OUTPUT_FILE.write_text(map.get_root().render(), encoding="utf-8")


def main() -> None:
    args = parse_args()
    track: list[tuple[float, float]] = []
    gpx_points: list[tuple[float, float, float | None, str | None]] = []
    browser_open = False
    last_update = 0.0

    server, http_port = start_local_server(OUTPUT_FILE.parent)
    map_url = f"http://127.0.0.1:{http_port}/{OUTPUT_FILE.name}"

    try:
        with connect_gpsd(args.host, args.port) as sock:
            stream = sock.makefile("r", encoding="utf-8")
            print(
                f"Connected to gpsd at {args.host}:{args.port} "
                f"(map: {map_url}, initial zoom: {args.zoom}, polling: {args.interval}s, "
                f"GPX: {args.output}, press Ctrl+C to stop)"
            )

            for line in stream:
                try:
                    packet = json.loads(line)
                except json.JSONDecodeError:
                    continue

                if packet.get("class") != "TPV" or packet.get("mode", 0) < 2:
                    continue

                lat = packet.get("lat")
                lon = packet.get("lon")
                if not isinstance(lat, (int, float)) or not isinstance(
                    lon, (int, float)
                ):
                    continue

                point = (lat, lon)
                if not track or track[-1] != point:
                    track.append(point)
                    elevation_raw = packet.get("altMSL", packet.get("alt"))
                    elevation = (
                        float(elevation_raw)
                        if isinstance(elevation_raw, (int, float))
                        else None
                    )
                    timestamp_raw = packet.get("time")
                    timestamp = str(timestamp_raw) if timestamp_raw else None
                    gpx_points.append((lat, lon, elevation, timestamp))

                now = time.monotonic()
                if now - last_update >= args.interval:
                    write_status(track, packet)
                    last_update = now
                    print(f"Fix: {lat:.6f}, {lon:.6f} (points: {len(track)})")

                    if not browser_open:
                        create_homepage(
                            lat, lon, args.interval, args.zoom, args.tiles
                        )
                        open_in_firefox(map_url)
                        browser_open = True
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.shutdown()
        server.server_close()
        if gpx_points:
            save_gpx(gpx_points, args.output)
            print(f"GPX saved: {args.output} ({len(gpx_points)} points)")


if __name__ == "__main__":
    main()
