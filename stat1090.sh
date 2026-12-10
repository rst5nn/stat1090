#!/bin/bash
# stat1090 graph generator script
# Supports exact time range filtering via FROM and TILL parameters
# Graphs supported: aircraft, range, signal, messages, tracks, traffic, temperature, sensor, humidity, cpu, memory

renice -n 20 -p $$ &>/dev/null || true

DB="/var/lib/collectd/rrd"
if [[ -d /run/collectd/localhost ]]; then
    DB="/run/collectd"
fi

# Load config if present
if [[ -f /etc/default/stat1090 ]]; then
    source /etc/default/stat1090
fi

# Default graph dimensions
width=${GRAPH_WIDTH:-1100}
height=${GRAPH_HEIGHT:-340}
colorscheme="${7:-${GRAPH_COLOR_SCHEME:-dark}}"

if [[ "$colorscheme" == "bright" ]]; then
    colorscheme="light"
fi

# Color palette definition
CANVAS="18191c"
BACK="222428"
FONT="e1e4e8"
AXIS="8b949e"
FRAME="30363d"
GRID="2d333b"
MGRID="444c56"

# Antigravity Design System Color Name Constants
COLOR_EMERALD="34d399"       # Mint Emerald (Landings, Demodulator, Used, Signal Noise, Aircraft boundary)
COLOR_CYAN="38bdf8"          # Sky Cyan (Departures, USB/Reader, Cache, Position line, Median Signal, Max Range)
COLOR_INDIGO="818cf8"        # Indigo Purple (Background/Other, Buffers, Peak Range)
COLOR_ROSE="f43f5e"          # Rose Red (Peak Signal, Closest Distance)
COLOR_AMBER="fbbf24"         # Amber Gold (Min Signal, Median Distance)
COLOR_SILVER="888888"        # Subdued Silver (Reference lines, Averages)
COLOR_AREA_PRIMARY="1c3d2e"  # Dark primary translucent area fill

if [[ "$colorscheme" == "light" ]]; then
    CANVAS="FFFFFF"
    BACK="F8F9FA"
    FONT="212529"
    AXIS="495057"
    FRAME="CED4DA"
    GRID="E9ECEF"
    MGRID="DEE2E6"

    # Light Theme Color Name Constants
    COLOR_EMERALD="10B981"
    COLOR_CYAN="0284C7"
    COLOR_INDIGO="4F46E5"
    COLOR_ROSE="E11D48"
    COLOR_AMBER="D97706"
    COLOR_SILVER="6C757D"
    COLOR_AREA_PRIMARY="E6F4EA"
fi

COLORS=(
    -c "CANVAS#$CANVAS"
    -c "BACK#$BACK"
    -c "FONT#$FONT"
    -c "AXIS#$AXIS"
    -c "FRAME#$FRAME"
    -c "GRID#$GRID"
    -c "MGRID#$MGRID"
    -c "SHADEA#$BACK"
    -c "SHADEB#$BACK"
)

# Helper for missing rrd files
EMPTY_RRD="/var/lib/stat1090/empty.rrd"
if ! mkdir -p "$(dirname "$EMPTY_RRD")" &>/dev/null; then
    EMPTY_RRD="/tmp/stat1090/empty.rrd"
    mkdir -p "$(dirname "$EMPTY_RRD")" &>/dev/null || true
fi
EMPTY_AIRCRAFT_RRD="$(dirname "$EMPTY_RRD")/empty_aircraft.rrd"

