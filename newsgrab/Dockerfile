FROM python:3.11-slim

WORKDIR /app
COPY newsgrab/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY newsgrab /app/newsgrab

ENV PYTHONUNBUFFERED=1
CMD ["python","-m","newsgrab.cli","run","--limit","10"]

