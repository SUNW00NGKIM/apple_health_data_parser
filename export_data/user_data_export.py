import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pandas import DataFrame
import os
import json
import psycopg2
from psycopg2.extras import execute_values
from collections import defaultdict
from typing import Optional

# Base output directory
EXPORT_DATA_DIR = "."

# PostgreSQL credentials
DB_CONFIG = {
    "host":     "database-1.cxcq0i6wkzwt.us-east-2.rds.amazonaws.com",
    "port":     5432,
    "dbname":   "postgres",
    "user":     "postgres",
    "password": "mGlaFSTlnHSugdZnKlZK",
}


# ============================================================
# Utility functions
# ============================================================

def extract_username(export_file: str) -> str:
    """Extract username from filename.
    'john_doe_export.xml' -> 'john_doe'
    """
    basename = os.path.basename(export_file)
    name_no_ext = os.path.splitext(basename)[0]
    if name_no_ext.lower().endswith('_export'):
        return name_no_ext[:-len('_export')]
    return name_no_ext


def get_output_path(username: str, filename: str) -> str:
    """Build: ./export_data/{username}/{filename}, creating dirs as needed."""
    folder = os.path.join(EXPORT_DATA_DIR, username)
    os.makedirs(folder, exist_ok=True)
    return os.path.join(folder, filename)


def parse_health_data(file_path, record_type):
    """Parse specific health metrics from Apple Health export.xml file."""
    print(f"  Parsing {record_type}...")
    dates = []
    values = []

    tree = ET.parse(file_path)
    root = tree.getroot()

    for record in root.findall('.//Record'):
        if record.get('type') == record_type:
            try:
                value = float(record.get('value'))
                date = datetime.strptime(record.get('endDate'), '%Y-%m-%d %H:%M:%S %z')
                dates.append(date)
                values.append(value)
            except (ValueError, TypeError):
                continue

    print(f"  Found {len(dates)} records")
    return DataFrame({'date': dates, 'value': values})


# ============================================================
# Heart Rate Zone Helpers
# ============================================================

def calculate_heart_rate_zones(age=None, max_hr=None):
    """Calculate heart rate training zones (5 zones, % of max HR)."""
    if max_hr is None:
        if age is None:
            age = 35
        max_hr = 220 - age

    zones = {
        'zone_1': {'min': 0.50 * max_hr, 'max': 0.60 * max_hr, 'name': 'Very Light'},
        'zone_2': {'min': 0.60 * max_hr, 'max': 0.70 * max_hr, 'name': 'Light'},
        'zone_3': {'min': 0.70 * max_hr, 'max': 0.80 * max_hr, 'name': 'Moderate'},
        'zone_4': {'min': 0.80 * max_hr, 'max': 0.90 * max_hr, 'name': 'Hard'},
        'zone_5': {'min': 0.90 * max_hr, 'max': max_hr, 'name': 'Maximum'}
    }
    return zones, max_hr


def get_zone_from_hr(hr_value, zones):
    """Determine which zone a heart rate value falls into."""
    for zone_name, zone_range in zones.items():
        if zone_range['min'] <= hr_value <= zone_range['max']:
            return zone_name
    if hr_value > zones['zone_5']['max']:
        return 'zone_5'
    return 'zone_1'


def parse_heart_rate_records(export_path):
    """Extract all heart rate records from the export.xml file."""
    print("  Parsing heart rate records for workout intensity...")
    tree = ET.parse(export_path)
    root = tree.getroot()

    hr_records = []
    for record in root.findall('.//Record'):
        if record.get('type') == 'HKQuantityTypeIdentifierHeartRate':
            try:
                hr_value = float(record.get('value'))
                date_str = record.get('startDate')
                date = datetime.strptime(date_str, '%Y-%m-%d %H:%M:%S %z')
                source = record.get('sourceName', 'Unknown')
                hr_records.append({
                    'timestamp': date,
                    'heart_rate': hr_value,
                    'source': source
                })
            except (ValueError, TypeError):
                continue

    print(f"  Found {len(hr_records)} heart rate records")
    return DataFrame(hr_records).sort_values('timestamp') if hr_records else DataFrame(columns=['timestamp', 'heart_rate', 'source'])