if command -v rrdtool &>/dev/null; then
    if [[ ! -f "$EMPTY_RRD" ]]; then
        rrdtool create "$EMPTY_RRD" --step 60 DS:value:GAUGE:120:U:U RRA:AVERAGE:0.5:1:2880 RRA:MAX:0.5:1:2880 RRA:MIN:0.5:1:2880 &>/dev/null || true
    elif ! rrdtool info "$EMPTY_RRD" 2>/dev/null | grep -q 'cf = "MIN"'; then
        rrdtool create "$EMPTY_RRD" --step 60 DS:value:GAUGE:120:U:U RRA:AVERAGE:0.5:1:2880 RRA:MAX:0.5:1:2880 RRA:MIN:0.5:1:2880 &>/dev/null || true
    fi
    if [[ ! -f "$EMPTY_AIRCRAFT_RRD" ]]; then
        rrdtool create "$EMPTY_AIRCRAFT_RRD" --step 60 DS:total:GAUGE:120:U:U DS:positions:GAUGE:120:U:U RRA:AVERAGE:0.5:1:2880 RRA:MAX:0.5:1:2880 &>/dev/null || true
    fi
fi

check_rrd() {
    local fallback="${2:-$EMPTY_RRD}"
    if [[ -f "$1" ]]; then
        echo "$1"
    else
        echo "$fallback"
    fi
}

# Parse parameters
# Usage: stat1090.sh <graph_type> <output_png> <from_val> <till_val> [hostname] [db_dir]
TYPE="${1:-aircraft}"
OUT_FILE="${2:-/tmp/stat1090_out.png}"
FROM_VAL="${3:-24h}"
TILL_VAL="${4:-now}"
HOST_NAME="${5:-localhost}"
CUSTOM_DB="${6:-$DB}"

DB_DIR="${CUSTOM_DB}/${HOST_NAME}/stat1090-${HOST_NAME}"
if [[ ! -d "$DB_DIR" ]]; then
    # Fallback search for any stat1090 folder
    FOUND_DB=$(find "$CUSTOM_DB" -maxdepth 2 -type d -name "stat1090-*" | head -n 1)
    if [[ -n "$FOUND_DB" ]]; then
        DB_DIR="$FOUND_DB"
    fi
fi

parse_time() {
    local val="$1"
    local default_val="$2"
    if [[ -z "$val" ]]; then
        echo "$default_val"
        return
    fi
    if [[ "$val" =~ ^[0-9]+[smhdwy]$ ]]; then
        echo "end-$val"
        return
    fi
    if [[ "$val" =~ ^[0-9]{9,12}$ ]]; then
        echo "$val"
        return
    fi
    local epoch
    if [[ "$val" =~ ^@?[0-9]{9,12}$ ]]; then
        epoch=$(date -d "@${val#@}" +%s 2>/dev/null)
    else
        epoch=$(date -d "$val" +%s 2>/dev/null || date -d "${val/T/ }" +%s 2>/dev/null)
    fi
    if [[ -n "$epoch" ]]; then
        echo "$epoch"
    else
        echo "$default_val"
    fi
}

START_VAL=$(parse_time "$FROM_VAL" "end-24h")
END_VAL=$(parse_time "$TILL_VAL" "now")

START_OPT=("--start" "$START_VAL")
END_OPT=("--end" "$END_VAL")

TMP_OUT="${OUT_FILE}.tmp.$RANDOM"
NOW_STR=$(date "+%Y-%m-%d %H:%M:%S %Z")

