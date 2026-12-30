"""Announce the Adelaide maintenance window and request a worldserver rollout."""

import base64
from datetime import datetime, timedelta
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
import ssl
import time
from xml.etree import ElementTree
from zoneinfo import ZoneInfo


ADELAIDE = ZoneInfo("Australia/Adelaide")
SERVICE_ACCOUNT = Path("/var/run/secrets/kubernetes.io/serviceaccount")


def announce(message):
    credentials = f"{os.environ['SOAP_USERNAME']}:{os.environ['SOAP_PASSWORD']}"
    auth = base64.b64encode(credentials.encode()).decode()
    envelope = ElementTree.Element("{http://schemas.xmlsoap.org/soap/envelope/}Envelope")
    body = ElementTree.SubElement(envelope, "{http://schemas.xmlsoap.org/soap/envelope/}Body")
    command = ElementTree.SubElement(body, "{urn:AC}executeCommand")
    ElementTree.SubElement(command, "command").text = f"announce [Server] {message}"
    soap = HTTPConnection("wotlk-worldserver-soap.wotlk.svc.cluster.local", 7878, timeout=10)
    try:
        soap.request("POST", "/", ElementTree.tostring(envelope), {
            "Authorization": f"Basic {auth}",
            "Content-Type": "text/xml; charset=utf-8",
            "SOAPAction": "urn:AC#executeCommand",
        })
        response = soap.getresponse()
        if response.status != 200:
            raise RuntimeError(f"Worldserver announcement failed (HTTP {response.status})")
        result = ElementTree.fromstring(response.read(65536))
        if result.find(".//{urn:AC}executeCommandResponse") is None:
            raise RuntimeError("Worldserver did not acknowledge the announcement")
        print(message, flush=True)
    finally:
        soap.close()


def restart_worldserver():
    token = (SERVICE_ACCOUNT / "token").read_text().strip()
    tls = ssl.create_default_context(cafile=str(SERVICE_ACCOUNT / "ca.crt"))
    restart_job = os.environ["RESTART_JOB"]
    patch = {"spec": {"template": {"metadata": {"annotations": {
        "homelab.cooked.beer/weekly-restart-job": restart_job,
    }}}}}
    api = HTTPSConnection("kubernetes.default.svc", timeout=20, context=tls)
    try:
        api.request("PATCH",
                    "/apis/apps/v1/namespaces/wotlk/deployments/wotlk-worldserver"
                    "?fieldManager=flux-client-side-apply",
                    json.dumps(patch), {
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/merge-patch+json",
                    })
        status = api.getresponse().status
        if status != 200:
            raise RuntimeError(f"Worldserver restart request failed (HTTP {status})")
        print("Worldserver rollout accepted", flush=True)
    finally:
        api.close()


def now():
    return datetime.now(ADELAIDE)


def main():
    start = now()
    opening = start.replace(hour=4, minute=30, second=0, microsecond=0)
    if start.weekday() != 2 or not opening <= start < opening + timedelta(minutes=15):
        raise SystemExit("Skipping: outside the Wednesday 04:30–04:45 Adelaide start window")

    target = opening + timedelta(minutes=30)
    announce("Scheduled worldserver restart at 05:00 Adelaide time.")
    for minutes in (15, 5, 1):
        remaining = (target - timedelta(minutes=minutes) - now()).total_seconds()
        if remaining > 0:
            time.sleep(remaining)
            if now() >= target:
                raise SystemExit("Skipping: a countdown warning was delayed past 05:00")
            unit = "minute" if minutes == 1 else "minutes"
            announce(f"Scheduled worldserver restart in {minutes} {unit}.")

    time.sleep(max(0, (target - now()).total_seconds()))
    if not target <= now() < target + timedelta(seconds=30):
        raise SystemExit("Skipping: outside the 05:00 Adelaide restart window")
    restart_worldserver()


if __name__ == "__main__":
    main()
