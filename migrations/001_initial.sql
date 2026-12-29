CREATE TABLE meta (key TEXT PRIMARY KEY, value INTEGER NOT NULL);
INSERT INTO meta VALUES ('revision',0);
CREATE TABLE sources (
 id INTEGER PRIMARY KEY, host TEXT NOT NULL, collector TEXT NOT NULL,
 UNIQUE(host,collector)
);
CREATE TABLE sessions (
 id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
 boot_id TEXT NOT NULL, started_utc TEXT NOT NULL, started_boottime_ns INTEGER NOT NULL,
 software_version TEXT NOT NULL, config_json TEXT NOT NULL
);
CREATE TABLE health_events (
 id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES sessions(id),
 time_utc TEXT NOT NULL, boottime_ns INTEGER NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('heartbeat','shutdown','gap','router_baseline')),
 details_json TEXT NOT NULL
);
CREATE TABLE collection_windows (
 id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES sessions(id),
 started_utc TEXT NOT NULL, started_boottime_ns INTEGER NOT NULL
);
CREATE TABLE probes (
 id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL REFERENCES sessions(id),
 window_id INTEGER REFERENCES collection_windows(id), target TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('baseline','router_baseline')),
 started_utc TEXT NOT NULL, ended_utc TEXT NOT NULL,
 started_boottime_ns INTEGER NOT NULL, ended_boottime_ns INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('success','no_reply','execution_timeout','execution_error','parse_error')),
 sent INTEGER CHECK(sent >= 0), received INTEGER CHECK(received >= 0 AND received <= sent),
 reported_loss REAL CHECK(reported_loss BETWEEN 0 AND 100),
 rtt_ms REAL CHECK(rtt_ms >= 0), rtt_relation TEXT CHECK(rtt_relation IN ('=','<')),
 exit_code INTEGER, raw_output TEXT NOT NULL, command_json TEXT NOT NULL,
 CHECK ((sent IS NULL) = (received IS NULL)),
 CHECK (status != 'execution_timeout' OR (sent IS NULL AND received IS NULL AND reported_loss IS NULL))
);
CREATE TABLE speedtests (
 id INTEGER PRIMARY KEY, window_id INTEGER NOT NULL UNIQUE REFERENCES collection_windows(id),
 started_utc TEXT NOT NULL, ended_utc TEXT NOT NULL,
 started_boottime_ns INTEGER NOT NULL, ended_boottime_ns INTEGER NOT NULL,
 status TEXT NOT NULL CHECK(status IN ('success','execution_timeout','execution_error','parse_error','skipped')),
 ping_ms REAL, download_mbps REAL, upload_mbps REAL,
 raw_output TEXT NOT NULL, command_json TEXT NOT NULL
);
CREATE TABLE imports (
 id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
 sha256 TEXT NOT NULL, filename TEXT NOT NULL, timezone TEXT NOT NULL,
 imported_utc TEXT NOT NULL, original_bytes BLOB NOT NULL,
 UNIQUE(source_id,sha256)
);
CREATE TABLE measurements (
 id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
 session_id INTEGER REFERENCES sessions(id), window_id INTEGER UNIQUE REFERENCES collection_windows(id),
 time_utc TEXT, time_key TEXT NOT NULL, original_time TEXT NOT NULL,
 time_status TEXT NOT NULL CHECK(time_status IN ('utc','resolved','resolved_by_order','ambiguous','nonexistent','invalid','order_conflict')),
 timezone TEXT NOT NULL, fingerprint TEXT NOT NULL, values_json TEXT NOT NULL,
 raw_fields_json TEXT NOT NULL, created_utc TEXT NOT NULL
);
CREATE INDEX measurement_match ON measurements(source_id,fingerprint);
CREATE INDEX measurement_time ON measurements(source_id,time_key);
CREATE TABLE measurement_state (
 measurement_id INTEGER PRIMARY KEY REFERENCES measurements(id),
 state TEXT NOT NULL CHECK(state IN ('active','pending','excluded'))
);
CREATE TABLE import_rows (
 import_id INTEGER NOT NULL REFERENCES imports(id), row_number INTEGER NOT NULL,
 measurement_id INTEGER NOT NULL REFERENCES measurements(id), original_fields_json TEXT NOT NULL,
 PRIMARY KEY(import_id,row_number)
);
CREATE TABLE conflicts (
 id INTEGER PRIMARY KEY, source_id INTEGER NOT NULL REFERENCES sources(id),
 time_key TEXT NOT NULL, reason TEXT NOT NULL, resolved INTEGER NOT NULL DEFAULT 0 CHECK(resolved IN (0,1)),
 UNIQUE(source_id,time_key)
);
CREATE TABLE conflict_members (
 conflict_id INTEGER NOT NULL REFERENCES conflicts(id),
 measurement_id INTEGER NOT NULL REFERENCES measurements(id),
 PRIMARY KEY(conflict_id,measurement_id)
);
CREATE TABLE decisions (
 id INTEGER PRIMARY KEY, conflict_id INTEGER NOT NULL REFERENCES conflicts(id),
 time_utc TEXT NOT NULL, actor TEXT NOT NULL, reason TEXT NOT NULL,
 before_json TEXT NOT NULL, after_json TEXT NOT NULL, reverses_id INTEGER REFERENCES decisions(id)
);