case "$TYPE" in
    aircraft|"aircraft_seen")
        # ADS-B Aircraft Tracked
        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "ADS-B Aircraft Tracked" \
            --vertical-label "Aircraft Count" \
            --right-axis 1:0 \
            --right-axis-label "Aircraft Count" \
            --lower-limit 0 \
            --units-exponent 0 \
            "TEXTALIGN:center" \
            "DEF:all=$(check_rrd "$DB_DIR/stat1090_aircraft-recent.rrd" "$EMPTY_AIRCRAFT_RRD"):total:AVERAGE" \
            "DEF:all_max=$(check_rrd "$DB_DIR/stat1090_aircraft-recent.rrd" "$EMPTY_AIRCRAFT_RRD"):total:MAX" \
            "DEF:pos=$(check_rrd "$DB_DIR/stat1090_aircraft-recent.rrd" "$EMPTY_AIRCRAFT_RRD"):positions:AVERAGE" \
            "DEF:mlat=$(check_rrd "$DB_DIR/stat1090_mlat-recent.rrd"):value:AVERAGE" \
            "DEF:tisb=$(check_rrd "$DB_DIR/stat1090_tisb-recent.rrd"):value:AVERAGE" \
            "DEF:rgps=$(check_rrd "$DB_DIR/stat1090_gps-recent.rrd"):value:AVERAGE" \
            "CDEF:tisb0=tisb,UN,0,tisb,IF" \
            "CDEF:cgps_raw=pos,tisb0,-,mlat,-" \
            "CDEF:cgps=cgps_raw,0,LT,0,cgps_raw,IF" \
            "CDEF:gps=rgps,UN,cgps,rgps,IF" \
            "VDEF:avgac=all,AVERAGE" \
            "VDEF:maxac=all_max,MAXIMUM" \
            "VDEF:avggps=gps,AVERAGE" \
            "VDEF:maxgps=gps,MAXIMUM" \
            "AREA:all#$COLOR_AREA_PRIMARY" \
            "LINE1.5:all#$COLOR_EMERALD:Aircraft Tracked   " \
            "GPRINT:avgac:Avg\:%3.0lf   " \
            "GPRINT:maxac:Max\:%3.0lf\l" \
            "LINE1.5:gps#$COLOR_CYAN:w/ ADS-B pos.      " \
            "GPRINT:avggps:Avg\:%3.0lf   " \
            "GPRINT:maxgps:Max\:%3.0lf\l" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    range|"adsb_range")
        # ADS-B Range Graph
        unitconv=0.000539956803 # default Nautical Miles
        label="Nautical Miles"
        shortlabel="NM"
        if [[ "${RANGE_UNIT:-nautical}" == "statute" ]]; then
            unitconv=0.000621371
            label="Statute Miles"
            shortlabel="mi"
        elif [[ "${RANGE_UNIT:-nautical}" == "metric" ]]; then
            unitconv=0.001
            label="Kilometers"
            shortlabel="km"
        fi

        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --slope-mode \
            --title "ADS-B Max Range ($label)" \
            --vertical-label "$label" \
            --right-axis 1:0 \
            --right-axis-label "$label" \
            --units-exponent 0 \
            --lower-limit 0 \
            "TEXTALIGN:center" \
            "DEF:drange=$(check_rrd "$DB_DIR/stat1090_range-max_range.rrd"):value:MAX" \
            "DEF:drange_a=$(check_rrd "$DB_DIR/stat1090_range-max_range.rrd"):value:AVERAGE" \
            "DEF:dmin=$(check_rrd "$DB_DIR/stat1090_range-minimum.rrd"):value:MIN" \
            "DEF:dmedian=$(check_rrd "$DB_DIR/stat1090_range-median.rrd"):value:AVERAGE" \
            "CDEF:range=drange,$unitconv,*" \
            "CDEF:range_a=drange_a,$unitconv,*" \
            "CDEF:min=dmin,$unitconv,*" \
            "CDEF:median=dmedian,$unitconv,*" \
            "VDEF:avgrange=range_a,AVERAGE" \
            "VDEF:peakrange=range,MAXIMUM" \
            "LINE1.5:range#$COLOR_CYAN:Max Range " \
            "LINE1:peakrange#$COLOR_INDIGO:Max Dist:dashes" \
            "GPRINT:peakrange:%1.0lf $shortlabel   " \
            "LINE1:avgrange#$COLOR_SILVER:Avg:dashes" \
            "GPRINT:avgrange:%1.0lf $shortlabel   " \
            "LINE1.5:min#$COLOR_ROSE:Closest " \
            "GPRINT:min:MIN:%4.1lf $shortlabel   " \
            "LINE1.5:median#$COLOR_AMBER:Median " \
            "GPRINT:median:AVERAGE:%4.1lf $shortlabel\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    signal|"signal_level")
        # ADS-B Signal Level Graph
        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "ADS-B Signal Level" \
            --vertical-label "dBFS" \
            --right-axis 1:0 \
            --right-axis-label "dBFS" \
            --units-exponent 0 \
            --upper-limit 3 \
            --lower-limit -45 \
            --rigid \
            "TEXTALIGN:center" \
            "DEF:signal=$(check_rrd "$DB_DIR/stat1090_dbfs-signal.rrd"):value:AVERAGE" \
            "DEF:min=$(check_rrd "$DB_DIR/stat1090_dbfs-min_signal.rrd"):value:MIN" \
            "DEF:median=$(check_rrd "$DB_DIR/stat1090_dbfs-median.rrd"):value:AVERAGE" \
            "DEF:peak=$(check_rrd "$DB_DIR/stat1090_dbfs-peak_signal.rrd"):value:MAX" \
            "DEF:noise=$(check_rrd "$DB_DIR/stat1090_dbfs-noise.rrd"):value:AVERAGE" \
            "DEF:msg_local=$(check_rrd "$DB_DIR/stat1090_messages-local_accepted.rrd"):value:AVERAGE" \
            "DEF:msg_remote=$(check_rrd "$DB_DIR/stat1090_messages-remote_accepted.rrd"):value:AVERAGE" \
            "DEF:strong=$(check_rrd "$DB_DIR/stat1090_messages-strong_signals.rrd"):value:AVERAGE" \
            "CDEF:messages=msg_local,msg_remote,ADDNAN" \
            "VDEF:strong_total=strong,TOTAL" \
            "VDEF:messages_total=messages,TOTAL" \
            "CDEF:strong_percent=messages,POP,messages_total,0,GT,strong_total,100,*,messages_total,/,0,IF" \
            "VDEF:strong_percent_vdef=strong_percent,LAST" \
            "VDEF:avgnoise=noise,AVERAGE" \
            "CDEF:mes=median,UN,signal,median,IF" \
            "VDEF:maxpeak=peak,MAXIMUM" \
            "VDEF:avgmes=mes,AVERAGE" \
            "VDEF:minsig=min,MINIMUM" \
            "CDEF:bot=noise,UN,-45,-45,IF" \
            "CDEF:noise_area=noise,45,+" \
            "AREA:bot#00000000" \
            "AREA:noise_area#$COLOR_AREA_PRIMARY:STACK" \
            "LINE1.5:peak#$COLOR_ROSE:Peak Signal   " \
            "GPRINT:maxpeak:Max\:%5.1lf dBFS   " \
            "LINE1.5:mes#$COLOR_CYAN:Median Signal   " \
            "GPRINT:avgmes:Avg\:%5.1lf dBFS   " \
            "LINE1.5:min#$COLOR_AMBER:Min Signal   " \
            "GPRINT:minsig:Min\:%5.1lf dBFS\l" \
            "LINE1.5:noise#$COLOR_EMERALD:Noise Floor   " \
            "LINE1:avgnoise#$COLOR_SILVER:Noise Avg:dashes" \
            "GPRINT:avgnoise:%5.1lf dBFS   " \
            "HRULE:-3#$COLOR_SILVER:-3dBFS   :dashes=5,5" \
            "GPRINT:strong_percent_vdef:Messages > -3dBFS\: %1.1lf%% of messages\l" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    messages|"message_rate"|"messages_received")
        # Message Rate Graph
        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --slope-mode \
            --title "Message Rate" \
            --vertical-label "Messages/Second" \
            --right-axis 1:0 \
            --right-axis-label "Messages/Second" \
            --units-exponent 0 \
            --lower-limit 0 \
            "TEXTALIGN:center" \
            "DEF:msg_local=$(check_rrd "$DB_DIR/stat1090_messages-local_accepted.rrd"):value:AVERAGE" \
            "DEF:msg_local_max=$(check_rrd "$DB_DIR/stat1090_messages-local_accepted.rrd"):value:MAX" \
            "DEF:msg_remote=$(check_rrd "$DB_DIR/stat1090_messages-remote_accepted.rrd"):value:AVERAGE" \
            "DEF:msg_remote_max=$(check_rrd "$DB_DIR/stat1090_messages-remote_accepted.rrd"):value:MAX" \
            "DEF:strong=$(check_rrd "$DB_DIR/stat1090_messages-strong_signals.rrd"):value:AVERAGE" \
            "CDEF:messages=msg_local,msg_remote,ADDNAN" \
            "CDEF:messages_max=msg_local_max,msg_remote_max,ADDNAN" \
            "VDEF:avgmsg=messages,AVERAGE" \
            "VDEF:maxmsg=messages_max,MAXIMUM" \
            "VDEF:strong_total=strong,TOTAL" \
            "VDEF:messages_total=messages,TOTAL" \
            "CDEF:strong_percent=messages,POP,messages_total,0,GT,strong_total,100,*,messages_total,/,0,IF" \
            "VDEF:strong_percent_vdef=strong_percent,LAST" \
            "AREA:messages#$COLOR_AREA_PRIMARY:Messages Received   " \
            "LINE1:messages#$COLOR_EMERALD" \
            "GPRINT:avgmsg:Avg\:%3.0lf msgs/s   " \
            "GPRINT:maxmsg:Max\:%3.0lf msgs/s   " \
            "AREA:strong#$COLOR_ROSE:Messages > -3dBFS" \
            "GPRINT:strong_percent_vdef: (%1.1lf%% of messages)\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    tracks|"tracks_seen"|"adsb_tracks_seen")
        # ADS-B Tracks Seen Graph (8 minute exp. moving avg.)
        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --slope-mode \
            --title "ADS-B Tracks Seen" \
            --vertical-label "Tracks/Hour" \
            --right-axis 1:0 \
            --right-axis-label "Tracks/Hour" \
            --units-exponent 0 \
            --lower-limit 0 \
            --rigid \
            "TEXTALIGN:center" \
            "DEF:all=$(check_rrd "$DB_DIR/stat1090_tracks-all.rrd"):value:AVERAGE" \
            "DEF:single=$(check_rrd "$DB_DIR/stat1090_tracks-single_message.rrd"):value:AVERAGE" \
            "CDEF:s=single,3600,*" \
            "CDEF:m_raw=all,3600,*,s,-" \
            "CDEF:m=m_raw,0,LT,0,m_raw,IF" \
            "CDEF:s8=s,480,TRENDNAN,4.1,*" \
            "CDEF:m8=m,480,TRENDNAN,4.1,*" \
            "CDEF:s4=s,240,TRENDNAN,2.6,*" \
            "CDEF:m4=m,240,TRENDNAN,2.6,*" \
            "CDEF:s2=s,120,TRENDNAN,1.6,*" \
            "CDEF:m2=m,120,TRENDNAN,1.6,*" \
            "CDEF:s1=s,60,TRENDNAN" \
            "CDEF:m1=m,60,TRENDNAN" \
            "CDEF:s_ema=s8,s4,+,s2,+,s1,+,9.3,/" \
            "CDEF:m_ema=m8,m4,+,m2,+,m1,+,9.3,/" \
            "VDEF:avg_m=m_ema,AVERAGE" \
            "VDEF:max_m=m_ema,MAXIMUM" \
            "VDEF:avg_s=s_ema,AVERAGE" \
            "VDEF:max_s=s_ema,MAXIMUM" \
            "AREA:m_ema#$COLOR_AREA_PRIMARY:> 1 message   " \
            "LINE1:m_ema#$COLOR_EMERALD" \
            "GPRINT:avg_m:Avg\:%4.0lf/h   " \
            "GPRINT:max_m:Max\:%4.0lf/h   " \
            "AREA:s_ema#$COLOR_CYAN:Single message:STACK" \
            "GPRINT:avg_s:Avg\:%4.0lf/h   " \
            "GPRINT:max_s:Max\:%4.0lf/h\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;


    traffic|"landings"|"arrivals"|"departures")
        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --step 60 \
            --title "Landings & Departures (Hourly)" \
            --vertical-label "Cumulative Flights" \
            --right-axis 1:0 \
            --right-axis-label "Cumulative Flights" \
            --right-axis-format "%1.0lf" \
            --units-exponent 0 \
            --lower-limit 0 \
            --upper-limit 5 \
            --alt-autoscale-max \
            "TEXTALIGN:center" \
            "DEF:landings_raw=$(check_rrd "$DB_DIR/stat1090_ops-landings.rrd"):value:AVERAGE" \
            "DEF:departures_raw=$(check_rrd "$DB_DIR/stat1090_ops-departures.rrd"):value:AVERAGE" \
            "CDEF:landings_clean=landings_raw,UN,0,landings_raw,IF" \
            "CDEF:departures_clean=departures_raw,UN,0,departures_raw,IF" \
            "CDEF:landings_base=landings_clean,STEPWIDTH,*" \
            "CDEF:departures_base=departures_clean,STEPWIDTH,*" \
            "CDEF:landings_int=landings_base,0.5,+,FLOOR" \
            "CDEF:departures_int=departures_base,0.5,+,FLOOR" \
            "CDEF:landings=TIME,3600,%,0,EQ,0,PREV,UN,0,PREV,IF,IF,landings_int,+" \
            "CDEF:departures=TIME,3600,%,0,EQ,0,PREV,UN,0,PREV,IF,IF,departures_int,+" \
            "VDEF:max_landings=landings,MAXIMUM" \
            "VDEF:max_departures=departures,MAXIMUM" \
            "AREA:landings#${COLOR_EMERALD}44" \
            "LINE2:landings#$COLOR_EMERALD:Landings (Arrivals) " \
            "GPRINT:max_landings:Max/Hour\:%3.0lf   " \
            "AREA:departures#${COLOR_CYAN}44" \
            "LINE2:departures#$COLOR_CYAN:Departures           " \
            "GPRINT:max_departures:Max/Hour\:%3.0lf\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    temperature|temp)
        TEMP_RRD=""
        TEMP_SCALE=1
        DB_BASE=$(dirname "$DB_DIR")
        if [[ -f "$DB_DIR/stat1090_temperature-cpu_thermal.rrd" ]]; then
            TEMP_RRD="$DB_DIR/stat1090_temperature-cpu_thermal.rrd"
        else
            for rrd in "$DB_DIR/stat1090_temperature-"*.rrd; do
                if [[ "$rrd" != *"ambient"* && "$rrd" != *"sht30"* && -f "$rrd" ]]; then
                    TEMP_RRD="$rrd"
                    break
                fi
            done
        fi
        if [[ -z "$TEMP_RRD" && -f "$DB_BASE/table-${HOST_NAME}/gauge-cpu_temp.rrd" ]]; then
            TEMP_RRD="$DB_BASE/table-${HOST_NAME}/gauge-cpu_temp.rrd"
            TEMP_SCALE=1000
        elif [[ -z "$TEMP_RRD" && -f "$DB_BASE/table-localhost/gauge-cpu_temp.rrd" ]]; then
            TEMP_RRD="$DB_BASE/table-localhost/gauge-cpu_temp.rrd"
            TEMP_SCALE=1000
        fi
        [[ -z "$TEMP_RRD" ]] && TEMP_RRD="$EMPTY_RRD"

        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "System Temperature" \
            --vertical-label "°C" \
            --right-axis 1:0 \
            --right-axis-label "°C" \
            --right-axis-format "%1.1lf" \
            --units-exponent 0 \
            --lower-limit 20 \
            --alt-autoscale-max \
            "TEXTALIGN:center" \
            "DEF:temp_raw=${TEMP_RRD}:value:AVERAGE" \
            "CDEF:temp=temp_raw,${TEMP_SCALE},/" \
            "VDEF:temp_avg=temp,AVERAGE" \
            "VDEF:temp_max=temp,MAXIMUM" \
            "VDEF:temp_min=temp,MINIMUM" \
            "AREA:temp#${COLOR_EMERALD}44" \
            "LINE2:temp#$COLOR_EMERALD:Temperature  " \
            "GPRINT:temp_avg:Avg\:%4.1lf°C   " \
            "GPRINT:temp_max:Max\:%4.1lf°C   " \
            "GPRINT:temp_min:Min\:%4.1lf°C\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    sensor|"ambient"|"ambient_temp"|"sensor_temp")
        SENSOR_TEMP=""
        for candidate in "$DB_DIR/stat1090_temperature-ambient.rrd" "$DB_DIR/stat1090_temperature-sht30.rrd"; do
            [[ -f "$candidate" ]] && { SENSOR_TEMP="$candidate"; break; }
        done
        [[ -z "$SENSOR_TEMP" ]] && SENSOR_TEMP="$EMPTY_RRD"

        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "Ambient Temperature" \
            --vertical-label "°C" \
            --right-axis 1:0 \
            --right-axis-label "°C" \
            --right-axis-format "%1.1lf" \
            --units-exponent 0 \
            "TEXTALIGN:center" \
            "DEF:temp_raw=${SENSOR_TEMP}:value:AVERAGE" \
            "CDEF:temp=temp_raw,1,*" \
            "VDEF:temp_cur=temp,LAST" \
            "VDEF:temp_avg=temp,AVERAGE" \
            "VDEF:temp_max=temp,MAXIMUM" \
            "VDEF:temp_min=temp,MINIMUM" \
            "AREA:temp#${COLOR_EMERALD}44" \
            "LINE2:temp#$COLOR_EMERALD:Temperature  " \
            "GPRINT:temp_cur:Cur\:%4.1lf°C   " \
            "GPRINT:temp_avg:Avg\:%4.1lf°C   " \
            "GPRINT:temp_max:Max\:%4.1lf°C   " \
            "GPRINT:temp_min:Min\:%4.1lf°C\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    humidity|"ambient_humidity"|"sensor_humidity"|"hum")
        SENSOR_HUM=""
        for candidate in "$DB_DIR/stat1090_humidity-ambient.rrd" "$DB_DIR/stat1090_humidity-sht30.rrd" "$DB_DIR/stat1090_humidity.rrd"; do
            [[ -f "$candidate" ]] && { SENSOR_HUM="$candidate"; break; }
        done
        [[ -z "$SENSOR_HUM" ]] && SENSOR_HUM="$EMPTY_RRD"

        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "Ambient Humidity" \
            --vertical-label "% RH" \
            --right-axis 1:0 \
            --right-axis-label "% RH" \
            --right-axis-format "%1.0lf%%" \
            --units-exponent 0 \
            --lower-limit 0 \
            --upper-limit 100 \
            --rigid \
            "TEXTALIGN:center" \
            "DEF:hum_raw=${SENSOR_HUM}:value:AVERAGE" \
            "CDEF:hum=hum_raw,1,*" \
            "VDEF:hum_cur=hum,LAST" \
            "VDEF:hum_avg=hum,AVERAGE" \
            "VDEF:hum_max=hum,MAXIMUM" \
            "VDEF:hum_min=hum,MINIMUM" \
            "AREA:hum#${COLOR_CYAN}44" \
            "LINE2:hum#$COLOR_CYAN:Humidity     " \
            "GPRINT:hum_cur:Cur\:%4.1lf%%  " \
            "GPRINT:hum_avg:Avg\:%4.1lf%%  " \
            "GPRINT:hum_max:Max\:%4.1lf%%  " \
            "GPRINT:hum_min:Min\:%4.1lf%%\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    cpu|"cpu_utilization"|"cpu_usage")
        CPU_DEMOD="$(check_rrd "$DB_DIR/stat1090_cpu-demod.rrd")"
        CPU_READER="$(check_rrd "$DB_DIR/stat1090_cpu-reader.rrd")"
        CPU_BG="$(check_rrd "$DB_DIR/stat1090_cpu-background.rrd")"

        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "Decoder CPU Usage" \
            --vertical-label "CPU %" \
            --right-axis 1:0 \
            --right-axis-label "CPU %" \
            --right-axis-format "%1.0lf" \
            --units-exponent 0 \
            --lower-limit 0 \
            --rigid \
            "TEXTALIGN:center" \
            "DEF:demod_raw=${CPU_DEMOD}:value:AVERAGE" \
            "DEF:reader_raw=${CPU_READER}:value:AVERAGE" \
            "DEF:bg_raw=${CPU_BG}:value:AVERAGE" \
            "CDEF:demod=demod_raw,10,/" \
            "CDEF:reader=reader_raw,10,/" \
            "CDEF:bg=bg_raw,10,/" \
            "VDEF:avg_demod=demod,AVERAGE" \
            "VDEF:max_demod=demod,MAXIMUM" \
            "VDEF:avg_reader=reader,AVERAGE" \
            "VDEF:max_reader=reader,MAXIMUM" \
            "VDEF:avg_bg=bg,AVERAGE" \
            "VDEF:max_bg=bg,MAXIMUM" \
            "AREA:demod#${COLOR_EMERALD}aa:Demodulator      " \
            "GPRINT:avg_demod:Avg\:%4.1lf%%   " \
            "GPRINT:max_demod:Max\:%4.1lf%%\l" \
            "AREA:reader#${COLOR_CYAN}aa:USB/Reader       :STACK" \
            "GPRINT:avg_reader:Avg\:%4.1lf%%   " \
            "GPRINT:max_reader:Max\:%4.1lf%%\l" \
            "AREA:bg#${COLOR_INDIGO}aa:Background/Other :STACK" \
            "GPRINT:avg_bg:Avg\:%4.1lf%%   " \
            "GPRINT:max_bg:Max\:%4.1lf%%\l" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    memory|mem)
        MEM_USED="$(check_rrd "$DB_DIR/stat1090_memory-used.rrd")"
        MEM_BUFFERS="$(check_rrd "$DB_DIR/stat1090_memory-buffers.rrd")"
        MEM_CACHED="$(check_rrd "$DB_DIR/stat1090_memory-cached.rrd")"
        MEM_FREE="$(check_rrd "$DB_DIR/stat1090_memory-free.rrd")"

        rrdtool graph \
            "$TMP_OUT" \
            "${START_OPT[@]}" \
            "${END_OPT[@]}" \
            --width "$width" \
            --height "$height" \
            "${COLORS[@]}" \
            --title "Memory Utilization" \
            --vertical-label "Bytes" \
            --right-axis 1:0 \
            --right-axis-label "Bytes" \
            -b 1024 \
            -M \
            --lower-limit 0 \
            "TEXTALIGN:center" \
            "DEF:used=${MEM_USED}:value:AVERAGE" \
            "DEF:buffers=${MEM_BUFFERS}:value:AVERAGE" \
            "DEF:cached=${MEM_CACHED}:value:AVERAGE" \
            "DEF:free=${MEM_FREE}:value:AVERAGE" \
            "VDEF:used_last=used,LAST" \
            "VDEF:buffers_last=buffers,LAST" \
            "VDEF:cached_last=cached,LAST" \
            "VDEF:free_last=free,LAST" \
            "AREA:used#${COLOR_EMERALD}aa:Used\:" \
            "GPRINT:used_last:%4.1lf%sB   " \
            "AREA:buffers#${COLOR_INDIGO}aa:Buffers\::STACK" \
            "GPRINT:buffers_last:%4.1lf%sB   " \
            "AREA:cached#${COLOR_CYAN}aa:Cache\::STACK" \
            "GPRINT:cached_last:%4.1lf%sB   " \
            "AREA:free#${COLOR_SILVER}88:Free\::STACK" \
            "GPRINT:free_last:%4.1lf%sB\c" \
            --watermark "stat1090 | Rendered: $NOW_STR" >/dev/null
        ;;

    *)
        echo "Unknown graph type: $TYPE"
        exit 1
        ;;
esac

if [[ -f "$TMP_OUT" ]]; then
    mv "$TMP_OUT" "$OUT_FILE"
else
    echo "Failed to generate graph $TYPE"
    exit 1
fi
