#!/bin/bash
set -e

if [[ "$EUID" -ne 0 ]]; then
    echo "Please run as root (e.g. sudo ./install.sh)." >&2
    exit 1
fi

IPATH="/usr/share/stat1090"
REPO="$(cd "$(dirname "$0")" && pwd)"

echo "---------------------------------------------------"
echo " Installing stat1090 - Standalone ADS-B Analytics"
echo "---------------------------------------------------"

# 1. Dependencies
APT_UPDATED=false
for pkg in rrdtool collectd-core python3; do
    if ! dpkg -s "$pkg" &>/dev/null; then
        if [[ "$APT_UPDATED" == "false" ]]; then
            apt-get update
            APT_UPDATED=true
        fi
        echo "Installing $pkg..."
        apt-get install -y "$pkg"
    fi
done
if ! dpkg -s python3-smbus2 &>/dev/null; then
    if [[ "$APT_UPDATED" == "false" ]]; then
        apt-get update || true
        APT_UPDATED=true
    fi
    echo "Installing optional python3-smbus2 (for SHT30 I2C sensor)..."
    apt-get install -y python3-smbus2 || echo "Warning: python3-smbus2 unavailable; SHT30 sensor collection disabled unless smbus2 is installed."
fi

# 2. Stop graphs1090 service if present
systemctl stop graphs1090 2>/dev/null || true
systemctl disable graphs1090 2>/dev/null || true

# 3. Create destination directories
mkdir -p "$IPATH"/{scripts,html}
mkdir -p /var/lib/collectd/rrd
mkdir -p /var/lib/stat1090

