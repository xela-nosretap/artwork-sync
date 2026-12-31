FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY artwork_sync ./artwork_sync

ARG BUILD=
ENV BUILD_NUMBER=$BUILD
USER 1000:1000
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=20s --start-period=60s \
  CMD ["python", "-c", "import os,urllib.request as u; u.urlopen('http://127.0.0.1:'+os.getenv('PORT','8080')+'/health', timeout=15)"]
CMD ["python", "-m", "artwork_sync"]
