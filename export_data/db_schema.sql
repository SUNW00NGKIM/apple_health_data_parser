CREATE TABLE IF NOT EXISTS users (
    id          SERIAL PRIMARY KEY,
    username    VARCHAR(255) NOT NULL UNIQUE,
    created_at  TIMESTAMP DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS steps (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date        DATE NOT NULL,
    value       DOUBLE PRECISION NOT NULL,
    UNIQUE (user_id, date)
);

CREATE TABLE IF NOT EXISTS distance (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date        DATE NOT NULL,
    value       DOUBLE PRECISION NOT NULL,
    UNIQUE (user_id, date)
);

CREATE TABLE IF NOT EXISTS heart_rate (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date        DATE NOT NULL,
    value       DOUBLE PRECISION NOT NULL,
    UNIQUE (user_id, date)
);

CREATE TABLE IF NOT EXISTS weight (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date        DATE NOT NULL,
    value       DOUBLE PRECISION NOT NULL,
    UNIQUE (user_id, date)
);

CREATE TABLE IF NOT EXISTS sleep (
    id              SERIAL PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date            DATE NOT NULL,
    start_time      TIME NOT NULL,
    end_time        TIME NOT NULL,
    duration_minutes DOUBLE PRECISION,
    duration_hours  DOUBLE PRECISION,
    sleep_type      VARCHAR(50),
    sleep_value     VARCHAR(255),
    source          VARCHAR(255),
    UNIQUE (user_id, date, start_time, sleep_type)
);

CREATE TABLE IF NOT EXISTS workouts (
    id                  SERIAL PRIMARY KEY,
    user_id             INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    date                DATE NOT NULL,
    start_time          TIME NOT NULL,
    end_time            TIME,
    activity_type       VARCHAR(100),
    duration_minutes    DOUBLE PRECISION,
    duration_hours      DOUBLE PRECISION,
    calories            DOUBLE PRECISION,
    distance_km         DOUBLE PRECISION,
    source              VARCHAR(255),
    workout_events      INTEGER DEFAULT 0,
    has_pauses          BOOLEAN DEFAULT FALSE,
    hr_count            INTEGER,
    hr_avg              DOUBLE PRECISION,
    hr_max              DOUBLE PRECISION,
    hr_min              DOUBLE PRECISION,
    hr_std              DOUBLE PRECISION,
    hr_avg_apple        DOUBLE PRECISION,
    zone_1_percent      DOUBLE PRECISION,
    zone_1_minutes      DOUBLE PRECISION,
    zone_2_percent      DOUBLE PRECISION,
    zone_2_minutes      DOUBLE PRECISION,
    zone_3_percent      DOUBLE PRECISION,
    zone_3_minutes      DOUBLE PRECISION,
    zone_4_percent      DOUBLE PRECISION,
    zone_4_minutes      DOUBLE PRECISION,
    zone_5_percent      DOUBLE PRECISION,
    zone_5_minutes      DOUBLE PRECISION,
    UNIQUE (user_id, date, start_time, activity_type)
);

CREATE INDEX IF NOT EXISTS idx_steps_user_date       ON steps      (user_id, date);
CREATE INDEX IF NOT EXISTS idx_distance_user_date    ON distance   (user_id, date);
CREATE INDEX IF NOT EXISTS idx_heart_rate_user_date  ON heart_rate (user_id, date);
CREATE INDEX IF NOT EXISTS idx_weight_user_date      ON weight     (user_id, date);
CREATE INDEX IF NOT EXISTS idx_sleep_user_date       ON sleep      (user_id, date);
CREATE INDEX IF NOT EXISTS idx_workouts_user_date    ON workouts   (user_id, date);