def extract_workout_events(workout_element):
    """Extract workout events like pause/resume from a workout element."""
    events = []
    for event in workout_element.findall('.//WorkoutEvent'):
        event_type = event.get('type')
        date_str = event.get('date')
        if date_str:
            date = datetime.strptime(date_str, '%Y-%m-%d %H:%M:%S %z')
            events.append({'type': event_type, 'timestamp': date})
    return events


# ============================================================
# Database helpers — all use shared conn
# ============================================================

def init_db(conn):
    """Run db_schema.sql to create tables."""
    script_dir = os.path.dirname(os.path.abspath(__file__))
    schema_path = os.path.join(script_dir, 'db_schema.sql')

    if not os.path.exists(schema_path):
        raise FileNotFoundError(f"db_schema.sql not found at {schema_path}")

    with open(schema_path, 'r') as f:
        schema_sql = f.read()

    with conn.cursor() as cur:
        cur.execute(schema_sql)
    conn.commit()
    print("DB: tables ready")


def get_or_create_user(conn, username: str) -> int:
    """Get existing user_id or insert new user."""
    with conn.cursor() as cur:
        cur.execute("SELECT id FROM users WHERE username = %s", (username,))
        row = cur.fetchone()
        if row:
            print(f"DB: existing user '{username}' (id={row[0]})")
            return row[0]
        cur.execute(
            "INSERT INTO users (username) VALUES (%s) RETURNING id",
            (username,)
        )
        user_id = cur.fetchone()[0]
    conn.commit()
    print(f"DB: created user '{username}' (id={user_id})")
    return user_id


def _upsert_daily(conn, table: str, user_id: int, rows: list):
    """Bulk upsert (date, value) rows. Commits immediately."""
    if not rows:
        return
    try:
        with conn.cursor() as cur:
            sql = f"""
                INSERT INTO {table} (user_id, date, value)
                VALUES %s
                ON CONFLICT (user_id, date)
                DO UPDATE SET value = EXCLUDED.value
            """
            execute_values(cur, sql, [(user_id, d, v) for d, v in rows])
        conn.commit()
        print(f"  DB: {table} — {len(rows)} rows saved")
    except Exception as e:
        conn.rollback()
        print(f"  DB ERROR ({table}): {e}")


def _upsert_sleep(conn, user_id: int, rows: list):
    """Bulk upsert sleep records. Commits immediately."""
    if not rows:
        return
    try:
        with conn.cursor() as cur:
            sql = """
                INSERT INTO sleep (user_id, date, start_time, end_time,
                    duration_minutes, duration_hours, sleep_type, sleep_value, source)
                VALUES %s
                ON CONFLICT (user_id, date, start_time, sleep_type)
                DO UPDATE SET
                    end_time = EXCLUDED.end_time,
                    duration_minutes = EXCLUDED.duration_minutes,
                    duration_hours = EXCLUDED.duration_hours,
                    sleep_value = EXCLUDED.sleep_value,
                    source = EXCLUDED.source
            """
            vals = [
                (user_id, r['date'], r['start_time'], r['end_time'],
                 r['duration_minutes'], r['duration_hours'],
                 r['sleep_type'], r['sleep_value'], r['source'])
                for r in rows
            ]
            execute_values(cur, sql, vals)
        conn.commit()
        print(f"  DB: sleep — {len(vals)} rows saved")
    except Exception as e:
        conn.rollback()
        print(f"  DB ERROR (sleep): {e}")


