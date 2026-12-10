# VDVC cloud gateway. Built on the gateway EC2 instance (arm64/Graviton) by gateway/deploy/install.sh
# and run with host networking, like the reference setup (ECS on EC2, network mode host):
#   docker run --network host --env-file /etc/vdvc/gateway.env vdvc-gateway
# Host networking: WebRTC uses many UDP ports, and the container reaches the instance role (IMDSv2)
# without raising the metadata hop limit.
FROM public.ecr.aws/docker/library/python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt && useradd --system --uid 10001 --no-create-home gateway
COPY vdvc_gateway ./vdvc_gateway
COPY specs ./specs
COPY gateway_server.py .
ENV VDVC_SPECS_DIR=/app/specs
USER 10001
ENTRYPOINT ["python", "gateway_server.py"]
CMD ["--kvs"]
