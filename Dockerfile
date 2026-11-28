FROM python:3.14-slim
WORKDIR /app
# Dependencies before the code: this layer stays cached until requirements.txt changes
COPY backend/requirements.txt backend/
RUN pip install --no-cache-dir -r backend/requirements.txt
# The OCR models go into the image: at run time the container needs no network
COPY backend/ekko/worker/ocr.py /tmp/ocr.py
RUN python -c "import sys, numpy as np; sys.path.insert(0, '/tmp'); import ocr; ocr.read(np.zeros((100, 100, 3), dtype=np.uint8))" && rm /tmp/ocr.py
COPY backend backend
COPY frontend frontend
WORKDIR /app/backend
# A new named volume takes the owner of the directory it is mounted on
RUN useradd --create-home --uid 1000 app && mkdir /index /originals /state && chown app:app /index /originals /state
USER app
ENV PYTHONUNBUFFERED=1 TZ=Europe/Rome PYTHONPATH=/app/backend
