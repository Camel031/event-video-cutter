# Using the console remotely (Cloudflare Tunnel + Access)

This lets you watch and control the operator console from a phone or another computer without opening a firewall port.

```
your browser ──HTTPS──> Cloudflare edge (Access login)
                           │  outbound-only connection made by cloudflared
                           ▼
   cloudflared on the PC ──> http://127.0.0.1:8088 (console)
                               └─> Resolve, ffmpeg, local media
```

- The console stays on the PC that has Resolve and the media, listening on `127.0.0.1:8088` only.
- `cloudflared` runs on the same PC and maps `https://console.<your domain>` to `http://localhost:8088` over an outbound connection.
- Cloudflare Access sits in front of that hostname, so unauthenticated requests stop at Cloudflare. The console's own login is a second layer.
- The console pages use relative `/api` paths, so they work under the tunnel hostname unchanged. Segment previews and annotation links point at the public annotation Worker.

## Prerequisites

1. A domain (zone) on Cloudflare. A `workers.dev` subdomain is not enough, because Access applications and named tunnel hostnames need your own zone. The free plan works.
2. `cloudflared` installed on the PC.
3. The console running (`start_console.ps1`).

## One-time setup

Replace `console.example.com` with your hostname.

```powershell
winget install --id Cloudflare.cloudflared
cloudflared tunnel login                                   # pick your domain in the browser
cloudflared tunnel create video-console                    # creates a UUID and <UUID>.json credentials
cloudflared tunnel route dns video-console console.example.com
```

Create `%USERPROFILE%\.cloudflared\config.yml` from [cloudflared.config.example.yml](cloudflared.config.example.yml), then test and install it as a service:

```powershell
cloudflared tunnel run video-console     # https://console.example.com should show the console
cloudflared service install              # run at boot
```

## Access policy

In the Cloudflare dashboard, go to Zero Trust, Access, Applications:

1. Add an application, type Self-hosted.
2. Application domain: `console.example.com`.
3. Authentication: Email one-time PIN is the simplest; Google and other identity providers also work.
4. Policy: Allow, limited to your own email address or a small group.

## Security notes

- The console can delete projects and their cloud data, browse the PC's drives and drive Resolve. Keep the Access policy limited to people you trust, and keep the console login enabled (`CONSOLE_SESSION_SECRET` set).
- Don't leave a quick tunnel (`cloudflared tunnel --url http://localhost:8088`) running. It gives a random public URL with no Access login in front.
- Keep the console bound to `127.0.0.1`. cloudflared connects to localhost, so there is no reason to listen on `0.0.0.0`.

## Day to day

The PC must be on with the console and cloudflared running. Monitoring works any time; batch output also needs Resolve open with the reference-graded timeline.
