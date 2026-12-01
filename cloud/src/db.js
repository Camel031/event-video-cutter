// D1 query helpers for projects, rundown, and segments.

export async function createProject(env, p) {
  const id = p.id || crypto.randomUUID();
  const now = p.created_at || new Date().toISOString();
  const parts = Array.isArray(p.parts) ? p.parts : [];
  // Legacy projects.fps is NOT NULL; keep it satisfied with the first part's fps.
  const legacyFps = parts.length ? parts[0].fps : (p.fps ?? 0);
  await env.DB.prepare(
    `INSERT INTO projects (id, source_file, name, proxy_key, fps, fade_seconds, status, created_at)
     VALUES (?, ?, ?, NULL, ?, ?, 'annotating', ?)`
  )
    .bind(id, p.source_file ?? null, p.name ?? null, legacyFps, p.fade_seconds ?? 1.0, now)
    .run();

  if (parts.length) {
    const stmt = env.DB.prepare(
      `INSERT INTO parts (id, project_id, seq, proxy_key, fps, source_name)
       VALUES (?, ?, ?, ?, ?, ?)`
    );
    await env.DB.batch(
      parts.map((pt, i) =>
        stmt.bind(
          pt.id || crypto.randomUUID(),
          id,
          pt.seq ?? i,
          pt.proxy_key ?? null,
          pt.fps,
          pt.source_name ?? null
        )
      )
    );
  }

  const rundown = Array.isArray(p.rundown) ? p.rundown : [];
  if (rundown.length) {
    const stmt = env.DB.prepare(
      `INSERT INTO rundown (project_id, seq, no, name) VALUES (?, ?, ?, ?)`
    );
    await env.DB.batch(
      rundown.map((r, i) => stmt.bind(id, i, String(r.no), String(r.name)))
    );
  }
  return id;
}

export async function getProject(env, id) {
  const proj = await env.DB.prepare(
    `SELECT id, source_file, name, fade_seconds, status, created_at FROM projects WHERE id = ?`
  )
    .bind(id)
    .first();
  if (!proj) return null;
  proj.parts = await listParts(env, id);
  const { results } = await env.DB.prepare(
    `SELECT no, name FROM rundown WHERE project_id = ? ORDER BY seq`
  )
    .bind(id)
    .all();
  proj.rundown = results;
  return proj;
}

export async function deleteProject(env, id) {
  const { results } = await env.DB.prepare(
    `SELECT proxy_key FROM parts WHERE project_id = ?`
  )
    .bind(id)
    .all();
  const keys = results.map((r) => r.proxy_key).filter(Boolean);
  await env.DB.batch([
    env.DB.prepare("DELETE FROM segments WHERE project_id = ?").bind(id),
    env.DB.prepare("DELETE FROM rundown WHERE project_id = ?").bind(id),
    env.DB.prepare("DELETE FROM parts WHERE project_id = ?").bind(id),
    env.DB.prepare("DELETE FROM projects WHERE id = ?").bind(id),
  ]);
  return keys;
}

export async function createPart(env, projectId, part) {
  const id = part.id || crypto.randomUUID();
  await env.DB.prepare(
    `INSERT INTO parts (id, project_id, seq, proxy_key, fps, source_name)
     VALUES (?, ?, ?, ?, ?, ?)`
  )
    .bind(id, projectId, part.seq ?? 0, part.proxy_key ?? null, part.fps, part.source_name ?? null)
    .run();
  return id;
}

export async function listParts(env, projectId) {
  const { results } = await env.DB.prepare(
    `SELECT id, seq, proxy_key, fps, source_name FROM parts WHERE project_id = ? ORDER BY seq, id`
  )
    .bind(projectId)
    .all();
  return results;
}

