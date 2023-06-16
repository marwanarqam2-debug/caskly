FROM python:3.12-slim

# Caskly is stdlib-only at runtime; the image carries the package
# and nothing else. The database lives on a volume so the estate
# file survives the container.
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
RUN pip install --no-cache-dir . \
    && useradd --create-home caskly \
    && mkdir -p /data && chown caskly:caskly /data
USER caskly
ENV CASKLY_DB=/data/caskly.db
VOLUME ["/data"]
ENTRYPOINT ["caskly"]
CMD ["--help"]
