import { env, SELF } from "cloudflare:test";
import { describe, it, expect } from "vitest";

async function makeProject() {
  const res = await SELF.fetch("https://x/api/projects", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      source_file: "D:/x/clip.mp4",
      fade_seconds: 1.0,
      parts: [{ id: "k0", seq: 0, proxy_key: "k/proxy.mp4", fps: 59.94 }],
      rundown: [{ no: "01", name: "開場" }],
    }),
  });
  expect(res.status).toBe(201);
  return (await res.json()).id;
}

describe("project API", () => {
  it("creates and fetches a project with parts + rundown", async () => {
    const id = await makeProject();
    const res = await SELF.fetch("https://x/api/projects/" + id);
    expect(res.status).toBe(200);
    const body = await res.json();
    expect(body.parts[0].fps).toBeCloseTo(59.94);
    expect(body.rundown[0].name).toBe("開場");
  });

  it("400 when source_file missing", async () => {
    const res = await SELF.fetch("https://x/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fade_seconds: 1.0 }),
    });
    expect(res.status).toBe(400);
  });

  it("404 for unknown project", async () => {
    const res = await SELF.fetch("https://x/api/projects/nope");
    expect(res.status).toBe(404);
  });

  it("lists projects", async () => {
    const id = await makeProject();
    const res = await SELF.fetch("https://x/api/projects");
    expect(res.status).toBe(200);
    const list = await res.json();
    expect(Array.isArray(list)).toBe(true);
    expect(list.some((p) => p.id === id)).toBe(true);
  });

  it("replaces rundown via PUT", async () => {
    const id = await makeProject();
    const put = await SELF.fetch(`https://x/api/projects/${id}/rundown`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ rundown: [{ no: "07", name: "安可" }] }),
    });
    expect(put.status).toBe(200);
    const proj = await (await SELF.fetch(`https://x/api/projects/${id}`)).json();
    expect(proj.rundown).toEqual([{ no: "07", name: "安可" }]);
  });
});

describe("segment API", () => {
  it("creates, lists, and deletes segments", async () => {
    const id = await makeProject();
    const create = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        in_frame: 100,
        out_frame: 300,
        name_source: "rundown",
        program_no: "01",
        program_name: "開場",
        annotator: "Amy",
        part_id: "k0",
      }),
    });
    expect(create.status).toBe(201);
    const segId = (await create.json()).id;

    const list = await SELF.fetch(`https://x/api/projects/${id}/segments`);
    const segs = await list.json();
    expect(segs).toHaveLength(1);
    expect(segs[0].annotator).toBe("Amy");

    const del = await SELF.fetch(
      `https://x/api/projects/${id}/segments/${segId}`,
      { method: "DELETE" }
    );
    expect(del.status).toBe(200);
    const list2 = await SELF.fetch(`https://x/api/projects/${id}/segments`);
    expect(await list2.json()).toHaveLength(0);
  });

  it("400 when out_frame <= in_frame", async () => {
    const id = await makeProject();
    const res = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        in_frame: 300,
        out_frame: 100,
        name_source: "custom",
        custom_name: "x",
      }),
    });
    expect(res.status).toBe(400);
  });

  it("400 when custom name_source lacks custom_name", async () => {
    const id = await makeProject();
    const res = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        in_frame: 1,
        out_frame: 2,
        name_source: "custom",
      }),
    });
    expect(res.status).toBe(400);
  });

  it("accepts a rundown segment with no program_no (program_name suffices)", async () => {
    const id = await makeProject();
    const res = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        in_frame: 10,
        out_frame: 20,
        name_source: "rundown",
        program_no: "",
        program_name: "獨白",
        part_id: "k0",
      }),
    });
    expect(res.status).toBe(201);
  });

  it("edits an existing segment in place via PUT", async () => {
    const id = await makeProject();
    const create = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        in_frame: 100,
        out_frame: 300,
        name_source: "rundown",
        program_no: "01",
        program_name: "開場",
        part_id: "k0",
      }),
    });
    const segId = (await create.json()).id;

    const put = await SELF.fetch(
      `https://x/api/projects/${id}/segments/${segId}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          in_frame: 120,
          out_frame: 280,
          name_source: "custom",
          custom_name: "改名",
          category: "頒獎",
          note: "備註",
        }),
      }
    );
    expect(put.status).toBe(200);

    const segs = await (
      await SELF.fetch(`https://x/api/projects/${id}/segments`)
    ).json();
    expect(segs).toHaveLength(1);
    expect(segs[0].id).toBe(segId);
    expect(segs[0].in_frame).toBe(120);
    expect(segs[0].out_frame).toBe(280);
    expect(segs[0].name_source).toBe("custom");
    expect(segs[0].custom_name).toBe("改名");
    expect(segs[0].category).toBe("頒獎");
  });

  it("404 when editing a missing segment via PUT", async () => {
    const id = await makeProject();
    const put = await SELF.fetch(
      `https://x/api/projects/${id}/segments/nope`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          in_frame: 1,
          out_frame: 2,
          name_source: "custom",
          custom_name: "x",
        }),
      }
    );
    expect(put.status).toBe(404);
  });

  it("400 when PUT body fails validation (out <= in)", async () => {
    const id = await makeProject();
    const create = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        in_frame: 100,
        out_frame: 300,
        name_source: "custom",
        custom_name: "x",
        part_id: "k0",
      }),
    });
    const segId = (await create.json()).id;
    const put = await SELF.fetch(
      `https://x/api/projects/${id}/segments/${segId}`,
      {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          in_frame: 300,
          out_frame: 100,
          name_source: "custom",
          custom_name: "x",
        }),
      }
    );
    expect(put.status).toBe(400);
  });
});

