#!/usr/bin/env python3
"""
stat1090 Daily Batch Exporter for Google BigQuery.

Reads 1-minute metrics from collectd RRD files via `rrdtool fetch` and uploads
complete UTC days to a DAY-partitioned BigQuery table using free Batch Load
jobs (no streaming insert fees, no external Python SDKs required).

Uses partition decorators (`table$YYYYMMDD`) with WRITE_TRUNCATE so re-running
an export for any day is 100% idempotent without duplicate rows.
"""

import argparse
import base64
import configparser
import datetime
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

BASE_DIR = os.path.dirname(os.path.realpath(__file__))
BQ_SCOPE = "https://www.googleapis.com/auth/bigquery"
BQ_API_BASE = "https://bigquery.googleapis.com/bigquery/v2"
BQ_UPLOAD_BASE = "https://bigquery.googleapis.com/upload/bigquery/v2"

# (column_name, bq_type, rrd_candidates, ds_name, transform)
# transform: "float" | "div10" | "ops_per_min"
METRIC_SPECS = [
    # Aircraft
    ("aircraft_total", "FLOAT64", ("stat1090_aircraft-recent.rrd",), "total", "float"),
    ("aircraft_positions", "FLOAT64", ("stat1090_aircraft-recent.rrd",), "positions", "float"),
    ("aircraft_gps", "FLOAT64", ("stat1090_gps-recent.rrd",), "value", "float"),
    ("aircraft_mlat", "FLOAT64", ("stat1090_mlat-recent.rrd",), "value", "float"),
    ("aircraft_tisb", "FLOAT64", ("stat1090_tisb-recent.rrd",), "value", "float"),
    # Range (meters)
    ("range_max_m", "FLOAT64", ("stat1090_range-max_range.rrd",), "value", "float"),
    ("range_min_m", "FLOAT64", ("stat1090_range-minimum.rrd",), "value", "float"),
    ("range_median_m", "FLOAT64", ("stat1090_range-median.rrd",), "value", "float"),
    ("range_quart1_m", "FLOAT64", ("stat1090_range-quart1.rrd",), "value", "float"),
    ("range_quart3_m", "FLOAT64", ("stat1090_range-quart3.rrd",), "value", "float"),
    # Signal (dBFS)
    ("signal_dbfs", "FLOAT64", ("stat1090_dbfs-signal.rrd",), "value", "float"),
    ("signal_peak_dbfs", "FLOAT64", ("stat1090_dbfs-peak_signal.rrd",), "value", "float"),
    ("signal_min_dbfs", "FLOAT64", ("stat1090_dbfs-min_signal.rrd",), "value", "float"),
    ("signal_median_dbfs", "FLOAT64", ("stat1090_dbfs-median.rrd",), "value", "float"),
    ("signal_quart1_dbfs", "FLOAT64", ("stat1090_dbfs-quart1.rrd",), "value", "float"),
    ("signal_quart3_dbfs", "FLOAT64", ("stat1090_dbfs-quart3.rrd",), "value", "float"),
    ("signal_noise_dbfs", "FLOAT64", ("stat1090_dbfs-noise.rrd",), "value", "float"),
    # Messages (msgs/sec)
    ("messages_local_per_sec", "FLOAT64", ("stat1090_messages-local_accepted.rrd",), "value", "float"),
    ("messages_remote_per_sec", "FLOAT64", ("stat1090_messages-remote_accepted.rrd",), "value", "float"),
    ("messages_strong_per_sec", "FLOAT64", ("stat1090_messages-strong_signals.rrd",), "value", "float"),
    ("messages_positions_per_sec", "FLOAT64", ("stat1090_messages-positions.rrd",), "value", "float"),
    # Tracks (tracks/sec)
    ("tracks_all_per_sec", "FLOAT64", ("stat1090_tracks-all.rrd",), "value", "float"),
    ("tracks_single_msg_per_sec", "FLOAT64", ("stat1090_tracks-single_message.rrd",), "value", "float"),
    # Traffic spotter (counts in that 1-minute bucket)
    ("landings_count", "INT64", ("stat1090_ops-landings.rrd",), "value", "ops_per_min"),
    ("departures_count", "INT64", ("stat1090_ops-departures.rrd",), "value", "ops_per_min"),
    # Decoder CPU (%)
    ("cpu_demod_pct", "FLOAT64", ("stat1090_cpu-demod.rrd",), "value", "div10"),
    ("cpu_reader_pct", "FLOAT64", ("stat1090_cpu-reader.rrd",), "value", "div10"),
    ("cpu_background_pct", "FLOAT64", ("stat1090_cpu-background.rrd",), "value", "div10"),
    # Temperatures & humidity
    ("temp_cpu_c", "FLOAT64", ("stat1090_temperature-cpu_thermal.rrd", "__cpu_temp_fallback__"), "value", "float"),
    ("temp_ambient_c", "FLOAT64", ("stat1090_temperature-ambient.rrd", "stat1090_temperature-sht30.rrd"), "value", "float"),
    ("humidity_ambient_pct", "FLOAT64", ("stat1090_humidity-ambient.rrd", "stat1090_humidity-sht30.rrd", "stat1090_humidity.rrd"), "value", "float"),
    # Memory (bytes)
    ("memory_used_bytes", "FLOAT64", ("stat1090_memory-used.rrd",), "value", "float"),
    ("memory_buffers_bytes", "FLOAT64", ("stat1090_memory-buffers.rrd",), "value", "float"),
    ("memory_cached_bytes", "FLOAT64", ("stat1090_memory-cached.rrd",), "value", "float"),
    ("memory_free_bytes", "FLOAT64", ("stat1090_memory-free.rrd",), "value", "float"),
    # Receiver gain
    ("gain_db", "FLOAT64", ("stat1090_misc-gain_db.rrd",), "value", "float"),
]


