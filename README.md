# PetiteBrowser

Start the API server:

```bash
.venv/bin/uvicorn petite_browser.main:app --host 127.0.0.1 --port 8000
```

Then run an interactive client against that server:

```bash
.venv/bin/python tools/browse.py 'https://example.com'
```

Enter a displayed link ID such as `l1` to follow it, or a collapsed-section ID
such as `b1` to expand it in the same browser session. Enter `q` to close the
browser session and quit. This command uses the FastAPI session at port 8000.
