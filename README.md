# PetiteBrowser

Start the API server:

```bash
.venv/bin/uvicorn petite_browser.main:app --host 127.0.0.1 --port 8000
```

Then run the V2 Markdown interactive client against that server:

```bash
.venv/bin/python tools/browse.py 'https://example.com'
```

Enter a displayed `lN` link to follow it, `bN` to expand a disclosure, `xN` to
fetch deferred content, `tN` for a text range, `mN` for media details, or `fN`
to inspect a form. Enter `q` to quit.

## Docker

Build and run the V2 API with Chromium included:

```bash
docker build -t petite-browser .
docker run --rm -p 8000:8000 petite-browser
```

The API is then available at `http://127.0.0.1:8000`. To run the API and
comparison dashboard together:

```bash
docker compose up --build
```

Open the dashboard at `http://127.0.0.1:8090`; it is configured to use the
containerized API at port 8000. If those host ports are occupied, override only
the host mappings:

```bash
PETITE_API_PORT=18000 PETITE_DASHBOARD_PORT=18090 docker compose up --build
```

Then use `http://127.0.0.1:18090`; dashboard workers reach the internal API
through `http://api:8000`, while the `/browse` page uses the host-reachable
`http://127.0.0.1:18000` URL. If the dashboard is opened from another machine,
set `PETITE_PUBLIC_SERVER` to the API host address, for example:

```bash
PETITE_API_PORT=18000 PETITE_DASHBOARD_PORT=18090 \
PETITE_PUBLIC_SERVER=http://192.168.1.20:18000 docker compose up --build
```
