"""Publish a finished proxy to R2 and register the project on the cloud service."""
import json
import os
import urllib.request
from typing import Callable, Optional

# Default multipart part size. Files at or below this go up in a single PutObject.
DEFAULT_PART_SIZE = 64 * 1024 * 1024  # 64 MB


def make_s3_client(account_id: str, access_key_id: str, secret_access_key: str):
    """Build a boto3 S3 client pointed at the account's R2 endpoint."""
    import boto3

    return boto3.client(
        "s3",
        endpoint_url=f"https://{account_id}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name="auto",
    )


def _read_upload_state(state_path: str, key: str) -> Optional[dict]:
    """Return a saved multipart-upload state for this key, or None."""
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, ValueError):
        return None
    if state.get("key") == key and state.get("upload_id"):
        return state
    return None


def _write_upload_state(
    state_path: str, key: str, upload_id: str, parts: list, part_size: int, total: int
) -> None:
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(
            {
                "key": key,
                "upload_id": upload_id,
                "part_size": part_size,
                "total": total,
                "parts": parts,
            },
            f,
        )


def upload_proxy(
    s3,
    bucket: str,
    key: str,
    file_path: str,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    part_size: int = DEFAULT_PART_SIZE,
    state_path: Optional[str] = None,
) -> None:
    """Upload a proxy to R2, resumably, reporting progress.

    Files at or below part_size use a single PutObject. Larger files use a
    multipart upload whose state (upload id + completed part ETags) is persisted
    to state_path (default file_path + ".upload.json"), so an interrupted upload
    resumes instead of restarting. progress_cb, if given, is called with
    (bytes_uploaded, total_bytes).
    """
    total = os.path.getsize(file_path)

    def report(uploaded: int) -> None:
        if progress_cb:
            progress_cb(min(uploaded, total), total)

    if total <= part_size:
        with open(file_path, "rb") as f:
            s3.put_object(Bucket=bucket, Key=key, Body=f, ContentType="video/mp4")
        report(total)
        return

    if state_path is None:
        state_path = file_path + ".upload.json"

    # Resume only if the saved state matches this exact file+chunking. A mismatch
    # (part_size changed across a code update, or the proxy was regenerated) would
    # splice old and new bytes into a silently corrupt object, so discard it.
    state = _read_upload_state(state_path, key)
    if state and state.get("part_size") == part_size and state.get("total") == total:
        upload_id = state["upload_id"]
        done = {p["PartNumber"]: p["ETag"] for p in state["parts"]}
    else:
        if state and state.get("upload_id"):
            try:
                s3.abort_multipart_upload(
                    Bucket=bucket, Key=key, UploadId=state["upload_id"]
                )
            except Exception:
                pass
        resp = s3.create_multipart_upload(
            Bucket=bucket, Key=key, ContentType="video/mp4"
        )
        upload_id = resp["UploadId"]
        done = {}
        _write_upload_state(state_path, key, upload_id, [], part_size, total)

    num_parts = (total + part_size - 1) // part_size
    parts = [{"PartNumber": pn, "ETag": done[pn]} for pn in sorted(done)]
    report(len(done) * part_size)

    with open(file_path, "rb") as f:
        for pn in range(1, num_parts + 1):
            if pn in done:
                continue
            f.seek((pn - 1) * part_size)
            chunk = f.read(part_size)
            resp = s3.upload_part(
                Bucket=bucket, Key=key, PartNumber=pn, UploadId=upload_id, Body=chunk
            )
            done[pn] = resp["ETag"]
            parts.append({"PartNumber": pn, "ETag": resp["ETag"]})
            parts.sort(key=lambda p: p["PartNumber"])
            _write_upload_state(state_path, key, upload_id, parts, part_size, total)
            report((pn - 1) * part_size + len(chunk))

    s3.complete_multipart_upload(
        Bucket=bucket,
        Key=key,
        UploadId=upload_id,
        MultipartUpload={"Parts": parts},
    )
    try:
        os.remove(state_path)
    except OSError:
        pass
    report(total)


