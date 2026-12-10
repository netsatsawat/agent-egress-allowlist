# The image for the sandbox and the gate. Build it with `make image`.
#
# My runs used an image with the same Python, tools and versions as this one. It also held
# 3 things these tasks never needed, which I left out here: imp.py and telnetlib.py shims
# for old Python projects, and /wheels, 124 wheels left over from another project. None of
# those wheels is a package the tasks install (Markdown, python-dateutil, tabulate). The
# agent listed /wheels in 7 of my 248 runs.
FROM python:3.13.18-slim

RUN apt-get update -qq \
    && apt-get install -y -qq --no-install-recommends git patch protobuf-compiler pigz \
    && rm -rf /var/lib/apt/lists/* \
    && pip install --no-cache-dir \
        pytest==9.2.0 pytest-timeout==2.1.0 typer==0.27.3 pdm-backend==2.5.0 \
        setuptools==84.2.1 wheel==0.48.0 poetry-core==2.5.0 hatchling==1.33.0 \
        flit-core==4.2.0 editables==0.6

RUN git config --global user.email "agent@eval" \
    && git config --global user.name "Agent" \
    && git config --global init.defaultBranch main

ENV TEST_TMPDIR=/tmp
WORKDIR /workspace
CMD ["python3"]
