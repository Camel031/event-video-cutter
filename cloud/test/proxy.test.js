import { env } from "cloudflare:test";
import { describe, it, expect, beforeAll } from "vitest";
import { serveR2 } from "../src/proxy.js";

const BODY = new Uint8Array(1000).map((_, i) => i % 256);
const KEY = "pk/proxy.mp4";

describe("serveR2", () => {
  beforeAll(async () => {
    await env.BUCKET.put(KEY, BODY);
  });

  it("serves the whole object with 200 and Accept-Ranges", async () => {
    const res = await serveR2(new Request("https://x/api/proxy/p/k"), env, KEY);
    expect(res.status).toBe(200);
    expect(res.headers.get("Accept-Ranges")).toBe("bytes");
    expect(res.headers.get("Content-Length")).toBe("1000");
    const buf = new Uint8Array(await res.arrayBuffer());
    expect(buf.length).toBe(1000);
  });

  it("serves a byte range with 206 and Content-Range", async () => {
    const req = new Request("https://x/api/proxy/p/k", {
      headers: { Range: "bytes=100-199" },
    });
    const res = await serveR2(req, env, KEY);
    expect(res.status).toBe(206);
    expect(res.headers.get("Content-Range")).toBe("bytes 100-199/1000");
    expect(res.headers.get("Content-Length")).toBe("100");
    const buf = new Uint8Array(await res.arrayBuffer());
    expect(buf.length).toBe(100);
    expect(buf[0]).toBe(100);
  });

  it("404 when key is missing or absent", async () => {
    expect((await serveR2(new Request("https://x"), env, null)).status).toBe(404);
    expect((await serveR2(new Request("https://x"), env, "nope/x.mp4")).status).toBe(404);
  });
});