def seed_cloud_project(base_url: str, project: dict) -> str:
    """POST the project (and rundown) to the annotation service; return its id."""
    data = json.dumps(project).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/projects",
        data=data,
        # A real User-Agent is required: Cloudflare returns 403 for the default
        # "Python-urllib" agent.
        headers={
            "Content-Type": "application/json",
            "User-Agent": "event-video-cutter/0.1",
        },
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    return body["id"]


def fetch_segments(base_url: str, project_id: str) -> list:
    """GET all annotated segments for a project from the annotation service."""
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/projects/{project_id}/segments",
        headers={"User-Agent": "event-video-cutter/0.1"},
        method="GET",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def delete_cloud_project(base_url: str, project_id: str) -> dict:
    """DELETE a project (D1 rows + R2 proxy) on the annotation service."""
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/projects/{project_id}",
        headers={"User-Agent": "event-video-cutter/0.1"},
        method="DELETE",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def set_cloud_rundown(base_url: str, project_id: str, rundown: list) -> dict:
    """Replace a project's rundown on the annotation service."""
    data = json.dumps({"rundown": rundown}).encode("utf-8")
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/api/projects/{project_id}/rundown",
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "event-video-cutter/0.1",
        },
        method="PUT",
    )
    with urllib.request.urlopen(req) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _request_json(base_url: str, path: str, method: str, payload: Optional[dict] = None) -> dict:
    """Issue a JSON request to the annotation service and return the parsed body.

    A real User-Agent is required: Cloudflare returns 403 for "Python-urllib".
    """
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"User-Agent": "event-video-cutter/0.1"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}{path}", data=data, headers=headers, method=method
    )
    with urllib.request.urlopen(req) as resp:
        body = resp.read().decode("utf-8")
    return json.loads(body) if body else {}


def add_cloud_part(base_url: str, project_id: str, part: dict) -> dict:
    """Register a new part on the annotation service."""
    return _request_json(base_url, f"/api/projects/{project_id}/parts", "POST", part)


def update_cloud_part(base_url: str, project_id: str, part_id: str, fields: dict) -> dict:
    """Update fields of an existing part on the annotation service."""
    return _request_json(
        base_url, f"/api/projects/{project_id}/parts/{part_id}", "PUT", fields
    )


def delete_cloud_part(base_url: str, project_id: str, part_id: str) -> dict:
    """Delete a part (and cascade its segments + R2 proxy) on the annotation service."""
    return _request_json(
        base_url, f"/api/projects/{project_id}/parts/{part_id}", "DELETE"
    )


def set_cloud_parts_order(base_url: str, project_id: str, order: list) -> dict:
    """Replace the part ordering on the annotation service."""
    return _request_json(
        base_url, f"/api/projects/{project_id}/parts", "PUT", {"order": order}
    )


def set_cloud_name(base_url: str, project_id: str, name: str) -> dict:
    """Replace a project's display name on the annotation service."""
    return _request_json(
        base_url, f"/api/projects/{project_id}/name", "PUT", {"name": name}
    )


def update_cloud_segment(
    base_url: str, project_id: str, seg_id: str, fields: dict
) -> dict:
    """Edit an existing segment on the annotation service (in/out, name, etc.)."""
    return _request_json(
        base_url, f"/api/projects/{project_id}/segments/{seg_id}", "PUT", fields
    )


def parse_rundown(text: str) -> list:
    """Parse pasted rundown text into [{no, name}] entries.

    One entry per line as "序號,節目名"; tolerates half/full-width comma or tab.
    A line with no delimiter is treated as a name with an empty number.
    """
    items = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        idx = -1
        for ch in (",", "，", "\t"):
            pos = line.find(ch)
            if pos != -1 and (idx == -1 or pos < idx):
                idx = pos
        if idx == -1:
            no, name = "", line
        else:
            no, name = line[:idx].strip(), line[idx + 1:].strip()
        if name:
            items.append({"no": no, "name": name})
    return items


def annotation_link(base_url: str, project_id: str) -> str:
    """Build the employee-facing annotation URL."""
    return f"{base_url.rstrip('/')}/?p={project_id}"