def get_table_schema():
    fields = [
        {"name": "ts", "type": "TIMESTAMP", "mode": "REQUIRED"},
        {"name": "host", "type": "STRING", "mode": "NULLABLE"},
        {"name": "host_location", "type": "STRING", "mode": "NULLABLE"},
        {"name": "antenna", "type": "STRING", "mode": "NULLABLE"},
    ]
    for col_name, col_type, _, _, _ in METRIC_SPECS:
        fields.append({"name": col_name, "type": col_type, "mode": "NULLABLE"})
    return fields


def load_config(config_path=None):
    candidates = [
        config_path,
        os.environ.get("STAT1090_CONF"),
        "/etc/default/stat1090.conf",
        os.path.join(BASE_DIR, "stat1090.conf"),
    ]
    resolved = None
    for path in candidates:
        if path and os.path.isfile(path):
            resolved = path
            break

    cfg = {
        "enabled": False,
        "project_id": "",
        "dataset": "stat1090",
        "table": "metrics_1m",
        "location": "US",
        "credentials_file": "/etc/stat1090-bigquery-key.json",
        "host_label": "localhost",
        "host_location": "unset",
        "antenna": "unset",
        "config_path": resolved,
    }
    if not resolved:
        return cfg

    parser = configparser.ConfigParser()
    parser.read(resolved)
    if parser.has_section("bigquery"):
        cfg["enabled"] = parser.getboolean("bigquery", "enabled", fallback=False)
        cfg["project_id"] = parser.get("bigquery", "project_id", fallback="").strip()
        cfg["dataset"] = parser.get("bigquery", "dataset", fallback="stat1090").strip() or "stat1090"
        cfg["table"] = parser.get("bigquery", "table", fallback="metrics_1m").strip() or "metrics_1m"
        cfg["location"] = parser.get("bigquery", "location", fallback="US").strip() or "US"
        cfg["credentials_file"] = parser.get(
            "bigquery", "credentials_file", fallback="/etc/stat1090-bigquery-key.json"
        ).strip()
        cfg["host_label"] = parser.get("bigquery", "host_label", fallback="localhost").strip() or "localhost"
        cfg["host_location"] = parser.get("bigquery", "host_location", fallback="unset").strip() or "unset"
        cfg["antenna"] = parser.get("bigquery", "antenna", fallback="unset").strip() or "unset"
    return cfg


def resolve_rrd_dir(custom_db=None, host="localhost"):
    base = custom_db
    if not base:
        base = "/run/collectd" if os.path.isdir("/run/collectd/localhost") else "/var/lib/collectd/rrd"

    direct = os.path.join(base, host, f"stat1090-{host}")
    if os.path.isdir(direct):
        return direct

    if os.path.isdir(base):
        # Allow passing the stat1090-* directory directly
        if any(name.endswith(".rrd") for name in os.listdir(base)):
            return base
        for entry in sorted(os.listdir(base)):
            sub = os.path.join(base, entry)
            if os.path.isdir(sub):
                for child in sorted(os.listdir(sub)):
                    if child.startswith("stat1090-") and os.path.isdir(os.path.join(sub, child)):
                        return os.path.join(sub, child)
    return direct


