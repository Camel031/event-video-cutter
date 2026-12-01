CREATE TABLE projects (
  id TEXT PRIMARY KEY,
  source_file TEXT NOT NULL,
  proxy_key TEXT,
  fps REAL NOT NULL,
  fade_seconds REAL NOT NULL DEFAULT 1.0,
  status TEXT NOT NULL DEFAULT 'annotating',
  created_at TEXT NOT NULL
);

CREATE TABLE rundown (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  project_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  no TEXT NOT NULL,
  name TEXT NOT NULL
);

CREATE TABLE segments (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  in_frame INTEGER NOT NULL,
  out_frame INTEGER NOT NULL,
  name_source TEXT NOT NULL,
  program_no TEXT,
  program_name TEXT,
  custom_name TEXT,
  annotator TEXT,
  category TEXT,
  note TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX idx_rundown_project ON rundown(project_id);
CREATE INDEX idx_segments_project ON segments(project_id);
