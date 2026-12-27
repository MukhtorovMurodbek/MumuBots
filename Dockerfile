# `main.py --check` runs in the build, so an image that cannot load every bot is never made.
FROM python:3.11-slim-bookworm

# LibreOffice without a screen, and fonts that measure the same as Office's.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libarchive-tools tini \
    tesseract-ocr-eng tesseract-ocr-rus tesseract-ocr-uzb tesseract-ocr-uzb-cyrl \
    libreoffice-impress-nogui libreoffice-writer-nogui libreoffice-calc-nogui \
    fonts-crosextra-carlito fonts-crosextra-caladea fonts-liberation2 fonts-dejavu-core fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

# MALLOC_*: freed memory goes back to the system.
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2 \
    MALLOC_MMAP_THRESHOLD_=131072 \
    MALLOC_TRIM_THRESHOLD_=131072 \
    LOG_TO_FILES=0 \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata \
    CHECK_OFFICE=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# The code stays root's: the bots' user can write only data/.
# image-files: large files whose cached pages the bots let go (shared/resources.py).
RUN python -m compileall -q main.py bots shared \
 && python main.py --check \
 && useradd --create-home --uid 10001 bots \
 && mkdir -p data && chown -R bots /app/data \
 && find /usr /app -xdev -type f -size +64k -printf '%s %p\n' | sort -rn | cut -d' ' -f2- > /usr/local/share/image-files \
 && chmod 755 /app/start.sh

# tini stays root, so the bots' user cannot read its environment; start.sh starts the bots as `bots`.
ENTRYPOINT ["/usr/bin/tini", "--", "/app/start.sh"]
CMD ["python", "main.py"]
