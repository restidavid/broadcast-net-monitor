"""Local reachability monitor for Linux and Raspberry Pi."""
import argparse
from collections import deque
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, ip_address
import json
import os
from pathlib import Path
import re
import shutil
import socket
import sqlite3
import subprocess
from threading import Event, Lock, Thread
from time import monotonic

import yaml


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_config(path):
    config = yaml.safe_load(path.read_text())
    if not isinstance(config, dict) or not isinstance(config.get("devices"), list):
        raise ValueError("Config must have a devices list")
    for key, default, low, high in [
        ("interval", 5, 1, 3600), ("timeout", 1, 1, 10),
        ("failures", 3, 1, 20), ("workers", 8, 1, 32),
    ]:
        config.setdefault(key, default)
        if type(config[key]) is not int or not low <= config[key] <= high:
            raise ValueError(f"{key} must be an integer from {low} to {high}")
    names = set()
    for device in config["devices"]:
        if not isinstance(device, dict):
            raise ValueError("Each device must be an object")
        for key in ("name", "host", "group"):
            if not isinstance(device.get(key), str) or not device[key].strip():
                raise ValueError(f"Device requires a nonempty {key}")
        if device["name"] in names or device["host"].startswith("-"):
            raise ValueError("Device names must be unique and hosts cannot start with '-'")
        names.add(device["name"])
        if "port" in device and (type(device["port"]) is not int or not 1 <= device["port"] <= 65535):
            raise ValueError("TCP port must be an integer from 1 to 65535")
        if "snmp" in device:
            settings = device["snmp"]
            if not isinstance(settings, dict):
                raise ValueError("SNMP settings must be a mapping")
            profile = settings.get("profile_dir")
            if not isinstance(profile, str) or not profile.strip() or ":" in profile:
                raise ValueError("SNMP requires one profile_dir containing snmp.conf")
            settings["profile_dir"] = str((path.parent / profile).resolve())
            port = settings.get("port", 161)
            if type(port) is not int or not 1 <= port <= 65535:
                raise ValueError("SNMP port must be an integer from 1 to 65535")
            settings["port"] = port
            oids = settings.setdefault("oids", {"System name": ".1.3.6.1.2.1.1.5.0"})
            if not isinstance(oids, dict) or not 1 <= len(oids) <= 8 or any(
                not isinstance(label, str) or not label.strip() or not isinstance(oid, str)
                or not re.fullmatch(r"\.?[0-2](\.[0-9]+)+", oid)
                for label, oid in oids.items()
            ):
                raise ValueError("SNMP requires 1–8 named numeric OIDs")
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", device["host"]):
                raise ValueError("SNMP host must be an IPv4 address or DNS name")
    return config


def probe(device, timeout):
    started = monotonic()
    try:
        if "port" in device:
            with socket.create_connection((device["host"], device["port"]), timeout):
                pass
        else:
            ping = subprocess.run(
                ["ping", "-n", "-c", "1", "-W", str(timeout), "--", device["host"]],
                capture_output=True, text=True, timeout=timeout + 1, check=False,
            )
            if ping.returncode > 1:
                return "error", None
            if ping.returncode == 1:
                return "miss", None
            # Linux iputils reports the network RTT in its summary.
            summary = next((line for line in ping.stdout.splitlines() if line.startswith("rtt ")), "")
            if summary:
                return "ok", round(float(summary.split(" = ")[1].split("/")[1]), 2)
            return "ok", None
    except subprocess.TimeoutExpired:
        return "error", None
    except socket.gaierror:
        return "error", None
    except OSError:
        return ("miss" if "port" in device else "error"), None
    return "ok", round((monotonic() - started) * 1000, 2)


def discovered(devices):
    neighbors = subprocess.run(["ip", "-j", "-4", "neigh", "show"], check=True,
                               capture_output=True, timeout=3)
    known = {device["host"] for device in devices}
    return sorted({
        str(IPv4Address(row["dst"])) for row in json.loads(neighbors.stdout)
        if row.get("lladdr") and row["dst"] not in known
        and set(row.get("state", ())) & {"REACHABLE", "STALE", "DELAY", "PROBE", "PERMANENT"}
    })