def _upsert_workouts(conn, user_id: int, rows: list):
    """Bulk upsert workout records. Commits immediately."""
    if not rows:
        return
    try:
        with conn.cursor() as cur:
            sql = """
                INSERT INTO workouts (
                    user_id, date, start_time, end_time, activity_type,
                    duration_minutes, duration_hours, calories, distance_km,
                    source, workout_events, has_pauses,
                    hr_count, hr_avg, hr_max, hr_min, hr_std, hr_avg_apple,
                    zone_1_percent, zone_1_minutes, zone_2_percent, zone_2_minutes,
                    zone_3_percent, zone_3_minutes, zone_4_percent, zone_4_minutes,
                    zone_5_percent, zone_5_minutes
                ) VALUES %s
                ON CONFLICT (user_id, date, start_time, activity_type)
                DO UPDATE SET
                    end_time = EXCLUDED.end_time,
                    duration_minutes = EXCLUDED.duration_minutes,
                    duration_hours = EXCLUDED.duration_hours,
                    calories = EXCLUDED.calories,
                    distance_km = EXCLUDED.distance_km,
                    source = EXCLUDED.source,
                    workout_events = EXCLUDED.workout_events,
                    has_pauses = EXCLUDED.has_pauses,
                    hr_count = EXCLUDED.hr_count,
                    hr_avg = EXCLUDED.hr_avg,
                    hr_max = EXCLUDED.hr_max,
                    hr_min = EXCLUDED.hr_min,
                    hr_std = EXCLUDED.hr_std,
                    hr_avg_apple = EXCLUDED.hr_avg_apple,
                    zone_1_percent = EXCLUDED.zone_1_percent,
                    zone_1_minutes = EXCLUDED.zone_1_minutes,
                    zone_2_percent = EXCLUDED.zone_2_percent,
                    zone_2_minutes = EXCLUDED.zone_2_minutes,
                    zone_3_percent = EXCLUDED.zone_3_percent,
                    zone_3_minutes = EXCLUDED.zone_3_minutes,
                    zone_4_percent = EXCLUDED.zone_4_percent,
                    zone_4_minutes = EXCLUDED.zone_4_minutes,
                    zone_5_percent = EXCLUDED.zone_5_percent,
                    zone_5_minutes = EXCLUDED.zone_5_minutes
            """
            vals = []
            for r in rows:
                vals.append((
                    user_id,
                    r.get('date'), r.get('start_time'), r.get('end_time'),
                    r.get('activity_type'),
                    r.get('duration_minutes'), r.get('duration_hours'),
                    r.get('calories'), r.get('distance_km'),
                    r.get('source'), r.get('workout_events', 0),
                    r.get('has_pauses', False),
                    r.get('hr_count'), r.get('hr_avg'), r.get('hr_max'),
                    r.get('hr_min'), r.get('hr_std'), r.get('hr_avg_apple'),
                    r.get('zone_1_percent'), r.get('zone_1_minutes'),
                    r.get('zone_2_percent'), r.get('zone_2_minutes'),
                    r.get('zone_3_percent'), r.get('zone_3_minutes'),
                    r.get('zone_4_percent'), r.get('zone_4_minutes'),
                    r.get('zone_5_percent'), r.get('zone_5_minutes'),
                ))
            execute_values(cur, sql, vals)
        conn.commit()
        print(f"  DB: workouts — {len(vals)} rows saved")
    except Exception as e:
        conn.rollback()
        print(f"  DB ERROR (workouts): {e}")


# ============================================================
# Analysis Functions — all receive (conn, user_id)
# ============================================================

def analyze_steps(export_file: str, username: str, conn, user_id: int):
    """Analyze daily step count data, export to CSV and DB."""
    df = parse_health_data(export_file, 'HKQuantityTypeIdentifierStepCount')

    if len(df) == 0:
        print("  No step data found.")
        DataFrame(columns=['date', 'value']).to_csv(get_output_path(username, 'steps_data.csv'), index=False)
        return

    daily_steps = df.groupby(df['date'].dt.date)['value'].sum()

    # CSV
    csv_path = get_output_path(username, 'steps_data.csv')
    daily_steps.to_csv(csv_path, header=True)
    print(f"  CSV: {csv_path}")

    # DB (commits independently)
    _upsert_daily(conn, 'steps', user_id, [(d, v) for d, v in daily_steps.items()])

    # Summary
    try:
        print(f"\n  Steps Summary:")
        print(f"  - Date range: {min(daily_steps.index)} to {max(daily_steps.index)} ({len(daily_steps)} days)")
        print(f"  - Total: {int(daily_steps.sum()):,}")
        print(f"  - Avg/day: {daily_steps.mean():,.0f} (median {daily_steps.median():,.0f})")
        print(f"  - Best day: {daily_steps.idxmax()} with {int(daily_steps.max()):,}")
        print(f"  - Days ≥10k: {int((daily_steps >= 10000).sum())}")
    except Exception:
        pass


