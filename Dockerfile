ARG BASE=alpine:3.23
FROM ${BASE} AS runtime
RUN apk add --no-cache python3 py3-yaml git git-lfs ca-certificates tzdata
ENV HOME=/tmp PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 RK_ROOT=/work
WORKDIR /app
COPY repo_keeper/ repo_keeper/
USER 1000:1000
ENTRYPOINT ["python3", "-m", "repo_keeper"]
CMD ["serve"]
