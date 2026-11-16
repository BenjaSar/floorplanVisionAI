# syntax=docker/dockerfile:1
# check=skip=InvalidDefaultArgInFrom
#
# The service plus the pinned pipeline, in one image. Build context: repository root.
#
# BASE_IMAGE must provide Python 3.12 and the CUDA runtime the pinned torch wheel
# targets. It has no default on purpose: building against whatever happens to be
# current is how an environment drifts from the one the release was measured in.
# (The check directive above silences the linter's complaint about exactly that;
# compose.yaml makes the argument required, so an empty FROM cannot be built.)
ARG BASE_IMAGE
FROM ${BASE_IMAGE}

# The pipeline resolves its weights by directory layout, not by setting:
# preprocessing/src/preprocessing_annotations/config/config.py takes parents[4]
# as its project root, which is this WORKDIR. YOLO checkpoints therefore have to
# be mounted at /app/yolo_checkpoints (see compose.yaml).
WORKDIR /app

# The pipeline package is never installed here -- the service does not import
# it. preprocessing/scripts/visualize_bbox.py does, at module scope, so without
# this the script fails at import before parsing an argument. The service sets
# the same path on the subprocess it launches (src/floorplan_service/
# visualize.py); this makes the script runnable by hand in the container too.
ENV PYTHONPATH=/app/preprocessing/src

# Dependencies first -- large, and they change least -- so this layer caches.
COPY preprocessing/requirements.txt preprocessing/requirements.txt
RUN pip install --no-cache-dir -r preprocessing/requirements.txt
COPY deploy/pipeline-extras.txt deploy/pipeline-extras.txt
RUN pip install --no-cache-dir -r deploy/pipeline-extras.txt

COPY preprocessing/ preprocessing/
COPY pyproject.toml ./
COPY src/ src/
# Editable, so floorplan_service resolves the preprocessing/ submodule next to
# src/ exactly as it does in a checkout.
RUN pip install --no-cache-dir -e .

# Bind address and port come from UVICORN_HOST / UVICORN_PORT in the environment.
CMD ["uvicorn", "--factory", "floorplan_service.api.app:build_app"]
