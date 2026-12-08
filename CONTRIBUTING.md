# Contributing

Thanks for helping improve Petite Browser.

## Before opening a pull request

- Check existing issues and pull requests.
- Keep changes focused and explain the user-visible behavior.
- Add or update tests for behavior changes.
- Update README or benchmark documentation when interfaces change.
- Do not commit API keys, cookies, private URLs, benchmark logs, or scraped
  personal data.

Run the checks locally:

```bash
.venv/bin/pytest -q
docker build -t petite-browser:local .
```

The Docker build requires Docker and downloads the Playwright browser and its
runtime dependencies. A clean checkout should also work with:

```bash
python -m pip install -e '.[dev]'
pytest -q
```

## Design guidelines

Keep the browser extraction and session behavior in `petite_browser/`. Keep
terminal tools and comparison experiments in `tools/` and `benchmark/`.
Prefer Markdown-first responses and short, stable handles. Avoid adding
provider-specific behavior to the core API unless it is clearly optional.

Treat web content as untrusted input. Do not weaken authentication, network,
or confirmation safeguards to make a test pass.

## Pull requests

Describe:

- the problem and the intended behavior;
- important implementation choices;
- tests run and any limitations;
- documentation or API changes.

A maintainer may ask for changes before merging. Contributions are accepted
under the repository's GNU Affero General Public License, version 3.

## Releases

The package version is maintained in `pyproject.toml`. For a release:

1. update the version and relevant documentation;
2. run the test suite and Docker build;
3. commit the release changes;
4. create an annotated `v<version>` tag;
5. push the branch and tag to GitHub.

The tag-triggered workflow publishes the corresponding Docker image to GHCR.

## Publishing the MCP package

Keep the package version in `pyproject.toml`, both version fields in
`server.json`, and the release tag in sync. The public PyPI package and MCP
Registry entry are separate from the Docker backend image.

1. Build the wheel and source distribution with `uv build`. Configure an MCP
   client to run `uvx --from /path/to/petite_browser-VERSION-py3-none-any.whl
   petite-browser --server http://127.0.0.1:8000` and open a page.
2. Publish the distributions to the official PyPI project `petite-browser`
   using authorized PyPI credentials. Never commit credentials.
3. After PyPI makes the new version available, use the official
   [MCP Registry publisher](https://github.com/modelcontextprotocol/registry/blob/main/docs/modelcontextprotocol-io/quickstart.mdx)
   to authenticate as the GitHub namespace owner and submit the manifest:

   ```bash
   mcp-publisher login github
   mcp-publisher publish server.json
   ```

The Registry entry documents the stdio adapter, not a hosted HTTP browser.
