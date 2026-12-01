CREATE TABLE parts (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  proxy_key TEXT,
  fps REAL NOT NULL,
  source_name TEXT
);

CREATE INDEX idx_parts_project ON parts(project_id);

ALTER TABLE segments ADD COLUMN part_id TEXT;
