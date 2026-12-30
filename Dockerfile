# Hugging Face Spaces (Docker SDK) image for the Link Resolver.
# Pure Python standard library — no pip install step needed.
FROM python:3.12-slim

WORKDIR /app

COPY resolver_common.py generic_resolver.py shortxlinks_resolver.py \
     shortest_resolver.py resolve.py \
     shortxlinks-bypass-server.py shortxlinks-bypass.html ./

# HF Spaces routes to the port declared as app_port in README.md (7860).
ENV PORT=7860
EXPOSE 7860

CMD ["python3", "shortxlinks-bypass-server.py", "--host", "0.0.0.0", "--no-browser"]
