# The optional relay

**You need this only for training jobs on Colab or Kaggle, or to show your dashboard to others.** Everything else in loadcap works
without it and without an account.

The relay is a small web service that you deploy yourself: serverless functions in `relay/` and a Redis store. It is off until you
set its address (`public_site_url`).

<a id="what-it-is-for"></a>It does two things:

1. **Cloud training jobs.** A notebook can't reach your computer. With a relay loadcap puts there what each cloud job should do (run, pause, stop), and
   the notebook's [training client](training-client.md) reads it and leaves its progress. loadcap collects that about once a minute.
2. **A public page.** Anyone with its address can read a copy of your dashboard, but only after you press **Publish**. Nothing is
   published by itself.

## What the relay can see

It runs on somebody else's computers, so know what goes there:

- **For every cloud job:** its id, wanted state and reason, step and throttle level, for Kaggle the notebook's name, and everything the notebook
  reports (progress, metrics, events).
- **While cloud jobs run:** when your computer was last seen, and whether it is asleep.
- **When you publish:** your sessions, jobs and records that are not private, with labels, states, progress and metrics. **Anyone with the address
  can read it.** [What it contains](API.md#public-snapshot)

Folder paths, resume commands and process ids are never sent, and nothing about local jobs except what you publish. What is marked private is never on the
public page, but a private cloud job still goes through the relay. Of your settings, a cloud job gets the two about it: `keep_warm_minutes` and `pause_cloud_on_sleep`.

## Deploying it

You need Node 20 or later, a Vercel account and an Upstash Redis database.

<a id="1-create-a-redis-database"></a><a id="2-choose-a-relay-token"></a>

**1. Collect three values.** The first two come from your Redis database, the third you make up:

| Variable | Value |
|---|---|
| `KV_REST_API_URL` or `UPSTASH_REDIS_REST_URL` | the address of its REST API |
| `KV_REST_API_TOKEN` or `UPSTASH_REDIS_REST_TOKEN` | its token |
| `PUBLISH_TOKEN` | a long random text, the secret between loadcap and the relay |

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

<a id="3-build-the-read-only-page"></a>**2. Build the page.** Vercel doesn't build it, and it is not in git:

```bash
cd web
npm ci
npm run build:public
npm run check:public
```

The result is in `relay/dist`. The check fails if something that belongs only on your own computer got into it.

<a id="4-deploy"></a>**3. Deploy.** Create a Vercel project with the root directory `relay/`, and set the three variables in it. Then:

```bash
cd relay
vercel link
vercel deploy --prod
```

**4. Check it.** `curl https://<your-relay>/api/snapshot` answers `{"error":"nothing published yet"}`. With `storage not configured` the
Redis variables are missing.

## Configuring loadcap

Give loadcap the address. It must begin with `https://`:

```bash
curl -s -X PUT http://127.0.0.1:7777/settings -H 'Content-Type: application/json' \
  -d '{"public_site_url": "https://<your-relay>"}'
```

And the same token as `PUBLISH_TOKEN`, in a file that only you can read:

```bash
(umask 077; printf '%s' '<token>' > ~/.loadcap/relay.token)
```

The variable `LOADCAP_RELAY_TOKEN` works too and wins over the file, but the background service doesn't pass it on.
A changed token is read within 10 minutes, or as soon as the relay refuses the old one.

The token stays with the first address that was set for it, since any program on your computer can change `public_site_url`. To move to
another address, or to correct a wrong one, write it into `~/.loadcap/config.json` as `"relay_url": "https://<new-relay>"`, restart loadcap,
and then set `public_site_url` as above.

## Publish the page

Look first at what would be sent: `http://127.0.0.1:7777/publish/preview`. Then press **Publish** on the dashboard, or:

```bash
curl -s -X POST http://127.0.0.1:7777/publish
```

The page at `https://<your-relay>/` shows the name of each project folder and the `--label` of each job. A job without one appears as what loadcap
knows its command as, such as "cargo build", or as "a job without a label", never with the command line.

**Look at your labels.** Paths, credentials and addresses in a label or message are replaced where they have a usual shape, which is no guarantee.

**To keep jobs off the page,** make a private session once and run them in it:

```bash
curl -s -X POST http://127.0.0.1:7777/sessions -H 'Content-Type: application/json' \
  -d '{"name": "private work", "private": true}'
export LOADCAP_SESSION_ID=s_...
```

The first command prints the `session_id` for the second. For one command: `loadcap run --session s_... -- <command>`.

## Turn it off

Set `public_site_url` back to `""`. Nothing is sent or collected after that, **but the last page stays online.** To take it down, also delete the
key `snapshot` in the Redis store (`DEL snapshot`). Copies can be served for about ten more minutes. If a password was on the page, change it.

While the relay is on, publishing again brings the page back, with finished jobs of the last 7 days.

## For reference

<a id="what-it-stores"></a>**What it stores.** `<h>` is the SHA-256 of a job's token; the token itself is never stored.

| Redis key | Content | Expires |
|---|---|---|
| `snapshot`, `snapshot_rev` | the last published page and its number | never |
| `ctl:<h>` | what a cloud job should do | 30 days, renewed while the job is live |
| `mac` | when your computer was last seen, and whether it is asleep | never |
| `prog:<h>`, `evt:<h>`, `met:<h>` | progress (the newest 50), events and states (at most 2000), metrics (at most 20 MB), until loadcap has collected them | 7 days |
| `seq:<h>`, `metb:<h>`, `mark:<h>` | bookkeeping for those | 30 days, 7 days, 1 day |

When events or metrics are full, the relay answers 429 and the training client keeps them in a file until there is room.

<a id="routes"></a>**Routes.** loadcap and the training client send their token as `Authorization: Bearer <token>`.

| Route | Token | What |
|---|---|---|
| `GET /api/snapshot` | none | the last published page as JSON (cached for 60 s; a query string gets 400) |
| `POST /api/snapshot` | `PUBLISH_TOKEN` | store a page (409 if a newer one is there) or what cloud jobs should do |
| `POST /api/progress-drain` | `PUBLISH_TOKEN` | collect what cloud jobs left, and confirm what was stored |
| `GET /api/job/control` | the job's | what this job should do, and when your computer was last seen |
| `POST /api/job/progress` | the job's | leave up to 20 items of 64 KB each; answers like the one above. 410 for a finished job |
| `/api/control/<token>`, `/api/progress/<token>` | - | for old clients: always 410 |
