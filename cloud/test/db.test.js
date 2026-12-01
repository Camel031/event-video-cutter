import { env } from "cloudflare:test";
import { describe, it, expect } from "vitest";
import {
  createProject,
  getProject,
  listProjects,
  replaceRundown,
  listSegments,
  createSegment,
  deleteSegment,
  updateSegment,
  deleteProject,
  createPart,
  listParts,
  updatePart,
  deletePart,
  setPartsOrder,
} from "../src/db.js";

describe("project + rundown", () => {
  it("creates a project with parts + rundown and reads it back", async () => {
    const id = await createProject(env, {
      source_file: "D:/x/clip.mp4",
      fade_seconds: 1.0,
      parts: [{ id: "p0", seq: 0, proxy_key: "p1/p0.mp4", fps: 59.94 }],
      rundown: [
        { no: "01", name: "開場" },
        { no: "02", name: "頒獎" },
      ],
    });
    expect(id).toBeTruthy();
    const proj = await getProject(env, id);
    expect(proj.source_file).toBe("D:/x/clip.mp4");
    expect(proj.parts[0].fps).toBeCloseTo(59.94);
    expect(proj.rundown).toHaveLength(2);
    expect(proj.rundown[0]).toEqual({ no: "01", name: "開場" });
  });

  it("returns null for unknown project", async () => {
    expect(await getProject(env, "nope")).toBeNull();
  });

  it("lists projects newest first", async () => {
    await createProject(env, { id: "lp-a", source_file: "a.mp4", fps: 30, created_at: "2026-01-01", rundown: [] });
    await createProject(env, { id: "lp-b", source_file: "b.mp4", fps: 30, created_at: "2026-02-01", rundown: [] });
    const list = await listProjects(env);
    const ids = list.map((p) => p.id);
    expect(ids).toContain("lp-a");
    expect(ids).toContain("lp-b");
    expect(ids.indexOf("lp-b")).toBeLessThan(ids.indexOf("lp-a"));
  });

  it("replaces a project's rundown", async () => {
    const id = await createProject(env, {
      source_file: "r.mp4", fps: 30,
      rundown: [{ no: "01", name: "舊" }],
    });
    await replaceRundown(env, id, [
      { no: "01", name: "開場" },
      { no: "02", name: "頒獎" },
    ]);
    const proj = await getProject(env, id);
    expect(proj.rundown).toEqual([
      { no: "01", name: "開場" },
      { no: "02", name: "頒獎" },
    ]);
    await replaceRundown(env, id, []);
    expect((await getProject(env, id)).rundown).toEqual([]);
  });
});

describe("segments", () => {
  it("creates, lists ordered by in_frame, and deletes", async () => {
    const pid = await createProject(env, {
      source_file: "a.mp4",
      fps: 30,
      rundown: [],
    });
    const s2 = await createSegment(env, pid, {
      in_frame: 500,
      out_frame: 800,
      name_source: "custom",
      custom_name: "彩蛋",
    });
    await createSegment(env, pid, {
      in_frame: 100,
      out_frame: 300,
      name_source: "rundown",
      program_no: "01",
      program_name: "開場",
    });
    const segs = await listSegments(env, pid);
    expect(segs).toHaveLength(2);
    expect(segs[0].in_frame).toBe(100);
    expect(segs[1].in_frame).toBe(500);
    expect(segs[0].program_name).toBe("開場");

    expect(await deleteSegment(env, pid, s2)).toBe(true);
    expect(await listSegments(env, pid)).toHaveLength(1);
    expect(await deleteSegment(env, pid, "missing")).toBe(false);
  });

  it("updates an existing segment in place, keeping its id", async () => {
    const pid = await createProject(env, { source_file: "u.mp4", fps: 30, rundown: [] });
    const sid = await createSegment(env, pid, {
      in_frame: 100,
      out_frame: 300,
      name_source: "rundown",
      program_no: "01",
      program_name: "開場",
    });
    const ok = await updateSegment(env, pid, sid, {
      in_frame: 120,
      out_frame: 280,
      name_source: "custom",
      program_no: null,
      program_name: null,
      custom_name: "改名",
      category: "頒獎",
      note: "備註",
    });
    expect(ok).toBe(true);
    const segs = await listSegments(env, pid);
    expect(segs).toHaveLength(1);
    expect(segs[0].id).toBe(sid);
    expect(segs[0].in_frame).toBe(120);
    expect(segs[0].out_frame).toBe(280);
    expect(segs[0].name_source).toBe("custom");
    expect(segs[0].custom_name).toBe("改名");
    expect(segs[0].program_name).toBeNull();
    expect(segs[0].category).toBe("頒獎");
    expect(segs[0].note).toBe("備註");
  });

  it("returns false when updating a missing segment", async () => {
    const pid = await createProject(env, { source_file: "u2.mp4", fps: 30, rundown: [] });
    const ok = await updateSegment(env, pid, "missing", {
      in_frame: 1,
      out_frame: 2,
      name_source: "custom",
      custom_name: "x",
    });
    expect(ok).toBe(false);
  });
});

describe("deleteProject", () => {
  it("cascades segments + rundown + parts + project and returns all part keys", async () => {
    const id = await createProject(env, {
      source_file: "del.mp4",
      fade_seconds: 1.0,
      parts: [
        { id: "d1", seq: 0, proxy_key: "del/d1.mp4", fps: 30 },
        { id: "d2", seq: 1, proxy_key: "del/d2.mp4", fps: 30 },
      ],
      rundown: [{ no: "01", name: "開場" }],
    });
    await createSegment(env, id, {
      in_frame: 100, out_frame: 300, name_source: "custom", custom_name: "片段一",
      part_id: "d1",
    });

    const keys = await deleteProject(env, id);
    expect(new Set(keys)).toEqual(new Set(["del/d1.mp4", "del/d2.mp4"]));

    expect(await getProject(env, id)).toBeNull();
    expect(await listSegments(env, id)).toHaveLength(0);
    expect((await listProjects(env)).some((p) => p.id === id)).toBe(false);

    // A second delete on a missing project returns an empty key list.
    expect(await deleteProject(env, id)).toEqual([]);
  });
});

describe("parts", () => {
  it("adds, updates, reorders and cascade-deletes parts", async () => {
    const id = await createProject(env, { source_file: "e", rundown: [], parts: [] });
    const pid1 = await createPart(env, id, { seq: 0, proxy_key: "k/1.mp4", fps: 30, source_name: "a" });
    const pid2 = await createPart(env, id, { seq: 1, proxy_key: "k/2.mp4", fps: 30, source_name: "b" });
    expect((await listParts(env, id)).length).toBe(2);

    await updatePart(env, id, pid1, { proxy_key: "k/1b.mp4" });
    expect((await listParts(env, id))[0].proxy_key).toBe("k/1b.mp4");

    await setPartsOrder(env, id, [{ id: pid2, seq: 0 }, { id: pid1, seq: 1 }]);
    expect((await listParts(env, id)).map((p) => p.id)).toEqual([pid2, pid1]);

    await createSegment(env, id, {
      in_frame: 1, out_frame: 2, name_source: "custom", custom_name: "x", part_id: pid1,
    });
    const key = await deletePart(env, id, pid1);
    expect(key).toBe("k/1b.mp4");
    expect((await listParts(env, id)).map((p) => p.id)).toEqual([pid2]);
    expect(await listSegments(env, id)).toHaveLength(0);
  });
});
