# The optional relay

The relay in `relay/` is a small set of serverless functions in front of a Redis store, which you deploy
yourself. **It is off by default.** loadcap's core (leases, queueing, throttling, the guard, the CLI, the
dashboard, local training jobs) needs no relay, no account and no network access beyond `127.0.0.1`.
Until you set `public_site_url`, the coordinator never contacts a relay.

## What it is for

1. **Cloud training jobs.** A Colab or Kaggle notebook cannot reach the coordinator on your machine. With
   a relay, the coordinator pushes each cloud job's control document (desired state, pause reason,
   keep-warm time, whether your machine is awake) to it, and the notebook's training client reads it and
   buffers its progress, metrics and events there. The coordinator drains those buffers about once a
   minute while a cloud job is live, and acknowledges what it has stored only after storing it.
2. **A read-only public snapshot (optional).** The relay can serve a read-only page of your dashboard to
   anyone with its URL. A snapshot is sent only when you press Publish (`POST /publish`); there is no
   automatic publishing. What goes into it is described in
   [API.md](API.md#state-shape) (allowlisted fields, nothing private, scrubbed text).

## What it stores

| Redis key | Content | Expires |
|---|---|---|
| `snapshot`, `snapshot_rev` | the last published snapshot and its revision | never |
| `ctl:<sha256(job token)>` | one cloud job's control document | 30 days (refreshed every 12 h while the job is live) |
| `mac` | when your machine was last seen, and whether it is asleep | never |
| `prog:<h>`, `evt:<h>`, `met:<h>` | a cloud job's buffered progress (newest 50 kept), events and state reports (at most 2000), metrics (at most 20 MB) | 7 days |
| `seq:<h>`, `metb:<h>`, `mark:<h>` | bookkeeping for those buffers | 30 days, 7 days, 1 day |

Job tokens are never stored: keys use their SHA-256. Events, state reports and metrics are never evicted
to make room; when a buffer is full the relay answers 429 and the training client keeps the items in a
spool file until there is room.

## Routes

| Route | Auth | Used by | What |
|---|---|---|---|
| `GET /api/snapshot` | none | anyone with the URL | the last published snapshot (cached for 60 s at the edge; a query string gets 400) |
| `POST /api/snapshot` | `Authorization: Bearer <PUBLISH_TOKEN>` | the coordinator | store a snapshot (only if its `rev` is higher than the stored one, else 409) and/or control documents |
| `POST /api/progress-drain` | `Authorization: Bearer <PUBLISH_TOKEN>` | the coordinator | read buffered cloud-job items without deleting them, then acknowledge what was stored |
| `GET /api/job/control` | `Authorization: Bearer <job token>` | the training client | the job's control document plus when the machine was last seen |
| `POST /api/job/progress` | `Authorization: Bearer <job token>` | the training client | buffer up to 20 items (64 KB each) and get the control document back; 410 for a finished job |
| `GET /api/control/<token>`, `POST /api/progress/<token>` | - | old clients | retired: always 410, nothing is read or stored |

The page at `/` is the read-only dashboard, built from `web/` with `npm run build:public`. It fetches
`/api/snapshot` at most once a minute while it is visible.

## Deploying it

The functions in `relay/api/` use the Vercel serverless function interface (`relay/vercel.json`) and the
Upstash Redis REST API (`relay/lib/kv.js`). They need Node 20 or later and have no npm dependencies.

### 1. Create a Redis database

Create an Upstash Redis database. The relay reads its REST credentials from either pair of environment
variables (the names used by Vercel's Upstash integration, or Upstash's own):

| Variable | Alternative |
|---|---|
| `KV_REST_API_URL` | `UPSTASH_REDIS_REST_URL` |
| `KV_REST_API_TOKEN` | `UPSTASH_REDIS_REST_TOKEN` |

Without them every route answers 503 `storage not configured`.

### 2. Choose a relay token

The coordinator authenticates with a shared secret, which the relay reads from `PUBLISH_TOKEN`. Generate
a long random value, for example:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

The relay compares SHA-256 digests of the expected and the presented token in constant time. Without
`PUBLISH_TOKEN`, every authenticated route answers 401.

### 3. Build the read-only page

`vercel.json` does not build anything on the server (`buildCommand` only prints a message) and serves
`relay/dist`, which is not in git. Build it locally first:

```bash
cd web
npm ci
npm run build:public      # writes ../relay/dist
npm run check:public      # fails if a control endpoint or local-only setting leaked into the bundle
```

### 4. Deploy

Create a Vercel project whose root directory is `relay/`, set the environment variables from steps 1
and 2 on it (`KV_REST_API_URL`, `KV_REST_API_TOKEN` or the Upstash pair, and `PUBLISH_TOKEN`), and
deploy from your machine so the locally built `dist/` is included:

```bash
cd relay
vercel link
vercel deploy --prod
```

`vercel.json` adds `X-Content-Type-Options`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`
and a restrictive `Content-Security-Policy` to every response.

Check it: `curl https://<your-relay>/api/snapshot` should answer 404 `{"error": "nothing published yet"}`
before your first publish.

## Configuring loadcap

1. Set the relay URL. It must be `https://` (the token is sent to it); anything else is refused:

   ```bash
   curl -s -X PUT http://127.0.0.1:7777/settings -H 'Content-Type: application/json' \
     -d '{"public_site_url": "https://<your-relay>"}'
   ```

2. Give the coordinator the same token as `PUBLISH_TOKEN`, either in the file `relay.token` in the
   loadcap home, readable only by you:

   ```bash
   (umask 077; printf '%s' '<token>' > ~/.loadcap/relay.token)
   ```

   or in the environment variable `LOADCAP_RELAY_TOKEN`, which takes precedence. The background service
   written by `loadcap install` passes only `PATH`, `PYTHONUNBUFFERED`, `PYTHONPATH`, `LOADCAP_HOME`,
   `LOADCAP_PORT` and `LOADCAP_ALLOW_RELAUNCH` to the coordinator, so with the service the file is the simpler choice.

The coordinator reads the token at most every 10 minutes, and again at once after the relay answers 401
(a rotated token). It never sends the token to a non-`https` address and never follows a redirect with
it. The token is also added to the strings the scrubber removes from public text. A test instance never
reads it (see `LOADCAP_ALLOW_RELAY_TOKEN` in [configuration.md](configuration.md)).

To publish, press Publish on the dashboard or call `POST /publish`. To check first what would be sent,
open `GET /publish/preview`.

The page shows the name of each project folder (the session's name) and the `--label` of each job. A job without one
is shown by what loadcap knows its command as, such as "cargo build", or as "a job without a label", never with its command line.
Paths, credentials and addresses in a label or a message are replaced where they have a usual shape, which is no guarantee.

To turn the relay off, set `public_site_url` back to `""`. Nothing is pushed or drained after that.

## What the relay can see

Be clear about what you send to a service you run on someone else's infrastructure:

- for every cloud job: its control document (job id, desired state and reason, step, keep-warm time,
  throttle level, and for Kaggle the notebook slug) and everything the notebook reports (progress,
  metrics, events);
- whether your machine is awake and when it was last seen, while cloud jobs are active;
- the snapshot, but only when you publish one. It shows your sessions, jobs and records that are not
  private (labels, states, progress, metrics), and it is readable by anyone who has the URL.

Outside a snapshot you publish, nothing about local jobs is sent. Settings, the fan limit, CPU caps,
working folders, resume commands, pids and anything marked private are never sent.
