FROM python:3.13-alpine

# Non-root runtime; stdlib-only app, so no pip installs needed.
RUN adduser -D -H app
USER app

WORKDIR /app
COPY app.py .

ENV PORT=8321
EXPOSE 8321

HEALTHCHECK --interval=60s --timeout=10s --start-period=30s \
  CMD python3 -c 'import os,urllib.request; urllib.request.urlopen("http://127.0.0.1:"+os.environ.get("PORT","8321")+"/health", timeout=8)' || exit 1

CMD ["python3", "app.py"]