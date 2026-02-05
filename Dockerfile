# Base image
ARG WOLFI_IMAGE=cgr.dev/chainguard/wolfi-base

# Builder stage
FROM $WOLFI_IMAGE AS builder

WORKDIR /app

USER root

# Install build dependencies
RUN apk add --no-cache \
  bash \
  python-3.13 \
  py3.13-pip

# Install uv for fast dependency management
RUN pip install uv --no-cache-dir

# Copy dependency files
COPY pyproject.toml uv.lock* ./

# Export dependencies to requirements.txt and build wheels
RUN uv pip compile pyproject.toml -o requirements.txt
RUN pip wheel --no-cache-dir --wheel-dir=/wheels/ -r requirements.txt

# Runtime stage
FROM $WOLFI_IMAGE AS runtime

WORKDIR /app

USER root

# Install runtime dependencies only (NO SHELL for security)
RUN apk add --no-cache \
  python-3.13 \
  py3.13-pip

# Copy wheels from builder and install
COPY --from=builder /wheels/ /wheels/
RUN pip install /wheels/* --no-index --find-links=/wheels/ --no-cache-dir \
  && rm -rf /wheels

# Copy application code
COPY main.py .

# Create non-root user for security
RUN adduser -D -u 1000 appuser
USER appuser

EXPOSE 8000

CMD ["python", "-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
