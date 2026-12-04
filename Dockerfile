FROM python:3.13-slim

# pandoc and XeTeX for `noesis pdf` (about 1 GB, used rarely); diff for `noesis diff`.
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      pandoc texlive-xetex lmodern texlive-fonts-recommended diffutils \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml ./
COPY noesis/ noesis/
# The test extra so `pytest tests/` runs in the image (SERVER.md's smoke test).
RUN pip install --no-cache-dir ".[test]"
COPY tests/ tests/
# The tests of the scripts load them from here.
COPY scripts/ scripts/
COPY etc/config.toml /etc/noesis/config.toml
# The icon every project shares, fetched as the image is built from where it
# is kept (twohands' PROJECTS.md § Shared rules) and served from here. A
# file fetched by ADD is its owner's alone, and the server does not run as root.
ADD --chmod=644 https://twohands.co/favicon.ico https://twohands.co/icon-192.png https://twohands.co/apple-touch-icon.png /app/icons/

EXPOSE 8001
CMD ["noesis", "serve", "--host", "0.0.0.0", "--port", "8001"]
