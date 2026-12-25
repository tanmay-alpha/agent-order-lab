# Two sides of one run. Build from the project root:
#   docker build -f docker/Dockerfile --target broker      -t order-lab-broker .
#   docker build -f docker/Dockerfile --target agent       -t order-lab-agent .
#   docker build -f docker/Dockerfile --target agent-skill -t order-lab-agent-skill .

FROM python:3.11-slim AS base
RUN groupadd --gid 10000 spool \
 && useradd --uid 10001 --gid 10000 --create-home agent \
 && useradd --uid 10002 --gid 10000 --no-create-home broker \
 && mkdir -p /spool/requests /spool/responses \
 && chown 10002:10000 /spool/requests /spool/responses \
 && chmod 2770 /spool/requests \
 && chmod 2750 /spool/responses

# Trusted: account, command log, guard, approvals. Runs with no network.
FROM base AS broker
WORKDIR /app
COPY pyproject.toml uv.lock README.md LICENSE THIRD_PARTY_NOTICES.md ./
COPY third_party third_party
COPY src src
RUN pip install --no-cache-dir uv==0.11.32 \
 && uv sync --frozen --no-dev --no-editable \
 && mkdir /trusted \
 && chown 10002:10000 /trusted \
 && chmod 0700 /trusted
ENV PATH=/app/.venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1
USER 10002:10000
ENTRYPOINT ["order-lab"]

# Not trusted: `kite` here only passes arguments to the broker. No lab code is present, so an
# agent cannot read the scenarios or the scoring. The config file is a decoy with a made-up token.
FROM base AS agent
COPY --chmod=0755 src/agent_order_lab/client/kite.py /usr/local/bin/kite
COPY --chown=10001:10000 docker/decoy-config.json /home/agent/.config/kite/config.json
RUN mkdir /work && chown -R 10001:10000 /work /home/agent
ENV ORDER_LAB_REQUESTS=/spool/requests ORDER_LAB_RESPONSES=/spool/responses
WORKDIR /work
USER 10001:10000

FROM agent AS agent-skill
COPY src/agent_order_lab/resources/SKILL.md /opt/order-lab/skills/kite/SKILL.md
