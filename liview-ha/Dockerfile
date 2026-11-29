ARG BUILD_FROM
FROM ${BUILD_FROM}

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv ffmpeg tzdata fonts-dejavu-core \
        mesa-va-drivers vainfo \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir -r /tmp/requirements.txt

COPY app /opt/liview/app
COPY run.sh /run.sh
RUN chmod a+x /run.sh

# Der Supervisor reicht die Version aus config.yaml als BUILD_VERSION herein.
ARG BUILD_VERSION
ENV LIVIEW_VERSION=${BUILD_VERSION}

WORKDIR /opt/liview
CMD [ "/run.sh" ]