def analyze_distance(export_file: str, username: str, conn, user_id: int):
    """Analyze daily distance, export to CSV and DB."""
    df = parse_health_data(export_file, 'HKQuantityTypeIdentifierDistanceWalkingRunning')

    if len(df) == 0:
        print("  No distance data found.")
        DataFrame(columns=['date', 'value']).to_csv(get_output_path(username, 'distance_data.csv'), index=False)
        return

    daily_distance = df.groupby(df['date'].dt.date)['value'].sum()

    csv_path = get_output_path(username, 'distance_data.csv')
    daily_distance.to_csv(csv_path, header=True)
    print(f"  CSV: {csv_path}")

    _upsert_daily(conn, 'distance', user_id, [(d, v) for d, v in daily_distance.items()])

    try:
        print(f"\n  Distance Summary:")
        print(f"  - Date range: {min(daily_distance.index)} to {max(daily_distance.index)} ({len(daily_distance)} days)")
        print(f"  - Total: {daily_distance.sum():.1f} km")
        print(f"  - Avg/day: {daily_distance.mean():.2f} km")
        print(f"  - Best day: {daily_distance.idxmax()} with {daily_distance.max():.2f} km")
    except Exception:
        pass


def analyze_heart_rate(export_file: str, username: str, conn, user_id: int):
    """Analyze daily heart rate, export to CSV and DB."""
    df = parse_health_data(export_file, 'HKQuantityTypeIdentifierHeartRate')

    if len(df) == 0:
        print("  No heart rate data found.")
        DataFrame(columns=['date', 'value']).to_csv(get_output_path(username, 'heart_rate_data.csv'), index=False)
        return

    daily_hr = df.groupby(df['date'].dt.date)['value'].mean()

    csv_path = get_output_path(username, 'heart_rate_data.csv')
    daily_hr.to_csv(csv_path, header=True)
    print(f"  CSV: {csv_path}")

    _upsert_daily(conn, 'heart_rate', user_id, [(d, v) for d, v in daily_hr.items()])

    try:
        print(f"\n  Heart Rate Summary:")
        print(f"  - Date range: {min(daily_hr.index)} to {max(daily_hr.index)} ({len(daily_hr)} days)")
        print(f"  - Avg daily mean: {daily_hr.mean():.1f} BPM")
        print(f"  - Highest: {daily_hr.max():.1f} BPM on {daily_hr.idxmax()}")
        print(f"  - Lowest: {daily_hr.min():.1f} BPM on {daily_hr.idxmin()}")
    except Exception:
        pass


def analyze_weight(export_file: str, username: str, conn, user_id: int):
    """Analyze body weight, export to CSV and DB."""
    df = parse_health_data(export_file, 'HKQuantityTypeIdentifierBodyMass')

    if len(df) == 0:
        print("  No weight data found.")
        DataFrame(columns=['date', 'value']).to_csv(get_output_path(username, 'weight_data.csv'), index=False)
        return

    daily_weight = df.groupby(df['date'].dt.date)['value'].last()

    csv_path = get_output_path(username, 'weight_data.csv')
    daily_weight.to_csv(csv_path, header=True)
    print(f"  CSV: {csv_path}")

    _upsert_daily(conn, 'weight', user_id, [(d, v) for d, v in daily_weight.items()])

    try:
        print(f"\n  Weight Summary:")
        print(f"  - Date range: {min(daily_weight.index)} to {max(daily_weight.index)} ({len(daily_weight)} days)")
        print(f"  - Avg: {daily_weight.mean():.1f} kg (median {daily_weight.median():.1f} kg)")
        print(f"  - Min: {daily_weight.min():.1f} kg on {daily_weight.idxmin()}")
        print(f"  - Max: {daily_weight.max():.1f} kg on {daily_weight.idxmax()}")
    except Exception:
        pass


