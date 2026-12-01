// Stream a project's proxy object from R2 with HTTP Range support.

function parseRange(header, size) {
  const m = /^bytes=(\d*)-(\d*)$/.exec(header || "");
  if (!m) return null;
  const startStr = m[1];
  const endStr = m[2];
  if (startStr === "" && endStr === "") return null;
  if (startStr === "") {
    const suffix = Number(endStr);
    const offset = Math.max(0, size - suffix);
    return { offset, length: size - offset };
  }
  const offset = Number(startStr);
  const end = endStr === "" ? size - 1 : Math.min(Number(endStr), size - 1);
  return { offset, length: end - offset + 1 };
}

export async function serveR2(request, env, key) {
  if (!key) return new Response("proxy not found", { status: 404 });
  const head = await env.BUCKET.head(key);
  if (!head) return new Response("proxy not found", { status: 404 });
  const size = head.size;

  const rangeHeader = request.headers.get("Range");
  const range = rangeHeader ? parseRange(rangeHeader, size) : null;

  const headers = new Headers();
  headers.set("Accept-Ranges", "bytes");
  headers.set("Content-Type", head.httpMetadata?.contentType || "video/mp4");

  if (request.method === "HEAD") {
    headers.set("Content-Length", String(size));
    return new Response(null, { status: 200, headers });
  }

  if (range) {
    const object = await env.BUCKET.get(key, {
      range: { offset: range.offset, length: range.length },
    });
    const end = range.offset + range.length - 1;
    headers.set("Content-Range", `bytes ${range.offset}-${end}/${size}`);
    headers.set("Content-Length", String(range.length));
    return new Response(object.body, { status: 206, headers });
  }

  const object = await env.BUCKET.get(key);
  headers.set("Content-Length", String(size));
  return new Response(object.body, { status: 200, headers });
}