describe("parts API", () => {
  async function makeMultipart() {
    const res = await SELF.fetch("https://x/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_file: "evt",
        fade_seconds: 1.0,
        rundown: [],
        parts: [
          { id: "pA", seq: 0, proxy_key: "k/pA.mp4", fps: 30, source_name: "A" },
          { id: "pB", seq: 1, proxy_key: "k/pB.mp4", fps: 30, source_name: "B" },
        ],
      }),
    });
    return (await res.json()).id;
  }

  it("returns parts on GET and streams a part's proxy", async () => {
    const id = await makeMultipart();
    await env.BUCKET.put("k/pB.mp4", "fake");
    const proj = await (await SELF.fetch(`https://x/api/projects/${id}`)).json();
    expect(proj.parts.map((p) => p.id)).toEqual(["pA", "pB"]);
    const res = await SELF.fetch(`https://x/api/proxy/${id}/pB`);
    expect(res.status).toBe(200);
    await res.arrayBuffer(); // consume R2 body stream (Windows teardown needs it)
  });

  it("adds and deletes a part via API", async () => {
    const id = await makeMultipart();
    const add = await SELF.fetch(`https://x/api/projects/${id}/parts`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ seq: 2, proxy_key: "k/pC.mp4", fps: 30, source_name: "C" }),
    });
    expect(add.status).toBe(201);
    const partC = (await add.json()).id;
    const del = await SELF.fetch(`https://x/api/projects/${id}/parts/${partC}`, {
      method: "DELETE",
    });
    expect(del.status).toBe(200);
    const proj = await (await SELF.fetch(`https://x/api/projects/${id}`)).json();
    expect(proj.parts.map((p) => p.id)).toEqual(["pA", "pB"]);
  });

  it("requires part_id for a multi-part project segment", async () => {
    const id = await makeMultipart();
    const bad = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ in_frame: 1, out_frame: 2, name_source: "custom", custom_name: "x" }),
    });
    expect(bad.status).toBe(400);
    const ok = await SELF.fetch(`https://x/api/projects/${id}/segments`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ in_frame: 1, out_frame: 2, name_source: "custom", custom_name: "x", part_id: "pA" }),
    });
    expect(ok.status).toBe(201);
  });
});

describe("delete project API", () => {
  it("deletes a project, then GET is 404, and a second DELETE is idempotent", async () => {
    const id = await makeProject();

    const del = await SELF.fetch(`https://x/api/projects/${id}`, {
      method: "DELETE",
    });
    expect(del.status).toBe(200);
    expect(await del.json()).toEqual({ deleted: true });

    const get = await SELF.fetch(`https://x/api/projects/${id}`);
    expect(get.status).toBe(404);

    // Idempotent: deleting an already-gone project still returns 200.
    const del2 = await SELF.fetch(`https://x/api/projects/${id}`, {
      method: "DELETE",
    });
    expect(del2.status).toBe(200);
    expect(await del2.json()).toEqual({ deleted: true });
  });

  it("cascades to R2: deletes the proxy object on project delete", async () => {
    const key = "k/proxy.mp4";
    await env.BUCKET.put(key, "fake-proxy-bytes");
    // Use head() to assert presence so we never leave an unconsumed R2 body
    // stream open (an undisposed stream breaks isolated-storage teardown).
    expect(await env.BUCKET.head(key)).not.toBeNull();

    // makeProject() uses proxy_key "k/proxy.mp4".
    const id = await makeProject();
    const del = await SELF.fetch(`https://x/api/projects/${id}`, {
      method: "DELETE",
    });
    expect(del.status).toBe(200);

    expect(await env.BUCKET.head(key)).toBeNull();
  });

  it("stores and updates project name", async () => {
    const res = await SELF.fetch("https://x/api/projects", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        source_file: "D:/x/c.mp4",
        name: "年度晚會",
        parts: [{ id: "k0", seq: 0, proxy_key: "k/p.mp4", fps: 30 }],
      }),
    });
    const id = (await res.json()).id;
    expect((await (await SELF.fetch("https://x/api/projects/" + id)).json()).name).toBe("年度晚會");
    const list = await (await SELF.fetch("https://x/api/projects")).json();
    expect(list.find((p) => p.id === id).name).toBe("年度晚會");

    const put = await SELF.fetch("https://x/api/projects/" + id + "/name", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "期末公演" }),
    });
    expect(put.status).toBe(200);
    expect((await (await SELF.fetch("https://x/api/projects/" + id)).json()).name).toBe("期末公演");

    const blank = await SELF.fetch("https://x/api/projects/" + id + "/name", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "   " }),
    });
    expect(blank.status).toBe(400);
  });
});
