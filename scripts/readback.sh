#!/bin/bash
# stat1090 readback: restore RRD archive from disk to RAM
ARCHIVE="/var/lib/collectd/rrd/localhost.tar.gz"
TARGET="/run/collectd"

mkdir -p "$TARGET"

shopt -s nullglob
backups=(/var/lib/collectd/rrd/auto-backup-*.tar.gz)
candidates=("$ARCHIVE")
for ((i=${#backups[@]}-1; i>=0; i--)); do
    candidates+=("${backups[i]}")
done

for archive in "${candidates[@]}"; do
    if [[ -f "$archive" ]] && gzip -t "$archive" &>/dev/null; then
        if tar xzf "$archive" -C "$TARGET" 2>/dev/null; then
            find "$TARGET" -name '*.rrd' -size 0 -delete
            echo "stat1090: restored from $archive"
            exit 0
        else
            rm -rf "$TARGET/localhost"
        fi
    fi
done
echo "stat1090: no valid archive, starting fresh."
