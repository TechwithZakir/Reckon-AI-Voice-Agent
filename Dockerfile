# Reckon AI Voice Agent, developed by Reckon Technologies Ltd. One image runs every process; compose picks the command.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.lock requirements-speech.txt ./
RUN pip install -r requirements.lock && pip install -r requirements-speech.txt
COPY . .
RUN useradd --create-home app && mkdir -p /app/.local && chown -R app /app/.local
USER app
EXPOSE 8080
CMD ["uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "8080"]
