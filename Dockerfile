# Paper Auditor - reproducible run in a container.
#   docker build -t paper-auditor .
#   docker run --rm -e ANTHROPIC_API_KEY -v "$PWD/papers:/data:ro" -v "$PWD/outputs:/app/outputs" \
#       paper-auditor run /data --out outputs
# @author Cristian Encarnacion
FROM python:3.10-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY auditor ./auditor

ENTRYPOINT ["python", "-m", "auditor"]
CMD ["--help"]
