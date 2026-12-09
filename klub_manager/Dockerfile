FROM python:3.12-alpine

WORKDIR /app

RUN apk add --no-cache sqlite-libs

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app /app

RUN mkdir -p /data

EXPOSE 8099

CMD ["python", "/app/main.py"]