export async function updatePart(env, projectId, partId, fields) {
  const allowed = ["seq", "proxy_key", "fps", "source_name"];
  const cols = Object.keys(fields).filter((k) => allowed.includes(k));
  if (!cols.length) return;
  const setSql = cols.map((c) => `${c} = ?`).join(", ");
  await env.DB.prepare(
    `UPDATE parts SET ${setSql} WHERE id = ? AND project_id = ?`
  )
    .bind(...cols.map((c) => fields[c]), partId, projectId)
    .run();
}

export async function deletePart(env, projectId, partId) {
  const row = await env.DB.prepare(
    `SELECT proxy_key FROM parts WHERE id = ? AND project_id = ?`
  )
    .bind(partId, projectId)
    .first();
  const key = row ? row.proxy_key : null;
  await env.DB.batch([
    env.DB.prepare("DELETE FROM segments WHERE project_id = ? AND part_id = ?").bind(projectId, partId),
    env.DB.prepare("DELETE FROM parts WHERE id = ? AND project_id = ?").bind(partId, projectId),
  ]);
  return key;
}

export async function setPartsOrder(env, projectId, order) {
  const stmt = env.DB.prepare("UPDATE parts SET seq = ? WHERE id = ? AND project_id = ?");
  await env.DB.batch(order.map((o) => stmt.bind(o.seq, o.id, projectId)));
}

export async function listProjects(env) {
  const { results } = await env.DB.prepare(
    `SELECT id, source_file, name, proxy_key, fps, fade_seconds, status, created_at
     FROM projects ORDER BY created_at DESC, id DESC`
  ).all();
  return results;
}

export async function setName(env, projectId, name) {
  await env.DB.prepare("UPDATE projects SET name = ? WHERE id = ?")
    .bind(name, projectId)
    .run();
}

export async function replaceRundown(env, projectId, rundown) {
  await env.DB.prepare("DELETE FROM rundown WHERE project_id = ?")
    .bind(projectId)
    .run();
  const items = Array.isArray(rundown) ? rundown : [];
  if (items.length) {
    const stmt = env.DB.prepare(
      "INSERT INTO rundown (project_id, seq, no, name) VALUES (?, ?, ?, ?)"
    );
    await env.DB.batch(
      items.map((r, i) => stmt.bind(projectId, i, String(r.no), String(r.name)))
    );
  }
}

export async function listSegments(env, projectId) {
  const { results } = await env.DB.prepare(
    `SELECT * FROM segments WHERE project_id = ? ORDER BY in_frame`
  )
    .bind(projectId)
    .all();
  return results;
}

export async function createSegment(env, projectId, s) {
  const id = crypto.randomUUID();
  const now = new Date().toISOString();
  await env.DB.prepare(
    `INSERT INTO segments
       (id, project_id, part_id, in_frame, out_frame, name_source,
        program_no, program_name, custom_name, annotator, category, note, created_at)
     VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
  )
    .bind(
      id,
      projectId,
      s.part_id ?? null,
      s.in_frame,
      s.out_frame,
      s.name_source,
      s.program_no ?? null,
      s.program_name ?? null,
      s.custom_name ?? null,
      s.annotator ?? null,
      s.category ?? null,
      s.note ?? null,
      now
    )
    .run();
  return id;
}

export async function updateSegment(env, projectId, segId, s) {
  const res = await env.DB.prepare(
    `UPDATE segments
       SET in_frame = ?, out_frame = ?, name_source = ?,
           program_no = ?, program_name = ?, custom_name = ?,
           category = ?, note = ?
     WHERE id = ? AND project_id = ?`
  )
    .bind(
      s.in_frame,
      s.out_frame,
      s.name_source,
      s.program_no ?? null,
      s.program_name ?? null,
      s.custom_name ?? null,
      s.category ?? null,
      s.note ?? null,
      segId,
      projectId
    )
    .run();
  return res.meta.changes > 0;
}

export async function deleteSegment(env, projectId, segId) {
  const res = await env.DB.prepare(
    `DELETE FROM segments WHERE id = ? AND project_id = ?`
  )
    .bind(segId, projectId)
    .run();
  return res.meta.changes > 0;
}
