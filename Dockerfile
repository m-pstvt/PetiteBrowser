FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Playwright's bundled Node needs libatomic before it can install Chromium deps.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libatomic1 \
    && rm -rf /var/lib/apt/lists/*

# Install the package first, then the matching Playwright Chromium browser.
COPY pyproject.toml README.md LICENSE llm.md AGENTS.md ./
COPY petite_browser ./petite_browser
COPY benchmark ./benchmark
RUN pip install --no-cache-dir . \
    && python -m playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright

RUN useradd --system --create-home --uid 10001 appuser \
    && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000 8090

CMD ["uvicorn", "petite_browser.main:app", "--host", "0.0.0.0", "--port", "8000"]
