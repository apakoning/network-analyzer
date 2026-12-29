-- Heartbeats are replaceable session liveness, not a permanent event stream.
-- Existing raw heartbeat events remain append-only; seed their latest state.
CREATE TABLE session_liveness (
 session_id INTEGER PRIMARY KEY REFERENCES sessions(id),
 last_utc TEXT NOT NULL,
 last_boottime_ns INTEGER NOT NULL CHECK(last_boottime_ns >= 0),
 heartbeat_count INTEGER NOT NULL CHECK(heartbeat_count > 0)
);
CREATE INDEX health_events_session_kind ON health_events(session_id,kind,id);
INSERT INTO session_liveness (session_id,last_utc,last_boottime_ns,heartbeat_count)
 SELECT h.session_id,h.time_utc,h.boottime_ns,counts.total
 FROM health_events h
 JOIN (
  SELECT session_id,MAX(id) AS latest_id,COUNT(*) AS total
  FROM health_events WHERE kind='heartbeat' GROUP BY session_id
 ) counts ON h.id=counts.latest_id;
