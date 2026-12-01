"""FastAPI operator console: project management and transcode triggering."""
import json
import logging
import os
import threading
import time
import urllib.error
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from event_video_cutter import auth as _auth
from event_video_cutter.store import Store

logger = logging.getLogger("event_video_cutter.console")


class AudioConfig(BaseModel):
    enabled: bool = False
    target_lufs: float = Field(default=-14.0, ge=-24.0, le=-9.0)
    threshold_db: float = Field(default=-18.0, ge=-60.0, le=0.0)
    ratio: float = Field(default=3.0, ge=1.0, le=20.0)


class CreateProjectRequest(BaseModel):
    source_file: str = ""
    sources: list[str] = []
    fade_seconds: float = 1.0
    rundown: str = ""
    audio: AudioConfig | None = None
    output_dir: str = ""


class RundownRequest(BaseModel):
    rundown: str = ""


class AddPartRequest(BaseModel):
    source_file: str


class ReorderRequest(BaseModel):
    order: list[str]


class RenameRequest(BaseModel):
    name: str


class OutputDirRequest(BaseModel):
    output_dir: str = ""


class SegmentEditRequest(BaseModel):
    in_frame: int
    out_frame: int
    name_source: str
    program_no: str | None = None
    program_name: str | None = None
    custom_name: str | None = None
    category: str | None = None
    note: str | None = None


class ProcessRequest(BaseModel):
    # Empty -> render everything / retry failures (the default re-output). A
    # non-empty list re-renders exactly those segment ids (selective re-output).
    segment_ids: list[str] = []


class LoginRequest(BaseModel):
    username: str
    password: str


def effective_output_dir(project, default_dir: str) -> str:
    """Resolve a project's output dir: the explicit per-project setting if any, else
    an '輸出' folder next to the source media, else the global default."""
    if project.output_dir:
        return project.output_dir
    parts = getattr(project, "parts", None) or []
    if parts and parts[0].get("source_file"):
        return os.path.join(os.path.dirname(parts[0]["source_file"]), "輸出")
    return default_dir


def _transcode_error_detail(exc: Exception) -> str:
    """Concise, operator-facing reason for a failed transcode.

    Prefer a subprocess's captured stderr (ffprobe/ffmpeg's own message, e.g.
    "No such file or directory") over the bare Python exception text, then fall
    back to the exception string. Returns the last non-empty line, capped so it
    fits a console cell rather than dumping a whole traceback into the UI.
    """
    stderr = getattr(exc, "stderr", None)
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    text = (stderr or "").strip() or str(exc).strip() or exc.__class__.__name__
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return (lines[-1] if lines else text)[:300]


