# Free deployment: website on Vercel, API on Google Cloud Run

| Part | Host | Cost |
|---|---|---|
| Website (`web/`) | Vercel Hobby | free |
| API (`Dockerfile`) | Cloud Run, `us-central1`, scales to zero | free tier: about 180 builds a month at 2 vCPU / 4 GiB |
| Model calls | each user's own Nebius key | billed to the user |
| Image build | Cloud Build | free tier (2,500 build-minutes a month) |

## Bring your own key

With `AF_REQUIRE_USER_KEY=1` (set in the `Dockerfile`), the server holds no `NEBIUS_API_KEY`.

**For users:** paste your own Nebius key in **Settings → Your Nebius API key**. It is kept in the browser tab's
`sessionStorage` and sent only with the two requests that start a build (`X-Model-Api-Key`).

**On the server:** the key lives only in that run's router, in memory. It is never written to `run.json`, events, logs
or generated code (`tests/test_server.py::test_bring_your_own_key_is_required_used_and_never_stored`). A build request
without a key gets a 400 asking for one.

**Access:** the platform token (`AF_PLATFORM_TOKEN`) still gates the API, so only people you give it to can see runs
and use the free compute. All token holders share one run list.

## Limits of the free setup

- **Run history is lost when the API shuts down.** Cloud Run keeps files in memory, and the API shuts down after a
  quiet period. Download a build's zip from the Files tab, or publish it to GitHub, to keep it.
- **Keep the Live observer open while a build runs.** Its stream counts as an active request; with no request open,
  Cloud Run may stop an idle instance in the middle of a build.
- **One instance, at most 2 builds at a time** (`--max-instances 1`, `AF_MAX_CONCURRENT_RUNS=2`). This caps the worst
  case if the platform token leaks.
- **No GitHub publishing.** `GITHUB_TOKEN` is not set on Cloud Run, so users' builds cannot publish to your account.
- **A budget alert at $1** warns you before any charge.

## Commands

### API

```bash
gcloud run deploy agentforge-api --source . --region us-central1 --memory 4Gi --cpu 2 --no-cpu-throttling \
  --min-instances 0 --max-instances 1 --concurrency 20 --timeout 3600 --execution-environment gen2 \
  --allow-unauthenticated --set-env-vars AF_PLATFORM_TOKEN=<token>,AF_CORS_ORIGINS=<vercel url>,AF_MAX_CONCURRENT_RUNS=2
```

### Website (run from `web/`)

```bash
vercel deploy --prod --build-env VITE_API_BASE_URL=<cloud run url>/api/v1
```
