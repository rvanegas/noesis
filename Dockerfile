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
# is kept (twohands' PROJECTS.md § Shared rules) and served from here. By
# RUN, not ADD: BuildKit's cache refuses the ETag twohands.co answers. It
# follows COPY noesis/, so a deploy with any change to the code fetches it
# afresh; the files are 644, since the server does not run as root.
RUN mkdir -p /app/icons && python -c "import urllib.request as u; [u.urlretrieve('https://twohands.co/' + f, '/app/icons/' + f) for f in ('favicon.ico', 'icon-192.png', 'apple-touch-icon.png')]" \
 && chmod 644 /app/icons/*

EXPOSE 8001
CMD ["noesis", "serve", "--host", "0.0.0.0", "--port", "8001"]