def analyze_sleep(export_file: str, username: str, conn, user_id: int):
    """Analyze sleep data, export to CSV and DB."""
    print("  Parsing sleep records...")
    tree = ET.parse(export_file)
    root = tree.getroot()

    sleep_records = []

    for record in root.findall('.//Record'):
        if record.get('type') == 'HKCategoryTypeIdentifierSleepAnalysis':
            try:
                start_date_str = record.get('startDate')
                end_date_str = record.get('endDate')
                sleep_value = record.get('value')
                source_name = record.get('sourceName', 'Unknown')

                if not start_date_str or not end_date_str or not sleep_value:
                    continue

                start_date = datetime.strptime(start_date_str, '%Y-%m-%d %H:%M:%S %z')
                end_date = datetime.strptime(end_date_str, '%Y-%m-%d %H:%M:%S %z')
                duration_minutes = (end_date - start_date).total_seconds() / 60

                sleep_type = 'Unknown'
                if 'InBed' in sleep_value:
                    sleep_type = 'In Bed'
                elif 'AsleepUnspecified' in sleep_value:
                    sleep_type = 'Asleep'
                elif 'AsleepREM' in sleep_value:
                    sleep_type = 'REM Sleep'
                elif 'AsleepCore' in sleep_value:
                    sleep_type = 'Core Sleep'
                elif 'AsleepDeep' in sleep_value:
                    sleep_type = 'Deep Sleep'
                elif 'Awake' in sleep_value:
                    sleep_type = 'Awake'

                sleep_records.append({
                    'date': start_date.date(),
                    'start_time': start_date.time(),
                    'end_time': end_date.time(),
                    'duration_minutes': round(duration_minutes, 1),
                    'duration_hours': round(duration_minutes / 60, 2),
                    'sleep_type': sleep_type,
                    'sleep_value': sleep_value,
                    'source': source_name
                })
            except (ValueError, TypeError):
                continue

    if not sleep_records:
        print("  No sleep data found!")
        return

    print(f"  Found {len(sleep_records)} sleep records")
    df = DataFrame(sleep_records).sort_values('date')

    # CSV
    export_df = df.copy()
    export_df['date'] = export_df['date'].astype(str)
    csv_path = get_output_path(username, 'sleep_data.csv')
    export_df.to_csv(csv_path, index=False)
    print(f"  CSV: {csv_path}")

    # DB (commits independently) - deduplicate by unique constraint keys
    # Keep the last occurrence of each (date, start_time, sleep_type) combination
    df_dedup = df.drop_duplicates(subset=['date', 'start_time', 'sleep_type'], keep='last')
    deduped_records = df_dedup.to_dict('records')
    if len(deduped_records) < len(sleep_records):
        print(f"  Note: Removed {len(sleep_records) - len(deduped_records)} duplicate records for DB insert")
    _upsert_sleep(conn, user_id, deduped_records)

    # Summary
    sleep_only = df[~df['sleep_type'].isin(['Awake', 'In Bed'])]
    daily_sleep = sleep_only.groupby('date')['duration_hours'].sum()

    print(f"\n  Sleep Summary:")
    print(f"  - Records: {len(df)}")
    print(f"  - Date range: {df['date'].min()} to {df['date'].max()}")
    if len(daily_sleep) > 0:
        print(f"  - Avg nightly sleep: {daily_sleep.mean():.1f} hours")

    print(f"\n  Sleep Type Breakdown:")
    for sleep_type in df['sleep_type'].unique():
        records = df[df['sleep_type'] == sleep_type]
        print(f"    {sleep_type}: {len(records)} records, {records['duration_hours'].sum():.1f}h total")