def resolve_metric_rrd(rrd_dir, candidates):
    for cand in candidates:
        if cand == "__cpu_temp_fallback__":
            if os.path.isdir(rrd_dir):
                for name in sorted(os.listdir(rrd_dir)):
                    if (
                        name.startswith("stat1090_temperature-")
                        and name.endswith(".rrd")
                        and "ambient" not in name
                        and "sht30" not in name
                    ):
                        return os.path.join(rrd_dir, name)
            continue
        path = os.path.join(rrd_dir, cand)
        if os.path.isfile(path):
            return path
    return None


def parse_rrd_fetch_output(output, start_ts, end_ts):
    """Parse `rrdtool fetch` output into {epoch: {ds_name: float}} within [start_ts, end_ts)."""
    ds_names = None
    rows = {}

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if ds_names is None:
            ds_names = line.split()
            continue
        if ":" not in line:
            continue
        ts_part, vals_part = line.split(":", 1)
        try:
            ts = int(ts_part.strip())
        except ValueError:
            continue
        if ts < start_ts or ts >= end_ts:
            continue

        val_tokens = vals_part.strip().split()
        entry = {}
        for idx, name in enumerate(ds_names):
            if idx >= len(val_tokens):
                break
            tok = val_tokens[idx].lower()
            if tok in ("nan", "-nan", "+nan", "inf", "-inf", "+inf", "u"):
                continue
            try:
                num = float(tok)
            except ValueError:
                continue
            if math.isnan(num) or math.isinf(num):
                continue
            entry[name] = num
        if entry:
            rows[ts] = entry

    return rows


