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