def read_snmp(device, oid):
    settings = device["snmp"]
    if not (Path(settings["profile_dir"]) / "snmp.conf").is_file():
        return "error", "SNMP profile unavailable"
    target = f'udp:{device["host"]}:{settings["port"]}'
    try:
        result = subprocess.run(
            ["snmpget", "-r", "0", "-t", "2", "-Ov", target, "." + oid.lstrip(".")],
            env={**os.environ, "SNMPCONFPATH": settings["profile_dir"], "LC_ALL": "C"},
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=4,
        )
    except subprocess.TimeoutExpired:
        return "error", "SNMP query timed out"
    except OSError:
        return "error", "SNMP client unavailable"
    value = result.stdout.strip()
    if result.returncode:
        return "error", "SNMP query timed out" if "Timeout:" in result.stderr else "SNMP query failed"
    if not value or value.startswith(("No Such Object", "No Such Instance", "End of MIB")):
        return "error", "OID unavailable on this device"
    return "value", value[:512]


class Monitor:
    def __init__(self, config, demo, history_path=None):
        self.config = config
        self.demo = demo
        self.lock = Lock()
        self.stop = Event()
        self.history_path = history_path
        self.events = deque(maxlen=100)
        self.history_error = False
        self.snmp_events = deque(maxlen=200)
        self.snmp_latest = {}
        self.incidents = deque(maxlen=100)
        self.open_incidents = {}
        if history_path is not None:
            with closing(sqlite3.connect(history_path)) as db, db:
                db.execute("""CREATE TABLE IF NOT EXISTS web_targets (
                    name TEXT PRIMARY KEY, host TEXT NOT NULL,
                    "group" TEXT NOT NULL, port INTEGER
                )""")
                existing = {device["name"]: device for device in config["devices"]}
                for name, host, group, port in db.execute('SELECT name, host, "group", port FROM web_targets'):
                    device = dict(existing.get(name, {}), name=name, host=host, group=group)
                    if port is None:
                        device.pop("port", None)
                    else:
                        device["port"] = port
                    existing[name] = device
                config["devices"] = list(existing.values())
                db.execute("""CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, at TEXT NOT NULL,
                    name TEXT NOT NULL, status TEXT NOT NULL
                )""")
                events = db.execute("SELECT at, name, status FROM events ORDER BY id DESC LIMIT 100")
                self.events.extend(dict(zip(("at", "name", "status"), row)) for row in events)
                db.execute("""CREATE TABLE IF NOT EXISTS snmp_events (
                    id INTEGER PRIMARY KEY, at TEXT NOT NULL, name TEXT NOT NULL,
                    metric TEXT NOT NULL, status TEXT NOT NULL, value TEXT NOT NULL
                )""")
                rows = db.execute("SELECT at, name, metric, status, value FROM snmp_events ORDER BY id DESC LIMIT 200")
                for at, name, metric, status, value in rows:
                    self.snmp_events.append({"at": at, "name": name, "metric": metric, "status": status, "value": value})
                    self.snmp_latest.setdefault((name, metric), (status, value))
                db.execute("""CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY, name TEXT NOT NULL,
                    started TEXT NOT NULL, recovered TEXT
                )""")
                db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS open_incident_per_device
                              ON incidents(name) WHERE recovered IS NULL""")
                if "retired" not in {row[1] for row in db.execute("PRAGMA table_info(incidents)")}:
                    db.execute("ALTER TABLE incidents ADD COLUMN retired INTEGER NOT NULL DEFAULT 0")
                rows = db.execute("""SELECT name, started, recovered, retired FROM incidents
                                     WHERE recovered IS NULL
                                     UNION ALL
                                     SELECT * FROM (
                                         SELECT name, started, recovered, retired FROM incidents
                                         WHERE recovered IS NOT NULL ORDER BY id DESC LIMIT 100
                                     )""")
                for name, started, recovered, retired in rows:
                    incident = {"name": name, "started": started, "recovered": recovered}
                    if retired:
                        incident["retired"] = True
                    if recovered is None:
                        self.open_incidents[name] = incident
                    else:
                        self.incidents.append(incident)
        self.targets = {device["name"]: device for device in config["devices"]}
        self.devices = {
            device["name"]: dict({key: value for key, value in device.items() if key != "snmp"},
                                 status="pending", misses=0, ms=None, checked=None)
            for device in config["devices"]
        }
        self.latency = {name: deque(maxlen=60) for name in self.devices}
        self.updated = None

    def save_target(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("Expected a target object")
        name, host, group = (payload.get(key) for key in ("name", "host", "group"))
        if any(not isinstance(value, str) or not value.strip() or len(value) > 253
               for value in (name, host, group)):
            raise ValueError("Name, address and group are required")
        name, host, group = name.strip(), host.strip(), group.strip()
        try:
            ip_address(host)
        except ValueError:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
                raise ValueError("Enter an IP address or DNS name")
        port = payload.get("port")
        if port is not None and (type(port) is not int or not 1 <= port <= 65535):
            raise ValueError("TCP port must be between 1 and 65535")
        if port is None and not self.demo and not shutil.which("ping"):
            raise ValueError("ICMP requires the Linux ping client")
        editing = payload.get("editing") is True
        with self.lock:
            previous = self.targets.get(name)
            if editing != (previous is not None):
                raise ValueError("Target already exists or is no longer available")
            if previous and "snmp" in previous and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", host):
                raise ValueError("An SNMP target requires an IPv4 address or DNS name")
            changed_endpoint = previous is not None and (previous["host"], previous.get("port")) != (host, port)
            retired_at = timestamp() if changed_endpoint and name in self.open_incidents else None
            target = dict(previous or {}, name=name, host=host, group=group)
            if port is None:
                target.pop("port", None)
            else:
                target["port"] = port
            if self.history_path is not None:
                with closing(sqlite3.connect(self.history_path)) as db, db:
                    db.execute("""INSERT INTO web_targets VALUES (?, ?, ?, ?)
                                  ON CONFLICT(name) DO UPDATE SET host=excluded.host,
                                  "group"=excluded."group", port=excluded.port""", (name, host, group, port))
                    if retired_at:
                        db.execute("UPDATE incidents SET recovered = ?, retired = 1 WHERE name = ? AND recovered IS NULL",
                                   (retired_at, name))
                        db.execute("""DELETE FROM incidents WHERE recovered IS NOT NULL AND id NOT IN (
                            SELECT id FROM incidents WHERE recovered IS NOT NULL ORDER BY id DESC LIMIT 100
                        )""")
            if retired_at:
                self.incidents.appendleft(dict(self.open_incidents.pop(name), recovered=retired_at, retired=True))
            self.targets[name] = target
            public = {key: value for key, value in target.items() if key != "snmp"}
            if previous is None or changed_endpoint:
                self.devices[name] = dict(public, status="pending", misses=0, ms=None, checked=None)
                self.latency[name] = deque(maxlen=60)
            else:
                self.devices[name].update(public)
            return dict(self.devices[name])

    def snapshot(self):
        with self.lock:
            return {"devices": [dict(device) for device in self.devices.values()],
                    "events": list(self.events), "updated": self.updated, "demo": self.demo,
                    "history_error": self.history_error,
                    "snmp_events": list(self.snmp_events),
                    "latency": {name: list(samples) for name, samples in self.latency.items()},
                    "incidents": [dict(item) for item in self.open_incidents.values()]
                    + list(self.incidents)}

    def record(self, name, outcome, ms):
        device = self.devices[name]
        previous = device["status"]
        if outcome == "ok":
            device.update(status="online", misses=0)
        elif outcome == "error":
            device.update(status="error", misses=0)
        else:
            device["misses"] += 1
            device["status"] = "offline" if device["misses"] >= self.config["failures"] else "checking"
        device.update(ms=ms, checked=timestamp())
        self.latency[name].append({"at": device["checked"], "ms": ms})
        incident = self.open_incidents.get(name)
        started = device["status"] == "offline" and incident is None
        recovered = device["status"] == "online" and incident is not None
        if started:
            self.open_incidents[name] = {"name": name, "started": device["checked"], "recovered": None}
        elif recovered:
            self.incidents.appendleft(dict(self.open_incidents.pop(name), recovered=device["checked"]))
        if device["status"] != previous and device["status"] in ("online", "offline", "error"):
            event = {"at": device["checked"], "name": name, "status": device["status"]}
            if self.history_path is not None:
                try:
                    with closing(sqlite3.connect(self.history_path)) as db, db:
                        db.execute("INSERT INTO events (at, name, status) VALUES (:at, :name, :status)", event)
                        if started:
                            db.execute("INSERT OR IGNORE INTO incidents (name, started) VALUES (?, ?)",
                                       (name, device["checked"]))
                        elif recovered:
                            db.execute("UPDATE incidents SET recovered = ? WHERE name = ? AND recovered IS NULL",
                                       (device["checked"], name))
                            db.execute("""DELETE FROM incidents WHERE recovered IS NOT NULL AND id NOT IN (
                                SELECT id FROM incidents WHERE recovered IS NOT NULL ORDER BY id DESC LIMIT 100
                            )""")
                        db.execute("DELETE FROM events WHERE id <= (SELECT MAX(id) FROM events) - 100")
                except sqlite3.Error:
                    self.history_error = True
            self.events.appendleft(event)

    def record_snmp(self, name, metric, status, value, target=None):
        key = (name, metric)
        with self.lock:
            if target is not None and self.targets.get(name) is not target:
                return
            if self.snmp_latest.get(key) == (status, value):
                return
            event = {"at": timestamp(), "name": name, "metric": metric, "status": status, "value": value}
            if self.history_path is not None:
                try:
                    with closing(sqlite3.connect(self.history_path)) as db, db:
                        db.execute("""INSERT INTO snmp_events (at, name, metric, status, value)
                                      VALUES (:at, :name, :metric, :status, :value)""", event)
                        db.execute("DELETE FROM snmp_events WHERE id <= (SELECT MAX(id) FROM snmp_events) - 200")
                except sqlite3.Error:
                    self.history_error = True
            self.snmp_latest[key] = (status, value)
            self.snmp_events.appendleft(event)

    def run_snmp(self):
        if self.demo:
            name = "Core switch"
            for status, value in [("value", "up(1)"), ("value", "down(2)"), ("value", "up(1)")]:
                self.record_snmp(name, "Uplink operational status", status, value)
            return

        def poll(target):
            device, metric, oid = target
            if not self.stop.is_set():
                self.record_snmp(device["name"], metric, *read_snmp(device, oid), target=device)

        with ThreadPoolExecutor(max_workers=self.config["workers"]) as executor:
            while not self.stop.is_set():
                started = monotonic()
                with self.lock:
                    targets = [(device, metric, oid) for device in self.targets.values()
                               if "snmp" in device for metric, oid in device["snmp"]["oids"].items()]
                for _ in executor.map(poll, targets):
                    pass
                self.stop.wait(max(0, self.config["snmp_interval"] - (monotonic() - started)))

    def run(self):
        cycle = 0
        with ThreadPoolExecutor(max_workers=self.config["workers"]) as executor:
            while not self.stop.is_set():
                started = monotonic()
                with self.lock:
                    devices = list(self.targets.values())
                if self.demo:
                    results = [
                        ("miss", None) if device["name"] == "Audio console" and cycle % 12 < 6
                        else ("ok", round(0.4 + i * 0.72 + (cycle % 4) * 0.12, 2))
                        for i, device in enumerate(devices)
                    ]
                else:
                    results = executor.map(lambda device: probe(device, self.config["timeout"]), devices)
                results = list(results)
                with self.lock:
                    for device, (outcome, ms) in zip(devices, results):
                        if self.targets.get(device["name"]) is device:
                            self.record(device["name"], outcome, ms)
                    self.updated = timestamp()
                cycle += 1
                self.stop.wait(max(0, self.config["interval"] - (monotonic() - started)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("devices.yaml"))
    parser.add_argument("--history", type=Path, help="SQLite history path (default: beside the config file)")
    parser.add_argument("--listen", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true")
    mode.add_argument("--discover", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    try:
        config = load_config(root / "devices.example.yaml" if args.demo else args.config)
        if args.discover:
            print(yaml.safe_dump({"candidates": discovered(config["devices"])}, sort_keys=False), end="")
            return
        if not args.demo and any("snmp" in device for device in config["devices"]) and not shutil.which("snmpget"):
            parser.error("SNMP checks require the Net-SNMP snmpget client")
        if not args.demo and any("port" not in device for device in config["devices"]) and not shutil.which("ping"):
            parser.error("ICMP checks require Linux iputils-ping")
    except (OSError, ValueError, yaml.YAMLError, subprocess.SubprocessError) as exc:
        parser.error(str(exc))

    history_path = None if args.demo else (args.history or args.config.with_name("history.sqlite3"))
    try:
        monitor = Monitor(config, args.demo, history_path)
    except sqlite3.Error as exc:
        parser.error(f"Cannot open event history: {exc}")
    dashboard = (root / "dashboard.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def editor_allowed(self):
            host = self.headers.get("Host", "")
            hostname = host.rsplit(":", 1)[0] if ":" in host else host
            return (args.listen == "127.0.0.1" and self.client_address[0] == "127.0.0.1"
                    and hostname in ("localhost", "127.0.0.1"))

        def do_POST(self):
            if self.path != "/api/targets":
                self.send_error(404)
                return
            host = self.headers.get("Host", "")
            if not self.editor_allowed() or self.headers.get("Origin") != "http://" + host:
                self.send_json({"error": "Edit targets from the local dashboard"}, 403)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 4096 or self.headers.get_content_type() != "application/json":
                    raise ValueError("Expected a JSON target up to 4096 bytes")
                target = monitor.save_target(json.loads(self.rfile.read(length)))
            except ValueError as exc:
                self.send_json({"error": str(exc)}, 400)
            except sqlite3.Error:
                self.send_json({"error": "Could not save target"}, 503)
            else:
                self.send_json(target)

        def send_json(self, payload, status=200):
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/api/status":
                body = json.dumps(dict(monitor.snapshot(), editor=self.editor_allowed())).encode()
                content_type = "application/json"
            elif self.path == "/api/neighbors":
                try:
                    if monitor.demo:
                        candidates = ["192.0.2.60", "192.0.2.61"]
                    else:
                        candidates = discovered(monitor.snapshot()["devices"])
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.send_error(503, "Linux neighbor table unavailable")
                    return
                body = json.dumps({"candidates": candidates, "demo": monitor.demo}).encode()
                content_type = "application/json"
            elif self.path in ("/", "/?view=tv"):
                body = dashboard
                content_type = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_request(self, code="-", size="-"):
            # Poll requests are expected and would fill the system journal.
            pass

    try:
        with ThreadingHTTPServer((args.listen, args.port), Handler) as server:
            worker = Thread(target=monitor.run)
            worker.start()
            snmp_worker = None
            if args.demo or any("snmp" in device for device in config["devices"]):
                snmp_worker = Thread(target=monitor.run_snmp)
                snmp_worker.start()
            print(f"Dashboard listening on {args.listen}:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
            finally:
                monitor.stop.set()
                worker.join()
                if snmp_worker is not None:
                    snmp_worker.join()
    except OSError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
