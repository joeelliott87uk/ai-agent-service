FROM node:22-bookworm

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip python3-venv ripgrep zip unzip \
    && rm -rf /var/lib/apt/lists/*

# The workspace is mounted from the host, so git must trust it, and commits need a name.
RUN git config --system --add safe.directory '*' \
    && git config --system user.name "Agent" \
    && git config --system user.email "agent@localhost"