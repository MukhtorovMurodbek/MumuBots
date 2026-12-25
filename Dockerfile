# The production image. Railway builds it from this file; the build runs `main.py --check`, so an image that
# cannot load every bot is never built.
FROM python:3.11-slim-bookworm

# LibreOffice, in its -nogui build (no X11 or GTK), does ConvertBot's PowerPoint, Word and Excel files:
# PPT/PPTX/ODP, DOC/ODT/RTF, XLS/ODS, and a PDF opened as slides (the PDF import is in libreoffice-core-nogui).
# The fonts are what decks and documents are laid out in: Carlito and Caladea measure the same as Calibri and
# Cambria, Liberation as Arial, Times New Roman and Courier New, so the text breaks where it did in Office;
# DejaVu covers Cyrillic and Noto CJK Korean, Chinese and Japanese, which would otherwise come out as boxes.
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libarchive-tools tini \
    tesseract-ocr-eng tesseract-ocr-rus tesseract-ocr-uzb tesseract-ocr-uzb-cyrl \
    libreoffice-impress-nogui libreoffice-writer-nogui libreoffice-calc-nogui \
    fonts-crosextra-carlito fonts-crosextra-caladea fonts-liberation2 fonts-dejavu-core fonts-noto-cjk \
 && rm -rf /var/lib/apt/lists/*

# MALLOC_*: memory that is freed goes back to the system, which the host bills by. mumu-files (below) is for the same:
# the files whose cached pages the bots let go (shared/resources.py, "Cached files").
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    MALLOC_ARENA_MAX=2 \
    MALLOC_MMAP_THRESHOLD_=131072 \
    MALLOC_TRIM_THRESHOLD_=131072 \
    LOG_TO_FILES=0 \
    TESSDATA_PREFIX=/usr/share/tesseract-ocr/5/tessdata \
    MUMU_CHECK_OFFICE=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

COPY . .
# The code stays root's: the bots' user can write only data/, so nothing that takes over a bot can change the
# code it runs.
RUN python -m compileall -q main.py bots shared \
 && python main.py --check \
 && useradd --create-home --uid 10001 bots \
 && mkdir -p data && chown -R bots /app/data \
 && find /usr /app -xdev -type f -size +64k -printf '%s %p\n' | sort -rn | cut -d' ' -f2- > /usr/local/share/mumu-files \
 && chmod 755 /app/start.sh

# tini (process 1) stays root, so its environment -- every variable the host sets, tokens included -- can't be
# read by the bots' user. start.sh hands the volume to that user and starts the bots as `bots`, with every
# capability dropped and no way to gain one back.
ENTRYPOINT ["/usr/bin/tini", "--", "/app/start.sh"]
CMD ["python", "main.py"]
