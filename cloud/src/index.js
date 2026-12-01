import {
  createProject,
  getProject,
  listProjects,
  replaceRundown,
  listSegments,
  createSegment,
  updateSegment,
  deleteSegment,
  deleteProject,
  createPart,
  listParts,
  updatePart,
  deletePart,
  setPartsOrder,
  setName,
} from "./db.js";
import { serveR2 } from "./proxy.js";

const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type",
};

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", ...CORS },
  });
}

function validateSegment(s) {
  if (!Number.isInteger(s.in_frame) || !Number.isInteger(s.out_frame)) {
    return "in_frame and out_frame must be integers";
  }
  if (s.out_frame <= s.in_frame) {
    return "out_frame must be greater than in_frame";
  }
  if (s.name_source !== "rundown" && s.name_source !== "custom") {
    return "name_source must be 'rundown' or 'custom'";
  }
  if (s.name_source === "custom" && !s.custom_name) {
    return "custom_name is required when name_source is custom";
  }
  if (s.name_source === "rundown" && !s.program_name) {
    return "program_name is required when name_source is rundown";
  }
  return null;
}

export default {
  async fetch(request, env) {
    if (request.method === "OPTIONS") {
      return new Response(null, { status: 204, headers: CORS });
    }
    const url = new URL(request.url);
    const path = url.pathname;
    let m;
    try {
      if (path === "/api/projects" && request.method === "GET") {
        return json(await listProjects(env));
      }

      if (path === "/api/projects" && request.method === "POST") {
        const body = await request.json();
        if (!body.source_file) {
          return json({ error: "source_file is required" }, 400);
        }
        const id = await createProject(env, body);
        return json({ id }, 201);
      }

      if (
        (m = path.match(/^\/api\/projects\/([^/]+)\/rundown$/)) &&
        request.method === "PUT"
      ) {
        const body = await request.json();
        await replaceRundown(env, m[1], body.rundown || []);
        return json({ ok: true });
      }

      if (
        (m = path.match(/^\/api\/projects\/([^/]+)\/name$/)) &&
        request.method === "PUT"
      ) {
        const body = await request.json();
        const name = (body.name || "").trim();
        if (!name) return json({ error: "name must not be empty" }, 400);
        await setName(env, m[1], name);
        return json({ ok: true });
      }

      if ((m = path.match(/^\/api\/projects\/([^/]+)\/parts$/))) {
        if (request.method === "POST") {
          const id = await createPart(env, m[1], await request.json());
          return json({ id }, 201);
        }
        if (request.method === "PUT") {
          const body = await request.json();
          await setPartsOrder(env, m[1], body.order || []);
          return json({ ok: true });
        }
      }

      if ((m = path.match(/^\/api\/projects\/([^/]+)\/parts\/([^/]+)$/))) {
        if (request.method === "PUT") {
          await updatePart(env, m[1], m[2], await request.json());
          return json({ ok: true });
        }
        if (request.method === "DELETE") {
          const key = await deletePart(env, m[1], m[2]);
          if (key) await env.BUCKET.delete(key);
          return json({ deleted: true });
        }
      }

      if ((m = path.match(/^\/api\/projects\/([^/]+)$/))) {
        if (request.method === "GET") {
          const proj = await getProject(env, m[1]);
          return proj ? json(proj) : json({ error: "project not found" }, 404);
        }
        if (request.method === "DELETE") {
          // Delete R2 objects first: if it fails the request errors with the
          // D1 rows intact (recoverable), rather than orphaning the objects.
          const parts = await listParts(env, m[1]);
          for (const p of parts) {
            if (p.proxy_key) await env.BUCKET.delete(p.proxy_key);
          }
          await deleteProject(env, m[1]);
          return json({ deleted: true });
        }
      }

      if ((m = path.match(/^\/api\/projects\/([^/]+)\/segments$/))) {
        if (request.method === "GET") {
          return json(await listSegments(env, m[1]));
        }
        if (request.method === "POST") {
          const s = await request.json();
          const err = validateSegment(s);
          if (err) return json({ error: err }, 400);
          const parts = await listParts(env, m[1]);
          if (parts.length && !s.part_id) {
            return json({ error: "part_id is required for a multi-part project" }, 400);
          }
          const id = await createSegment(env, m[1], s);
          return json({ id }, 201);
        }
      }

      if ((m = path.match(/^\/api\/projects\/([^/]+)\/segments\/([^/]+)$/))) {
        if (request.method === "PUT") {
          const s = await request.json();
          const err = validateSegment(s);
          if (err) return json({ error: err }, 400);
          const ok = await updateSegment(env, m[1], m[2], s);
          return ok
            ? json({ ok: true })
            : json({ error: "segment not found" }, 404);
        }
        if (request.method === "DELETE") {
          const ok = await deleteSegment(env, m[1], m[2]);
          return ok
            ? json({ deleted: true })
            : json({ error: "segment not found" }, 404);
        }
      }

      if (
        (m = path.match(/^\/api\/proxy\/([^/]+)(?:\/([^/]+))?$/)) &&
        (request.method === "GET" || request.method === "HEAD")
      ) {
        const parts = await listParts(env, m[1]);
        const part = m[2] ? parts.find((p) => p.id === m[2]) : parts[0];
        return serveR2(request, env, part ? part.proxy_key : null);
      }

      if (path.startsWith("/api/")) {
        return json({ error: "not found" }, 404);
      }

      return env.ASSETS.fetch(request);
    } catch (e) {
      return json({ error: String(e) }, 500);
    }
  },
};
