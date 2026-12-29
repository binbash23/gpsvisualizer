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

AUSGABE_DATEI = Path("gpsd_karte.html")
STATUS_DATEI = Path("gpsd_status.json")
STANDARD_GPX_DATEI = Path("gpsd_spur.gpx")
STANDARD_TILE_URL = "https://tile.openstreetmap.de/{z}/{x}/{y}.png"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Liest Live-Daten von gpsd und aktualisiert eine normale OSM-Karte in Firefox per JSON-Polling."
    )
    parser.add_argument(
        "host",
        nargs="?",
        default="127.0.0.1",
        help="Hostname oder IP-Adresse des gpsd-Servers (Standard: 127.0.0.1)",
    )
    parser.add_argument(
        "-p",
        "--port",
        type=int,
        default=2947,
        help="TCP-Port von gpsd (Standard: 2947)",
    )
    parser.add_argument(
        "-i",
        "--interval",
        type=float,
        default=5.0,
        help="Aktualisierungsintervall in Sekunden (Standard: 5)",
    )
    parser.add_argument(
        "-z",
        "--zoom",
        type=int,
        default=16,
        help="Start-Zoomstufe der Karte von 1 bis 19 (Standard: 16)",
    )
    parser.add_argument(
        "-t",
        "--tiles",
        default=STANDARD_TILE_URL,
        help=f"Tile-URL-Template (Standard: {STANDARD_TILE_URL})",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        default=STANDARD_GPX_DATEI,
        help=f"Zieldatei für den GPX-Export (Standard: {STANDARD_GPX_DATEI})",
    )
    return parser.parse_args()


class LeiserHTTPHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return

    def end_headers(self) -> None:
        if self.path.split("?", 1)[0].endswith(".json"):
            self.send_header("Cache-Control", "no-store, max-age=0")
        super().end_headers()


def starte_lokalen_server(verzeichnis: Path) -> tuple[http.server.ThreadingHTTPServer, int]:
    handler = functools.partial(LeiserHTTPHandler, directory=str(verzeichnis.resolve()))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, port


def verbinde_gpsd(host: str, port: int) -> socket.socket:
    sock = socket.create_connection((host, port), timeout=10)
    sock.sendall(b'?WATCH={"enable":true,"json":true};\n')
    return sock


def oeffne_in_firefox(url: str) -> None:
    firefox = shutil.which("firefox")
    if firefox:
        subprocess.Popen(
            [firefox, url],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    webbrowser.open(url)


def gpx_speichern(
    gpx_punkte: list[tuple[float, float, float | None, str | None]],
    datei: Path,
) -> None:
    if not gpx_punkte:
        return

    datei.parent.mkdir(parents=True, exist_ok=True)
    zeilen = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<gpx version="1.1" creator="gpsd_stil_karte.py" xmlns="http://www.topografix.com/GPX/1/1">',
        "  <trk>",
        "    <name>gpsd Spur</name>",
        "    <trkseg>",
    ]
    for lat, lon, ele, zeit in gpx_punkte:
        zeilen.append(f'      <trkpt lat="{lat:.8f}" lon="{lon:.8f}">')
        if isinstance(ele, (int, float)):
            zeilen.append(f"        <ele>{ele:.2f}</ele>")
        if zeit:
            zeilen.append(f"        <time>{html.escape(zeit)}</time>")
        zeilen.append("      </trkpt>")

    zeilen.extend(
        [
            "    </trkseg>",
            "  </trk>",
            "</gpx>",
            "",
        ]
    )
    datei.write_text("\n".join(zeilen), encoding="utf-8")


def status_schreiben(spur: list[tuple[float, float]], daten: dict) -> None:
    lat, lon = spur[-1]
    epx = daten.get("epx")
    epy = daten.get("epy")
    radius = (
        float(max(epx, epy))
        if isinstance(epx, (int, float)) and isinstance(epy, (int, float))
        else None
    )
    hoehe_roh = daten.get("altMSL", daten.get("alt"))
    hoehe = float(hoehe_roh) if isinstance(hoehe_roh, (int, float)) else None
    speed_roh = daten.get("speed")
    speed_kmh = (
        float(speed_roh) * 3.6 if isinstance(speed_roh, (int, float)) else None
    )
    zeit = str(daten.get("time", "n/a"))

    nutzlast = {
        "lat": lat,
        "lon": lon,
        "radius": radius,
        "hoehe": hoehe,
        "speed_kmh": speed_kmh,
        "zeit": zeit,
        "punkte": len(spur),
        "spur": [[p[0], p[1]] for p in spur],
    }
    tmp_datei = STATUS_DATEI.with_suffix(".json.tmp")
    tmp_datei.write_text(json.dumps(nutzlast), encoding="utf-8")
    tmp_datei.replace(STATUS_DATEI)


