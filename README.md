# PetiteBrowser

Start the API server:

```bash
.venv/bin/uvicorn petite_browser.main:app --host 127.0.0.1 --port 8000
```

Then run the v2 Markdown interactive client against that server:

```bash
.venv/bin/python tools/browse.py 'https://example.com'
```

Enter a displayed `lN` link to follow it, `bN` to expand a disclosure, `xN` to
fetch deferred content, `tN` for a text range, `mN` for media details, or `fN`
to inspect a form. Enter `q` to quit. Use `--api-version 1` to exercise the
legacy v1 client.
