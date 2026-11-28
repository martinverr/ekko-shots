FROM python:3.14-slim
WORKDIR /app
# Dependencies before the code: this layer stays cached until requirements.txt changes
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
# The OCR models go into the image: at run time the container needs no network
COPY ocr.py .
RUN python -c "import ocr, numpy as np; ocr.read(np.zeros((100, 100, 3), dtype=np.uint8))"
COPY . .
# A new named volume takes the owner of the directory it is mounted on
RUN useradd --create-home --uid 1000 app && mkdir /index /originals /state && chown app:app /index /originals /state
USER app
ENV PYTHONUNBUFFERED=1 TZ=Europe/Rome
