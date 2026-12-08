FROM python:3.12-alpine
WORKDIR /app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 KNOWLEDGE_DIR=/app/knowledge
COPY assistant/*.py assistant/demo-run.json ./
COPY knowledge/ ./knowledge/
RUN chmod -R a+rX /app && mkdir /data && chown 65534:65534 /data
USER 65534:65534
EXPOSE 8000
CMD ["python", "app.py"]
