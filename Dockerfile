FROM python:3.13-slim@sha256:8ecf205d1da0963036b80808e1d91b2a92c6eb305ecf9e663b5b4934e33d0f1f

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir --require-hashes -r requirements.txt \
    && useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin app \
    && mkdir -p /data \
    && chown 10001:10001 /data

COPY --chown=10001:10001 access.py backup.py bot.py counting.py dashboard.py dates.py edit_poll.py i18n.py new_poll.py phragmen.py poll_page.py result_facts.py services.py sign_in.py store.py tie_search.py voting.py web.py ./
COPY --chown=10001:10001 pages/ ./pages/
USER 10001:10001

# Fail the build if a module or a page is missing, before the image can be published.
RUN BALLOTBOT_DB=/tmp/check/elections.json python -c "import backup, bot, web; web.make_app()" && rm -r /tmp/check

ENV BALLOTBOT_DB=/data/elections.json \
    BALLOTBOT_READY_FILE=/tmp/dove-ready \
    WEB_HOST=0.0.0.0

# The bot writes this file once it is connected and its commands are registered.
HEALTHCHECK --interval=30s --start-period=2m --start-interval=2s CMD test -f "$BALLOTBOT_READY_FILE"

CMD ["python", "bot.py"]
