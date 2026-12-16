#!/usr/bin/env python3
"""
Migrate stat1090 RRD files to a single 31-day 1-minute AVERAGE RRA
(step=60, 44640 rows, xff=0.8) using `rrdtool create --source`.

Optional history filtering:
  --exact-only           Keep only unquantized 1-minute rows (from the source
                         pdp_per_row == 1 RRA, e.g. last ~50h) and drop older
                         downsampled archives.
  --max-age-hours HOURS  Keep only rows within the last HOURS hours relative to
                         the source RRD's last_update.
"""

import argparse
import os
import re
import shutil
import subprocess
import sys

TARGET_STEP = 60
TARGET_ROWS = 44640
TARGET_XFF = "0.8"

DS_RE = re.compile(r"^ds\[([^\]]+)\]\.(\w+)\s*=\s*(.+)$")
RRA_RE = re.compile(r"^rra\[(\d+)\]\.(\w+)\s*=\s*(.+)$")
ROW_TS_RE = re.compile(r"(<!--.*?/\s*(\d+)\s*-->\s*<row>)(.*?)(</row>)")
VAL_TAG_RE = re.compile(r"<v>[^<]*</v>")


def _strip_quotes(val):
    val = val.strip()
    if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
        return val[1:-1]
    return val


def _format_bound(val):
    raw = _strip_quotes(val)
    if raw.lower() in ("nan", "-nan", "u", ""):
        return "U"
    try:
        num = float(raw)
        if num != num:  # NaN check
            return "U"
        return f"{num:.15g}"
    except ValueError:
        return "U"


def parse_rrd_info(output):
    step = None
    last_update = None
    dses = {}
    rras = {}

    for line in output.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("step = "):
            try:
                step = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
            continue
        if line.startswith("last_update = "):
            try:
                last_update = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
            continue

        m = DS_RE.match(line)
        if m:
            name, field, val = m.group(1), m.group(2), m.group(3).strip()
            entry = dses.setdefault(name, {"name": name})
            if field in ("index", "minimal_heartbeat"):
                try:
                    entry[field] = int(val)
                except ValueError:
                    pass
            elif field == "type":
                entry["type"] = _strip_quotes(val)
            elif field in ("min", "max"):
                entry[field] = _format_bound(val)
            continue

        m = RRA_RE.match(line)
        if m:
            idx, field, val = int(m.group(1)), m.group(2), m.group(3).strip()
            entry = rras.setdefault(idx, {})
            if field == "cf":
                entry["cf"] = _strip_quotes(val)
            elif field in ("rows", "pdp_per_row"):
                try:
                    entry[field] = int(val)
                except ValueError:
                    pass

    return {"step": step, "last_update": last_update, "dses": dses, "rras": rras}


def is_already_migrated(info, target_step=TARGET_STEP, target_rows=TARGET_ROWS):
    rras = info["rras"]
    if info["step"] != target_step or len(rras) != 1:
        return False
    only_rra = next(iter(rras.values()))
    return (
        only_rra.get("cf") == "AVERAGE"
        and only_rra.get("pdp_per_row") == 1
        and only_rra.get("rows") == target_rows
    )


