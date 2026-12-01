# Event Video Cutter

活動影片切段系統

Tools for turning a long, locked-off recording of a live event (a school show, a concert, a company party) into one video per act. Marking where each act starts and ends is the slow part, so that step runs on a small web page that a whole crew can use at the same time from their own browsers. The cutting, grading and rendering run on the operator's PC through DaVinci Resolve. I wrote it for a production crew handling multi-hour stage recordings; the web pages are in Traditional Chinese.

![Annotation page with four marked segments and a new in/out range](docs/images/annotator.png)

The screenshot is the annotation page running locally under `wrangler dev`, with a generated test pattern as the proxy video and made-up names.

## How it works

```mermaid
flowchart LR
  subgraph PC["Operator PC"]
    SRC[(Source recording)] -->|ffmpeg: 720p proxy,<br/>frame number burned in| PROXY[Proxy MP4]
    CONSOLE["Operator console<br/>(FastAPI, 127.0.0.1)"]
    RESOLVE["DaVinci Resolve Studio<br/>(scripting API)"]
    CONSOLE --> RESOLVE
    RESOLVE -->|render, then ffmpeg<br/>audio fade and loudness| OUT[(One file per act)]
  end
  subgraph CF["Cloudflare"]
    R2[(R2: proxy videos)]
    WORKER["Worker + static page"]
    D1[(D1: projects, rundown,<br/>segments)]
    WORKER --- D1
    WORKER -->|range requests| R2
  end
  CREW["Crew browsers"] -->|watch proxy,<br/>mark in/out| WORKER
  PROXY -->|S3 API upload| R2
  CONSOLE -->|register project| WORKER
  WORKER -->|pull segments| CONSOLE
```

One project goes through these steps:

1. The operator creates a project in the console from one or more source files (a recording split across several camera files is handled as parts).
2. The console transcodes each part to a 720p H.264 proxy (8-bit 4:2:0, faststart, frame number and timecode burned in) and uploads it to R2.
3. The console registers the project with the Worker and gives out a link. Crew members open it, scrub the proxy, set in and out points with the keyboard (`I`/`O`, `J`/`K`/`L`, arrow keys for single frames), and name each segment from the show's rundown or with a custom name. The list updates live for everyone.
4. The operator pulls the segments back and starts a batch. The console builds one Resolve timeline with every segment, copies the grade from a reference clip to each one, takes each segment's transform (framing) from the reference-timeline clip of the same source file so camera moves between files can be leveled separately, adds a Fusion fade in and out, and queues the renders. As each render finishes, an ffmpeg pass applies the audio fade and, if enabled, a compressor and two-pass loudnorm (default target -14 LUFS), so the CPU audio work overlaps the GPU renders. A failed segment doesn't stop the batch, an interrupted batch resumes where it stopped, and the results table shows OK or FAIL per segment.
5. Output files are named from the rundown (number and act name), cleaned for the file system and de-duplicated.

Code layout:

- `src/event_video_cutter/`: the operator side. `api.py` is the console (FastAPI), `proxy_transcode.py` and `parallel_proxy.py` build proxies, `cloud_publish.py` talks to R2 and the Worker, `batch_process.py`, `segment_pipeline.py` and `resolve_ops.py` run the Resolve batch, `store.py` keeps projects in SQLite, `auth.py` handles console logins.
- `src/event_video_cutter/console/`: console pages (desktop, mobile, login).
- `scripts/repair_rsv.py`: rebuilds a playable MP4 from a Sony XAVC `.RSV` file (the unfinalized recording a camera leaves when it loses power), using a finished clip from the same camera as the template. Run `verify` on the reference clip first; see the docstring.
- `cloud/`: the annotation service. A Cloudflare Worker with static assets, D1 for data, R2 for proxies (`src/`), the annotation page (`public/index.html`), and D1 migrations.

## Requirements

- Windows PC with DaVinci Resolve Studio (external scripting enabled) for batch output. Proxy creation and annotation work without Resolve.
- Python 3.10+ (64-bit CPython from python.org, so Resolve's `fusionscript.dll` loads).
- ffmpeg and ffprobe on PATH. NVENC is used for proxies if you set `PROXY_VIDEO_CODEC=h264_nvenc`.
- Node.js and a Cloudflare account with R2 enabled. The free tier was enough for my use.

## Setup

### Annotation service (Cloudflare)

```bash
cd cloud
npm install
npx wrangler d1 create event-video-cutter        # put the printed database_id in wrangler.toml
npx wrangler r2 bucket create event-video-cutter-proxy
npx wrangler d1 migrations apply event-video-cutter --remote
npx wrangler deploy
```

The deploy prints the Worker URL, for example `https://event-video-cutter-annotate.<your-subdomain>.workers.dev`. Annotation links have the form `<worker URL>/?p=<project id>`.

To run it locally instead, use `npx wrangler d1 migrations apply event-video-cutter --local` and `npx wrangler dev`; local D1 and R2 live under `cloud/.wrangler/`.

### Operator console

```powershell
py -m pip install fastapi "uvicorn[standard]" boto3
copy r2_secret.local.ps1.example r2_secret.local.ps1          # R2 access key and secret
copy console_secret.local.ps1.example console_secret.local.ps1  # session signing secret
.\user.cmd add <username>                                     # create a console login
```

Edit `start_console.ps1` to set your Worker URL, Cloudflare account ID, bucket name and (optionally) a Resolve render preset name, then run it:

```powershell
.\start_console.ps1
```

The console listens on http://127.0.0.1:8088. The two `*.local.ps1` files are gitignored. Without a session secret the console refuses every request; for local development you can set `CONSOLE_ALLOW_OPEN=1` to run it without a login.

Before a batch, Resolve must be open with a real project loaded, and the first clip on the current timeline must carry the grade you want copied to every segment.

To reach the console from another device, see [docs/remote-access.md](docs/remote-access.md) (Cloudflare Tunnel with Access in front).

## Tests

```bash
py -m pip install pytest httpx
py -m pytest -q          # 239 pass; 7 tests that need Resolve or a real source file are skipped
cd cloud && npm test     # 30 Worker tests in the local workerd runtime
```

## Limitations

- The annotation Worker has no login. Anyone with a project link can read and edit that project's segments, and the API allows CORS from any origin. Project IDs are random UUIDs, so links act as the access control. Put Cloudflare Access in front of the Worker if that isn't enough.
- Batch output depends on DaVinci Resolve Studio's scripting API and has only been used on Windows.
- Parallel chunked proxy encoding (`PROXY_PARALLEL_WORKERS` > 1) stalled on 4:2:2 10-bit HEVC sources in my tests, so the default is single-pass.
- Console and annotation pages are in Traditional Chinese only.

## License

MIT, see [LICENSE](LICENSE).
