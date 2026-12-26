FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py events.py ./
COPY public ./public
RUN useradd -m app && mkdir -p /data && chown app:app /data
USER app
ENV COOKIE_SECURE=1
EXPOSE 8789
CMD ["python", "server.py", "--host", "0.0.0.0", "--port", "8789", "--data", "/data"]