# 4. Deploy stat1090 files
cp "$REPO"/stat1090.sh "$IPATH/"
cp "$REPO"/stat1090.py "$IPATH/"
cp "$REPO"/stat1090-server.py "$IPATH/"
cp "$REPO"/service-stat1090.sh "$IPATH/"
cp "$REPO"/backup-collectd.sh "$IPATH/"
cp "$REPO"/export-bigquery.py "$IPATH/"
cp "$REPO"/stat1090.db "$IPATH/"
cp -r "$REPO"/html/* "$IPATH/html/"
cp "$REPO"/scripts/*.sh "$IPATH/scripts/"
cp "$REPO"/scripts/*.py "$IPATH/scripts/"
cp "$REPO"/scripts/malarky.conf "$IPATH/scripts/"
chmod +x "$IPATH"/scripts/*.sh "$IPATH"/scripts/*.py "$IPATH"/*.sh "$IPATH"/export-bigquery.py

# 5. Config files (preserve user config, backup pre-stat1090 collectd.conf)
if [[ ! -f /etc/default/stat1090.conf ]]; then
    cp "$REPO"/stat1090.conf /etc/default/stat1090.conf
else
    if ! grep -q "\[sensor\]" /etc/default/stat1090.conf; then
        cat >> /etc/default/stat1090.conf <<'EOF'

[sensor]
# Enable SHT30 I2C temperature & humidity sensor collection (true/false)
enabled = true
# I2C bus number (e.g. 2 for /dev/i2c-2)
i2c_bus = 2
# I2C device address in hex (default 0x44)
i2c_addr = 0x44
EOF
    fi
    if ! grep -q "\[ui\]" /etc/default/stat1090.conf; then
        cat >> /etc/default/stat1090.conf <<'EOF'

[ui]
# Enforce maximum history/time-range limit in the web UI (true/false)
limit_history = true
# Maximum number of days selectable in the web UI when limit_history = true
max_history_days = 30
EOF
    fi
    if ! grep -q "\[bigquery\]" /etc/default/stat1090.conf; then
        cat >> /etc/default/stat1090.conf <<'EOF'

[bigquery]
# Enable daily batch export of 1-minute metrics to Google BigQuery (true/false)
enabled = false
# GCP Project ID (leave empty to use project_id from credentials_file)
project_id =
# BigQuery dataset name (created automatically if missing)
dataset = stat1090
# BigQuery table name (DAY-partitioned on ts, created automatically if missing)
table = metrics_1m
# BigQuery dataset location (e.g. US, EU, us-central1, europe-west1)
location = US
# Path to GCP Service Account JSON key file (chmod 600 recommended)
credentials_file = /etc/stat1090-bigquery-key.json
# Host label stored in the 'host' column
host_label = localhost
# Receiver installation location label stored in 'host_location' (e.g. home-roof, office, cabin)
host_location = unset
# Antenna model / setup label stored in 'antenna' (e.g. stock, flightaware-66cm, diy-collinear)
antenna = unset
EOF
    fi
fi
if [[ -f /etc/collectd/collectd.conf ]] && [[ ! -f /etc/collectd/collectd.conf.pre-stat1090 ]]; then
    cp /etc/collectd/collectd.conf /etc/collectd/collectd.conf.pre-stat1090
fi
cp "$REPO"/collectd-stat1090.conf /etc/collectd/collectd.conf

# 6. Data symlink to active decoder
mkdir -p "$IPATH/data-symlink"
SYMLINK_SET=false
for candidate in /run/readsb /run/dump1090-fa /run/dump1090; do
    if [[ -d "$candidate" ]]; then
        ln -snf "$candidate" "$IPATH/data-symlink/data"
        SYMLINK_SET=true
        break
    fi
done
if [[ "$SYMLINK_SET" == "false" ]]; then
    echo "Warning: No active decoder directory (/run/readsb, /run/dump1090-fa, /run/dump1090) found."
    echo "Once your decoder is running, create: ln -snf /run/readsb $IPATH/data-symlink/data"
fi

# 7. Malarky drop-in (RAM persistence)
mkdir -p /etc/systemd/system/collectd.service.d
cp "$IPATH/scripts/malarky.conf" /etc/systemd/system/collectd.service.d/malarky.conf

# 8. Empty RRD fallback
EMPTY="/var/lib/stat1090/empty.rrd"
if [[ ! -f "$EMPTY" ]]; then
    rrdtool create "$EMPTY" --step 60 \
        DS:value:GAUGE:120:U:U RRA:AVERAGE:0.5:1:1
fi

# 9. Systemd services
cp "$REPO"/stat1090.service /etc/systemd/system/stat1090.service
systemctl daemon-reload
systemctl enable stat1090.service

# 10. Daily cron tasks (flush, backup, and optional BigQuery export)
cat > /etc/cron.d/stat1090 <<'EOF'
# stat1090: restart collectd daily to flush RAM to disk
42 23 * * * root /bin/systemctl restart collectd
# stat1090: daily RRD backup
0 1 * * * root /usr/share/stat1090/backup-collectd.sh >> /var/log/stat1090-backup.log 2>&1
# stat1090: daily BigQuery batch export (no-op unless [bigquery] enabled = true)
15 1 * * * root /usr/bin/python3 /usr/share/stat1090/export-bigquery.py >> /var/log/stat1090-bigquery.log 2>&1
EOF

# 11. Lighttpd integration if present
if [[ -d /etc/lighttpd/conf-available ]]; then
    cp "$REPO"/88-stat1090.conf /etc/lighttpd/conf-available/88-stat1090.conf
    if command -v lighty-enable-mod &>/dev/null; then
        lighty-enable-mod stat1090 proxy alias setenv || true
        systemctl reload lighttpd &>/dev/null || true
    fi
fi

# 12. Migrate existing RRDs (if any) to 31-day 1-minute layout, then start services
systemctl stop collectd 2>/dev/null || true

if [[ ! -d /run/collectd/localhost ]] && [[ -f /var/lib/collectd/rrd/localhost.tar.gz ]]; then
    /bin/bash "$IPATH/scripts/readback.sh" || true
fi

if [[ -d /run/collectd/localhost ]]; then
    MIGRATE_ARGS=(--exact-only)
    if [[ -n "${RRD_MIGRATE_OPTS+x}" ]]; then
        read -r -a MIGRATE_ARGS <<< "$RRD_MIGRATE_OPTS" || true
    fi
    python3 "$IPATH/scripts/migrate-rrd.py" /run/collectd/localhost \
        "${MIGRATE_ARGS[@]}" \
        --backup-archive /var/lib/collectd/rrd/localhost.tar.gz \
        --writeback-script "$IPATH/scripts/writeback.sh" || \
        echo "Warning: RRD migration reported errors; continuing with service startup."
fi

systemctl start collectd
systemctl restart stat1090

echo "---------------------------------------------------"
echo " stat1090 installation completed successfully!"
echo " Web Interface running at: http://localhost:8080"
echo "---------------------------------------------------"
