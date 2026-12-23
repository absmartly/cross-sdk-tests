FROM python:3.11-slim AS sdk-builder

# PYTHON_SDK_DIR lets local validation point at an SDK worktree in the build context.
ARG PYTHON_SDK_DIR=python3-sdk
WORKDIR /python3-sdk
COPY ${PYTHON_SDK_DIR}/ ./
# python3-sdk's opt-in `brotli` extra (python3-sdk#22, 0.5.1) installs the codec (brotlicffi off CPython), so
# requests/urllib3 offer and decode br on the context GET (contextFetchBrotli). Owner decision: the wrapper
# installs absmartly[brotli]. The check fails the image build if the extra stops providing the codec.
RUN pip install --no-cache-dir -e ".[brotli]" && python -c "import brotli"

FROM sdk-builder AS tester
RUN pip install --no-cache-dir pytest
WORKDIR /python3-sdk
CMD ["python", "-c", "import sys, pytest; code = pytest.main([\"test/\", \"-v\", \"-p\", \"no:cacheprovider\"]); sys.stdout.flush(); sys.stderr.flush(); import os; os._exit(code)"]

FROM sdk-builder AS server
WORKDIR /app
COPY cross-sdk-tests/python-wrapper/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

COPY cross-sdk-tests/python-wrapper/server.py cross-sdk-tests/python-wrapper/holdout_self_test.py cross-sdk-tests/python-wrapper/switchback_self_test.py cross-sdk-tests/python-wrapper/shared_variable_keys_self_test.py ./

FROM server AS wrapper-tests
COPY cross-sdk-tests/python-wrapper/test_switchback_self_test.py cross-sdk-tests/python-wrapper/test_pre_ready_goals.py cross-sdk-tests/python-wrapper/test_capabilities.py ./
RUN pip install --no-cache-dir pytest
RUN python -m pytest -q test_pre_ready_goals.py test_capabilities.py
RUN python -m unittest -v test_switchback_self_test && touch /wrapper-tests.passed

# The runtime image depends on wrapper-tests (through its marker), so BuildKit and buildah cannot
# skip the stage and a failing wrapper test fails the image build. Test files stay out of the runtime.
FROM server
COPY --from=wrapper-tests /wrapper-tests.passed /wrapper-tests.passed

EXPOSE 3000

CMD ["python", "server.py"]
