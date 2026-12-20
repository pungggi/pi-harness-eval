ARG BASE_IMAGE=pi-eval-runner
FROM ${BASE_IMAGE}

COPY fake_pi.sh /opt/stub-bin/pi
RUN chmod 0755 /opt/stub-bin/pi

ENV PATH="/opt/stub-bin:${PATH}"
