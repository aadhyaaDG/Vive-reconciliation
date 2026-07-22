# Render's native Python runtime only runs `pip install`, which can't install
# the actual native ODBC driver pyodbc needs to talk to Azure SQL.
# The ODBC driver must be installed at the OS level, so we use Docker.

FROM python:3.12-slim-bookworm

# Pinned to Debian 12 (bookworm) for compatibility with Microsoft's
# Debian 12 ODBC packages.

# Install Microsoft ODBC Driver 18 for SQL Server.
#
# Use Microsoft's repository configuration package instead of manually
# importing the GPG key. This avoids GPG key/signature issues such as:
# NO_PUBKEY EB3E94ADBE1229CF
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl \
        ca-certificates \
    && curl -sSL -o packages-microsoft-prod.deb \
        https://packages.microsoft.com/config/debian/12/packages-microsoft-prod.deb \
    && dpkg -i packages-microsoft-prod.deb \
    && rm packages-microsoft-prod.deb \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends \
        msodbcsql18 \
        unixodbc-dev \
    && apt-get purge -y --auto-remove curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python dependencies separately so Docker can cache this layer
# when application code changes but requirements.txt does not.
COPY requirements.txt .

RUN pip install --no-cache-dir -r requirements.txt

# Copy application code.
COPY . .

# Render sets $PORT dynamically.
# 8000 is used as the fallback for local Docker runs.
EXPOSE 8000

CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
