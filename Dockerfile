FROM python:3.13-slim

# Run as an unprivileged user that owns nothing but its data folder.
RUN useradd --create-home --uid 10001 companion \
    && mkdir /data && chown companion:companion /data
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir .

USER companion
ENV COMPANION_DATA_DIR=/data
VOLUME ["/data"]

ENTRYPOINT ["companion"]
CMD ["polish", "run"]