def compute_cutoff_ts(info, exact_only=False, max_age_hours=None):
    if not exact_only and max_age_hours is None:
        return None

    last_update = info.get("last_update")
    step = info.get("step") or TARGET_STEP
    if last_update is None:
        return None

    newest_slot = (last_update // step) * step
    cutoffs = []

    if exact_only:
        exact_rows = 0
        for rra in info["rras"].values():
            if rra.get("cf") == "AVERAGE" and rra.get("pdp_per_row") == 1:
                exact_rows = max(exact_rows, rra.get("rows", 0))
        if exact_rows > 0:
            cutoffs.append(newest_slot - (exact_rows - 1) * step)
        else:
            # No unquantized pdp_per_row==1 archive exists -> discard all quantized rows
            cutoffs.append(newest_slot + step)

    if max_age_hours is not None:
        cutoffs.append(newest_slot - int(round(max_age_hours * 3600)))

    return max(cutoffs) if cutoffs else None


def prune_rrd_xml(xml_text, cutoff_ts):
    out_lines = []
    kept = 0
    pruned = 0

    for line in xml_text.splitlines(keepends=True):
        m = ROW_TS_RE.search(line)
        if m:
            row_ts = int(m.group(2))
            if row_ts < cutoff_ts:
                new_vals = VAL_TAG_RE.sub("<v>NaN</v>", m.group(3))
                line = line[:m.start()] + m.group(1) + new_vals + m.group(4) + line[m.end():]
                pruned += 1
            else:
                kept += 1
        out_lines.append(line)

    return "".join(out_lines), kept, pruned


def build_create_cmd(src_path, tmp_path, info, target_step=TARGET_STEP, target_rows=TARGET_ROWS, target_xff=TARGET_XFF):
    sorted_dses = sorted(
        info["dses"].values(),
        key=lambda d: (d.get("index", 999999), d["name"]),
    )
    if not sorted_dses:
        raise ValueError(f"No data sources found in {src_path}")

    cmd = [
        "rrdtool",
        "create",
        tmp_path,
        "--step",
        str(target_step),
        "--source",
        src_path,
    ]
    for ds in sorted_dses:
        ds_type = ds.get("type")
        if not ds_type or ds_type == "COMPUTE":
            raise ValueError(f"Unsupported DS type {ds_type!r} in {src_path}")
        heartbeat = ds.get("minimal_heartbeat", target_step * 2)
        ds_min = ds.get("min", "U")
        ds_max = ds.get("max", "U")
        cmd.append(f"DS:{ds['name']}:{ds_type}:{heartbeat}:{ds_min}:{ds_max}")

    cmd.append(f"RRA:AVERAGE:{target_xff}:1:{target_rows}")
    return cmd


def inspect_rrd(rrd_path):
    res = subprocess.run(
        ["rrdtool", "info", rrd_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"rrdtool info exited with {res.returncode}")
    return parse_rrd_info(res.stdout)


def prune_rrd_before(rrd_path, cutoff_ts):
    dump_res = subprocess.run(
        ["rrdtool", "dump", rrd_path],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if dump_res.returncode != 0:
        raise RuntimeError(dump_res.stderr.strip() or f"rrdtool dump exited with {dump_res.returncode}")

    filtered_xml, kept, pruned = prune_rrd_xml(dump_res.stdout, cutoff_ts)

    restored_path = f"{rrd_path}.restored.tmp"
    try:
        restore_res = subprocess.run(
            ["rrdtool", "restore", "--force-overwrite", "-", restored_path],
            input=filtered_xml,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if restore_res.returncode != 0 or not os.path.exists(restored_path) or os.path.getsize(restored_path) == 0:
            raise RuntimeError(restore_res.stderr.strip() or f"rrdtool restore exited with {restore_res.returncode}")
        os.replace(restored_path, rrd_path)
        return kept, pruned
    finally:
        if os.path.exists(restored_path):
            try:
                os.remove(restored_path)
            except OSError:
                pass


def migrate_file(rrd_path, info, exact_only=False, max_age_hours=None, dry_run=False):
    tmp_path = f"{rrd_path}.migrate.{os.getpid()}.tmp"
    cmd = build_create_cmd(rrd_path, tmp_path, info)
    cutoff_ts = compute_cutoff_ts(info, exact_only=exact_only, max_age_hours=max_age_hours)

    if dry_run:
        note = ""
        if cutoff_ts is not None and info.get("last_update") is not None:
            hours = max(0.0, (info["last_update"] - cutoff_ts) / 3600.0)
            note = f" (keeping exact data within last {hours:.1f}h)"
        print(f"[dry-run] Would migrate {rrd_path}{note}")
        return True

    st = os.stat(rrd_path)
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        if res.returncode != 0 or not os.path.exists(tmp_path) or os.path.getsize(tmp_path) == 0:
            raise RuntimeError(res.stderr.strip() or f"rrdtool create exited with {res.returncode}")

        if cutoff_ts is not None:
            prune_rrd_before(tmp_path, cutoff_ts)

        # Verify created RRD is readable and matches target layout
        new_info = inspect_rrd(tmp_path)
        if not is_already_migrated(new_info):
            raise RuntimeError("Migrated RRD failed layout verification")

        os.chmod(tmp_path, st.st_mode & 0o7777)
        try:
            os.chown(tmp_path, st.st_uid, st.st_gid)
        except PermissionError:
            pass

        os.replace(tmp_path, rrd_path)
        return True
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def find_rrd_files(root_dir):
    found = []
    for dirpath, _, filenames in os.walk(root_dir):
        for name in sorted(filenames):
            if name.endswith(".rrd"):
                found.append(os.path.join(dirpath, name))
    return found


def main():
    parser = argparse.ArgumentParser(
        description="Migrate stat1090 RRD files to 31-day 1-minute AVERAGE resolution."
    )
    parser.add_argument(
        "rrd_dir",
        nargs="?",
        default="/run/collectd/localhost",
        help="Directory containing RRD files (default: /run/collectd/localhost)",
    )
    parser.add_argument(
        "--exact-only",
        action="store_true",
        help="Transfer only unquantized 1-minute rows (pdp_per_row == 1, e.g. last ~50h) and discard coarser archives",
    )
    parser.add_argument(
        "--max-age-hours",
        type=float,
        default=None,
        help="Transfer only data within the last N hours (e.g. 48); older rows are set to NaN",
    )
    parser.add_argument(
        "--backup-archive",
        help="Path to archive (e.g. /var/lib/collectd/rrd/localhost.tar.gz) to copy once before migrating",
    )
    parser.add_argument(
        "--writeback-script",
        help="Script to invoke after migrating at least one file (e.g. /usr/share/stat1090/scripts/writeback.sh)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Show which files would be migrated without modifying anything",
    )
    args = parser.parse_args()

    if args.max_age_hours is not None and args.max_age_hours < 0:
        parser.error("--max-age-hours must be >= 0")

    if not os.path.isdir(args.rrd_dir):
        print(f"stat1090: RRD directory {args.rrd_dir} not found, skipping migration.")
        return 0

    if not shutil.which("rrdtool"):
        print("stat1090: rrdtool not found in PATH, skipping migration.", file=sys.stderr)
        return 1

    rrd_files = find_rrd_files(args.rrd_dir)
    if not rrd_files:
        print(f"stat1090: no RRD files found under {args.rrd_dir}.")
        return 0

    pending = []
    already_ok = 0
    failed = 0

    for path in rrd_files:
        try:
            info = inspect_rrd(path)
        except Exception as exc:
            print(f"stat1090: warning: skipping unreadable RRD {path}: {exc}", file=sys.stderr)
            failed += 1
            continue

        if is_already_migrated(info):
            already_ok += 1
        else:
            pending.append((path, info))

    if not pending:
        print(f"stat1090: all {already_ok} RRD file(s) already use 31-day 1-minute layout.")
        return 0

    if args.backup_archive and not args.dry_run and os.path.isfile(args.backup_archive):
        backup_dst = f"{args.backup_archive}.pre-1m-migration"
        if not os.path.exists(backup_dst):
            shutil.copy2(args.backup_archive, backup_dst)
            print(f"stat1090: saved pre-migration backup to {backup_dst}")

    migrated = 0
    for path, info in pending:
        try:
            if migrate_file(
                path,
                info,
                exact_only=args.exact_only,
                max_age_hours=args.max_age_hours,
                dry_run=args.dry_run,
            ):
                migrated += 1
        except Exception as exc:
            print(f"stat1090: error migrating {path}: {exc}", file=sys.stderr)
            failed += 1

    action = "would migrate" if args.dry_run else "migrated"
    mode_desc = ""
    if args.exact_only and args.max_age_hours is not None:
        mode_desc = f" [exact-only, max {args.max_age_hours:g}h]"
    elif args.exact_only:
        mode_desc = " [exact-only]"
    elif args.max_age_hours is not None:
        mode_desc = f" [max {args.max_age_hours:g}h]"

    print(
        f"stat1090: {action} {migrated} RRD file(s) to 31-day 1-minute layout{mode_desc} "
        f"({already_ok} already up to date, {failed} failed)."
    )

    if migrated > 0 and args.writeback_script and not args.dry_run:
        res = subprocess.run(["/bin/bash", args.writeback_script])
        if res.returncode != 0:
            print(
                f"stat1090: warning: writeback script exited with {res.returncode}",
                file=sys.stderr,
            )
            return 1

    return 0 if failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