def startseite_erstellen(
    lat: float,
    lon: float,
    update_sekunden: float,
    zoom: int,
    tile_url: str,
) -> None:
    zoom_sicher = max(1, min(19, zoom))
    poll_ms = max(250, int(round(update_sekunden * 1000)))
    karte = folium.Map(
        location=[lat, lon],
        zoom_start=zoom_sicher,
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
    ).add_to(karte)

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
      <div><b>Position:</b> <span id="gpsd-pos">lade...</span></div>
      <div><b>Höhe:</b> <span id="gpsd-ele">n/a</span> &nbsp;|&nbsp; <b>Tempo:</b> <span id="gpsd-speed">n/a</span></div>
      <div><b>Genauigkeit:</b> <span id="gpsd-acc">n/a</span> &nbsp;|&nbsp; <b>Punkte:</b> <span id="gpsd-count">0</span></div>
      <div><b>Zeit (UTC):</b> <span id="gpsd-time">n/a</span></div>
      <div style="margin-top: 6px; display: flex; align-items: center; gap: 10px;">
        <button id="gpsd-follow-btn" type="button" style="
          padding: 3px 8px;
          border: 1px solid #d1d5db;
          border-radius: 4px;
          background: #f3f4f6;
          color: #111827;
          font: 12px system-ui, sans-serif;
          cursor: pointer;
        ">Auf Position zentrieren</button>
        <label style="font: 12px system-ui, sans-serif; cursor: pointer; display: flex; align-items: center; gap: 4px;">
          <input id="gpsd-autofollow" type="checkbox">
          Auto-Folgen
        </label>
      </div>
    </div>
    """
    karte.get_root().html.add_child(folium.Element(info_box))

    karten_var = karte.get_name()
    polling_js = f"""
    <script>
      (function () {{
        var letztePos = [{lat:.8f}, {lon:.8f}];
        var initialisiert = false;
        var map = null;
        var spurLinie = null;
        var kreis = null;
        var marker = null;

        function esc(wert) {{
          return String(wert)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;");
        }}

        function setText(id, text) {{
          var el = document.getElementById(id);
          if (el) el.textContent = text;
        }}

        function findeKarte() {{
          var kandidat = window["{karten_var}"];
          if (kandidat && typeof kandidat.setView === "function") {{
            return kandidat;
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

        function zentrieren() {{
          if (!map) map = findeKarte();
          if (!map) return;
          map.stop();
          map.setView(letztePos, map.getZoom(), {{ animate: false }});
        }}

        function init() {{
          if (initialisiert) return;
          map = findeKarte();
          if (!map) return;
          initialisiert = true;

          var infoBox = document.getElementById("gpsd-info-box");
          if (infoBox && window.L && L.DomEvent) {{
            L.DomEvent.disableClickPropagation(infoBox);
            L.DomEvent.disableScrollPropagation(infoBox);
          }}

          var autoFollow = document.getElementById("gpsd-autofollow");
          spurLinie = L.polyline([], {{
            color: "#2563eb",
            weight: 3.5,
            opacity: 0.85
          }}).addTo(map);

          marker = L.circleMarker(letztePos, {{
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
              zentrieren();
            }});
          }}

          aktualisieren();
          setInterval(aktualisieren, {poll_ms});
        }}

        async function aktualisieren() {{
          if (!map) return;
          try {{
            var resp = await fetch("gpsd_status.json?_=" + Date.now(), {{
              cache: "no-store"
            }});
            if (!resp.ok) return;
            var d = await resp.json();
            if (typeof d.lat !== "number" || typeof d.lon !== "number") return;

            letztePos = [d.lat, d.lon];
            marker.setLatLng(letztePos);

            var autoFollow = document.getElementById("gpsd-autofollow");
            if (autoFollow && autoFollow.checked) {{
              map.panTo(letztePos, {{ animate: true }});
            }}

            if (Array.isArray(d.spur)) {{
              spurLinie.setLatLngs(d.spur);
            }}

            var accText = typeof d.radius === "number"
              ? "±" + d.radius.toFixed(1) + " m"
              : "n/a";
            if (typeof d.radius === "number") {{
              if (!kreis) {{
                kreis = L.circle(letztePos, {{
                  radius: d.radius,
                  color: "#d97706",
                  weight: 1.5,
                  fill: true,
                  fillColor: "#f59e0b",
                  fillOpacity: 0.15
                }}).addTo(map);
              }} else {{
                kreis.setLatLng(letztePos);
                kreis.setRadius(d.radius);
              }}
              kreis.bindTooltip("Geschätzte Abweichung: " + accText);
            }} else if (kreis) {{
              map.removeLayer(kreis);
              kreis = null;
            }}

            var posText = d.lat.toFixed(6) + ", " + d.lon.toFixed(6);
            var eleText = typeof d.hoehe === "number"
              ? d.hoehe.toFixed(1) + " m"
              : "n/a";
            var speedText = typeof d.speed_kmh === "number"
              ? d.speed_kmh.toFixed(2) + " km/h"
              : "n/a";
            var zeitText = d.zeit ? String(d.zeit) : "n/a";

            setText("gpsd-pos", posText);
            setText("gpsd-ele", eleText);
            setText("gpsd-speed", speedText);
            setText("gpsd-acc", accText);
            setText("gpsd-count", String(d.punkte || 0));
            setText("gpsd-time", zeitText);

            marker.bindPopup(
              "<b>Position:</b> " + esc(posText) + "<br>" +
              "<b>Höhe:</b> " + esc(eleText) + "<br>" +
              "<b>Tempo:</b> " + esc(speedText) + "<br>" +
              "<b>Zeit (UTC):</b> " + esc(zeitText),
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
    karte.get_root().html.add_child(folium.Element(polling_js))
    karte.get_root().header.add_child(
        folium.Element('<meta name="referrer" content="strict-origin-when-cross-origin">')
    )
    AUSGABE_DATEI.write_text(karte.get_root().render(), encoding="utf-8")


def main() -> None:
    args = parse_args()
    spur: list[tuple[float, float]] = []
    gpx_punkte: list[tuple[float, float, float | None, str | None]] = []
    browser_offen = False
    letztes_update = 0.0

    server, http_port = starte_lokalen_server(AUSGABE_DATEI.parent)
    karten_url = f"http://127.0.0.1:{http_port}/{AUSGABE_DATEI.name}"

    try:
        with verbinde_gpsd(args.host, args.port) as sock:
            stream = sock.makefile("r", encoding="utf-8")
            print(
                f"Verbunden mit gpsd auf {args.host}:{args.port} "
                f"(Karte: {karten_url}, Start-Zoom: {args.zoom}, Polling: {args.interval}s, "
                f"GPX: {args.output}, Strg+C zum Beenden)"
            )

            for zeile in stream:
                try:
                    paket = json.loads(zeile)
                except json.JSONDecodeError:
                    continue

                if paket.get("class") != "TPV" or paket.get("mode", 0) < 2:
                    continue

                lat = paket.get("lat")
                lon = paket.get("lon")
                if not isinstance(lat, (int, float)) or not isinstance(
                    lon, (int, float)
                ):
                    continue

                punkt = (lat, lon)
                if not spur or spur[-1] != punkt:
                    spur.append(punkt)
                    ele_roh = paket.get("altMSL", paket.get("alt"))
                    ele = (
                        float(ele_roh)
                        if isinstance(ele_roh, (int, float))
                        else None
                    )
                    zeit_roh = paket.get("time")
                    zeit = str(zeit_roh) if zeit_roh else None
                    gpx_punkte.append((lat, lon, ele, zeit))

                jetzt = time.monotonic()
                if jetzt - letztes_update >= args.interval:
                    status_schreiben(spur, paket)
                    letztes_update = jetzt
                    print(f"Fix: {lat:.6f}, {lon:.6f} (Punkte: {len(spur)})")

                    if not browser_offen:
                        startseite_erstellen(
                            lat, lon, args.interval, args.zoom, args.tiles
                        )
                        oeffne_in_firefox(karten_url)
                        browser_offen = True
    except KeyboardInterrupt:
        print("\nBeendet.")
    finally:
        server.shutdown()
        server.server_close()
        if gpx_punkte:
            gpx_speichern(gpx_punkte, args.output)
            print(f"GPX gespeichert: {args.output} ({len(gpx_punkte)} Punkte)")


if __name__ == "__main__":
    main()
