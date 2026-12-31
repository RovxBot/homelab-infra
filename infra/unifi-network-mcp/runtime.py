import http.client
import os
import re
import socket
import ssl
import sys

ORIGIN_HOST = "unifi-network-mcp.internal.cooked.beer"


def start():
    for key in ("UNIFI_NETWORK_USERNAME", "UNIFI_NETWORK_PASSWORD"):
        if not os.environ[key].strip():
            sys.exit(f"MCP startup: missing {key}")
    if not re.fullmatch(r"[0-9a-fA-F]{64}", os.environ["UNIFI_NETWORK_SSL_FINGERPRINT"]):
        sys.exit("MCP startup: controller pin must be a 64-digit SHA-256 fingerprint")
    token = os.environ["UNIFI_NETWORK_MCP_HTTP_AUTH_TOKEN"]
    if len(token) < 32 or not token.isascii() or not token.isprintable() or " " in token:
        sys.exit("MCP startup: invalid bearer token format")
    os.execvp("unifi-network-mcp", ["unifi-network-mcp"])


def probe(mode):
    connection = http.client.HTTPConnection("127.0.0.1", 3000, timeout=2)
    try:
        if mode == "https":
            context = ssl.create_default_context()
            with socket.create_connection(("127.0.0.1", 8443), timeout=2) as origin:
                connection.sock = context.wrap_socket(origin, server_hostname=ORIGIN_HOST)
        connection.request("GET", "/mcp", headers={"Host": ORIGIN_HOST} if mode == "https" else {})
        status = connection.getresponse().status
    except (OSError, http.client.HTTPException) as error:
        sys.exit(f"MCP {mode} probe: {type(error).__name__}")
    finally:
        connection.close()
    if status != 401:
        sys.exit(f"MCP {mode} probe: expected authentication challenge (401), got {status}")


if __name__ == "__main__":
    mode = sys.argv[1]
    if mode == "start":
        start()
    else:
        probe(mode)
