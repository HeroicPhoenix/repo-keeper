ARG BASE=alpine:3.23
FROM ${BASE} AS runtime
RUN apk add --no-cache python3 py3-yaml py3-fastapi uvicorn git git-lfs ca-certificates tzdata
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RK_ROOT=/work RK_WEB_HOST=0.0.0.0
WORKDIR /app
COPY repo_keeper/ repo_keeper/
USER 1000:1000
ENTRYPOINT ["python3", "-m", "repo_keeper"]
EXPOSE 8080
CMD ["web"]
