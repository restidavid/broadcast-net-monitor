# Broadcast Network Monitor

Lightweight reachability dashboard for a Raspberry Pi or Linux host on a broadcast network. Group switches, encoders, replay stations and audio gear by role. Checks run in parallel, and a configurable retry count filters brief interruptions.

## Try the demo

On Raspberry Pi OS or Debian:

```sh
sudo apt install python3-venv iputils-ping iproute2
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python monitor.py --demo
```

Open http://127.0.0.1:8080. The demo simulates failures and recovery without contacting any devices.

## Monitor your devices

```sh
cp devices.example.yaml devices.yaml
```

Replace the documentation IPs in `devices.yaml` with the addresses reachable from the monitor host. Each device needs a unique `name`, a `host` and a `group`. Add a `port` to test TCP connectivity instead of ICMP. Latency is ping RTT for ICMP and connection setup time for TCP. A responding port confirms connectivity to the listener. Stream quality and application health require their own checks.

```sh
.venv/bin/python monitor.py
```

Use `--discover` to print IPv4 candidates from the Linux neighbor table. It sees addresses already learned on local links and does not actively scan. Review candidates and add the desired devices to your YAML. Restart after editing the config.

The dashboard and JSON endpoint are read-only and listen on localhost by default. For remote access from a laptop, run `ssh -L 8080:127.0.0.1:8080 user@raspberrypi` and then open http://127.0.0.1:8080 on the laptop. A custom bind is available through `--listen` for trusted management networks. The app has no login or TLS. Distribute sample settings only.

## Dashboard and history

Find devices by name or host and combine the search with group and status filters. The summary shows totals across all devices.

The most recent 100 status changes are stored in SQLite beside the configuration file. Use `--history /path/to/history.sqlite3` to choose a different writable location. Demo events stay in memory and are discarded when the demo stops.

Select a device under **Device incidents** to see when an outage was confirmed, when the next successful check was recorded, and the elapsed time. Probe errors and retries leave an open incident open. The monitor retains all open incidents and the last 100 completed incidents in the same SQLite file. Incident tracking starts with v0.3.0. Previously recorded status events remain visible in Status history.

The selected device also shows the last 60 checks as a latency trend. Failed checks leave gaps and trend data resets on restart. In **Local neighbors**, use **Read neighbor table** to review unconfigured IPv4 addresses the Linux host already knows. Discovery is passive and adding a device still requires editing the YAML configuration. Demo mode uses sample neighbors.

## SNMP logs

Install the optional Net-SNMP client on Debian or Raspberry Pi OS with `sudo apt install snmp`. Enable read-only SNMP on the device and add a mapping under its entry in `devices.yaml`:

```yaml
snmp:
  profile_dir: /etc/broadcast-net-monitor/snmp/core-switch
  port: 161
  oids:
    System name: ".1.3.6.1.2.1.1.5.0"
    Uplink status (ifIndex 1): ".1.3.6.1.2.1.2.2.1.8.1"
```

Use the actual interface index from the device. The monitor accepts up to eight scalar or indexed numeric OIDs per device and uses System name by default. Set the top-level `snmp_interval` in seconds to change the default of 60. SNMP polling runs separately from reachability checks.

Create a private `snmp.conf` in the profile directory. For SNMPv3, use the device's read-only user and matching algorithms:

```ini
defVersion 3
defSecurityName monitor
defSecurityLevel authPriv
defAuthType SHA
defAuthPassphrase REPLACE_WITH_AUTH_PASSPHRASE
defPrivType AES
defPrivPassphrase REPLACE_WITH_PRIV_PASSPHRASE
```

For legacy devices using v2c, use `defVersion 2c` and `defCommunity` with a read-only community on a trusted management network. Profile paths can be absolute or relative to the YAML file. Restrict profile access to the service account or its group, and keep profiles outside the source tree.

**SNMP logs** shows the initial value, changes, errors, and return to successful reads. Repeating the same result does not add a new entry. SQLite retains the latest 200 SNMP events separately from status changes. The demo shows sample interface events. This release polls configured OIDs using SNMP GET. Traps, syslog, and device-native logs require separate integrations.

## Run at boot with systemd

From the extracted project directory after configuring your real targets:

```sh
sudo useradd --system --no-create-home broadcast-monitor
sudo install -d /opt/broadcast-net-monitor /etc/broadcast-net-monitor
sudo install -m 644 monitor.py dashboard.html devices.example.yaml requirements.txt /opt/broadcast-net-monitor/
sudo install -o root -g broadcast-monitor -m 640 devices.yaml /etc/broadcast-net-monitor/devices.yaml
sudo python3 -m venv /opt/broadcast-net-monitor/.venv
sudo /opt/broadcast-net-monitor/.venv/bin/pip install -r /opt/broadcast-net-monitor/requirements.txt
sudo install -m 644 broadcast-net-monitor.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now broadcast-net-monitor
```

Check service logs with `journalctl -u broadcast-net-monitor`. If it reports probe errors for ICMP, verify the service user can run `ping` on the target OS. For configuration changes, edit `/etc/broadcast-net-monitor/devices.yaml` and restart the service. The service stores its last 100 status changes in /var/lib/broadcast-net-monitor/history.sqlite3.

## License

MIT.
