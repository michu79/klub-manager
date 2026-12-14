FROM python:3.12-alpine

WORKDIR /app

RUN apk add --no-cache sqlite-libs

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app /app

RUN mkdir -p /data

EXPOSE 8099

CMD ["gunicorn", "--workers", "1", "--worker-class", "gthread", "--threads", "4", "--bind", "0.0.0.0:8099", "--timeout", "120", "wsgi:app"]
