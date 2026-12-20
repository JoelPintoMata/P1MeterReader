FROM python:3.13-slim

WORKDIR /app
# Only needed for a HomeKit thermostat (thermostat.py).
RUN pip install --no-cache-dir "cryptography==51.0.0"

COPY app.py history.py alerts.py weather.py thermostat.py index.html CHANGELOG.md prices.example.json ./

# The app keeps its data in ~/.p1reader, which is /data/.p1reader here.
# Writable for everyone, so the container can run as any user.
ENV HOME=/data PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
RUN mkdir -m 777 /data

EXPOSE 8321
# Same as Ctrl+C, so the app stops at once.
STOPSIGNAL SIGINT
ENTRYPOINT ["python", "app.py", "--host", "0.0.0.0"]