def fetch_rrd_window(rrd_path, start_ts, end_ts):
    # Fetch slightly wider range and filter strictly to [start_ts, end_ts)
    res = subprocess.run(
        [
            "rrdtool",
            "fetch",
            rrd_path,
            "AVERAGE",
            "--resolution",
            "60",
            "--start",
            str(start_ts - 60),
            "--end",
            str(end_ts),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or f"rrdtool fetch failed for {rrd_path}")
    return parse_rrd_fetch_output(res.stdout, start_ts, end_ts)


def transform_value(raw_val, transform):
    if transform == "div10":
        return round(raw_val / 10.0, 4)
    if transform == "ops_per_min":
        return int(round(raw_val * 60.0))
    return round(raw_val, 6)


def collect_day_rows(rrd_dir, utc_date, host_label, host_location="unset", antenna="unset"):
    """Collect all 1-minute metric rows for UTC date `utc_date` (datetime.date)."""
    start_dt = datetime.datetime(utc_date.year, utc_date.month, utc_date.day, tzinfo=datetime.timezone.utc)
    start_ts = int(start_dt.timestamp())
    end_ts = start_ts + 86400
    resolved_location = (host_location or "").strip() or "unset"
    resolved_antenna = (antenna or "").strip() or "unset"

    # Cache fetches per RRD file (stat1090_aircraft-recent.rrd supplies 2 columns)
    fetch_cache = {}
    by_ts = {}

    for col_name, _, candidates, ds_name, transform in METRIC_SPECS:
        rrd_path = resolve_metric_rrd(rrd_dir, candidates)
        if not rrd_path:
            continue
        if rrd_path not in fetch_cache:
            try:
                fetch_cache[rrd_path] = fetch_rrd_window(rrd_path, start_ts, end_ts)
            except Exception as exc:
                print(f"[WARN] Skipping {rrd_path}: {exc}", file=sys.stderr)
                fetch_cache[rrd_path] = {}

        series = fetch_cache[rrd_path]
        for ts, ds_map in series.items():
            if ds_name not in ds_map:
                continue
            row = by_ts.get(ts)
            if row is None:
                ts_iso = datetime.datetime.fromtimestamp(ts, tz=datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                row = {
                    "ts": ts_iso,
                    "host": host_label,
                    "host_location": resolved_location,
                    "antenna": resolved_antenna,
                }
                by_ts[ts] = row
            row[col_name] = transform_value(ds_map[ds_name], transform)

    return [by_ts[ts] for ts in sorted(by_ts.keys())]


def _b64url(data_bytes):
    return base64.urlsafe_b64encode(data_bytes).rstrip(b"=").decode("ascii")


def sign_rs256_openssl(signing_input_bytes, private_key_pem):
    """Sign JWT input with RS256 using system `openssl` CLI (zero pip dependencies)."""
    with tempfile.NamedTemporaryFile("w", prefix="stat1090_sa_", suffix=".pem", delete=False) as kf:
        os.chmod(kf.name, 0o600)
        kf.write(private_key_pem)
        key_path = kf.name

    try:
        res = subprocess.run(
            ["openssl", "dgst", "-sha256", "-sign", key_path],
            input=signing_input_bytes,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if res.returncode != 0 or not res.stdout:
            err = res.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"openssl RS256 signing failed: {err}")
        return res.stdout
    finally:
        try:
            os.remove(key_path)
        except OSError:
            pass


def build_service_account_jwt(sa_info, scope=BQ_SCOPE, now_ts=None):
    now = int(time.time()) if now_ts is None else int(now_ts)
    token_uri = sa_info.get("token_uri") or "https://oauth2.googleapis.com/token"
    header = {"alg": "RS256", "typ": "JWT"}
    payload = {
        "iss": sa_info["client_email"],
        "scope": scope,
        "aud": token_uri,
        "iat": now,
        "exp": now + 3600,
    }
    signing_input = (
        f"{_b64url(json.dumps(header, separators=(',', ':')).encode('utf-8'))}."
        f"{_b64url(json.dumps(payload, separators=(',', ':')).encode('utf-8'))}"
    )
    signature = sign_rs256_openssl(signing_input.encode("ascii"), sa_info["private_key"])
    return f"{signing_input}.{_b64url(signature)}", token_uri


def fetch_access_token(sa_info):
    assertion, token_uri = build_service_account_jwt(sa_info)
    form_data = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        token_uri,
        data=form_data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"OAuth2 token request failed ({exc.code}): {detail}") from exc

    token = body.get("access_token")
    if not token:
        raise RuntimeError(f"OAuth2 token response missing access_token: {body}")
    return token


def bq_request(method, url, token, json_body=None, raw_body=None, content_type="application/json", timeout=60):
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=UTF-8"
    elif raw_body is not None:
        data = raw_body
        headers["Content-Type"] = content_type

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8")
            return resp.status, (json.loads(text) if text else {})
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        return exc.code, detail


def ensure_dataset_and_table(project_id, dataset, table, location, token):
    # 1. Ensure dataset exists
    ds_url = f"{BQ_API_BASE}/projects/{urllib.parse.quote(project_id)}/datasets/{urllib.parse.quote(dataset)}"
    status, body = bq_request("GET", ds_url, token)
    if status == 404:
        create_ds_url = f"{BQ_API_BASE}/projects/{urllib.parse.quote(project_id)}/datasets"
        c_status, c_body = bq_request(
            "POST",
            create_ds_url,
            token,
            json_body={
                "datasetReference": {"projectId": project_id, "datasetId": dataset},
                "location": location,
            },
        )
        if c_status not in (200, 201, 409):
            raise RuntimeError(f"Failed to create BigQuery dataset {dataset} ({c_status}): {c_body}")
        print(f"[+] Created BigQuery dataset {project_id}.{dataset} ({location})")
    elif status != 200:
        raise RuntimeError(f"Failed to check BigQuery dataset {dataset} ({status}): {body}")

    # 2. Ensure DAY-partitioned table exists
    tbl_url = (
        f"{BQ_API_BASE}/projects/{urllib.parse.quote(project_id)}"
        f"/datasets/{urllib.parse.quote(dataset)}/tables/{urllib.parse.quote(table)}"
    )
    status, body = bq_request("GET", tbl_url, token)
    if status == 404:
        create_tbl_url = (
            f"{BQ_API_BASE}/projects/{urllib.parse.quote(project_id)}"
            f"/datasets/{urllib.parse.quote(dataset)}/tables"
        )
        c_status, c_body = bq_request(
            "POST",
            create_tbl_url,
            token,
            json_body={
                "tableReference": {
                    "projectId": project_id,
                    "datasetId": dataset,
                    "tableId": table,
                },
                "timePartitioning": {"type": "DAY", "field": "ts"},
                "clustering": {"fields": ["host", "host_location", "antenna"]},
                "schema": {"fields": get_table_schema()},
            },
        )
        if c_status not in (200, 201, 409):
            raise RuntimeError(f"Failed to create BigQuery table {table} ({c_status}): {c_body}")
        print(f"[+] Created DAY-partitioned BigQuery table {project_id}.{dataset}.{table}")
    elif status != 200:
        raise RuntimeError(f"Failed to check BigQuery table {table} ({status}): {body}")


def build_multipart_load_body(metadata_obj, ndjson_bytes, boundary):
    meta_bytes = json.dumps(metadata_obj, separators=(",", ":")).encode("utf-8")
    b = boundary.encode("ascii")
    parts = [
        b"--" + b + b"\r\n",
        b"Content-Type: application/json; charset=UTF-8\r\n\r\n",
        meta_bytes + b"\r\n",
        b"--" + b + b"\r\n",
        b"Content-Type: application/octet-stream\r\n\r\n",
        ndjson_bytes + b"\r\n",
        b"--" + b + b"--\r\n",
    ]
    return b"".join(parts)


def upload_day_partition(project_id, dataset, table, location, utc_date, rows, token):
    yyyymmdd = utc_date.strftime("%Y%m%d")
    partition_table = f"{table}${yyyymmdd}"
    ndjson_bytes = ("\n".join(json.dumps(r, separators=(",", ":")) for r in rows) + "\n").encode("utf-8")

    metadata = {
        "jobReference": {
            "projectId": project_id,
            "location": location,
        },
        "configuration": {
            "load": {
                "destinationTable": {
                    "projectId": project_id,
                    "datasetId": dataset,
                    "tableId": partition_table,
                },
                "schema": {"fields": get_table_schema()},
                "sourceFormat": "NEWLINE_DELIMITED_JSON",
                "writeDisposition": "WRITE_TRUNCATE",
                "createDisposition": "CREATE_IF_NEEDED",
                "timePartitioning": {"type": "DAY", "field": "ts"},
                "schemaUpdateOptions": ["ALLOW_FIELD_ADDITION"],
            }
        },
    }

    boundary = f"stat1090_bq_{uuid.uuid4().hex}"
    body = build_multipart_load_body(metadata, ndjson_bytes, boundary)
    upload_url = f"{BQ_UPLOAD_BASE}/projects/{urllib.parse.quote(project_id)}/jobs?uploadType=multipart"

    status, resp = bq_request(
        "POST",
        upload_url,
        token,
        raw_body=body,
        content_type=f"multipart/related; boundary={boundary}",
        timeout=120,
    )
    if status not in (200, 201):
        raise RuntimeError(f"BigQuery load job submission failed ({status}): {resp}")

    job_ref = resp.get("jobReference", {})
    job_id = job_ref.get("jobId")
    job_loc = job_ref.get("location") or location
    if not job_id:
        raise RuntimeError(f"BigQuery response missing jobId: {resp}")

    # Poll until job finishes
    poll_url = (
        f"{BQ_API_BASE}/projects/{urllib.parse.quote(project_id)}/jobs/{urllib.parse.quote(job_id)}"
        f"?location={urllib.parse.quote(job_loc)}"
    )
    deadline = time.time() + 180
    job_data = resp
    while job_data.get("status", {}).get("state") != "DONE":
        if time.time() > deadline:
            raise RuntimeError(f"Timed out waiting for BigQuery load job {job_id}")
        time.sleep(2)
        p_status, p_body = bq_request("GET", poll_url, token)
        if p_status != 200:
            raise RuntimeError(f"Failed polling BigQuery job {job_id} ({p_status}): {p_body}")
        job_data = p_body

    err = job_data.get("status", {}).get("errorResult")
    if err:
        raise RuntimeError(f"BigQuery load job {job_id} failed: {json.dumps(err)}")

    load_stats = job_data.get("statistics", {}).get("load", {})
    out_rows = load_stats.get("outputRows", str(len(rows)))
    out_bytes = load_stats.get("outputBytes", str(len(ndjson_bytes)))
    return job_id, out_rows, out_bytes


def resolve_target_dates(date_str=None, days=None, include_today=False):
    today_utc = datetime.datetime.now(datetime.timezone.utc).date()
    if date_str:
        return [datetime.date.fromisoformat(date_str)]
    if days is not None:
        if days <= 0:
            raise ValueError("--days must be >= 1")
        if include_today:
            return [today_utc - datetime.timedelta(days=offset) for offset in range(days - 1, -1, -1)]
        return [today_utc - datetime.timedelta(days=offset) for offset in range(days, 0, -1)]
    if include_today:
        return [today_utc]
    return [today_utc - datetime.timedelta(days=1)]


def main():
    parser = argparse.ArgumentParser(
        description="Export stat1090 1-minute RRD metrics to Google BigQuery via free Batch Load."
    )
    parser.add_argument("--config", help="Path to stat1090.conf (default: /etc/default/stat1090.conf)")
    parser.add_argument("--db-dir", help="Override RRD root directory (default: /run/collectd or /var/lib/collectd/rrd)")
    parser.add_argument("--host-location", help="Override receiver installation location label (e.g. home-roof)")
    parser.add_argument("--antenna", help="Override antenna model/setup label (e.g. flightaware-66cm)")
    parser.add_argument("--date", help="Specific UTC date to export (YYYY-MM-DD). Defaults to yesterday (UTC).")
    parser.add_argument("--days", type=int, help="Export the last N complete UTC days (e.g. --days 30 for backfill).")
    parser.add_argument("--include-today", action="store_true", help="Export today's partial UTC day.")
    parser.add_argument("--dry-run", action="store_true", help="Collect rows and print summary without uploading.")
    parser.add_argument("--dump-jsonl", help="Write exported NDJSON rows to a local file for inspection.")
    parser.add_argument("--force", action="store_true", help="Run even if [bigquery] enabled = false in config.")
    args = parser.parse_args()

    cfg = load_config(args.config)
    if not cfg["enabled"] and not args.force and not args.dry_run:
        print("stat1090-bigquery: disabled in config ([bigquery] enabled = false); exiting.")
        return 0

    try:
        target_dates = resolve_target_dates(args.date, args.days, args.include_today)
    except ValueError as exc:
        print(f"[ERROR] Invalid date arguments: {exc}", file=sys.stderr)
        return 1

    rrd_dir = resolve_rrd_dir(args.db_dir, host=cfg["host_label"])
    if not os.path.isdir(rrd_dir):
        print(f"[ERROR] RRD directory not found: {rrd_dir}", file=sys.stderr)
        return 1

    host_location = (args.host_location.strip() if args.host_location is not None else cfg["host_location"]) or "unset"
    antenna = (args.antenna.strip() if args.antenna is not None else cfg["antenna"]) or "unset"

    all_dumped_rows = []
    day_payloads = []
    for d in target_dates:
        rows = collect_day_rows(rrd_dir, d, cfg["host_label"], host_location=host_location, antenna=antenna)
        print(f"[+] {d.isoformat()} (UTC): collected {len(rows)} 1-minute rows from {rrd_dir}")
        if rows:
            day_payloads.append((d, rows))
            all_dumped_rows.extend(rows)

    if args.dump_jsonl:
        with open(args.dump_jsonl, "w", encoding="utf-8") as f:
            for r in all_dumped_rows:
                f.write(json.dumps(r, separators=(",", ":")) + "\n")
        print(f"[+] Wrote {len(all_dumped_rows)} rows to {args.dump_jsonl}")

    if args.dry_run:
        if all_dumped_rows:
            print(f"[dry-run] Sample row: {json.dumps(all_dumped_rows[0])}")
        print(f"[dry-run] Would upload {len(day_payloads)} day partition(s) to "
              f"{cfg['project_id'] or '<project_id>'}.{cfg['dataset']}.{cfg['table']}")
        return 0

    if not day_payloads:
        print("[!] No non-empty rows found for requested date(s); skipping BigQuery upload.")
        return 0

    cred_path = cfg["credentials_file"]
    if not cred_path or not os.path.isfile(cred_path):
        print(f"[ERROR] BigQuery credentials file not found: {cred_path}", file=sys.stderr)
        return 1

    with open(cred_path, "r", encoding="utf-8") as f:
        sa_info = json.load(f)

    project_id = cfg["project_id"] or sa_info.get("project_id", "")
    if not project_id:
        print("[ERROR] BigQuery project_id is not set in config or service account JSON.", file=sys.stderr)
        return 1

    token = fetch_access_token(sa_info)
    ensure_dataset_and_table(project_id, cfg["dataset"], cfg["table"], cfg["location"], token)

    for d, rows in day_payloads:
        job_id, out_rows, out_bytes = upload_day_partition(
            project_id, cfg["dataset"], cfg["table"], cfg["location"], d, rows, token
        )
        print(
            f"[+] Uploaded {d.isoformat()} -> {project_id}.{cfg['dataset']}.{cfg['table']}${d.strftime('%Y%m%d')} "
            f"(rows={out_rows}, bytes={out_bytes}, job={job_id})"
        )

    return 0


if __name__ == "__main__":
    sys.exit(main())