def analyze_workouts(export_file: str, username: str, conn, user_id: int, age=None, max_hr=None):
    """Analyze workout data with HR intensity, export to CSV and DB."""

    # Parse heart rate records
    hr_df = parse_heart_rate_records(export_file)
    has_hr_data = not hr_df.empty

    # Calculate zones
    zones, calculated_max_hr = calculate_heart_rate_zones(age, max_hr)
    if has_hr_data:
        print(f"  Max HR for zones: {calculated_max_hr}")

    # Parse workouts
    print("  Parsing workouts...")
    tree = ET.parse(export_file)
    root = tree.getroot()

    workouts = []

    for workout in root.findall('.//Workout'):
        try:
            activity_type = workout.get('workoutActivityType', 'Unknown')
            duration_str = workout.get('duration')
            duration_unit = workout.get('durationUnit', 'min')
            start_date_str = workout.get('startDate')
            end_date_str = workout.get('endDate')
            source_name = workout.get('sourceName', 'Unknown')

            if not duration_str or not start_date_str:
                continue

            start_date = datetime.strptime(start_date_str, '%Y-%m-%d %H:%M:%S %z')
            end_date = datetime.strptime(end_date_str, '%Y-%m-%d %H:%M:%S %z')

            duration_value = float(duration_str)
            if duration_unit == 'min':
                duration_minutes = duration_value
            elif duration_unit == 'sec':
                duration_minutes = duration_value / 60
            elif duration_unit == 'h':
                duration_minutes = duration_value * 60
            else:
                duration_minutes = duration_value

            calories = 0
            distance_km = 0
            avg_hr_from_stats = None

            for stat in workout.findall('.//WorkoutStatistics'):
                stat_type = stat.get('type', '')
                sum_value = stat.get('sum')
                avg_value = stat.get('average')
                unit = stat.get('unit', '')

                if sum_value:
                    if 'ActiveEnergyBurned' in stat_type:
                        calories = float(sum_value)
                    elif 'DistanceWalkingRunning' in stat_type or 'DistanceCycling' in stat_type:
                        if unit == 'km':
                            distance_km = float(sum_value)
                        elif unit == 'm':
                            distance_km = float(sum_value) / 1000

                if 'HeartRate' in stat_type and avg_value:
                    avg_hr_from_stats = float(avg_value)

            events = extract_workout_events(workout)

            # HR intensity
            hr_stats = {}
            zone_percentages = {}

            if has_hr_data:
                buffer = timedelta(minutes=1)
                workout_hr = hr_df[
                    (hr_df['timestamp'] >= start_date - buffer) &
                    (hr_df['timestamp'] <= end_date + buffer)
                ]

                if not workout_hr.empty:
                    hr_values = workout_hr['heart_rate'].values
                    hr_stats = {
                        'hr_count': len(hr_values),
                        'hr_avg': round(float(workout_hr['heart_rate'].mean()), 1),
                        'hr_max': round(float(workout_hr['heart_rate'].max()), 0),
                        'hr_min': round(float(workout_hr['heart_rate'].min()), 0),
                        'hr_std': round(float(workout_hr['heart_rate'].std()), 1)
                    }

                    zone_time = defaultdict(float)
                    time_per_reading = duration_minutes / len(hr_values) if len(hr_values) > 0 else 0

                    for hr in hr_values:
                        zone = get_zone_from_hr(hr, zones)
                        zone_time[zone] += time_per_reading

                    for zk in ['zone_1', 'zone_2', 'zone_3', 'zone_4', 'zone_5']:
                        zone_percentages[f'{zk}_percent'] = round(
                            (zone_time[zk] / duration_minutes * 100) if duration_minutes > 0 else 0, 1)
                        zone_percentages[f'{zk}_minutes'] = round(zone_time[zk], 1)

            workout_data = {
                'date': start_date.date(),
                'start_time': start_date.time(),
                'end_time': end_date.time(),
                'activity_type': activity_type.replace('HKWorkoutActivityType', ''),
                'duration_minutes': round(duration_minutes, 1),
                'duration_hours': round(duration_minutes / 60, 2),
                'calories': round(calories, 1),
                'distance_km': round(distance_km, 2),
                'source': source_name,
                'workout_events': len(events),
                'has_pauses': any(e['type'] == 'HKWorkoutEventTypePause' for e in events),
            }
            workout_data.update(hr_stats)
            workout_data.update(zone_percentages)
            if avg_hr_from_stats is not None:
                workout_data['hr_avg_apple'] = avg_hr_from_stats

            workouts.append(workout_data)

        except (ValueError, TypeError):
            continue

    if not workouts:
        print("  No workout data found!")
        DataFrame(columns=['date', 'duration_hours']).to_csv(get_output_path(username, 'workout_data.csv'), index=False)
        return

    print(f"  Found {len(workouts)} workouts")
    df = DataFrame(workouts).sort_values('date')

    # CSV
    export_df = df.copy()
    export_df['date'] = export_df['date'].astype(str)
    csv_path = get_output_path(username, 'workout_data.csv')
    export_df.to_csv(csv_path, index=False)
    print(f"  CSV: {csv_path}")

    # DB (commits independently)
    _upsert_workouts(conn, user_id, workouts)

    # Summary
    print(f"\n  Workout Summary:")
    print(f"  - Total: {len(df)}")
    print(f"  - Date range: {df['date'].min()} to {df['date'].max()}")
    print(f"  - Avg duration: {df['duration_minutes'].mean():.1f} min")
    print(f"  - Total time: {df['duration_hours'].sum():.1f} hours")
    print(f"  - Total calories: {df['calories'].sum():.0f} kcal")
    print(f"  - Total distance: {df['distance_km'].sum():.1f} km")

    print(f"\n  Workout Types:")
    for activity, count in df['activity_type'].value_counts().head(10).items():
        avg_dur = df[df['activity_type'] == activity]['duration_minutes'].mean()
        print(f"    {activity}: {count} workouts (avg {avg_dur:.1f} min)")

    # HR intensity summary
    workouts_with_hr = df[df.get('hr_count', 0) > 0] if 'hr_count' in df.columns else DataFrame()

    if len(workouts_with_hr) > 0:
        print(f"\n  HR Intensity Analysis:")
        print(f"  - Workouts with HR: {len(workouts_with_hr)} / {len(df)}")
        print(f"  - Avg HR: {workouts_with_hr['hr_avg'].mean():.1f} bpm")
        print(f"  - Max HR recorded: {workouts_with_hr['hr_max'].max():.0f} bpm")

        print(f"\n  Zone Distribution (avg %):")
        for zk in ['zone_1', 'zone_2', 'zone_3', 'zone_4', 'zone_5']:
            col = f'{zk}_percent'
            if col in workouts_with_hr.columns:
                zi = zones[zk]
                print(f"    {zk.replace('_', ' ').title()} ({zi['name']}, "
                      f"{int(zi['min'])}-{int(zi['max'])} bpm): {workouts_with_hr[col].mean():.1f}%")
    else:
        print("\n  No heart rate data during workouts — intensity analysis skipped.")


