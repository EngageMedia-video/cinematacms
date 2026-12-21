#!/bin/bash

# Exit on error with strict modes
set -Eeuo pipefail
trap 'echo -e "${RED}Error at ${BASH_SOURCE[0]}:${LINENO}${NC}"; exit 1' ERR

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color
echo -e "${GREEN}Starting frontend build process...${NC}"

# Get the script directory (should be in scripts/)
SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

# Prefer an explicitly configured interpreter, then the active venv, then uv.
PYTHON_CMD=()
if [ -n "${PYTHON:-}" ]; then
    PYTHON_CMD=("$PYTHON")
elif command -v python >/dev/null 2>&1; then
    PYTHON_CMD=("python")
elif command -v uv >/dev/null 2>&1; then
    PYTHON_CMD=("uv" "run" "python")
elif command -v python3 >/dev/null 2>&1; then
    PYTHON_CMD=("python3")
else
    echo -e "${RED}No Python interpreter found. Set PYTHON=/path/to/python and retry.${NC}"
    exit 1
fi

PYTHON_DISPLAY="${PYTHON_CMD[*]}"

cd "${PROJECT_ROOT}/frontend"

echo "Installing frontend dependencies..."
# Copies, because install.sh gives this tree to www-data and pnpm's default
# hardlinks would hand over the files of the installing user's store with it.
pnpm install --frozen-lockfile --package-import-method=clone-or-copy

echo -e "${YELLOW}Building frontend packages...${NC}"
pnpm run build:packages

echo -e "${YELLOW}Building main frontend application...${NC}"
pnpm run build
echo -e "${GREEN}✓ Main frontend built successfully${NC}"

# Return to project root
cd "${PROJECT_ROOT}"

# Run Django collectstatic (with error handling)
echo -e "${YELLOW}Running Django collectstatic...${NC}"
if "${PYTHON_CMD[@]}" manage.py collectstatic --noinput; then
    echo -e "${GREEN}✅ Frontend build and deployment complete!${NC}"
    echo -e "${GREEN}Static files collected to: ${PROJECT_ROOT}/static_collected/${NC}"
else
    echo -e "${RED}collectstatic failed. Aborting (set CONTINUE_ON_COLLECTSTATIC_FAIL=1 to ignore).${NC}"
    if [ "${CONTINUE_ON_COLLECTSTATIC_FAIL:-0}" = "1" ]; then
        echo -e "${YELLOW}Continuing despite collectstatic failure...${NC}"
        echo -e "${GREEN}✅ Frontend build complete!${NC}"
        echo -e "${GREEN}Frontend files built to: ${PROJECT_ROOT}/frontend/build/production/static/${NC}"
        echo -e "${YELLOW}To complete static file collection, fix any Python dependencies and run:${NC}"
        echo -e "${YELLOW}  ${PYTHON_DISPLAY} manage.py collectstatic --noinput${NC}"
    else
        exit 1
    fi
fi
