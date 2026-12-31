FROM python:3.11-alpine

WORKDIR /app

COPY Pipfile Pipfile.lock ./
RUN pip install --no-cache-dir pipenv \
    && PIP_NO_CACHE_DIR=1 pipenv install --system --deploy \
    && pipenv --clear

COPY . .

RUN adduser -D -H app
USER app

EXPOSE 8000

# Same command as the "prod" script in the Pipfile. "pipenv run" would create a
# virtualenv, which the unprivileged user can not do.
CMD ["gunicorn", "-b", "0.0.0.0:8000", "-w", "4", "-k", "uvicorn_worker.UvicornH11Worker", "app:app"]