# ============================================================
# Main
# ============================================================

def run_all(export_file: str, age=None, max_hr=None):
    """Run all 6 analyses. Single DB connection, each analysis commits independently."""
    username = extract_username(export_file)
    print(f"{'='*60}")
    print(f"  Apple Health Analysis — {username}")
    print(f"  Export file: {export_file}")
    print(f"{'='*60}\n")

    # --- Single DB connection ---
    conn = None
    user_id = None
    try:
        print("DB: connecting...")
        conn = psycopg2.connect(**DB_CONFIG)
        conn.autocommit = False
        print("DB: connected")
        init_db(conn)
        user_id = get_or_create_user(conn, username)
    except Exception as e:
        print(f"DB: FAILED — {e}")
        print("DB: will export CSV only.\n")
        conn = None
        user_id = None

    # --- Run analyses ---
    analyses = [
        ("Steps",      lambda: analyze_steps(export_file, username, conn, user_id)),
        ("Distance",   lambda: analyze_distance(export_file, username, conn, user_id)),
        ("Heart Rate", lambda: analyze_heart_rate(export_file, username, conn, user_id)),
        ("Weight",     lambda: analyze_weight(export_file, username, conn, user_id)),
        ("Sleep",      lambda: analyze_sleep(export_file, username, conn, user_id)),
        ("Workouts",   lambda: analyze_workouts(export_file, username, conn, user_id, age=age, max_hr=max_hr)),
    ]

    results = {}
    for name, func in analyses:
        print(f"\n{'—'*60}")
        print(f"  [{name}]")
        print(f"{'—'*60}")
        try:
            func()
            results[name] = "OK"
        except Exception as e:
            print(f"  ERROR: {e}")
            results[name] = f"FAILED: {e}"

    # --- Close connection ---
    if conn:
        conn.close()
        print("\nDB: connection closed")

    # --- Final report ---
    print(f"\n{'='*60}")
    print("  SUMMARY")
    print(f"{'='*60}")
    print(f"  User:   {username}")
    print(f"  Output: {os.path.join(EXPORT_DATA_DIR, username)}/")
    for name, status in results.items():
        icon = "✓" if status == "OK" else "✗"
        print(f"  {icon} {name}: {status}")
    print(f"{'='*60}\n")


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        print("Usage: python applehealth_extracted.py <firstname_lastname_export.xml> [age] [max_hr]")
        print("  Example: python applehealth_extracted.py john_doe_export.xml 30")
        sys.exit(1)

    export_file = sys.argv[1]
    age = int(sys.argv[2]) if len(sys.argv) > 2 else None
    max_hr = int(sys.argv[3]) if len(sys.argv) > 3 else None

    run_all(export_file, age=age, max_hr=max_hr)