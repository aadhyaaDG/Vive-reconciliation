# Render's native Python runtime only runs `pip install`, which can't install
# the actual native ODBC driver pyodbc needs to talk to Azure SQL — that
# driver has to be installed at the OS level via apt. Switching to a Docker
# deploy gives us that control.

FROM python:3.12-slim-bookworm
# Pinned to Debian 12 (bookworm) specifically, not just "slim" — the
# unpinned python:3.14-slim tag resolved to Debian 13 (trixie), which
# doesn't match the debian/12 package list fetched below, and that
# mismatch is what caused apt-get to choke on a malformed sources entry.
# Nothing in this project needs Python 3.14 specifically; 3.12 is a safe,
# well-supported pin for compatibility with Microsoft's ODBC packages.

# Install the Microsoft ODBC Driver 18 for SQL Server.
# Reference: https://learn.microsoft.com/en-us/sql/connect/odbc/linux-mac/installing-the-microsoft-odbc-driver-for-sql-server
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl gnupg2 apt-transport-https ca-certificates \
    && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc \
        | gpg --dearmor -o /usr/share/keyrings/microsoft-prod.gpg \
    && curl -fsSL https://packages.microsoft.com/config/debian/12/prod.list \
        -o /etc/apt/sources.list.d/mssql-release.list \
    && sed -i 's#deb #deb [signed-by=/usr/share/keyrings/microsoft-prod.gpg] #' \
        /etc/apt/sources.list.d/mssql-release.list \
    && apt-get update \
    && ACCEPT_EULA=Y apt-get install -y --no-install-recommends \
        msodbcsql18 unixodbc-dev \
    && apt-get purge -y --auto-remove curl gnupg2 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Render sets $PORT dynamically; default to 8000 for local Docker runs.
EXPOSE 8000
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