def create_app(db_path: str = "event_video_cutter.sqlite") -> FastAPI:
    app = FastAPI(title="Event Video Cutter 剪輯系統")
    store = Store(db_path)

    # A console crash mid-render leaves a project stuck in "processing" with no worker
    # thread (process state lives in app.state and is lost on restart). Demote any such
    # orphan to process_error on startup so it stops showing a phantom "輸出中…", and
    # becomes re-triggerable -- a re-trigger resumes from the renders already on disk.
    for _proj in store.list_projects():
        if _proj.status == "processing":
            store.update_project(_proj.id, status="process_error")
        # Same for a transcode cut short: the part stays "transcoding" forever and the
        # transcode endpoint only picks created/error parts, so demote it to error.
        for _pt in _proj.parts:
            if _pt["status"] == "transcoding":
                store.update_part(
                    _proj.id, _pt["part_id"], status="error", progress=0,
                    error="transcode interrupted (console restarted); re-run transcode",
                )

    # --- login / session gate ---------------------------------------------------
    # The console is reachable over the public tunnel, so every request must carry
    # a valid signed-session cookie. Login is only ACTIVE when a session secret is
    # configured; with none set the gate is open (and a loud warning is logged) so
    # local dev / tests are unaffected. Production sets CONSOLE_SESSION_SECRET.
    COOKIE = "evc_session"
    OPEN_PATHS = {"/login", "/api/login", "/api/health"}
    app.state.session_secret = os.environ.get("CONSOLE_SESSION_SECRET", "")
    app.state.session_ttl = int(os.environ.get("CONSOLE_SESSION_TTL", "604800"))
    app.state.cookie_secure = os.environ.get("CONSOLE_COOKIE_SECURE", "1") != "0"
    app.state.allow_open = os.environ.get("CONSOLE_ALLOW_OPEN") == "1"
    app.state.login_fail_delay = 0.5
    app.state.login_attempts = {}  # client ip -> [failure epoch, ...]
    app.state.login_attempts_global = []  # all failures (header-independent cap)
    if not app.state.session_secret:
        if app.state.allow_open:
            logger.warning(
                "CONSOLE_SESSION_SECRET not set and CONSOLE_ALLOW_OPEN=1 -- console is "
                "running WITHOUT login (dev only)."
            )
        else:
            logger.warning(
                "CONSOLE_SESSION_SECRET not set -- console refuses all requests (503) "
                "until set. Use start_console.ps1, or CONSOLE_ALLOW_OPEN=1 for dev."
            )

    _RL_MAX, _RL_WINDOW, _RL_GLOBAL_MAX = 5, 900, 20

    def _client_ip(request: Request) -> str:
        # Behind cloudflared the only real client identity is the CF header; the
        # socket peer is always localhost.
        cf = request.headers.get("cf-connecting-ip")
        if cf:
            return cf.strip()
        xff = request.headers.get("x-forwarded-for")
        if xff:
            return xff.split(",")[0].strip()
        return request.client.host if request.client else "?"

    def _login_locked(ip: str) -> bool:
        now = time.time()
        fails = [t for t in app.state.login_attempts.get(ip, []) if now - t < _RL_WINDOW]
        app.state.login_attempts[ip] = fails
        return len(fails) >= _RL_MAX

    @app.middleware("http")
    async def _auth_gate(request: Request, call_next):
        secret = app.state.session_secret
        path = request.url.path
        if not secret:
            # No secret configured: fail CLOSED (login cannot work, so refuse rather
            # than expose an unauthenticated console). /api/health stays reachable.
            # An explicit CONSOLE_ALLOW_OPEN=1 opt-out keeps it open for local dev.
            if app.state.allow_open or path == "/api/health":
                return await call_next(request)
            return JSONResponse({"detail": "login not configured"}, status_code=503)
        if path in OPEN_PATHS:
            return await call_next(request)
        user = _auth.verify_session(secret, request.cookies.get(COOKIE, ""))
        if user is None:
            if path.startswith("/api/"):
                return JSONResponse({"detail": "unauthenticated"}, status_code=401)
            return RedirectResponse("/login", status_code=302)
        request.state.user = user
        return await call_next(request)

    def _project_dict(p) -> dict:
        """Serialise a project, surfacing part-derived status/progress pre-publish."""
        d = p.__dict__.copy()
        # Part-derived status/progress only while in the pre-publish phase; once
        # published/processing the project-level status is authoritative.
        if p.status in ("created", "transcoding", "proxy_ready", "error"):
            d["status"] = store.project_status(p)
            d["progress"] = (
                round(sum(pt.get("progress", 0) for pt in p.parts) / len(p.parts))
                if p.parts else 0
            )
        prog = getattr(app.state, "process_progress", {}).get(p.id)
        if prog is not None:
            d["process_progress"] = prog
        err = getattr(app.state, "publish_errors", {}).get(p.id)
        if err:
            d["publish_error_detail"] = err
        return d

    def _busy(project) -> bool:
        """True while a background job is mid-flight on this project.

        Part add/delete/reorder is refused while busy so a worker that captured a
        parts snapshot cannot have parts pulled out from under it (which would
        orphan a proxy or diverge the cloud).
        """
        return project.status in ("publishing", "processing") or any(
            pt["status"] == "transcoding" for pt in project.parts
        )

    @app.post("/api/projects")
    def create_project(req: CreateProjectRequest):
        from event_video_cutter.cloud_publish import parse_rundown

        sources = req.sources or ([req.source_file] if req.source_file else [])
        if not sources:
            raise HTTPException(
                status_code=400, detail="at least one source file is required"
            )
        missing = [s for s in sources if not app.state.source_exists(s)]
        if missing:
            raise HTTPException(
                status_code=400, detail=f"source file not found: {missing[0]}"
            )
        audio = req.audio.model_dump() if req.audio else None
        p = store.create_project_multi(
            sources, req.fade_seconds, parse_rundown(req.rundown), audio=audio
        )
        if req.output_dir.strip():
            store.update_project(p.id, output_dir=req.output_dir.strip())
            p = store.get_project(p.id)
        return _project_dict(p)

    @app.get("/api/projects")
    def list_projects():
        return [_project_dict(p) for p in store.list_projects()]

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: int):
        try:
            return _project_dict(store.get_project(project_id))
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")

    @app.post("/api/projects/{project_id}/transcode")
    def transcode(project_id: int):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if project.status in ("publishing", "processing"):
            raise HTTPException(status_code=409, detail="project is busy")
        # Allow transcoding created/error parts at any other time, including
        # parts added to an already-published project.
        todo = [pt for pt in project.parts if pt["status"] in ("created", "error")]
        if not todo:
            raise HTTPException(status_code=409, detail="nothing to transcode")

        def worker():
            for pt in todo:
                pid = pt["part_id"]
                store.update_part(project_id, pid, status="transcoding", progress=0)
                proxy_path = pt["source_file"].rsplit(".", 1)[0] + f"_{pid}_proxy.mp4"
                try:
                    fps = app.state.probe_fps(pt["source_file"])
                    app.state.run_proxy(
                        app.state.ffmpeg,
                        pt["source_file"],
                        proxy_path,
                        video_codec=app.state.proxy_codec,
                        ffprobe=app.state.ffprobe,
                        progress_cb=lambda v, _pid=pid: store.update_part(
                            project_id, _pid, progress=v
                        ),
                        parallel_workers=app.state.proxy_workers,
                        chunk_min_seconds=app.state.proxy_chunk_min,
                    )
                    store.update_part(
                        project_id, pid, status="proxy_ready",
                        proxy_path=proxy_path, fps=fps, progress=100,
                    )
                except Exception as e:
                    logger.exception(
                        "transcode failed for project %s part %s", project_id, pid
                    )
                    store.update_part(
                        project_id, pid, status="error",
                        error=_transcode_error_detail(e),
                    )

        threading.Thread(target=worker, daemon=True).start()
        return {"status": "transcoding"}

    @app.get("/api/config")
    def get_config():
        return {"cloud_base_url": app.state.cloud_base_url}

    def _cloud_part(pt, annotate_id):
        key = f"{annotate_id}/{pt['part_id']}.mp4"
        source_name = pt["source_file"].replace("\\", "/").rsplit("/", 1)[-1]
        return key, {
            "id": pt["part_id"],
            "seq": pt["seq"],
            "proxy_key": key,
            "fps": pt["fps"],
            "source_name": source_name,
        }

    @app.post("/api/projects/{project_id}/publish")
    def publish(project_id: int):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        # A project already live on the cloud takes the incremental path: only
        # newly-added, ready-but-unpublished parts are uploaded and registered.
        # Otherwise it is a first (or retried) full publish of every part.
        post_publish = project.status in (
            "published", "done", "process_partial", "process_error"
        )
        if post_publish:
            to_publish = [
                pt for pt in project.parts
                if pt["status"] == "proxy_ready" and not pt.get("published")
            ]
            if not to_publish:
                raise HTTPException(
                    status_code=409, detail="no new parts ready to publish"
                )
            annotate_id = project.annotate_id
            incremental = True
            reused = False
        else:
            if store.project_status(project) != "proxy_ready" or not project.parts:
                raise HTTPException(
                    status_code=409, detail="not all parts are proxy_ready"
                )
            to_publish = list(project.parts)
            # A retried full publish reuses an existing id, which can collide with a
            # stale cloud copy left by an earlier failed seed (re-INSERT -> 500).
            # Flag it so the worker clears the cloud side before re-seeding.
            reused = bool(project.annotate_id)
            annotate_id = project.annotate_id or app.state.gen_annotate_id()
            incremental = False
        prev_status = project.status
        app.state.publish_errors.pop(project_id, None)
        store.update_project(
            project_id, status="publishing", annotate_id=annotate_id, progress=0
        )

        def _proxy_size(path):
            try:
                return os.path.getsize(path)
            except OSError:
                return 0

        def worker():
            try:
                if reused:
                    # Clear any stale cloud copy under this reused id first, so the
                    # re-seed cannot collide on the primary key (HTTP 500) -- the
                    # cause of a publish stuck in publish_error. Best-effort: a fresh
                    # id has nothing to delete, and the cloud delete is idempotent.
                    try:
                        app.state.delete_cloud(annotate_id)
                    except Exception:
                        logger.exception(
                            "pre-seed cloud cleanup failed for %s", project_id
                        )
                # Report overall upload progress across all parts so the console
                # progress bar moves during the (potentially multi-GB) upload.
                total_bytes = sum(_proxy_size(pt["proxy_path"]) for pt in to_publish)
                uploaded_before = 0
                cloud_parts = []
                for pt in to_publish:
                    key, cp = _cloud_part(pt, annotate_id)

                    def up_cb(up, _tot, _base=uploaded_before):
                        if total_bytes:
                            store.update_project(
                                project_id,
                                progress=int((_base + up) / total_bytes * 100),
                            )

                    app.state.upload_proxy(key, pt["proxy_path"], progress_cb=up_cb)
                    uploaded_before += _proxy_size(pt["proxy_path"])
                    cloud_parts.append(cp)
                    if incremental:
                        # Register and mark each part as it lands, so a mid-loop
                        # failure leaves finished parts published (retry skips
                        # them instead of re-registering duplicates on the cloud).
                        app.state.add_cloud_part(annotate_id, cp)
                        store.update_part(project_id, pt["part_id"], published=True)
                if not incremental:
                    app.state.seed_project(
                        {
                            "id": annotate_id,
                            "source_file": project.source_file,
                            "name": project.name,
                            "fade_seconds": project.fade_seconds,
                            "rundown": project.rundown,
                            "parts": cloud_parts,
                        }
                    )
                    for pt in to_publish:
                        store.update_part(project_id, pt["part_id"], published=True)
                store.update_project(project_id, status="published", progress=100)
            except Exception as e:
                logger.exception("publish failed for project %s", project_id)
                # Surface the failure to the console: an incremental failure
                # reverts to the prior status, which alone gives the operator
                # no feedback that anything went wrong.
                app.state.publish_errors[project_id] = str(e) or type(e).__name__
                # An incremental failure leaves the project still published.
                store.update_project(
                    project_id,
                    status=prev_status if incremental else "publish_error",
                )

        threading.Thread(target=worker, daemon=True).start()
        return {"status": "publishing", "annotate_id": annotate_id}

    @app.get("/api/projects/{project_id}/results")
    def get_results(project_id: int):
        return app.state.process_results.get(project_id, [])

    @app.get("/api/projects/{project_id}/annotations")
    def get_annotations(project_id: int):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if not project.annotate_id:
            raise HTTPException(status_code=409, detail="project not published")
        segs = app.state.fetch_segments(project.annotate_id)
        annotators = sorted({s.get("annotator") for s in segs if s.get("annotator")})
        # The rendered output is stale once the current annotations no longer
        # match the segment set that produced it (an in/out, part or name edit).
        stale = (
            project.status in ("done", "process_partial")
            and app.state.segment_signature(segs) != (project.output_signature or "")
        )
        return {
            "count": len(segs),
            "annotators": annotators,
            "segments": segs,
            "output_stale": stale,
        }

    @app.put("/api/projects/{project_id}/segments/{segment_id}")
    def edit_segment(project_id: int, segment_id: str, req: SegmentEditRequest):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if not project.annotate_id:
            raise HTTPException(status_code=409, detail="project not published")
        # Validate up front so the operator gets a clear 400 mirroring the
        # cloud's own checks, instead of a 502 wrapping the worker's rejection.
        if req.out_frame <= req.in_frame:
            raise HTTPException(
                status_code=400, detail="out_frame must be greater than in_frame"
            )
        if req.name_source not in ("rundown", "custom"):
            raise HTTPException(
                status_code=400, detail="name_source must be 'rundown' or 'custom'"
            )
        if req.name_source == "custom" and not (req.custom_name or "").strip():
            raise HTTPException(
                status_code=400,
                detail="custom_name is required when name_source is custom",
            )
        if req.name_source == "rundown" and not (req.program_name or "").strip():
            raise HTTPException(
                status_code=400,
                detail="program_name is required when name_source is rundown",
            )
        try:
            app.state.update_segment(project.annotate_id, segment_id, req.model_dump())
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise HTTPException(status_code=404, detail="segment not found")
            logger.exception(
                "cloud segment edit failed %s/%s", project_id, segment_id
            )
            raise HTTPException(status_code=502, detail="cloud segment edit failed")
        except Exception:
            logger.exception(
                "cloud segment edit failed %s/%s", project_id, segment_id
            )
            raise HTTPException(status_code=502, detail="cloud segment edit failed")
        return {"ok": True}

    @app.post("/api/projects/{project_id}/process")
    def process(project_id: int, req: ProcessRequest | None = None):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        retryable = ("published", "done", "process_partial", "process_error")
        if project.status not in retryable or not project.annotate_id:
            raise HTTPException(status_code=409, detail="project not published")
        # Optional operator-chosen subset to re-render; None -> full / retry path.
        selected_ids = list(req.segment_ids) if req and req.segment_ids else None
        out_dir = effective_output_dir(project, app.state.output_dir)
        # Pre-flight checks so the operator gets an immediate, clear reason
        # rather than a job that silently ends in process_error.
        try:
            os.makedirs(out_dir, exist_ok=True)
        except Exception as e:
            raise HTTPException(status_code=409, detail=f"output directory not usable: {e}")
        try:
            app.state.check_free_space(out_dir, app.state.min_free_gb)
        except Exception as e:
            raise HTTPException(status_code=409, detail=f"insufficient disk space: {e}")
        try:
            app.state.get_reference(app.state.connect_resolve())
        except Exception as e:
            raise HTTPException(
                status_code=409,
                detail=f"Resolve not reachable or no graded timeline open: {e}",
            )
        store.update_project(project_id, status="processing")

        def worker():
            try:
                segments = app.state.fetch_segments(project.annotate_id)
                if not segments:
                    raise RuntimeError("no segments to process")
                handles = app.state.connect_resolve()
                reference = app.state.get_reference(handles)
                part_sources = {pt["part_id"]: pt["source_file"] for pt in project.parts}
                part_seq = {pt["part_id"]: pt["seq"] for pt in project.parts}
                fps = (
                    float(project.parts[0]["fps"])
                    if project.parts and project.parts[0].get("fps")
                    else 30.0
                )
                prior = app.state.process_results.get(project_id) or []
                failed = {r["name"] for r in prior if not r["ok"]}
                if selected_ids:
                    # Explicit operator selection wins over the edited/failed logic:
                    # render exactly those segments (with their latest in/out),
                    # whatever their prior state. Map ids -> output names using the
                    # same plan_outputs the renderer will, so the names line up.
                    name_by_id = {
                        s.get("id"): n
                        for s, n in app.state.plan_outputs(segments, part_seq=part_seq)
                    }
                    only = {name_by_id[sid] for sid in selected_ids if sid in name_by_id}
                    if not only:
                        raise RuntimeError("none of the selected segments exist")
                else:
                    # The retry-the-failures path keys on output NAME, which is only a
                    # stable identifier when the segment set is unchanged. If any in/out,
                    # part or name was edited since the last render (signature differs),
                    # that keying is unsafe AND edits to already-rendered segments would
                    # be skipped -- so force a full re-render. Only do the cheap partial
                    # retry when the segments still match the stored signature.
                    edited = (
                        app.state.segment_signature(segments)
                        != (project.output_signature or "")
                    )
                    only = None if edited else (failed or None)

                def progress_cb(done, total):
                    app.state.process_progress[project_id] = {"done": done, "total": total}

                fresh = app.state.batch_process(
                    handles=handles,
                    reference_item=reference,
                    segments=segments,
                    out_dir=out_dir,
                    fade_seconds=project.fade_seconds,
                    part_sources=part_sources,
                    part_seq=part_seq,
                    audio=project.audio,
                    fps=fps,
                    preset_name=app.state.render_preset,
                    only_names=only,
                    progress_cb=progress_cb,
                )
                # Partial render (selection or failed-retry): keep prior results for
                # segments we did not touch, replace the ones we re-rendered (by name).
                if only is not None:
                    rerendered = {r["name"] for r in fresh}
                    results = [r for r in prior if r["name"] not in rerendered] + fresh
                else:
                    results = fresh
                app.state.process_results[project_id] = results
                ok = all(r["ok"] for r in results)
                update = {"status": "done" if ok else "process_partial"}
                # Only a FULL re-render reconciles the on-disk output with the current
                # annotations, so only then refresh the signature (which clears the
                # stale hint). A selective / failed-only retry leaves it untouched, so
                # the hint persists until a full re-output.
                if only is None:
                    update["output_signature"] = app.state.segment_signature(segments)
                store.update_project(project_id, **update)
            except Exception:
                logger.exception("process failed for project %s", project_id)
                store.update_project(project_id, status="process_error")

        threading.Thread(target=worker, daemon=True).start()
        return {"status": "processing"}

    @app.put("/api/projects/{project_id}/rundown")
    def set_rundown(project_id: int, req: RundownRequest):
        from event_video_cutter.cloud_publish import parse_rundown

        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        items = parse_rundown(req.rundown)
        store.update_project(project_id, rundown=json.dumps(items))
        if project.annotate_id and app.state.cloud_base_url:
            try:
                app.state.set_rundown(project.annotate_id, items)
            except Exception:
                logger.exception("cloud rundown update failed for %s", project_id)
        return {"rundown": items}

    @app.put("/api/projects/{project_id}/audio")
    def set_audio(project_id: int, req: AudioConfig):
        try:
            store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        cfg = req.model_dump()
        store.set_audio(project_id, cfg)
        return {"audio": cfg}

    @app.put("/api/projects/{project_id}/output_dir")
    def set_output_dir(project_id: int, req: OutputDirRequest):
        try:
            store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        out = req.output_dir.strip()
        store.update_project(project_id, output_dir=out)
        return {"output_dir": out}

    @app.get("/api/list_dir")
    def list_dir(path: str = ""):
        """List sub-directories for the in-browser folder picker (empty path -> drives)."""
        return app.state.list_dir(path)

    @app.put("/api/projects/{project_id}/name")
    def rename_project(project_id: int, req: RenameRequest):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        name = req.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="name must not be empty")
        store.update_project(project_id, name=name)
        if project.annotate_id and app.state.cloud_base_url:
            try:
                app.state.set_cloud_name(project.annotate_id, name)
            except Exception:
                logger.exception("cloud rename failed for %s", project_id)
        return {"name": name}

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: int):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if project.annotate_id and app.state.cloud_base_url:
            try:
                app.state.delete_cloud(project.annotate_id)
            except Exception:
                logger.exception("cloud delete failed for %s", project_id)
        store.delete_project(project_id)
        return {"deleted": True}

    @app.post("/api/projects/{project_id}/parts")
    def add_part(project_id: int, req: AddPartRequest):
        source = (req.source_file or "").strip()
        if not source:
            raise HTTPException(
                status_code=400, detail="source_file must be a non-empty path"
            )
        if not app.state.source_exists(source):
            raise HTTPException(
                status_code=400, detail=f"source file not found: {source}"
            )
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if _busy(project):
            raise HTTPException(
                status_code=409, detail="project is busy; wait for the current job"
            )
        pid = store.add_part(project_id, source)
        return {"part_id": pid}

    @app.delete("/api/projects/{project_id}/parts/{part_id}")
    def delete_part(project_id: int, part_id: str):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if _busy(project):
            raise HTTPException(
                status_code=409, detail="project is busy; wait for the current job"
            )
        # Delete on the cloud first; only remove locally if that succeeds, so a
        # cloud outage cannot orphan the R2 proxy / leave the two stores diverged.
        # A 404 means the cloud copy is already gone, which is fine to proceed on.
        if project.annotate_id and app.state.cloud_base_url:
            try:
                app.state.delete_cloud_part(project.annotate_id, part_id)
            except urllib.error.HTTPError as e:
                if e.code != 404:
                    logger.exception(
                        "cloud part delete failed %s/%s", project_id, part_id
                    )
                    raise HTTPException(
                        status_code=502,
                        detail="cloud part delete failed; part not deleted locally",
                    )
            except Exception:
                logger.exception(
                    "cloud part delete failed %s/%s", project_id, part_id
                )
                raise HTTPException(
                    status_code=502,
                    detail="cloud part delete failed; part not deleted locally",
                )
        store.delete_part(project_id, part_id)
        return {"deleted": True}

    @app.put("/api/projects/{project_id}/parts")
    def reorder_parts(project_id: int, req: ReorderRequest):
        try:
            project = store.get_project(project_id)
        except KeyError:
            raise HTTPException(status_code=404, detail="project not found")
        if _busy(project):
            raise HTTPException(
                status_code=409, detail="project is busy; wait for the current job"
            )
        existing = [pt["part_id"] for pt in project.parts]
        if sorted(req.order) != sorted(existing):
            raise HTTPException(
                status_code=400,
                detail="order must list every existing part exactly once",
            )
        # Sync the cloud first; only commit the local order if that succeeds, so
        # the two stores cannot diverge on a cloud failure.
        if project.annotate_id and app.state.cloud_base_url:
            try:
                app.state.set_cloud_parts_order(
                    project.annotate_id,
                    [{"id": pid, "seq": i} for i, pid in enumerate(req.order)],
                )
            except Exception:
                logger.exception("cloud reorder failed %s", project_id)
                raise HTTPException(
                    status_code=502, detail="cloud reorder failed; order unchanged"
                )
        try:
            store.set_parts_order(project_id, req.order)
        except ValueError:
            # The part set changed between validation and commit (e.g. a part was
            # added/deleted concurrently). Surface it instead of a 500.
            raise HTTPException(
                status_code=409, detail="parts changed during reorder; reload and retry"
            )
        return {"ok": True}

    index = Path(__file__).parent / "console" / "index.html"
    mobile = Path(__file__).parent / "console" / "mobile.html"
    login_page = Path(__file__).parent / "console" / "login.html"

    @app.get("/")
    def home():
        return FileResponse(str(index))

    @app.get("/m")
    def home_mobile():
        return FileResponse(str(mobile))

    @app.get("/login")
    def login_view():
        return FileResponse(str(login_page))

    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.post("/api/login")
    def login(req: LoginRequest, request: Request, response: Response):
        ip = _client_ip(request)
        now = time.time()
        # Header-independent global cap: the per-IP key is the client-supplied
        # CF-Connecting-IP, which an off-tunnel attacker could rotate, so also cap
        # total failures across all keys to bound distributed brute force.
        gfails = [t for t in app.state.login_attempts_global if now - t < _RL_WINDOW]
        app.state.login_attempts_global = gfails
        if _login_locked(ip) or len(gfails) >= _RL_GLOBAL_MAX:
            raise HTTPException(
                status_code=429, detail="嘗試過多,請稍後再試",
                headers={"Retry-After": str(_RL_WINDOW)},
            )
        rec = store.get_user(req.username)
        if rec is None or not _auth.verify_password(req.password, rec):
            app.state.login_attempts.setdefault(ip, []).append(now)
            app.state.login_attempts_global.append(now)
            if app.state.login_fail_delay:
                time.sleep(app.state.login_fail_delay)
            raise HTTPException(status_code=401, detail="帳號或密碼錯誤")
        app.state.login_attempts.pop(ip, None)
        token = _auth.sign_session(
            app.state.session_secret, req.username, app.state.session_ttl
        )
        response.set_cookie(
            COOKIE, token, max_age=app.state.session_ttl, httponly=True,
            secure=app.state.cookie_secure, samesite="lax", path="/",
        )
        return {"ok": True, "username": req.username}

    @app.post("/api/logout")
    def logout(response: Response):
        response.delete_cookie(COOKIE, path="/")
        return {"ok": True}

    @app.get("/api/me")
    def me(request: Request):
        return {"username": getattr(request.state, "user", None)}

    import secrets

    from event_video_cutter import config as _config
    from event_video_cutter import cloud_publish as _cp
    from event_video_cutter.proxy_transcode import run_proxy as _run_proxy
    from event_video_cutter.proxy_transcode import probe_video_info as _probe

    app.state.store = store
    app.state.run_proxy = _run_proxy
    # Injected so tests can stub it; production checks the real filesystem. Used
    # to reject a source path that does not exist at project-create / add-part
    # time, instead of accepting it and failing deep in ffprobe later.
    app.state.source_exists = os.path.isfile
    app.state.ffmpeg = _config.FFMPEG
    app.state.proxy_codec = _config.PROXY_VIDEO_CODEC
    app.state.proxy_workers = _config.PROXY_PARALLEL_WORKERS
    app.state.proxy_chunk_min = _config.PROXY_CHUNK_MIN_SECONDS

    app.state.cloud_base_url = _config.CLOUD_BASE_URL
    app.state.gen_annotate_id = lambda: secrets.token_urlsafe(8)
    app.state.probe_fps = lambda path: _probe(_config.FFPROBE, path)["fps"]

    def _real_upload(key, path, progress_cb=None):
        s3 = _cp.make_s3_client(
            _config.R2_ACCOUNT_ID,
            _config.R2_ACCESS_KEY_ID,
            _config.R2_SECRET_ACCESS_KEY,
        )
        _cp.upload_proxy(s3, _config.R2_BUCKET, key, path, progress_cb=progress_cb)

    app.state.upload_proxy = _real_upload
    app.state.seed_project = lambda project: _cp.seed_cloud_project(
        _config.CLOUD_BASE_URL, project
    )
    app.state.ffprobe = _config.FFPROBE
    app.state.delete_cloud = lambda aid: _cp.delete_cloud_project(
        _config.CLOUD_BASE_URL, aid
    )
    app.state.set_rundown = lambda aid, items: _cp.set_cloud_rundown(
        _config.CLOUD_BASE_URL, aid, items
    )
    app.state.set_cloud_name = lambda aid, name: _cp.set_cloud_name(
        _config.CLOUD_BASE_URL, aid, name
    )
    app.state.update_segment = lambda aid, seg_id, fields: _cp.update_cloud_segment(
        _config.CLOUD_BASE_URL, aid, seg_id, fields
    )
    app.state.add_cloud_part = lambda aid, part: _cp.add_cloud_part(
        _config.CLOUD_BASE_URL, aid, part
    )
    app.state.delete_cloud_part = lambda aid, pid: _cp.delete_cloud_part(
        _config.CLOUD_BASE_URL, aid, pid
    )
    app.state.set_cloud_parts_order = lambda aid, order: _cp.set_cloud_parts_order(
        _config.CLOUD_BASE_URL, aid, order
    )

    from event_video_cutter import batch_process as _bp
    from event_video_cutter import resolve_ops as _rops
    from event_video_cutter import ffmpeg_fade as _ff
    from event_video_cutter import audio_post as _ap
    from event_video_cutter.resolve_client import connect as _connect
    from event_video_cutter.resolve_ops import get_timeline_video_items as _items

    app.state.process_results = {}
    app.state.process_progress = {}
    app.state.publish_errors = {}
    app.state.output_dir = _config.OUTPUT_DIR
    app.state.min_free_gb = _config.MIN_FREE_GB
    app.state.render_preset = _config.RENDER_PRESET
    app.state.check_free_space = _bp.check_free_space
    app.state.segment_signature = _bp.segment_signature
    app.state.plan_outputs = _bp.plan_outputs
    app.state.fetch_segments = lambda aid: _cp.fetch_segments(
        _config.CLOUD_BASE_URL, aid
    )

    def _audio_fn(job, out_dir, fade_seconds, audio):
        """Per-segment AV mux: copy Resolve's preset video, take audio from the original
        source (ch1/ch2 -> stereo) + fade (+ optional loudnorm), write final, drop the raw."""
        raw = job["output"]
        final = os.path.join(out_dir, f"{job['name']}.mp4")
        duration = _ff.probe_duration(_config.FFPROBE, raw)
        fps = job.get("fps") or 30.0
        in_sec = job.get("in_frame", 0) / fps
        _ap.run_av(
            _config.FFMPEG, raw, job["src"], final, in_sec, duration, fade_seconds, audio or {}
        )
        try:
            os.remove(raw)
        except OSError:
            pass
        return final

    def _batch_pipeline(**kwargs):
        return _bp.batch_process_v2(resolve_ops=_rops, audio_fn=_audio_fn, **kwargs)

    app.state.batch_process = _batch_pipeline
    app.state.connect_resolve = _connect

    from event_video_cutter import dir_picker as _dir_picker
    app.state.list_dir = _dir_picker.list_dir

    def _get_reference(handles):
        # The operator opens a timeline whose first clip carries the fixed grade.
        timeline = handles.project.GetCurrentTimeline()
        if timeline is None:
            raise RuntimeError("No current timeline open in Resolve")
        items = _items(timeline)
        if not items:
            raise RuntimeError("Current timeline has no clips to grade from")
        return items[0]

    app.state.get_reference = _get_reference
    return app
