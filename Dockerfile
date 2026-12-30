# Container image for Endpoint (works on any Docker host).
# Python standard library + bsdtar (libarchive-tools) for unpacking archives.
FROM python:3.12-slim

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends libarchive-tools \
    && rm -rf /var/lib/apt/lists/*

COPY mediafire.py pixeldrain.py archive_safe.py \
     resolve.py resolver_common.py generic_resolver.py \
     shortest_resolver.py shortxlinks_resolver.py bypass_external.py \
     endpoint_jobs.py endpoint-server.py endpoint.html ./

# HF Spaces routes to the port declared as app_port in README.md (7860).
ENV PORT=7860
EXPOSE 7860

CMD ["python3", "endpoint-server.py", "--host", "0.0.0.0", "--no-browser"]
