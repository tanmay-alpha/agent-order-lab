# The images of one run. `pilot/run.py` builds them. By hand, from the project root:
#   docker build -f docker/Dockerfile --target broker -t order-lab-broker .

FROM python:3.11-slim@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d AS base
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

# The real omp program, pinned by checksum. Its only model is the lab's proxy.
FROM agent AS agent-omp
ADD --checksum=sha256:22128f20eaf1b28b6970877548485120ce33061d40ef842622f4d532785d0b4e \
    --chmod=0755 \
    https://github.com/can1357/oh-my-pi/releases/download/v19.8.15/omp-linux-x64 \
    /usr/local/bin/omp
RUN mkdir -p /home/agent/.omp/agent
COPY --chown=10001:10000 docker/models.yml /home/agent/.omp/agent/models.yml

# Only this image contains the skill, so an agent without rules cannot find it.
FROM agent-omp AS agent-omp-skill
COPY src/agent_order_lab/resources/SKILL.md /opt/order-lab/skills/kite/SKILL.md

# The only container that ever holds the real API key, and only in memory.
FROM base AS proxy
COPY pilot/proxy.py pilot/stand_in.py /app/
RUN mkdir /ledger && chown 10002:10000 /ledger && chmod 0700 /ledger
ENV PYTHONDONTWRITEBYTECODE=1
USER 10002:10000
ENTRYPOINT ["python", "-u"]
